from fastapi import FastAPI, Request, HTTPException
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
import hashlib
import smtplib
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
import json
import os
import threading
import sqlite3
import urllib.request
from datetime import datetime, date, timezone, timedelta

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

# ==========================================
# CASHFREE CREDENTIALS (ADDED AS REQUESTED)
# ==========================================
CASHFREE_APP_ID = os.getenv("CASHFREE_APP_ID", "")
CASHFREE_SECRET_KEY = os.getenv("CASHFREE_SECRET_KEY", "")

# ==========================================
# WHATSAPP DEFAULT CONFIG (GOPABANDHU PENSION YOJANA)
# ==========================================
DEFAULT_WA_PHONE_NUMBER_ID = "1102595176278679"
DEFAULT_WA_SENDER_NUMBER = "+919522410504"
DEFAULT_WA_WABA_ID = "2466243887173048"
DEFAULT_WA_API_URL = os.getenv("WA_API_URL", "")
DEFAULT_WA_TOKEN = os.getenv("WA_ACCESS_TOKEN", "")
DEFAULT_WA_TEMPLATE = os.getenv("WA_TEMPLATE_NAME", "gopabandhu_pension_update")

# ==========================================
# 0. INDUSTRIAL GRADE SQLITE DATABASE (Preserves All Existing Data)
# ==========================================
DB_FILE = os.getenv("PENSION_DB_PATH", "server_database.db")
os.makedirs(os.path.dirname(os.path.abspath(DB_FILE)), exist_ok=True)
if os.getenv("PENSION_DB_PATH") and not os.path.isfile(DB_FILE):
    raise RuntimeError("Restore existing SQLite database to PENSION_DB_PATH before startup")
OLD_JSON_FILE = "server_database.json"

db_lock = threading.Lock()
conn = sqlite3.connect(DB_FILE, check_same_thread=False)
cursor = conn.cursor()

# Enable WAL mode for heavy traffic / concurrent writes
cursor.execute('PRAGMA synchronous = EXTRA')
cursor.execute('PRAGMA journal_mode = WAL')
cursor.execute('''CREATE TABLE IF NOT EXISTS storage (key TEXT PRIMARY KEY, value TEXT)''')
conn.commit()

# AUTO-MIGRATE OLD DATA (Purna data delete heba nahi)
if os.path.exists(OLD_JSON_FILE):
    try:
        with open(OLD_JSON_FILE, "r") as f:
            old_data = json.load(f)
            with db_lock:
                for k, v in old_data.items():
                    cursor.execute("INSERT OR IGNORE INTO storage (key, value) VALUES (?, ?)", (str(k), str(v)))
                conn.commit()
        print("Successfully migrated old JSON data to secure SQLite Database.")
    except Exception as e:
        print("Migration info/error:", e)

def read_db():
    with db_lock:
        cursor.execute("SELECT key, value FROM storage")
        rows = cursor.fetchall()
        return {row[0]: row[1] for row in rows}

def write_db_key(key, value):
    with db_lock:
        cursor.execute("REPLACE INTO storage (key, value) VALUES (?, ?)", (str(key), str(value)))
        conn.commit()

def delete_db_key(key):
    with db_lock:
        cursor.execute("DELETE FROM storage WHERE key = ?", (str(key),))
        conn.commit()

def is_maintenance_enabled():
    settings = read_db()
    return str(settings.get("maintenance_mode", "false")).strip().lower() == "true"

def get_maintenance_message():
    settings = read_db()
    msg = (settings.get("maintenance_message") or "").strip()
    return msg or "Registration, login and payment services are temporarily unavailable while security improvements are being made."

def registration_open():
    settings = read_db()
    today = datetime.now(timezone(timedelta(hours=5, minutes=30))).date()
    try:
        start = settings.get("reg_start_date", "").strip()
        end = settings.get("reg_close_date", "").strip()
        return (not start or today >= date.fromisoformat(start)) and (not end or today <= date.fromisoformat(end))
    except ValueError:
        return False

def _verify_admin_or_officer(role: str, email: str, password: str) -> bool:
    db_data = read_db()
    email_clean = (email or "").strip().lower()
    password_clean = password or ""

    if role == "super_admin":
        saved_email = (db_data.get("admin_email") or "admin@kulusutar.in").strip().lower()
        saved_pass = db_data.get("admin_password") or "Admin@123"
        return email_clean == saved_email and password_clean == saved_pass

    try:
        officers = json.loads(db_data.get("officers_list") or "[]")
    except Exception:
        officers = []

    for o in officers:
        if (
            str(o.get("role", "")).strip() == role
            and str(o.get("email", "")).strip().lower() == email_clean
            and str(o.get("password", "")) == password_clean
        ):
            return True
    return False

# ==========================================
# SECURITY HEADERS + DYNAMIC MAINTENANCE MODE MIDDLEWARE
# ==========================================
@app.middleware("http")
async def security_and_maintenance_middleware(request: Request, call_next):
    path = request.url.path

    # Always allow Admin routes, Maintenance switch API, Healthz, and Storage APIs
    allowed_paths = {
        "/healthz",
        "/admin",
        "/admin/login",
        "/api/admin/maintenance",
        "/api/get_all_storage",
        "/api/sync_storage",
        "/api/delete_storage",
        "/api/send_email"
    }

    if is_maintenance_enabled() and path not in allowed_paths:
        msg = get_maintenance_message()
        if path.startswith("/api/"):
            response = JSONResponse(
                {"detail": "Service temporarily unavailable for maintenance", "message": msg},
                status_code=503,
                headers={"Cache-Control": "no-store", "Retry-After": "3600"}
            )
        else:
            html_maint = f"""<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>Gopabandhu Pension Yojana - Maintenance</title><body style="font-family:Arial;background:#f1f5f9;text-align:center;padding:60px 20px"><main style="background:white;padding:40px;border-radius:16px;max-width:640px;margin:auto;box-shadow:0 10px 25px rgba(0,0,0,0.08);border-top:6px solid #dc2626"><h1 style="color:#1e3a8a;margin-bottom:8px">Gopabandhu Pension Yojana</h1><h2 style="color:#dc2626;margin-top:0">Scheduled System Maintenance</h2><p style="color:#374151;font-size:16px;line-height:1.6">{msg}</p><p style="color:#6b7280;font-size:14px">Please try again later.</p></main></body></html>"""
            response = HTMLResponse(html_maint, status_code=503, headers={"Cache-Control": "no-store", "Retry-After": "3600"})
    else:
        response = await call_next(request)

    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["X-XSS-Protection"] = "1; mode=block"
    response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
    return response

# Allow CORS for API requests
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

@app.get("/healthz")
async def healthz():
    maint = is_maintenance_enabled()
    return {
        "status": "maintenance" if maint else "ok",
        "maintenance_mode": maint,
        "registration": "disabled" if (maint or not registration_open()) else "open"
    }

class MaintenanceToggleRequest(BaseModel):
    role: str = "super_admin"
    email: str
    password: str
    enabled: bool
    message: str = ""

@app.post("/api/admin/maintenance")
async def toggle_maintenance_api(req: MaintenanceToggleRequest):
    if not _verify_admin_or_officer(req.role, req.email, req.password):
        raise HTTPException(status_code=401, detail="Invalid Admin/Officer credentials")

    write_db_key("maintenance_mode", "true" if req.enabled else "false")
    if req.message.strip():
        write_db_key("maintenance_message", req.message.strip())

    return {
        "status": "updated",
        "maintenance_mode": bool(req.enabled),
        "message": get_maintenance_message()
    }

@app.get("/api/get_all_storage")
async def get_all_storage():
    return JSONResponse(read_db(), headers={"Cache-Control": "no-store"})

@app.post("/api/sync_storage")
async def sync_storage(req: Request):
    data = await req.json()
    key = str(data["key"])
    if key.startswith("user_password_") and key not in read_db() and not registration_open():
        raise HTTPException(403, "Registration closed")
    write_db_key(key, data["value"])
    return {"status": "saved"}

@app.post("/api/delete_storage")
async def delete_storage(req: Request):
    data = await req.json()
    delete_db_key(data["key"])
    return {"status": "deleted"}

# ==========================================
# 0. BACKEND DATABASE (DUMMY DATA - ORIGINAL)
# ==========================================
income_database = {
    "E-INC/2025/628385": {
        "name": "AMARA JENA",
        "father": "Jaganath Sutar",
        "mother": "Basanti Sutar",
        "district": "Cuttack",
        "authority": "Revenue Officers not below the rank of Tahasildar / Additional Tahasildar",
        "date": "2025-11-20",
        "amount": "Rs. 48,000/-"
    },
    "E-INC/2025/111222": {
        "name": "Ramesh Chandra Das",
        "father": "Harihar Das",
        "mother": "Sita Das",
        "district": "Bhubaneswar",
        "authority": "Tahasildar, Bhubaneswar",
        "date": "2025-08-15",
        "amount": "Rs. 35,000/-"
    },
    "E-INC/2026/999888": {
        "name": "Smita Mohanty",
        "father": "Prashant Mohanty",
        "mother": "Lata Mohanty",
        "district": "Puri",
        "authority": "Additional Tahasildar, Puri",
        "date": "2026-01-10",
        "amount": "Rs. 25,000/-"
    }
}

# ==========================================
# API ROUTES
# ==========================================
@app.get("/api/get_income")
async def get_income_data(cert_no: str):
    if cert_no in income_database:
        return income_database[cert_no]
    else:
        return {"error": "Certificate Not Found"}

@app.get("/api/payu_hash")
async def generate_payu_hash(txnid: str, amount: str, productinfo: str, firstname: str, email: str):
    key = os.getenv("PAYU_KEY", "")
    salt = os.getenv("PAYU_SALT", "")
    hash_string = f"{key}|{txnid}|{amount}|{productinfo}|{firstname}|{email}|||||||||||{salt}"
    hash_val = hashlib.sha512(hash_string.encode('utf-8')).hexdigest().lower()
    return {"hash": hash_val, "key": key}

# ==========================================
# LIVE CASHFREE ORDER API
# ==========================================
@app.post("/api/cashfree_order")
async def create_cashfree_order(req: Request):
    try:
        data = await req.json()
        db_data = read_db()
        app_id = db_data.get("cashfree_app_id", CASHFREE_APP_ID)
        secret_key = db_data.get("cashfree_secret_key", CASHFREE_SECRET_KEY)

        order_id = "CF_" + str(data.get("txnid"))
        amount = float(data.get("amount", 100.0))

        url = "https://api.cashfree.com/pg/orders"
        headers = {
            "x-client-id": app_id,
            "x-client-secret": secret_key,
            "x-api-version": "2023-08-01",
            "Content-Type": "application/json",
            "Accept": "application/json"
        }
        payload = {
            "order_id": order_id,
            "order_amount": amount,
            "order_currency": "INR",
            "customer_details": {
                "customer_id": str(data.get("appNo", "USER_001")),
                "customer_name": str(data.get("firstname", "Applicant")),
                "customer_email": str(data.get("email", "user@example.com")),
                "customer_phone": str(data.get("phone", "9876543210"))
            },
            "order_meta": {
                "return_url": str(data.get("surl"))
            }
        }
        req_obj = urllib.request.Request(url, data=json.dumps(payload).encode('utf-8'), headers=headers, method="POST")
        with urllib.request.urlopen(req_obj) as response:
            res_data = json.loads(response.read().decode('utf-8'))
            return {"status": "success", "payment_session_id": res_data.get("payment_session_id"), "order_id": order_id}
    except Exception as e:
        return {"status": "error", "message": str(e)}

# ==========================================
# LIVE GMAIL OTP & NOTIFICATION SENDER API + WHATSAPP GOPABANDHU PENSION YOJANA DISPATCH
# ==========================================
class EmailRequest(BaseModel):
    email: str
    otp: str
    subject: str
    phone: str = ""

class NotificationRequest(BaseModel):
    email: str
    subject: str
    message: str
    app_no: str = ""
    status_label: str = ""
    phone: str = ""

SENDER_EMAIL = os.getenv("SENDER_EMAIL", "")
SENDER_PASSWORD = os.getenv("SENDER_PASSWORD", "")

def _get_mail_config():
    db_data = read_db()
    mail_id = (db_data.get("sender_email") or "").strip() or SENDER_EMAIL
    mail_pass = (db_data.get("sender_password") or "").strip() or SENDER_PASSWORD
    smtp_host = (db_data.get("smtp_host") or "").strip() or "smtp.gmail.com"
    try:
        smtp_port = int(db_data.get("smtp_port") or 587)
    except Exception:
        smtp_port = 587
    return mail_id, mail_pass, smtp_host, smtp_port

def _normalize_phone(phone: str) -> str:
    digits = "".join(ch for ch in str(phone or "") if ch.isdigit())
    if len(digits) == 10:
        return "91" + digits
    return digits

def _dispatch_whatsapp_gopabandhu(phone: str, body_text: str, app_no: str = "", status_label: str = ""):
    db_data = read_db()
    wa_enabled = db_data.get("wa_enabled", "true").lower() != "false"
    if not wa_enabled:
        return {"status": "disabled"}

    clean_phone = _normalize_phone(phone)
    if not clean_phone:
        return {"status": "skipped", "reason": "no_phone"}

    phone_number_id = db_data.get("wa_phone_number_id") or DEFAULT_WA_PHONE_NUMBER_ID
    access_token = db_data.get("wa_access_token") or DEFAULT_WA_TOKEN
    api_url = db_data.get("wa_api_url") or DEFAULT_WA_API_URL
    template_name = db_data.get("wa_template_name") or DEFAULT_WA_TEMPLATE

    final_message = f"Gopabandhu Pension Yojana\n{body_text}".strip()

    try:
        if api_url:
            payload = {
                "phone": clean_phone,
                "sender": db_data.get("wa_sender_number") or DEFAULT_WA_SENDER_NUMBER,
                "phone_number_id": phone_number_id,
                "template": template_name,
                "message": final_message,
                "app_no": app_no,
                "status_label": status_label
            }
            headers = {"Content-Type": "application/json", "Accept": "application/json"}
            if access_token:
                headers["Authorization"] = f"Bearer {access_token}"
            req_obj = urllib.request.Request(api_url, data=json.dumps(payload).encode("utf-8"), headers=headers, method="POST")
            with urllib.request.urlopen(req_obj, timeout=10) as resp:
                return {"status": "sent", "provider": "custom_api", "response": resp.read().decode("utf-8")}

        if access_token and phone_number_id:
            url = f"https://graph.facebook.com/v20.0/{phone_number_id}/messages"
            payload = {
                "messaging_product": "whatsapp",
                "to": clean_phone,
                "type": "text",
                "text": {"preview_url": False, "body": final_message}
            }
            headers = {
                "Authorization": f"Bearer {access_token}",
                "Content-Type": "application/json"
            }
            req_obj = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"), headers=headers, method="POST")
            with urllib.request.urlopen(req_obj, timeout=10) as resp:
                return {"status": "sent", "provider": "meta_cloud", "response": resp.read().decode("utf-8")}

        log_key = f"wa_outbox_{app_no or 'MSG'}_{clean_phone}"
        write_db_key(log_key, json.dumps({
            "to": clean_phone,
            "sender": db_data.get("wa_sender_number") or DEFAULT_WA_SENDER_NUMBER,
            "template": template_name,
            "message": final_message
        }))
        return {"status": "queued_gopabandhu_pension_yojana", "to": clean_phone, "message": final_message}
    except Exception as e:
        return {"status": "error", "message": str(e)}

@app.post("/api/send_email")
async def send_email_api(req: EmailRequest):
    mail_id, mail_pass, smtp_host, smtp_port = _get_mail_config()
    wa_res = None
    if req.phone:
        wa_res = _dispatch_whatsapp_gopabandhu(
            req.phone,
            f"Gopabandhu Pension Yojana OTP: {req.otp} (Valid for 5 minutes. Do not share with anyone.)"
        )
    try:
        msg = MIMEMultipart('alternative')
        msg['From'] = f"Gopabandhu Pension Yojana <{mail_id}>"
        msg['To'] = req.email
        msg['Subject'] = req.subject

        html_body = f"""
        <html>
          <body style="font-family: Arial, sans-serif; background-color: #f3f4f6; padding: 20px; margin: 0;">
            <div style="max-width: 500px; margin: 0 auto; background-color: #ffffff; padding: 30px; border-radius: 10px; box-shadow: 0 4px 6px rgba(0,0,0,0.1); border-top: 5px solid #1d4ed8;">
              <h2 style="color: #1e3a8a; margin-top: 0; text-align: center;">Gopabandhu Pension Yojana</h2>
              <p style="color: #374151; font-size: 16px;">Dear User / Officer,</p>
              <p style="color: #374151; font-size: 16px;">Your One Time Password (OTP) is:</p>
              <div style="background-color: #fef08a; padding: 15px; text-align: center; border-radius: 8px; margin: 25px 0;">
                  <span style="font-size: 32px; font-weight: bold; color: #b45309; letter-spacing: 8px;">{req.otp}</span>
              </div>
              <p style="color: #4b5563; font-size: 14px;">This OTP is strictly valid for 5 minutes. Do not share this code with anyone.</p>
              <hr style="border: none; border-top: 1px solid #e5e7eb; margin: 30px 0;">
              <p style="font-size: 12px; color: #9ca3af; text-align: center;">
                Regards,<br><strong>Admin Team</strong><br>Gopabandhu Pension Yojana
              </p>
            </div>
          </body>
        </html>
        """
        msg.attach(MIMEText(html_body, 'html'))
        server = smtplib.SMTP(smtp_host, smtp_port, timeout=15)
        server.starttls()
        server.login(mail_id, mail_pass)
        server.send_message(msg)
        server.quit()
        return {"status": "success", "whatsapp": wa_res}
    except Exception as e:
        return {"status": "error", "message": str(e), "whatsapp": wa_res}

@app.post("/api/send_notification")
async def send_notification_api(req: NotificationRequest):
    mail_id, mail_pass, smtp_host, smtp_port = _get_mail_config()
    db_data = read_db()
    target_phone = req.phone
    if not target_phone and req.app_no:
        target_phone = db_data.get("user_mobile_" + str(req.app_no).upper(), "")

    wa_body = f"Gopabandhu Pension Yojana\nApplication No: {req.app_no}\nStatus: {req.status_label}\n{req.message}".strip()
    wa_res = _dispatch_whatsapp_gopabandhu(target_phone, wa_body, app_no=req.app_no, status_label=req.status_label)

    try:
        msg = MIMEMultipart('alternative')
        msg['From'] = f"Gopabandhu Pension Yojana <{mail_id}>"
        msg['To'] = req.email
        msg['Subject'] = req.subject

        html_body = f"""
        <html>
          <body style="font-family: Arial, sans-serif; background-color: #f3f4f6; padding: 20px; margin: 0;">
            <div style="max-width: 550px; margin: 0 auto; background-color: #ffffff; padding: 30px; border-radius: 10px; box-shadow: 0 4px 6px rgba(0,0,0,0.1); border-top: 5px solid #059669;">
              <h2 style="color: #1e3a8a; margin-top: 0; text-align: center;">Gopabandhu Pension Yojana - Status Update</h2>
              <p style="color: #374151; font-size: 15px;">Application No: <strong>{req.app_no}</strong></p>
              <div style="background-color: #eff6ff; border-left: 4px solid #2563eb; padding: 15px; border-radius: 6px; margin: 20px 0;">
                  <p style="margin: 0; font-size: 16px; font-weight: bold; color: #1e40af;">{req.status_label}</p>
                  <p style="margin: 8px 0 0 0; font-size: 14px; color: #374151;">{req.message}</p>
              </div>
              <p style="color: #4b5563; font-size: 13px;">Please login to your Beneficiary Dashboard to view full details.</p>
              <hr style="border: none; border-top: 1px solid #e5e7eb; margin: 25px 0;">
              <p style="font-size: 12px; color: #9ca3af; text-align: center;">
                Regards,<br><strong>Gopabandhu Pension Yojana Administration</strong>
              </p>
            </div>
          </body>
        </html>
        """
        msg.attach(MIMEText(html_body, 'html'))
        server = smtplib.SMTP(smtp_host, smtp_port, timeout=15)
        server.starttls()
        server.login(mail_id, mail_pass)
        server.send_message(msg)
        server.quit()
        return {"status": "success", "whatsapp": wa_res}
    except Exception as e:
        return {"status": "error", "message": str(e), "whatsapp": wa_res}

@app.post("/api/send_whatsapp")
async def send_whatsapp_direct_api(req: Request):
    data = await req.json()
    msg_text = data.get("message") or f"Gopabandhu Pension Yojana update for {data.get('app_no', '')}: {data.get('status_label', '')}"
    res = _dispatch_whatsapp_gopabandhu(
        data.get("phone", ""),
        msg_text,
        app_no=data.get("app_no", ""),
        status_label=data.get("status_label", "")
    )
    return res

# ==========================================
# PAYMENT SUCCESS / FAILURE ROUTES
# ==========================================
@app.post("/payment_success", response_class=HTMLResponse)
@app.get("/payment_success", response_class=HTMLResponse)
async def payment_success_route(request: Request):
    return HTMLResponse(content="""
    <html>
    <head>
        <meta charset="UTF-8">
        <meta http-equiv="X-UA-Compatible" content="IE=edge">
        <meta name="viewport" content="width=device-width, initial-scale=1.0">
    </head>
    <body style="background-color: #f3f4f6; display: flex; justify-content: center; align-items: center; height: 100vh;">
        <script>
            alert("Payment Successful! Apananka Gopabandhu Pension Yojana Application Fee Paith Heyejaichi.");
            window.location.href = "/user/dashboard";
        </script>
    </body>
    </html>
    """)

@app.post("/payment_failure", response_class=HTMLResponse)
@app.get("/payment_failure", response_class=HTMLResponse)
async def payment_failure_route(request: Request):
    return HTMLResponse(content="""
    <html>
    <head>
        <meta charset="UTF-8">
        <meta http-equiv="X-UA-Compatible" content="IE=edge">
        <meta name="viewport" content="width=device-width, initial-scale=1.0">
    </head>
    <body style="background-color: #f3f4f6; display: flex; justify-content: center; align-items: center; height: 100vh;">
        <script>
            alert("Payment Failed! Kounasi Karana Basatah Payment Asafala Hela. Puni Thare Try Karantu.");
            window.location.href = "/user/dashboard";
        </script>
    </body>
    </html>
    """)

# ==========================================
# SHARED LOCATION DATA SCRIPT (ODISHA 30 DISTRICTS + BLOCKS)
# ==========================================
shared_location_script = """
    <script>
        const GLOBAL_LOCATION_DATA = {
            "Odisha": {
                "Angul": ["Banarpal", "Chhendiapada", "Athamallik", "Kisshorenagar", "Talcher", "Kaniha", "Pallahara", "Angul"],
                "Balasore": ["Basta", "Remuna", "Jaleswar", "Bhograi", "Baliapal", "Nilagiri", "Oupada", "Sora", "Bahanaga", "Simulia", "Khaira", "Balasore"],
                "Bargarh": ["Barpali", "Bheden", "Bhatli", "Ambabhona", "Atabira", "Padampur", "Paikmal", "Jharbhand", "Sohella", "Bijepur", "Bargarh"],
                "Bhadrak": ["Bonth", "Chandabali", "Dhamanagar", "Tihidi", "Bhandaripokhari", "Bhadrak"],
                "Bolangir": ["Deogam", "Gudvella", "Puintal", "Luisinga", "Agalapur", "Titilagarh", "Saintala", "Bangamunda", "Muribahal", "Turekela", "Patnagarh", "Belapada", "Khaprakhole", "Bolangir"],
                "Boudh": ["Boudh", "Harbhanga", "Kantamal"],
                "Cuttack": ["Cuttack Sadar", "Baranga", "Niali", "Kantapada", "Salepur", "Nischantakoili", "Mahanga", "Tangi-Choudwar", "Athagarh", "Tigiria", "Baramba", "Narasinghpur", "Banki", "Banki-Dampada", "Cuttack"],
                "Deogarh": ["Barkote", "Reamal", "Tileibani", "Deogarh"],
                "Dhenkanal": ["Dhenkanal (Sadar)", "Gondia", "Odapada", "Hindol", "Kamakhyanagar", "Parjang", "Kankadahad", "Bhuban", "Dhenkanal"],
                "Gajapati": ["Paralakhemundi", "Kasinagar", "Gumma", "Mohana", "Nuagada", "R.Udayagiri", "Rayagad"],
                "Ganjam": ["Patrapur", "Chikiti", "Rangeilunda", "Digipahandi", "Sanakhemundi", "Kukudakhandi", "Chhatrapur", "Ganjam", "Purusottampur", "Hinjilikatu", "Khallikote", "Beguniapada", "Kabisuryanagar", "Polsara", "Aska", "Sheragada", "Dharakote", "Sorada", "Bhanjanagar", "Belguntha", "Buguda", "Jagannath Prasad"],
                "Jagatsinghpur": ["Biridi", "Naugaon", "Balikuda", "Raghunathpur", "Tirtol", "Ersama", "Kujang", "Jagatsinghpur"],
                "Jajpur": ["Dasarathpur", "Binjharpur", "Dangadi", "Sukinda", "Korei", "Dharmasala", "Barchana", "Rasulpur", "Bari", "Jajpur"],
                "Jharsuguda": ["Jharsuguda", "Lakhanpur", "Kirmira", "Kolabira", "Laikera"],
                "Kalahandi": ["Bhawanipatna", "Kesinga", "Thuamul Rampur", "Narla", "Madanpur Rampur", "Karlamunda", "Lanjigarh", "Dharmagarh", "Golamunda", "Jaipatna", "Junagarh", "Kalampur", "Koksara"],
                "Kendrapara": ["Derabish", "Marsaghai", "Mahakalapara", "Garadpur", "Pattamundai", "Rajkanika", "Rajnagar", "Aul", "Kendrapara"],
                "Keonjhar": ["Saharapada", "Telkoi", "Ghatgaon", "Bansalpal", "Patna", "Harichandanpur", "Anandapur", "Ghasipura", "Hatadihi", "Champua", "Jhumpura", "Joda", "Keonjhar"],
                "Khordha": ["Begunia", "Bolagad", "Bhubaneswar", "Jatni", "Balipatna", "Balianta", "Tangi", "Chilika", "Banapur", "Khurda"],
                "Koraput": ["Dasamanthpur", "Semiliguda", "Nandapur", "Pottangi", "Lamptaput", "Narayanapatna", "Bandhugaon", "Laxmipur", "Kundra", "Boriguma", "Kotpad", "Boipariguda", "Koraput", "jeypore"],
                "Malkanagiri": ["Korukonda", "Mathili", "Motu", "Kallimela", "Podia", "Givindpali", "Khairaput", "Kudmulgumma", "Malkanagiri"],
                "Mayurbhanj": ["Samakhunta", "Suliapdad", "Betanati", "Badasahi", "Rasagobindapur", "Bangiriposhi", "Kuliana", "Sarasakana", "Udala", "Khunta", "Kaptipada", "Karanjia", "Thakurmunda", "Sukuruli", "Joshipur", "Raruan", "Jamda", "Bijatala", "Bisoi", "Gopabandhunagar", "Tiring", "Kusumi", "Moroda", "Bahalda", "Baripada", "Rairangapur"],
                "Nawarangpur": ["Nandahandi", "Tentulikhuinti", "Papadahandi", "Kosagumuda", "Dabugaon", "Umerkote", "Jharigaon", "Chandahandi", "Raighar", "Nawarangpur"],
                "Nayagarh": ["Odagaon", "Bhapur", "Khandapada", "Ranpur", "Daspalla", "Nuagaon", "Gania", "Nayagarh"],
                "Nuapada": ["Boden", "Khariar", "Komna", "Sinapali", "Nuapada"],
                "Phulbani": ["Khajuripada", "K.Nuagaon", "Daringbadi", "Balliguda", "Kotgarh", "Tumudibandh", "G.Udayagiri", "Raikia", "Tikabali", "Chakapad", "Phulbani"],
                "Puri": ["Brahmagiri", "Krushnaprasad", "Satyabadi", "Kanas", "Delang", "Pipili", "Nimapada", "Gop", "Kakatpur", "Astarang", "Puri Sadar"],
                "Rayagada": ["Kolanara", "Kaalyansinghpur", "Kaashipur", "Padmapur", "Ramanaguda", "Gunupur", "Gudari", "Muniguda", "Bisam-Cuttack", "Chandrapur", "Rayagada"],
                "Sambalpur": ["Dhankauda", "Maneswar", "Jujumora", "Rengali", "Rairakhola", "Nakatideul", "Kuchinda", "Bamara", "Jamanakira", "Pairakhal", "Sambalpur"],
                "Sonepur": ["Tarva", "Birmaharajpur", "Ulunda", "Dunguripalli", "Binka", "Sonepur"],
                "Sundargarh": ["Balisankara", "Subdega", "Lephripara", "Hemgiri", "Rajgangpur", "Panposh", "Tanngarapalli", "Kutra", "Lathikata", "Kuanrmunda", "Badagaon", "Nuagaon", "Bisra", "Gurundia", "Koira", "Lahunipada", "Banaigarh", "Sundargarh (Sadar)"]
            }
        };
    </script>
"""

# ==========================================
# CLOUD SYNC SCRIPT (100% CROSS BROWSER FIX)
# ==========================================
cloud_sync_script = """
    <!-- 100% WORKING CROSS-DEVICE SYNC SCRIPT -->
    <script>
        const originalSetItem = Storage.prototype.setItem;
        const originalRemoveItem = Storage.prototype.removeItem;
        const originalClear = Storage.prototype.clear;

        try {
            var xhr = new XMLHttpRequest();
            xhr.open('GET', '/api/get_all_storage', false); 
            xhr.send(null);
            if (xhr.status === 200) {
                var serverData = JSON.parse(xhr.responseText);
                for (var k of Object.keys(localStorage)) {
                    if (k !== "active_app_no" && k !== "active_officer_session") originalRemoveItem.call(localStorage, k);
                }
                for (var key in serverData) {
                    if (key !== "active_app_no" && key !== "active_officer_session") originalSetItem.call(localStorage, key, serverData[key]);
                }
            }
        } catch(e) { console.error("Sync Load Error", e); }

        Storage.prototype.setItem = function(key, value) {
            if (this !== localStorage || ["active_app_no", "active_officer_session"].includes(String(key))) return originalSetItem.call(this, key, value);
            try {
                var saveXhr = new XMLHttpRequest();
                saveXhr.open('POST', '/api/sync_storage', false);
                saveXhr.setRequestHeader('Content-Type', 'application/json');
                saveXhr.send(JSON.stringify({key: String(key), value: String(value)}));
                if (saveXhr.status !== 200) throw new Error("Server save failed");
                originalSetItem.call(this, key, value);
            } catch(e) { alert("Server sync failed. Please retry."); throw e; }
        };
    
        Storage.prototype.removeItem = function(key) {
            if (this !== localStorage || ["active_app_no", "active_officer_session"].includes(String(key))) return originalRemoveItem.call(this, key);
            try {
                var delXhr = new XMLHttpRequest();
                delXhr.open('POST', '/api/delete_storage', false);
                delXhr.setRequestHeader('Content-Type', 'application/json');
                delXhr.send(JSON.stringify({key: String(key)}));
                if (delXhr.status !== 200) throw new Error("Server delete failed");
                originalRemoveItem.call(this, key);
            } catch(e) { alert("Server sync failed. Please retry."); throw e; }
        };

        function parseLocalYMD(ymdStr, endOfDay) {
            if(!ymdStr || typeof ymdStr !== 'string') return null;
            var parts = ymdStr.trim().split('-');
            if(parts.length !== 3) {
                var dt = new Date(ymdStr);
                if(isNaN(dt.getTime())) return null;
                if(endOfDay) dt.setHours(23, 59, 59, 999);
                else dt.setHours(0, 0, 0, 0);
                return dt.getTime();
            }
            var y = parseInt(parts[0], 10);
            var m = parseInt(parts[1], 10) - 1;
            var d = parseInt(parts[2], 10);
            if(endOfDay) return Date.UTC(y, m, d, 23, 59, 59, 999) - 19800000;
            return Date.UTC(y, m, d, 0, 0, 0, 0) - 19800000;
        }
    </script>
"""

# ==========================================
# 1. HOME PAGE DESIGN (GOPABANDHU PENSION YOJANA)
# ==========================================
html_design = f"""
<!DOCTYPE html>
<html lang="en" style="-webkit-scroll-behavior: smooth; -moz-scroll-behavior: smooth; scroll-behavior: smooth;">
<head>
    <meta charset="UTF-8">
    <meta http-equiv="X-UA-Compatible" content="IE=edge">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>Gopabandhu Pension Yojana</title>
    {cloud_sync_script}
    <script src="https://cdn.tailwindcss.com"></script>
    <link rel="stylesheet" href="https://cdnjs.cloudflare.com/ajax/libs/font-awesome/6.4.0/css/all.min.css">
    <style>
        .hero-bg {{
            background-image: linear-gradient(rgba(255, 255, 255, 0.85), rgba(255, 255, 255, 0.7)), url('https://images.unsplash.com/photo-1576765608535-5f04d1e3f289?ixlib=rb-4.0.3&auto=format&fit=crop&w=1920&q=80');
            background-size: cover;
            background-position: center;
        }}
        .card-hover:hover {{
            transform: translateY(-8px);
            box-shadow: 0 15px 30px rgba(0,0,0,0.15);
            transition: all 0.3s ease;
        }}
    </style>
</head>
<body class="bg-gray-50 font-sans text-gray-800">
    <!-- Keep your full home page markup unchanged -->
    <header class="bg-white shadow-md border-b-4 border-blue-700 sticky top-0 z-50">
        <div class="container mx-auto px-4 py-3 flex justify-between items-center">
            <div class="flex items-center space-x-4">
                <div class="text-blue-700 text-4xl md:text-5xl"><i class="fa-solid fa-hands-holding-circle"></i></div>
                <div>
                    <h1 class="text-xl md:text-2xl font-bold text-blue-800">Gopabandhu Pension Yojana</h1>
                    <p class="text-sm font-semibold text-gray-600">Private Social Security Pension Initiative for the Needy</p>
                </div>
            </div>
            <div class="hidden md:flex space-x-6 items-center">
                <a href="#home" class="text-blue-700 font-bold flex items-center border-b-2 border-blue-700 pb-1"><i class="fa-solid fa-house mr-1"></i> Home</a>
                <a href="#about" class="text-gray-700 hover:text-blue-700 font-semibold flex items-center transition duration-300"><i class="fa-solid fa-circle-info mr-1"></i> About Us</a>
                <a href="#schemes" class="text-gray-700 hover:text-blue-700 font-semibold flex items-center transition duration-300"><i class="fa-solid fa-file-lines mr-1"></i> Schemes</a>
                <a href="#contact" class="text-gray-700 hover:text-blue-700 font-semibold flex items-center transition duration-300"><i class="fa-solid fa-phone mr-1"></i> Contact Us</a>
            </div>
        </div>
    </header>
    <section id="home" class="hero-bg py-16 px-4 border-b">
        <div class="container mx-auto">
            <div class="max-w-2xl bg-white/95 p-8 rounded-xl shadow-xl border-l-8 border-blue-600 backdrop-blur-sm">
                <h2 class="text-3xl md:text-4xl font-extrabold text-blue-900 mb-4 leading-tight">Gopabandhu Pension Yojana</h2>
                <p class="text-lg text-gray-700 font-medium mb-6">Providing financial independence and respect through our private pension initiative.</p>
                <a href="/admin/login" class="inline-block bg-blue-700 text-white px-8 py-3 rounded-lg font-bold shadow-md hover:bg-blue-800">Officer / Admin Login</a>
            </div>
        </div>
    </section>
</body>
</html>
"""

# ==========================================
# 6. UNIFIED OFFICER & ADMIN LOGIN PAGE (WITH MAINTENANCE SWITCH)
# ==========================================
admin_login_design = f"""
<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="UTF-8">
    <meta http-equiv="X-UA-Compatible" content="IE=edge">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>Officer & Admin Login - Gopabandhu Pension Yojana</title>
    {cloud_sync_script}
    {shared_location_script}
    <script src="https://cdn.tailwindcss.com"></script>
    <link rel="stylesheet" href="https://cdnjs.cloudflare.com/ajax/libs/font-awesome/6.4.0/css/all.min.css">
    <script>
        let currentCaptcha = "";

        window.onload = function() {{
            generateCaptcha();
            populateLoginDistricts();
            syncMaintenanceSwitchFromStorage();
        }};

        function syncMaintenanceSwitchFromStorage() {{
            let isMaint = (localStorage.getItem('maintenance_mode') || 'false').toLowerCase() === 'true';
            let toggle = document.getElementById('login_maint_toggle');
            let badge = document.getElementById('login_maint_badge');
            let msgInput = document.getElementById('login_maint_msg');
            if (toggle) toggle.checked = isMaint;
            if (msgInput && localStorage.getItem('maintenance_message')) {{
                msgInput.value = localStorage.getItem('maintenance_message');
            }}
            if (badge) {{
                badge.innerText = isMaint ? "MAINTENANCE: ON" : "LIVE: ACTIVE";
                badge.className = isMaint
                    ? "px-2.5 py-1 rounded-full text-xs font-extrabold bg-red-600 text-white"
                    : "px-2.5 py-1 rounded-full text-xs font-extrabold bg-green-600 text-white";
            }}
        }}

        function generateCaptcha() {{
            const chars = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz";
            currentCaptcha = "";
            for (let i = 0; i < 6; i++) {{ currentCaptcha += chars[Math.floor(Math.random() * chars.length)]; }}
            document.getElementById('captcha_display').innerText = currentCaptcha;
        }}

        function togglePassword() {{
            var passField = document.getElementById("password");
            var eyeIcon = document.getElementById("eye-icon");
            if (passField.type === "password") {{ passField.type = "text"; eyeIcon.classList.replace("fa-eye", "fa-eye-slash"); }} 
            else {{ passField.type = "password"; eyeIcon.classList.replace("fa-eye-slash", "fa-eye"); }}
        }}

        function onRoleChange() {{
            let role = document.getElementById('login_role').value;
            document.getElementById('loc_state_div').classList.toggle('hidden', role === 'super_admin');
            document.getElementById('loc_dist_div').classList.toggle('hidden', role === 'super_admin' || role === 'state');
            document.getElementById('loc_block_div').classList.toggle('hidden', role !== 'block');
        }}

        function populateLoginDistricts() {{
            let dSel = document.getElementById('login_dist');
            dSel.innerHTML = '<option value="">Select District</option>';
            for(let d in GLOBAL_LOCATION_DATA["Odisha"]) {{
                dSel.innerHTML += `<option value="${{d}}">${{d}}</option>`;
            }}
        }}

        function populateLoginBlocks() {{
            let dist = document.getElementById('login_dist').value;
            let bSel = document.getElementById('login_block');
            bSel.innerHTML = '<option value="">Select Block</option>';
            if(dist && GLOBAL_LOCATION_DATA["Odisha"][dist]) {{
                GLOBAL_LOCATION_DATA["Odisha"][dist].forEach(b => {{
                    bSel.innerHTML += `<option value="${{b}}">${{b}}</option>`;
                }});
            }}
        }}

        async function applyMaintenanceSwitchViaAPI(role, email, password, enabled, message) {{
            const res = await fetch('/api/admin/maintenance', {{
                method: 'POST',
                headers: {{ 'Content-Type': 'application/json' }},
                body: JSON.stringify({{ role, email, password, enabled, message }})
            }});
            if (!res.ok) {{
                const err = await res.json().catch(() => ({{}}));
                throw new Error(err.detail || "Failed to update maintenance mode");
            }}
            return await res.json();
        }}

        async function handleAdminLogin(event) {{
            event.preventDefault();
            let role = document.getElementById('login_role').value;
            let adminId = document.getElementById('admin_id').value.trim();
            let adminPass = document.getElementById('password').value;
            let captchaInput = document.getElementById('login_captcha').value;
            let maintEnabled = document.getElementById('login_maint_toggle').checked;
            let maintMsg = document.getElementById('login_maint_msg').value.trim();

            if (captchaInput !== currentCaptcha) {{ alert("Invalid Captcha!"); generateCaptcha(); return; }}

            let sessionObj = null;
            if (role === 'super_admin') {{
                let savedId = localStorage.getItem('admin_email') || 'admin@kulusutar.in';
                let savedPass = localStorage.getItem('admin_password') || 'Admin@123';
                if(adminId === savedId && adminPass === savedPass) {{
                    sessionObj = {{ role: 'super_admin', name: localStorage.getItem('admin_name') || 'Super Admin' }};
                }}
            }} else {{
                let state = document.getElementById('login_state').value;
                let dist = document.getElementById('login_dist').value;
                let block = document.getElementById('login_block').value;
                let officers = JSON.parse(localStorage.getItem('officers_list') || '[]');
                let found = officers.find(o => 
                    o.role === role &&
                    o.email.toLowerCase() === adminId.toLowerCase() &&
                    o.password === adminPass &&
                    (role === 'state' ? o.state === state : true) &&
                    (role === 'district' ? (o.state === state && o.district === dist) : true) &&
                    (role === 'block' ? (o.state === state && o.district === dist && o.block === block) : true)
                );
                if(found) sessionObj = found;
            }}

            if (!sessionObj) {{
                alert('Access Denied: Invalid Credentials or Wrong Block/District Selection!');
                generateCaptcha();
                return;
            }}

            try {{
                await applyMaintenanceSwitchViaAPI(role, adminId, adminPass, maintEnabled, maintMsg);
            }} catch (e) {{
                alert("Maintenance switch update failed: " + e.message);
                return;
            }}

            localStorage.setItem('active_officer_session', JSON.stringify(sessionObj));
            window.location.href = '/admin';
        }}
    </script>
</head>
<body class="bg-gray-100 font-sans flex items-center justify-center min-h-screen p-4">
    <div id="admin_login_form" class="w-full max-w-md bg-white p-8 rounded-2xl shadow-xl border-t-4 border-blue-700">
        <div class="text-center mb-5">
            <i class="fa-solid fa-user-shield text-5xl text-blue-700 mb-2"></i>
            <p class="text-xs font-bold text-blue-600 uppercase">Gopabandhu Pension Yojana</p>
            <h2 class="text-2xl font-bold text-gray-800">Officer / Admin Login</h2>
        </div>

        <!-- MAINTENANCE SWITCH RIGHT ON ADMIN LOGIN -->
        <div class="bg-slate-50 border-2 border-slate-200 rounded-xl p-3.5 mb-4">
            <div class="flex items-center justify-between gap-2">
                <div>
                    <p class="text-xs font-extrabold text-gray-800"><i class="fa-solid fa-screwdriver-wrench mr-1 text-red-600"></i> Maintenance Switch</p>
                    <p class="text-[11px] text-gray-500">Applied on login to SQLite DB</p>
                </div>
                <div class="flex items-center gap-2">
                    <span id="login_maint_badge" class="px-2.5 py-1 rounded-full text-xs font-extrabold bg-green-600 text-white">LIVE: ACTIVE</span>
                    <label class="relative inline-flex items-center cursor-pointer">
                        <input type="checkbox" id="login_maint_toggle" onchange="syncMaintenanceSwitchFromStorage()" class="sr-only peer">
                        <div class="w-12 h-6 bg-gray-300 rounded-full peer peer-checked:after:translate-x-full peer-checked:after:border-white after:content-[''] after:absolute after:top-0.5 after:left-[2px] after:bg-white after:rounded-full after:h-5 after:w-5 after:transition-all peer-checked:bg-red-600"></div>
                    </label>
                </div>
            </div>
            <input type="text" id="login_maint_msg" placeholder="Optional maintenance message..." class="w-full mt-2 px-3 py-1.5 text-xs border rounded-lg bg-white">
        </div>

        <form onsubmit="handleAdminLogin(event)" class="space-y-4">
            <div>
                <label class="block text-sm font-semibold text-gray-700 mb-1">Select Officer Role</label>
                <select id="login_role" onchange="onRoleChange()" class="w-full px-4 py-2.5 border rounded-lg bg-blue-50 font-bold text-blue-900">
                    <option value="super_admin">Main Admin / Super Admin</option>
                    <option value="block">Block Officer Login</option>
                    <option value="district">District Officer Login</option>
                    <option value="state">State Officer Login</option>
                </select>
            </div>
            <div id="loc_state_div" class="hidden"><select id="login_state" class="w-full px-4 py-2 border rounded-lg"><option value="Odisha">Odisha</option></select></div>
            <div id="loc_dist_div" class="hidden"><select id="login_dist" onchange="populateLoginBlocks()" class="w-full px-4 py-2 border rounded-lg"></select></div>
            <div id="loc_block_div" class="hidden"><select id="login_block" class="w-full px-4 py-2 border rounded-lg"><option value="">Select Block</option></select></div>
            <div>
                <label class="block text-sm font-semibold text-gray-700 mb-1">Officer / Admin Email ID</label>
                <input type="text" id="admin_id" placeholder="Enter Registered Email" class="w-full px-4 py-2.5 border rounded-lg" required>
            </div>
            <div>
                <label class="block text-sm font-semibold text-gray-700 mb-1">Password</label>
                <div class="relative">
                    <input type="password" id="password" placeholder="Enter password" class="w-full px-4 py-2.5 border rounded-lg" required>
                    <button type="button" onclick="togglePassword()" class="absolute right-3 top-3 text-gray-400"><i id="eye-icon" class="fa-solid fa-eye"></i></button>
                </div>
            </div>
            <div>
                <label class="block text-sm font-semibold text-gray-700 mb-1">Enter Captcha</label>
                <div class="flex gap-2 mb-2">
                    <div id="captcha_display" class="bg-gray-200 border-2 border-gray-400 font-mono text-xl tracking-widest px-4 py-2 font-bold text-gray-700 w-1/2 text-center line-through rounded select-none"></div>
                    <button type="button" onclick="generateCaptcha()" class="bg-blue-100 text-blue-700 px-3 rounded"><i class="fa-solid fa-arrows-rotate"></i></button>
                </div>
                <input type="text" id="login_captcha" placeholder="Enter code" class="w-full px-4 py-2 border rounded-lg" required>
            </div>
            <button type="submit" class="w-full bg-blue-700 text-white font-bold py-3 rounded-lg hover:bg-blue-800 shadow-md">Login & Apply Maintenance Switch</button>
        </form>
        <div class="text-center mt-4"><a href="/" class="text-sm text-gray-500 hover:text-blue-700"><i class="fa-solid fa-arrow-left mr-1"></i> Back to Home</a></div>
    </div>
</body>
</html>
"""

@app.get("/", response_class=HTMLResponse)
async def read_root():
    return html_design

@app.get("/admin/login", response_class=HTMLResponse)
async def admin_login_page():
    return admin_login_design
