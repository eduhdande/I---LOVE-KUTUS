"""
i love kutus - Single-File FastAPI Backend + Embedded Storefront & Admin Portal
with Safaricom Daraja STK Push (Lipa na M-Pesa Online) integration.

Run in VS Code terminal:
  pip install fastapi uvicorn requests python-dotenv
  uvicorn app:app --reload --port 8000
"""

import os
import base64
import json
import sqlite3
import hashlib
import hmac
from datetime import datetime
from typing import Optional
import requests
from fastapi import FastAPI, HTTPException, Request, Header
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field
from dotenv import load_dotenv

# Load environment variables from .env if present
load_dotenv()

app = FastAPI(title="i love kutus - Live Storefront & Daraja STK Push Server")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# ==============================================================================
# CONFIGURATION (Set via environment variables or .env file in VS Code)
# ==============================================================================
MPESA_ENV = os.getenv("MPESA_ENV", "sandbox").strip().lower()
MPESA_CONSUMER_KEY = os.getenv("MPESA_CONSUMER_KEY", "").strip()
MPESA_CONSUMER_SECRET = os.getenv("MPESA_CONSUMER_SECRET", "").strip()
MPESA_SHORTCODE = os.getenv("MPESA_SHORTCODE", "247247").strip()
MPESA_ACCOUNT_REF = os.getenv("MPESA_ACCOUNT_REF", "0420187576902").strip()
MPESA_PASSKEY = os.getenv("MPESA_PASSKEY", "").strip()
MPESA_TRANSACTION_TYPE = os.getenv("MPESA_TRANSACTION_TYPE", "CustomerPayBillOnline").strip()
CALLBACK_BASE_URL = os.getenv("CALLBACK_BASE_URL", "").strip().rstrip("/")
ADMIN_PASSWORD = os.getenv("ADMIN_PASSWORD", "12345").strip()

DARAJA_BASE_URL = (
    "https://api.safaricom.co.ke"
    if MPESA_ENV == "production"
    else "https://sandbox.safaricom.co.ke"
)

DB_FILE = os.getenv("DATABASE_PATH", "ilovekutus_live.db").strip()
os.makedirs(os.path.dirname(os.path.abspath(DB_FILE)), exist_ok=True)


# ==============================================================================
# DATABASE INITIALIZATION & SEEDING
# ==============================================================================
def get_db_connection() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_FILE)
    conn.row_factory = sqlite3.Row
    return conn


def init_database() -> None:
    """Create products and orders tables and seed initial commercial listings."""
    try:
        conn = get_db_connection()
        cursor = conn.cursor()

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS products (
                id TEXT PRIMARY KEY,
                title TEXT NOT NULL,
                price REAL NOT NULL,
                description TEXT NOT NULL,
                image TEXT NOT NULL,
                created_at INTEGER NOT NULL,
                sold INTEGER NOT NULL DEFAULT 0
            )
        """)

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS orders (
                id TEXT PRIMARY KEY,
                product_id TEXT NOT NULL,
                product_title TEXT NOT NULL,
                total_price REAL NOT NULL,
                deposit_paid REAL NOT NULL,
                balance REAL NOT NULL,
                client_name TEXT NOT NULL,
                client_phone TEXT NOT NULL,
                client_location TEXT NOT NULL,
                payment_method TEXT NOT NULL,
                checkout_request_id TEXT,
                mpesa_receipt TEXT,
                status TEXT NOT NULL DEFAULT 'PENDING',
                created_at INTEGER NOT NULL,
                unread INTEGER NOT NULL DEFAULT 1,
                FOREIGN KEY (product_id) REFERENCES products (id)
            )
        """)

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS admin_settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            )
        """)

        seeded_row = cursor.execute(
            "SELECT value FROM admin_settings WHERE key = 'initial_products_seeded'"
        ).fetchone()
        existing_count = cursor.execute("SELECT COUNT(*) AS cnt FROM products").fetchone()["cnt"]
        if seeded_row is None and existing_count == 0:
            now_ms = int(datetime.utcnow().timestamp() * 1000)
            seed_items = [
                (
                    "prod-101",
                    "Industrial 3-Phase Backup Generator (25kVA)",
                    420000,
                    "Heavy-duty silent diesel generator ideal for commercial buildings, factories, and clinics. Low hours, full service warranty included.",
                    "https://images.unsplash.com/photo-1581092918056-0c4c3acd3789?auto=format&fit=crop&w=900&q=80",
                    now_ms - (2 * 60 * 1000),
                    0,
                ),
                (
                    "prod-102",
                    "Commercial Cold-Chain Delivery Van",
                    1350000,
                    "Refrigerated cargo van ready for fleet dispatch. Temperature-controlled cabin, clean logbook, and nationwide delivery available.",
                    "https://images.unsplash.com/photo-1519003722824-194d4455a60c?auto=format&fit=crop&w=900&q=80",
                    now_ms - (10 * 60 * 60 * 1000),
                    0,
                ),
                (
                    "prod-103",
                    "Enterprise Warehouse Pallet Racking System",
                    185000,
                    "High-load steel warehouse shelving bays (12 units). Easy bolt-together assembly for logistics hubs and wholesale stores.",
                    "https://images.unsplash.com/photo-1586528116311-ad8dd3c8310d?auto=format&fit=crop&w=900&q=80",
                    now_ms - (2 * 24 * 60 * 60 * 1000),
                    0,
                ),
            ]
            cursor.executemany(
                """
                INSERT INTO products (id, title, price, description, image, created_at, sold)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                seed_items,
            )
            cursor.execute(
                "INSERT INTO admin_settings (key, value) VALUES ('initial_products_seeded', '1')"
            )
        elif seeded_row is None:
            cursor.execute(
                "INSERT INTO admin_settings (key, value) VALUES ('initial_products_seeded', '1')"
            )

        conn.commit()
        conn.close()
    except Exception as exc:
        raise RuntimeError(f"Database initialization error: {exc}") from exc


init_database()


# ==============================================================================
# PYDANTIC MODELS
# ==============================================================================
class ProductCreatePayload(BaseModel):
    title: str = Field(..., min_length=2)
    price: float = Field(..., gt=0)
    description: str = Field(..., min_length=2)
    image: str = Field(..., min_length=5)


class ProductSoldTogglePayload(BaseModel):
    sold: bool


class StkPushRequestPayload(BaseModel):
    product_id: str
    client_name: str = Field(..., min_length=2)
    client_phone: str = Field(..., min_length=7)
    client_location: str = Field(..., min_length=2)
    deposit_amount: float = Field(..., gt=0)
    business_number: str = "247247"
    account_number: str = "0420187576902"


class BookingFinalizePayload(BaseModel):
    order_id: Optional[str] = None
    checkout_request_id: Optional[str] = None
    product_id: str
    client_name: str
    client_phone: str
    client_location: str
    deposit_amount: float


class AdminPasswordChangePayload(BaseModel):
    current_password: str = Field(..., min_length=1)
    new_password: str = Field(..., min_length=8)


# ==============================================================================
# SAFARICOM DARAJA HELPERS
# ==============================================================================
def normalize_kenya_phone(raw_phone: str) -> str:
    """Normalize Kenyan phone numbers to 2547XXXXXXXX or 2541XXXXXXXX format."""
    digits = "".join(ch for ch in raw_phone if ch.isdigit())
    if digits.startswith("254") and len(digits) == 12:
        return digits
    if digits.startswith("0") and len(digits) == 10:
        return "254" + digits[1:]
    if (digits.startswith("7") or digits.startswith("1")) and len(digits) == 9:
        return "254" + digits
    raise HTTPException(status_code=400, detail="Enter a valid Kenyan M-Pesa phone number (e.g., 0712345678).")


def daraja_credentials_configured() -> bool:
    return bool(MPESA_CONSUMER_KEY and MPESA_CONSUMER_SECRET and MPESA_PASSKEY)


def fetch_daraja_access_token() -> str:
    """Request OAuth access token from Safaricom Daraja API."""
    if not daraja_credentials_configured():
        raise HTTPException(
            status_code=400,
            detail="Safaricom Daraja API keys (MPESA_CONSUMER_KEY, MPESA_CONSUMER_SECRET, MPESA_PASSKEY) are not configured.",
        )

    token_url = f"{DARAJA_BASE_URL}/oauth/v1/generate?grant_type=client_credentials"
    try:
        resp = requests.get(
            token_url,
            auth=(MPESA_CONSUMER_KEY, MPESA_CONSUMER_SECRET),
            timeout=15,
        )
        resp.raise_for_status()
        payload = resp.json()
        access_token = payload.get("access_token")
        if not access_token:
            raise HTTPException(status_code=502, detail="Daraja OAuth response missing access_token.")
        return access_token
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Daraja authentication failed: {exc}") from exc


def hash_admin_password(password: str, salt: bytes) -> str:
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, 120000)
    return digest.hex()


def get_stored_admin_password() -> str:
    conn = get_db_connection()
    try:
        row = conn.execute(
            "SELECT value FROM admin_settings WHERE key = 'password_hash'",
        ).fetchone()
    finally:
        conn.close()

    if row is not None:
        return row["value"]

    salt = os.urandom(16)
    stored = f"{salt.hex()}:{hash_admin_password(ADMIN_PASSWORD, salt)}"
    conn = get_db_connection()
    try:
        conn.execute(
            "INSERT INTO admin_settings (key, value) VALUES ('password_hash', ?)",
            (stored,),
        )
        conn.commit()
    finally:
        conn.close()
    return stored


def verify_admin_password(password: str) -> bool:
    stored = get_stored_admin_password()
    try:
        salt_hex, expected_hash = stored.split(":", 1)
        actual_hash = hash_admin_password(password, bytes.fromhex(salt_hex))
        return hmac.compare_digest(actual_hash, expected_hash)
    except (ValueError, TypeError):
        return False


def verify_admin_header(x_admin_password: Optional[str]) -> None:
    if not x_admin_password or not verify_admin_password(x_admin_password):
        raise HTTPException(status_code=401, detail="Unauthorized admin password.")


# ==============================================================================
# API ROUTES
# ==============================================================================
@app.get("/api/health")
def health_check():
    return {
        "status": "ok",
        "brand": "i love kutus",
        "mpesa_env": MPESA_ENV,
        "daraja_configured": daraja_credentials_configured(),
        "callback_configured": bool(CALLBACK_BASE_URL),
    }


@app.post("/api/admin/change-password")
def change_admin_password(
    payload: AdminPasswordChangePayload,
    x_admin_password: Optional[str] = Header(None),
):
    verify_admin_header(x_admin_password)

    if not hmac.compare_digest(payload.current_password, x_admin_password):
        raise HTTPException(status_code=401, detail="Current password is incorrect.")

    if payload.new_password == payload.current_password:
        raise HTTPException(status_code=400, detail="New password must be different from the current password.")

    salt = os.urandom(16)
    stored = f"{salt.hex()}:{hash_admin_password(payload.new_password, salt)}"
    conn = get_db_connection()
    try:
        conn.execute(
            """
            INSERT INTO admin_settings (key, value)
            VALUES ('password_hash', ?)
            ON CONFLICT(key) DO UPDATE SET value = excluded.value
            """,
            (stored,),
        )
        conn.commit()
    finally:
        conn.close()

    return {"changed": True}


@app.get("/api/products")
def get_products():
    try:
        conn = get_db_connection()
        rows = conn.execute("SELECT * FROM products ORDER BY created_at DESC").fetchall()
        conn.close()
        return [
            {
                "id": r["id"],
                "title": r["title"],
                "price": r["price"],
                "description": r["description"],
                "image": r["image"],
                "createdAt": r["created_at"],
                "sold": bool(r["sold"]),
            }
            for r in rows
        ]
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Failed to load products: {exc}") from exc


@app.post("/api/products")
def create_product(payload: ProductCreatePayload, x_admin_password: Optional[str] = Header(None)):
    verify_admin_header(x_admin_password)
    try:
        prod_id = f"prod-{int(datetime.utcnow().timestamp() * 1000)}"
        created_at = int(datetime.utcnow().timestamp() * 1000)

        conn = get_db_connection()
        conn.execute(
            """
            INSERT INTO products (id, title, price, description, image, created_at, sold)
            VALUES (?, ?, ?, ?, ?, ?, 0)
            """,
            (prod_id, payload.title.strip(), float(payload.price), payload.description.strip(), payload.image.strip(), created_at),
        )
        conn.commit()
        conn.close()

        return {
            "id": prod_id,
            "title": payload.title.strip(),
            "price": float(payload.price),
            "description": payload.description.strip(),
            "image": payload.image.strip(),
            "createdAt": created_at,
            "sold": False,
        }
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Failed to publish product: {exc}") from exc


@app.patch("/api/products/{product_id}/sold")
def set_product_sold(product_id: str, payload: ProductSoldTogglePayload, x_admin_password: Optional[str] = Header(None)):
    verify_admin_header(x_admin_password)
    try:
        conn = get_db_connection()
        cur = conn.execute(
            "UPDATE products SET sold = ? WHERE id = ?",
            (1 if payload.sold else 0, product_id),
        )
        conn.commit()
        conn.close()
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail="Product not found.")
        return {"id": product_id, "sold": payload.sold}
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Failed to update product status: {exc}") from exc


@app.delete("/api/products/{product_id}")
def delete_product(product_id: str, x_admin_password: Optional[str] = Header(None)):
    verify_admin_header(x_admin_password)
    try:
        conn = get_db_connection()
        conn.execute("DELETE FROM products WHERE id = ?", (product_id,))
        conn.commit()
        conn.close()
        return {"deleted": True, "id": product_id}
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Failed to delete product: {exc}") from exc


@app.post("/api/mpesa/stkpush")
def initiate_daraja_stk_push(payload: StkPushRequestPayload):
    """
    Triggers a live Safaricom Daraja STK Push prompt to the client's phone number
    for at least 30% of the product's price.
    """
    conn = get_db_connection()
    product = conn.execute("SELECT * FROM products WHERE id = ?", (payload.product_id,)).fetchone()
    if not product:
        conn.close()
        raise HTTPException(status_code=404, detail="Selected product does not exist.")
    if bool(product["sold"]):
        conn.close()
        raise HTTPException(status_code=400, detail="This product has already been sold/booked.")

    min_deposit = round(float(product["price"]) * 0.30, 2)
    max_price = float(product["price"])
    if payload.deposit_amount < min_deposit or payload.deposit_amount > max_price:
        conn.close()
        raise HTTPException(
            status_code=400,
            detail=f"Deposit must be between KES {min_deposit:,.0f} (30%) and KES {max_price:,.0f}.",
        )

    phone_254 = normalize_kenya_phone(payload.client_phone)
    amount_int = max(1, int(round(payload.deposit_amount)))
    order_id = f"ORD-{int(datetime.utcnow().timestamp())}"
    created_at_ms = int(datetime.utcnow().timestamp() * 1000)
    balance_due = max(0.0, max_price - float(payload.deposit_amount))
    account_ref = (payload.account_number.strip() or MPESA_ACCOUNT_REF)[:12]
    shortcode = (payload.business_number.strip() or MPESA_SHORTCODE)

    # If Daraja credentials are not set yet, return clear status so UI can still test smoothly
    if not daraja_credentials_configured():
        conn.execute(
            """
            INSERT INTO orders (
                id, product_id, product_title, total_price, deposit_paid, balance,
                client_name, client_phone, client_location, payment_method,
                checkout_request_id, status, created_at, unread
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'AWAITING_KEYS', ?, 1)
            """,
            (
                order_id,
                product["id"],
                product["title"],
                max_price,
                float(payload.deposit_amount),
                balance_due,
                payload.client_name.strip(),
                phone_254,
                payload.client_location.strip(),
                f"Lipa na M-Pesa Paybill ({shortcode} / Acc: {account_ref})",
                None,
                created_at_ms,
            ),
        )
        conn.commit()
        conn.close()
        return {
            "live_stk_sent": False,
            "order_id": order_id,
            "phone": phone_254,
            "message": f"Daraja keys not configured in .env yet. Ready for simulated prompt on {phone_254}.",
        }

    if not CALLBACK_BASE_URL.startswith("https://"):
        conn.close()
        raise HTTPException(
            status_code=400,
            detail="CALLBACK_BASE_URL must be a public HTTPS URL (e.g., ngrok https URL) for Safaricom callbacks.",
        )

    access_token = fetch_daraja_access_token()
    timestamp = datetime.now().strftime("%Y%m%d%H%M%S")
    raw_password = f"{shortcode}{MPESA_PASSKEY}{timestamp}".encode("utf-8")
    password_b64 = base64.b64encode(raw_password).decode("utf-8")

    stk_url = f"{DARAJA_BASE_URL}/mpesa/stkpush/v1/processrequest"
    headers = {
        "Authorization": f"Bearer {access_token}",
        "Content-Type": "application/json",
    }
    stk_body = {
        "BusinessShortCode": shortcode,
        "Password": password_b64,
        "Timestamp": timestamp,
        "TransactionType": MPESA_TRANSACTION_TYPE,
        "Amount": amount_int,
        "PartyA": phone_254,
        "PartyB": shortcode,
        "PhoneNumber": phone_254,
        "CallBackURL": f"{CALLBACK_BASE_URL}/api/mpesa/callback",
        "AccountReference": account_ref,
        "TransactionDesc": f"i love kutus deposit {order_id}"[:13],
    }

    try:
        daraja_res = requests.post(stk_url, json=stk_body, headers=headers, timeout=20)
        daraja_json = daraja_res.json()
    except Exception as exc:
        conn.close()
        raise HTTPException(status_code=502, detail=f"Error calling Safaricom STK Push API: {exc}") from exc

    if daraja_res.status_code != 200 or str(daraja_json.get("ResponseCode")) != "0":
        err_msg = daraja_json.get("errorMessage") or daraja_json.get("ResponseDescription") or "STK Push rejected by Safaricom."
        conn.close()
        raise HTTPException(status_code=400, detail=err_msg)

    checkout_request_id = daraja_json.get("CheckoutRequestID", "")

    conn.execute(
        """
        INSERT INTO orders (
            id, product_id, product_title, total_price, deposit_paid, balance,
            client_name, client_phone, client_location, payment_method,
            checkout_request_id, status, created_at, unread
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'STK_SENT', ?, 1)
        """,
        (
            order_id,
            product["id"],
            product["title"],
            max_price,
            float(payload.deposit_amount),
            balance_due,
            payload.client_name.strip(),
            phone_254,
            payload.client_location.strip(),
            f"Lipa na M-Pesa Paybill ({shortcode} / Acc: {account_ref})",
            checkout_request_id,
            created_at_ms,
        ),
    )
    conn.commit()
    conn.close()

    return {
        "live_stk_sent": True,
        "order_id": order_id,
        "checkout_request_id": checkout_request_id,
        "phone": phone_254,
        "message": daraja_json.get("CustomerMessage", f"STK Push sent to {phone_254}. Enter your M-Pesa PIN on your phone."),
    }


@app.post("/api/mpesa/callback")
async def mpesa_callback(request: Request):
    """
    Safaricom Daraja CallBackURL endpoint.
    When ResultCode == 0, marks the order PAID and locks the product as SOLD.
    """
    try:
        data = await request.json()
        stk_cb = data.get("Body", {}).get("stkCallback", {})
        checkout_id = stk_cb.get("CheckoutRequestID")
        result_code = stk_cb.get("ResultCode")

        conn = get_db_connection()
        order = conn.execute(
            "SELECT * FROM orders WHERE checkout_request_id = ?",
            (checkout_id,),
        ).fetchone()

        if order:
            if result_code == 0:
                meta_items = stk_cb.get("CallbackMetadata", {}).get("Item", [])
                receipt_no = next(
                    (str(item.get("Value")) for item in meta_items if item.get("Name") == "MpesaReceiptNumber"),
                    "DARAJA-CONFIRMED",
                )
                conn.execute(
                    "UPDATE orders SET status = 'PAID', mpesa_receipt = ?, unread = 1 WHERE id = ?",
                    (receipt_no, order["id"]),
                )
                conn.execute("UPDATE products SET sold = 1 WHERE id = ?", (order["product_id"],))
            else:
                conn.execute(
                    "UPDATE orders SET status = 'FAILED', unread = 1 WHERE id = ?",
                    (order["id"],),
                )
            conn.commit()

        conn.close()
        return {"ResultCode": 0, "ResultDesc": "Callback received successfully"}
    except Exception as exc:
        return {"ResultCode": 0, "ResultDesc": f"Logged callback error: {exc}"}


@app.post("/api/orders/finalize")
def finalize_booking(payload: BookingFinalizePayload):
    """
    Records/finalizes the client booking and marks the product sold so the image & Buy Now
    button become unclickable on the storefront while pushing full client details to Admin.
    """
    try:
        conn = get_db_connection()
        product = conn.execute("SELECT * FROM products WHERE id = ?", (payload.product_id,)).fetchone()
        if not product:
            conn.close()
            raise HTTPException(status_code=404, detail="Product not found.")

        total_price = float(product["price"])
        deposit_paid = float(payload.deposit_amount)
        balance_due = max(0.0, total_price - deposit_paid)
        order_id = payload.order_id or f"ORD-{int(datetime.utcnow().timestamp())}"
        created_at_ms = int(datetime.utcnow().timestamp() * 1000)

        existing_order = conn.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
        if existing_order:
            new_status = "PAID" if existing_order["status"] == "PAID" else "CONFIRMED"
            conn.execute(
                """
                UPDATE orders
                SET deposit_paid = ?, balance = ?, client_name = ?, client_phone = ?, client_location = ?, status = ?, unread = 1
                WHERE id = ?
                """,
                (
                    deposit_paid,
                    balance_due,
                    payload.client_name.strip(),
                    payload.client_phone.strip(),
                    payload.client_location.strip(),
                    new_status,
                    order_id,
                ),
            )
        else:
            conn.execute(
                """
                INSERT INTO orders (
                    id, product_id, product_title, total_price, deposit_paid, balance,
                    client_name, client_phone, client_location, payment_method,
                    status, created_at, unread
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'CONFIRMED', ?, 1)
                """,
                (
                    order_id,
                    product["id"],
                    product["title"],
                    total_price,
                    deposit_paid,
                    balance_due,
                    payload.client_name.strip(),
                    payload.client_phone.strip(),
                    payload.client_location.strip(),
                    f"Lipa na M-Pesa Paybill ({MPESA_SHORTCODE} / Acc: {MPESA_ACCOUNT_REF})",
                    created_at_ms,
                ),
            )

        conn.execute("UPDATE products SET sold = 1 WHERE id = ?", (payload.product_id,))
        conn.commit()

        saved_order = conn.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
        conn.close()

        return {
            "id": saved_order["id"],
            "productId": saved_order["product_id"],
            "productTitle": saved_order["product_title"],
            "totalPrice": saved_order["total_price"],
            "depositPaid": saved_order["deposit_paid"],
            "balance": saved_order["balance"],
            "clientName": saved_order["client_name"],
            "clientPhone": saved_order["client_phone"],
            "clientLocation": saved_order["client_location"],
            "paymentMethod": saved_order["payment_method"],
            "mpesaReceipt": saved_order["mpesa_receipt"],
            "status": saved_order["status"],
            "createdAt": saved_order["created_at"],
            "unread": bool(saved_order["unread"]),
        }
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Failed to finalize booking: {exc}") from exc


@app.get("/api/admin/orders")
def get_admin_orders(x_admin_password: Optional[str] = Header(None)):
    verify_admin_header(x_admin_password)
    try:
        conn = get_db_connection()
        rows = conn.execute("SELECT * FROM orders ORDER BY created_at DESC").fetchall()
        conn.close()
        return [
            {
                "id": r["id"],
                "productId": r["product_id"],
                "productTitle": r["product_title"],
                "totalPrice": r["total_price"],
                "depositPaid": r["deposit_paid"],
                "balance": r["balance"],
                "clientName": r["client_name"],
                "clientPhone": r["client_phone"],
                "clientLocation": r["client_location"],
                "paymentMethod": r["payment_method"],
                "mpesaReceipt": r["mpesa_receipt"],
                "status": r["status"],
                "createdAt": r["created_at"],
                "unread": bool(r["unread"]),
            }
            for r in rows
        ]
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Failed to fetch orders: {exc}") from exc


@app.post("/api/admin/orders/mark-read")
def mark_orders_read(x_admin_password: Optional[str] = Header(None)):
    verify_admin_header(x_admin_password)
    conn = get_db_connection()
    conn.execute("UPDATE orders SET unread = 0")
    conn.commit()
    conn.close()
    return {"ok": True}


# ==============================================================================
# EMBEDDED HTML FRONTEND FOR "i love kutus"
# ==============================================================================
HTML_TEMPLATE = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>i love kutus | Commercial Storefront &amp; Booking Portal</title>
  <script src="https://cdn.tailwindcss.com"></script>
  <link rel="preconnect" href="https://fonts.googleapis.com">
  <link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
  <link href="https://fonts.googleapis.com/css2?family=Inter:wght@300;400;500;600;700;800&display=swap" rel="stylesheet">
  <link rel="stylesheet" href="https://cdnjs.cloudflare.com/ajax/libs/font-awesome/6.5.1/css/all.min.css">
  <style>
    body {
      font-family: 'Inter', sans-serif;
      background-color: #f8fafc;
      color: #0f172a;
    }
    .mpesa-green {
      background-color: #43B02A;
    }
    .mpesa-green-hover:hover {
      background-color: #369221;
    }
    .whatsapp-green {
      background-color: #25D366;
    }
    .whatsapp-green-hover:hover {
      background-color: #1ebe5d;
    }
    ::-webkit-scrollbar {
      width: 8px;
      height: 8px;
    }
    ::-webkit-scrollbar-track {
      background: #f1f5f9;
    }
    ::-webkit-scrollbar-thumb {
      background: #cbd5e1;
      border-radius: 9999px;
    }
    ::-webkit-scrollbar-thumb:hover {
      background: #94a3b8;
    }
    @keyframes pulse-ring {
      0% { transform: scale(0.95); opacity: 0.8; }
      70% { transform: scale(1.15); opacity: 0; }
      100% { transform: scale(1.15); opacity: 0; }
    }
    .animate-pulse-ring::before {
      content: '';
      position: absolute;
      inset: -4px;
      border-radius: 9999px;
      background-color: #25D366;
      z-index: -1;
      animation: pulse-ring 2s infinite;
    }
  </style>
</head>
<body class="min-h-screen flex flex-col antialiased selection:bg-indigo-600 selection:text-white">

  <!-- Toast Notification Container -->
  <div id="toast-container" class="fixed top-20 right-4 z-50 flex flex-col gap-2 max-w-sm w-full pointer-events-none"></div>

  <!-- Top Navigation Header -->
  <header class="sticky top-0 z-40 bg-white/95 backdrop-blur-md border-b border-slate-200 shadow-sm">
    <div class="max-w-7xl mx-auto px-4 sm:px-6 lg:px-8 h-16 flex items-center justify-between gap-3">
      <div class="flex items-center gap-3 cursor-pointer" onclick="switchView('storefront')">
        <div class="w-10 h-10 rounded-xl bg-slate-900 text-white flex items-center justify-center shadow-md">
          <i class="fa-solid fa-shoe-prints text-lg text-emerald-400"></i>
        </div>
        <div>
          <span class="font-extrabold text-lg sm:text-xl tracking-tight text-slate-900 block leading-none lowercase">i love <span class="text-emerald-600">kutus</span></span>
          <span class="text-[11px] font-medium text-slate-500 uppercase tracking-wider">Official Storefront</span>
        </div>
      </div>

      <div class="flex items-center gap-2 sm:gap-3">
        <button id="nav-store-btn" onclick="switchView('storefront')" class="px-3 py-2 rounded-xl text-sm font-semibold bg-slate-900 text-white transition flex items-center gap-2">
          <i class="fa-solid fa-store"></i>
          <span class="hidden sm:inline">Marketplace</span>
        </button>

        <a href="https://wa.me/254717110825?text=Hello%20i%20love%20kutus,%20I%20would%20like%20to%20inquire%20about%20your%20listed%20products." target="_blank" rel="noopener noreferrer"
           class="whatsapp-green whatsapp-green-hover text-white px-3 py-2 rounded-xl text-sm font-semibold shadow-sm transition flex items-center gap-2">
          <i class="fa-brands fa-whatsapp text-base"></i>
          <span class="hidden md:inline">Chat 0717110825</span>
        </a>

        <button id="nav-admin-btn" onclick="handleAdminNavClick()" class="relative px-3 py-2 rounded-xl text-sm font-semibold bg-slate-100 hover:bg-slate-200 text-slate-800 border border-slate-300 transition flex items-center gap-2">
          <i class="fa-solid fa-lock text-slate-600" id="admin-lock-icon"></i>
          <span>Admin</span>
          <span id="admin-unread-badge" class="hidden absolute -top-1.5 -right-1.5 bg-rose-600 text-white text-[11px] font-bold w-5 h-5 rounded-full flex items-center justify-center shadow">0</span>
        </button>
      </div>
    </div>
  </header>

  <!-- ==================== PUBLIC CLIENT STOREFRONT VIEW ==================== -->
  <main id="storefront-view" class="flex-1">
    <section class="bg-slate-900 text-white border-b border-slate-800">
      <div class="max-w-7xl mx-auto px-4 sm:px-6 lg:px-8 py-10 sm:py-14">
        <div class="flex flex-col lg:flex-row lg:items-center lg:justify-between gap-6">
          <div class="max-w-2xl">
            <div class="inline-flex items-center gap-2 px-3 py-1 rounded-full bg-emerald-500/10 border border-emerald-500/30 text-emerald-400 text-xs font-semibold mb-4">
              <span class="w-2 h-2 rounded-full bg-emerald-400 animate-pulse"></span>
              Verified Enterprise Inventory &bull; Live Daraja M-Pesa STK Push
            </div>
            <h1 class="text-3xl sm:text-4xl lg:text-5xl font-extrabold tracking-tight leading-tight">
              Commercial Goods &amp; Assets Ready for Booking
            </h1>
            <p class="mt-3 text-slate-300 text-sm sm:text-base leading-relaxed">
              Browse available listings, view or download high-resolution asset previews for free, and secure your order immediately with a minimum <span class="text-white font-semibold underline decoration-emerald-400">30% deposit</span> via Lipa na M-Pesa Paybill.
            </p>
          </div>
        </div>

        <div class="mt-6 grid grid-cols-1 sm:grid-cols-3 gap-3 bg-slate-800/80 p-3.5 rounded-2xl border border-slate-700">
          <div class="sm:col-span-2 relative">
            <i class="fa-solid fa-magnifying-glass text-slate-400 absolute left-3.5 top-1/2 -translate-y-1/2 text-xs"></i>
            <input type="text" id="store-search" oninput="renderStorefront()" placeholder="Search products or descriptions..."
                   class="w-full pl-9 pr-3.5 py-2 rounded-xl bg-slate-900 border border-slate-700 text-sm text-white placeholder-slate-400 focus:outline-none focus:border-emerald-400">
          </div>
          <div class="flex items-center justify-between gap-2">
            <span id="catalog-count-label" class="text-xs text-slate-400 whitespace-nowrap">Showing 0 listings</span>
            <select id="store-filter" onchange="renderStorefront()" class="bg-slate-900 border border-slate-700 rounded-xl px-2.5 py-2 text-xs text-slate-200 focus:outline-none">
              <option value="all">All Listings</option>
              <option value="available">Available Only</option>
              <option value="sold">Sold / Booked</option>
            </select>
          </div>
        </div>
      </div>
    </section>

    <section class="max-w-7xl mx-auto px-4 sm:px-6 lg:px-8 py-8 sm:py-12">
      <div id="product-grid" class="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-6 sm:gap-8"></div>

      <div id="empty-store-state" class="hidden text-center py-16 bg-white rounded-2xl border border-slate-200 shadow-sm">
        <div class="w-16 h-16 rounded-2xl bg-slate-100 text-slate-400 flex items-center justify-center mx-auto mb-4 text-2xl">
          <i class="fa-solid fa-box-open"></i>
        </div>
        <h3 class="text-lg font-bold text-slate-900">No listings match your filter</h3>
        <p class="text-sm text-slate-500 mt-1">Try clearing your search term or switching the availability filter.</p>
      </div>
    </section>
  </main>

  <!-- ==================== ADMIN PORTAL VIEW ==================== -->
  <main id="admin-view" class="hidden flex-1 max-w-7xl w-full mx-auto px-4 sm:px-6 lg:px-8 py-8">
    <div class="flex flex-col sm:flex-row sm:items-center justify-between gap-4 bg-white p-5 rounded-2xl border border-slate-200 shadow-sm mb-8">
      <div>
        <div class="flex items-center gap-2">
          <span class="px-2.5 py-0.5 rounded-md bg-emerald-100 text-emerald-800 text-xs font-bold uppercase">Authenticated Owner</span>
          <span class="text-xs text-slate-500">Business Line: <strong>0717110825</strong></span>
        </div>
        <h1 class="text-2xl font-extrabold text-slate-900 mt-1">Business Owner Control Center</h1>
      </div>
      <div class="flex flex-wrap items-center gap-2">
        <button onclick="logoutAdmin()" class="px-3.5 py-2 rounded-xl text-xs font-semibold bg-rose-600 hover:bg-rose-700 text-white transition">
          <i class="fa-solid fa-right-from-bracket mr-1"></i> Lock Admin
        </button>
      </div>
    </div>

    <div class="grid grid-cols-1 sm:grid-cols-3 gap-4 mb-8">
      <div class="bg-white p-5 rounded-2xl border border-slate-200 shadow-sm">
        <p class="text-xs font-semibold text-slate-500 uppercase">Total Deposits Collected</p>
        <p id="kpi-deposits" class="text-2xl font-extrabold text-emerald-600 mt-1">KES 0</p>
      </div>
      <div class="bg-white p-5 rounded-2xl border border-slate-200 shadow-sm">
        <p class="text-xs font-semibold text-slate-500 uppercase">Client Bookings / Notifications</p>
        <p id="kpi-orders" class="text-2xl font-extrabold text-slate-900 mt-1">0</p>
      </div>
      <div class="bg-white p-5 rounded-2xl border border-slate-200 shadow-sm">
        <p class="text-xs font-semibold text-slate-500 uppercase">Active Storefront Posts</p>
        <p id="kpi-posts" class="text-2xl font-extrabold text-indigo-600 mt-1">0</p>
      </div>
    </div>

    <div class="bg-white p-6 rounded-2xl border border-slate-200 shadow-sm mb-8">
      <div class="flex items-center gap-2.5 mb-5">
        <div class="w-9 h-9 rounded-xl bg-rose-600 text-white flex items-center justify-center">
          <i class="fa-solid fa-key"></i>
        </div>
        <div>
          <h2 class="text-lg font-bold text-slate-900">Change Admin Password</h2>
          <p class="text-xs text-slate-500">Use at least 8 characters to protect the owner section</p>
        </div>
      </div>
      <form id="admin-password-form" onsubmit="changeAdminPassword(event)" class="grid grid-cols-1 sm:grid-cols-3 gap-3">
        <input type="password" id="admin-current-password" required autocomplete="current-password" placeholder="Current password"
               class="w-full px-3.5 py-2.5 rounded-xl border border-slate-300 text-sm focus:outline-none focus:border-slate-900">
        <input type="password" id="admin-new-password" required minlength="8" autocomplete="new-password" placeholder="New password"
               class="w-full px-3.5 py-2.5 rounded-xl border border-slate-300 text-sm focus:outline-none focus:border-slate-900">
        <button type="submit" class="px-4 py-2.5 rounded-xl bg-slate-900 hover:bg-slate-800 text-white font-bold text-sm transition">
          Update Password
        </button>
      </form>
      <p id="admin-password-change-error" class="hidden text-xs text-rose-600 font-semibold mt-3"></p>
    </div>

    <div class="grid grid-cols-1 lg:grid-cols-12 gap-8">
      <div class="lg:col-span-5">
        <div class="bg-white p-6 rounded-2xl border border-slate-200 shadow-sm sticky top-24">
          <div class="flex items-center gap-2.5 mb-5">
            <div class="w-9 h-9 rounded-xl bg-indigo-600 text-white flex items-center justify-center">
              <i class="fa-solid fa-cloud-arrow-up"></i>
            </div>
            <div>
              <h2 class="text-lg font-bold text-slate-900">Post New Product / Asset</h2>
              <p class="text-xs text-slate-500">Unlimited slots &bull; Saved to backend database</p>
            </div>
          </div>

          <form id="admin-upload-form" onsubmit="handleProductUpload(event)" class="space-y-4">
            <div>
              <label class="block text-xs font-bold text-slate-700 uppercase mb-1">Product / Service Title *</label>
              <input type="text" id="prod-title" required placeholder="e.g., Commercial Solar Generator 15kVA"
                     class="w-full px-3.5 py-2.5 rounded-xl border border-slate-300 text-sm focus:outline-none focus:border-indigo-600">
            </div>

            <div>
              <label class="block text-xs font-bold text-slate-700 uppercase mb-1">Selling Price (KES) *</label>
              <input type="number" id="prod-price" required min="10" step="any" oninput="updateAdminDepositPreview()" placeholder="e.g., 150000"
                     class="w-full px-3.5 py-2.5 rounded-xl border border-slate-300 text-sm font-semibold focus:outline-none focus:border-indigo-600">
              <div class="mt-1.5 px-3 py-2 rounded-lg bg-emerald-50 border border-emerald-200 flex items-center justify-between text-xs">
                <span class="text-emerald-800 font-medium"><i class="fa-solid fa-calculator mr-1"></i> Auto 30% Min. Deposit:</span>
                <span id="admin-deposit-preview" class="font-bold text-emerald-700">KES 0</span>
              </div>
            </div>

            <div>
              <label class="block text-xs font-bold text-slate-700 uppercase mb-1">Description &amp; Specifications *</label>
              <textarea id="prod-desc" rows="3" required placeholder="Enter key condition details, warranty, or delivery terms..."
                        class="w-full px-3.5 py-2.5 rounded-xl border border-slate-300 text-sm focus:outline-none focus:border-indigo-600"></textarea>
            </div>

            <div>
              <label class="block text-xs font-bold text-slate-700 uppercase mb-1">Product Image *</label>
              <div class="space-y-2">
                <label class="flex flex-col items-center justify-center w-full h-28 border-2 border-dashed border-slate-300 rounded-xl cursor-pointer bg-slate-50 hover:bg-slate-100 transition">
                  <div class="flex flex-col items-center justify-center pt-2 pb-2 text-center px-3">
                    <i class="fa-solid fa-image text-slate-400 text-xl mb-1"></i>
                    <p class="text-xs font-semibold text-slate-600" id="file-upload-label">Click to upload photo from device</p>
                    <p class="text-[11px] text-slate-400">PNG, JPG, WEBP</p>
                  </div>
                  <input type="file" id="prod-image-file" accept="image/*" onchange="handleImageFileSelect(event)" class="hidden" />
                </label>
                <div id="admin-image-preview-wrap" class="hidden relative rounded-xl overflow-hidden border border-slate-200 bg-slate-100 h-32">
                  <img id="admin-image-preview" src="" alt="Upload Preview" class="w-full h-full object-cover">
                  <span class="absolute top-2 left-2 px-2 py-0.5 rounded bg-slate-900/80 text-white text-[10px] font-bold">Live Preview</span>
                </div>
                <div class="text-center text-[11px] text-slate-400 font-medium">— OR PASTE IMAGE URL —</div>
                <input type="url" id="prod-image-url" oninput="handleImageUrlPreview(event)" placeholder="https://example.com/product.jpg"
                       class="w-full px-3.5 py-2 rounded-xl border border-slate-300 text-xs focus:outline-none focus:border-indigo-600">
              </div>
            </div>

            <button type="submit" class="w-full py-3 rounded-xl bg-slate-900 hover:bg-slate-800 text-white font-bold text-sm shadow-md transition flex items-center justify-center gap-2">
              <i class="fa-solid fa-paper-plane"></i>
              <span>Publish to Storefront</span>
            </button>
          </form>
        </div>
      </div>

      <div class="lg:col-span-7 space-y-8">
        <div class="bg-white p-6 rounded-2xl border border-slate-200 shadow-sm">
          <div class="flex items-center justify-between mb-5">
            <div class="flex items-center gap-2.5">
              <div class="w-9 h-9 rounded-xl bg-emerald-600 text-white flex items-center justify-center">
                <i class="fa-solid fa-bell"></i>
              </div>
              <div>
                <h2 class="text-lg font-bold text-slate-900">Client Booking Notifications</h2>
                <p class="text-xs text-slate-500">Live client details &amp; M-Pesa deposit confirmations</p>
              </div>
            </div>
            <button onclick="markAllOrdersRead()" class="text-xs font-semibold text-indigo-600 hover:underline">Mark all read</button>
          </div>
          <div id="admin-orders-list" class="space-y-4"></div>
        </div>

        <div class="bg-white p-6 rounded-2xl border border-slate-200 shadow-sm">
          <div class="flex items-center gap-2.5 mb-5">
            <div class="w-9 h-9 rounded-xl bg-slate-800 text-white flex items-center justify-center">
              <i class="fa-solid fa-boxes-stacked"></i>
            </div>
            <div>
              <h2 class="text-lg font-bold text-slate-900">Manage Posted Listings</h2>
              <p class="text-xs text-slate-500">Re-list booked items or remove old posts</p>
            </div>
          </div>
          <div id="admin-inventory-list" class="divide-y divide-slate-100"></div>
        </div>
      </div>
    </div>
  </main>

  <!-- Floating WhatsApp Quick Chat Button -->
  <a href="https://wa.me/254717110825?text=Hello%20Business%20Owner,%20I%20am%20visiting%20your%20website%20and%20have%20an%20inquiry."
     target="_blank" rel="noopener noreferrer" aria-label="Chat on WhatsApp"
     class="fixed bottom-5 right-5 z-40 whatsapp-green whatsapp-green-hover text-white px-4 py-3.5 rounded-full shadow-xl flex items-center gap-2.5 font-bold text-sm transition transform hover:scale-105 animate-pulse-ring">
    <i class="fa-brands fa-whatsapp text-2xl"></i>
    <span class="hidden sm:inline">Chat on WhatsApp</span>
  </a>

  <!-- ==================== MODALS ==================== -->
  <div id="view-modal" class="hidden fixed inset-0 z-50 bg-slate-950/80 backdrop-blur-sm flex items-center justify-center p-4">
    <div class="bg-white rounded-2xl max-w-3xl w-full overflow-hidden shadow-2xl border border-slate-200">
      <div class="flex items-center justify-between px-5 py-3.5 border-b border-slate-200">
        <div>
          <h3 id="view-modal-title" class="font-bold text-slate-900 text-base">Product Preview</h3>
          <p id="view-modal-meta" class="text-xs text-slate-500">Free Full View</p>
        </div>
        <button onclick="closeModal('view-modal')" class="w-8 h-8 rounded-lg bg-slate-100 hover:bg-slate-200 text-slate-700 flex items-center justify-center">
          <i class="fa-solid fa-xmark"></i>
        </button>
      </div>
      <div class="bg-slate-900 flex items-center justify-center max-h-[65vh] overflow-hidden">
        <img id="view-modal-img" src="" alt="Preview" class="max-h-[65vh] w-auto object-contain">
      </div>
      <div class="p-4 bg-slate-50 flex flex-wrap items-center justify-between gap-3">
        <p id="view-modal-desc" class="text-xs text-slate-600 max-w-lg"></p>
        <button id="view-modal-download-btn" class="px-4 py-2 rounded-xl bg-slate-900 hover:bg-slate-800 text-white text-xs font-bold flex items-center gap-2">
          <i class="fa-solid fa-download"></i> Download Image Free
        </button>
      </div>
    </div>
  </div>

  <div id="checkout-modal" class="hidden fixed inset-0 z-50 bg-slate-950/75 backdrop-blur-sm flex items-center justify-center p-4 overflow-y-auto">
    <div class="bg-white rounded-2xl max-w-md w-full overflow-hidden shadow-2xl border border-slate-200 my-auto">
      <div class="px-5 py-4 bg-slate-900 text-white flex items-center justify-between">
        <div>
          <span id="checkout-step-label" class="text-[11px] font-bold uppercase tracking-wider text-emerald-400">Step 1 of 3 &bull; Client Details</span>
          <h3 id="checkout-product-title" class="font-bold text-base truncate max-w-[280px]">Product Booking</h3>
        </div>
        <button onclick="closeModal('checkout-modal')" class="w-8 h-8 rounded-lg bg-slate-800 hover:bg-slate-700 text-slate-300 flex items-center justify-center">
          <i class="fa-solid fa-xmark"></i>
        </button>
      </div>

      <!-- STEP 1 -->
      <div id="checkout-step-1" class="p-5 space-y-4">
        <div class="p-3 rounded-xl bg-slate-50 border border-slate-200 flex items-center justify-between">
          <span class="text-xs font-medium text-slate-600">Total Listed Price:</span>
          <span id="checkout-full-price" class="text-base font-extrabold text-slate-900">KES 0</span>
        </div>

        <div>
          <label class="block text-xs font-bold text-slate-700 uppercase mb-1">Full Name *</label>
          <input type="text" id="client-name" oninput="validateStep1()" placeholder="Enter your full name"
                 class="w-full px-3.5 py-2.5 rounded-xl border border-slate-300 text-sm focus:outline-none focus:border-slate-900">
        </div>

        <div>
          <label class="block text-xs font-bold text-slate-700 uppercase mb-1">Your Phone Number (For M-Pesa PIN Prompt) *</label>
          <input type="tel" id="client-phone" oninput="validateStep1()" placeholder="e.g., 0712345678"
                 class="w-full px-3.5 py-2.5 rounded-xl border border-slate-300 text-sm focus:outline-none focus:border-slate-900">
        </div>

        <div>
          <label class="block text-xs font-bold text-slate-700 uppercase mb-1">Location / Delivery Area *</label>
          <input type="text" id="client-location" oninput="validateStep1()" placeholder="e.g., Nairobi CBD, Baricho, Thika"
                 class="w-full px-3.5 py-2.5 rounded-xl border border-slate-300 text-sm focus:outline-none focus:border-slate-900">
        </div>

        <div>
          <div class="flex items-center justify-between mb-1">
            <label class="block text-xs font-bold text-slate-700 uppercase">Deposit Amount (KES) *</label>
            <span id="deposit-min-tag" class="text-[11px] font-bold text-emerald-700">Min 30%: KES 0</span>
          </div>
          <input type="number" id="client-deposit" min="0" step="any" oninput="validateStep1()"
                 class="w-full px-3.5 py-2.5 rounded-xl border border-slate-300 text-sm font-bold placeholder:text-slate-300 focus:outline-none focus:border-slate-900">
          <p id="deposit-error-msg" class="hidden text-xs text-rose-600 font-semibold mt-1"></p>
        </div>

        <button id="pay-now-btn" disabled onclick="goToMpesaStep()"
                class="w-full py-3.5 rounded-xl font-bold text-sm transition flex items-center justify-center gap-2 bg-slate-200 text-slate-400 cursor-not-allowed">
          <i class="fa-solid fa-lock"></i>
          <span>Pay Now</span>
        </button>
      </div>

      <!-- STEP 2 -->
      <div id="checkout-step-2" class="hidden p-5 space-y-4">
        <div class="mpesa-green text-white p-4 rounded-xl flex items-center justify-between shadow-sm">
          <div>
            <p class="text-[11px] uppercase font-bold tracking-wider opacity-90">Payment Method</p>
            <h4 class="text-lg font-extrabold tracking-tight">Lipa na M-Pesa</h4>
          </div>
          <span class="px-3 py-1 rounded-full bg-white text-emerald-800 text-xs font-extrabold shadow-sm">Paybill</span>
        </div>

        <div class="p-3 rounded-xl bg-emerald-50 border border-emerald-200 text-xs text-emerald-900 space-y-1">
          <div class="flex items-center justify-between">
            <span>Deposit Payable Now:</span>
            <span id="mpesa-payable-amount" class="text-base font-extrabold text-emerald-700">KES 0</span>
          </div>
          <div class="flex items-center justify-between text-[11px] text-emerald-800">
            <span>PIN Prompt Phone:</span>
            <strong id="paybill-client-phone-label">-</strong>
          </div>
        </div>

        <div class="p-3 rounded-xl bg-slate-100 border border-slate-300">
          <p class="text-[11px] font-semibold text-slate-500 uppercase mb-1">Business Number (Copy &amp; Paste Below):</p>
          <div class="flex items-center justify-between gap-2">
            <span class="text-base font-extrabold tracking-wider text-slate-900 select-all">247247</span>
            <button type="button" onclick="copyValueToClipboard('247247', 'copy-paybill-text', 'Business Number 247247')"
                    class="px-3 py-1.5 rounded-lg bg-slate-900 hover:bg-slate-800 text-white text-xs font-bold transition flex items-center gap-1.5">
              <i class="fa-regular fa-copy"></i>
              <span id="copy-paybill-text">Copy</span>
            </button>
          </div>
        </div>

        <div>
          <label class="block text-xs font-bold text-slate-700 uppercase mb-1">Enter Business Number *</label>
          <input type="tel" id="paybill-business-input" oninput="validatePaybillDetails()" placeholder="Paste or type 247247"
                 class="w-full px-3.5 py-2 rounded-xl border-2 border-slate-300 text-sm font-bold tracking-wider focus:outline-none focus:border-[#43B02A]">
        </div>

        <div class="p-3 rounded-xl bg-slate-100 border border-slate-300">
          <p class="text-[11px] font-semibold text-slate-500 uppercase mb-1">Account Number (Copy &amp; Paste Below):</p>
          <div class="flex items-center justify-between gap-2">
            <span class="text-base font-extrabold tracking-wider text-slate-900 select-all">0420187576902</span>
            <button type="button" onclick="copyValueToClipboard('0420187576902', 'copy-account-text', 'Account Number 0420187576902')"
                    class="px-3 py-1.5 rounded-lg bg-slate-900 hover:bg-slate-800 text-white text-xs font-bold transition flex items-center gap-1.5">
              <i class="fa-regular fa-copy"></i>
              <span id="copy-account-text">Copy</span>
            </button>
          </div>
        </div>

        <div>
          <label class="block text-xs font-bold text-slate-700 uppercase mb-1">Enter Account Number *</label>
          <input type="tel" id="paybill-account-input" oninput="validatePaybillDetails()" placeholder="Paste or type 0420187576902"
                 class="w-full px-3.5 py-2 rounded-xl border-2 border-slate-300 text-sm font-bold tracking-wider focus:outline-none focus:border-[#43B02A]">
          <p id="paybill-hint-msg" class="text-[11px] text-slate-500 mt-1">Enter Business No. <strong>247247</strong> and Account No. <strong>0420187576902</strong> to enable <strong>OK</strong>.</p>
        </div>

        <div class="flex items-center gap-3 pt-1">
          <button type="button" onclick="backToStep1()" class="px-4 py-3 rounded-xl bg-slate-100 hover:bg-slate-200 text-slate-700 font-bold text-sm">
            Back
          </button>
          <button id="mpesa-ok-btn" disabled onclick="goToMpesaPinStep()"
                  class="flex-1 py-3 rounded-xl font-bold text-sm transition bg-slate-200 text-slate-400 cursor-not-allowed">
            OK
          </button>
        </div>
      </div>

      <!-- STEP 3 -->
      <div id="checkout-step-3" class="hidden p-5 space-y-4">
        <div class="bg-slate-900 text-white p-4 rounded-xl border border-slate-700 space-y-2">
          <div class="flex items-center justify-between">
            <span class="text-xs font-bold text-[#43B02A] uppercase">M-Pesa PIN Prompt Sent to Phone</span>
            <i class="fa-solid fa-mobile-screen-button text-[#43B02A]"></i>
          </div>
          <p id="pin-prompt-status-banner" class="text-[11px] font-semibold text-emerald-400">
            Prompt active on client device — enter 4-digit M-Pesa PIN below to authorize.
          </p>
          <p class="text-xs text-slate-300 leading-relaxed">
            Prompting <strong id="pin-prompt-phone" class="text-emerald-300">your phone</strong> to pay <strong id="pin-prompt-amount" class="text-white">KES 0</strong> to Paybill <strong class="text-white">247247</strong>, Account <strong class="text-white">0420187576902</strong> for <span id="pin-prompt-item" class="text-emerald-300">Item</span>.
          </p>
        </div>

        <div>
          <label class="block text-xs font-bold text-slate-700 uppercase mb-1 text-center">Enter 4-Digit M-Pesa PIN</label>
          <input type="password" id="mpesa-pin-input" maxlength="4" inputmode="numeric" oninput="validateMpesaPin()" placeholder="••••"
                 class="w-48 mx-auto block text-center tracking-[0.6em] px-4 py-3 rounded-xl border-2 border-slate-300 text-xl font-extrabold focus:outline-none focus:border-[#43B02A]">
        </div>

        <div class="flex items-center gap-3 pt-2">
          <button type="button" onclick="backToStep2()" class="px-4 py-3 rounded-xl bg-slate-100 hover:bg-slate-200 text-slate-700 font-bold text-sm">
            Cancel
          </button>
          <button id="mpesa-confirm-pin-btn" disabled onclick="completeMpesaPayment()"
                  class="flex-1 py-3 rounded-xl font-bold text-sm transition bg-slate-200 text-slate-400 cursor-not-allowed">
            Confirm Payment
          </button>
        </div>
      </div>

      <!-- STEP 4 -->
      <div id="checkout-step-4" class="hidden p-5 space-y-4">
        <div class="text-center py-2">
          <div class="w-12 h-12 rounded-full bg-emerald-100 text-emerald-600 flex items-center justify-center mx-auto text-2xl mb-2">
            <i class="fa-solid fa-circle-check"></i>
          </div>
          <h4 class="text-lg font-extrabold text-slate-900">Booking &amp; Deposit Confirmed</h4>
          <p class="text-xs text-slate-500">Sent via Paybill <strong>247247</strong> &bull; Account <strong>0420187576902</strong></p>
        </div>
        <div id="receipt-details-box" class="p-4 rounded-xl bg-slate-50 border border-slate-200 text-xs space-y-1.5 text-slate-700"></div>
        <div class="flex items-center gap-2">
          <button type="button" onclick="downloadBookingReceipt()" class="flex-1 py-3 rounded-xl bg-slate-900 hover:bg-slate-800 text-white font-bold text-xs flex items-center justify-center gap-1.5">
            <i class="fa-solid fa-download"></i> Download Receipt
          </button>
          <button type="button" onclick="closeModal('checkout-modal')" class="px-4 py-3 rounded-xl bg-emerald-600 hover:bg-emerald-700 text-white font-bold text-xs">
            Done
          </button>
        </div>
      </div>
    </div>
  </div>

  <!-- Admin Login Modal -->
  <div id="admin-login-modal" class="hidden fixed inset-0 z-50 bg-slate-950/75 backdrop-blur-sm flex items-center justify-center p-4">
    <div class="bg-white rounded-2xl max-w-sm w-full p-6 shadow-2xl border border-slate-200">
      <div class="w-12 h-12 rounded-2xl bg-slate-900 text-emerald-400 flex items-center justify-center text-xl mb-4">
        <i class="fa-solid fa-user-shield"></i>
      </div>
      <h3 class="text-lg font-extrabold text-slate-900">Business Owner Access</h3>
      <p class="text-xs text-slate-500 mt-1">Enter your private admin password to upload products and view client notifications.</p>

      <form onsubmit="submitAdminLogin(event)" class="mt-4 space-y-4">
        <div>
          <input type="password" id="admin-password-input" required placeholder="Enter admin password"
                 class="w-full px-3.5 py-2.5 rounded-xl border border-slate-300 text-sm focus:outline-none focus:border-slate-900">
          <p id="admin-login-error" class="hidden text-xs text-rose-600 font-semibold mt-1.5">Incorrect password. Please try again.</p>
        </div>

        <div class="flex items-center gap-2">
          <button type="button" onclick="closeModal('admin-login-modal')" class="flex-1 py-2.5 rounded-xl bg-slate-100 hover:bg-slate-200 text-slate-700 font-bold text-xs">
            Cancel
          </button>
          <button type="submit" class="flex-1 py-2.5 rounded-xl bg-slate-900 hover:bg-slate-800 text-white font-bold text-xs">
            Unlock Portal
          </button>
        </div>
      </form>
    </div>
  </div>

  <!-- Footer -->
  <footer class="bg-white border-t border-slate-200 mt-12">
    <div class="max-w-7xl mx-auto px-4 sm:px-6 lg:px-8 py-6 flex flex-col sm:flex-row items-center justify-between gap-4 text-xs text-slate-500">
      <p>&copy; 2026 <span class="lowercase font-semibold text-slate-700">i love kutus</span>. All rights reserved.</p>
      <div class="flex items-center gap-4">
        <span>Paybill: <strong class="text-slate-800">247247</strong> &bull; Acc: <strong class="text-slate-800">0420187576902</strong></span>
        <a href="https://wa.me/254717110825" target="_blank" rel="noopener noreferrer" class="text-emerald-600 font-semibold hover:underline">
          WhatsApp (0717110825)
        </a>
      </div>
    </div>
  </footer>

  <script>
    const PAYBILL_NUMBER = '247247';
    const ACCOUNT_NUMBER = '0420187576902';

    let products = __INITIAL_PRODUCTS__;
    let orders = [];
    let adminPassword = '';
    let isAdminAuthenticated = false;
    let activeCheckoutProduct = null;
    let pendingOrderId = null;
    let lastCompletedOrder = null;
    let uploadedBase64Image = '';

    window.addEventListener('DOMContentLoaded', async () => {
      renderStorefront();
      fetchProductsFromServer().then(renderStorefront);
      setInterval(() => {
        renderStorefront();
        if (isAdminAuthenticated) renderAdminPanel();
      }, 30000);
    });

    async function fetchProductsFromServer() {
      try {
        const res = await fetch('/api/products');
        if (res.ok) {
          products = await res.json();
        }
      } catch (err) {
        showToast('Unable to reach server products endpoint.', 'error');
      }
    }

    async function fetchOrdersFromServer() {
      if (!isAdminAuthenticated) return;
      try {
        const res = await fetch('/api/admin/orders', {
          headers: { 'x-admin-password': adminPassword }
        });
        if (res.ok) {
          orders = await res.json();
          updateAdminBadge();
        }
      } catch (err) {
        showToast('Unable to fetch admin orders.', 'error');
      }
    }

    function formatKES(amount) {
      return 'KES ' + Number(amount || 0).toLocaleString('en-KE', { maximumFractionDigits: 0 });
    }

    function formatTimeAgo(timestamp) {
      const diffSeconds = Math.floor((Date.now() - timestamp) / 1000);
      if (diffSeconds < 60) return 'Just now';
      const diffMinutes = Math.floor(diffSeconds / 60);
      if (diffMinutes < 60) return diffMinutes === 1 ? '1 minute ago' : `${diffMinutes} minutes ago`;
      const diffHours = Math.floor(diffMinutes / 60);
      if (diffHours < 24) return diffHours === 1 ? '1 hour ago' : `${diffHours} hours ago`;
      const diffDays = Math.floor(diffHours / 24);
      if (diffDays < 30) return diffDays === 1 ? '1 day ago' : `${diffDays} days ago`;
      const diffMonths = Math.floor(diffDays / 30);
      return diffMonths === 1 ? '1 month ago' : `${diffMonths} months ago`;
    }

    function showToast(message, type = 'success') {
      const container = document.getElementById('toast-container');
      const toast = document.createElement('div');
      const bgClass = type === 'error' ? 'bg-rose-600' : type === 'info' ? 'bg-slate-900' : 'bg-emerald-600';
      const icon = type === 'error' ? 'fa-circle-exclamation' : type === 'info' ? 'fa-circle-info' : 'fa-circle-check';

      toast.className = `${bgClass} text-white px-4 py-3 rounded-xl shadow-xl text-xs font-semibold flex items-center gap-2.5 pointer-events-auto transition-all duration-300`;
      toast.innerHTML = `<i class="fa-solid ${icon} text-base"></i><span>${message}</span>`;
      container.appendChild(toast);

      setTimeout(() => {
        toast.style.opacity = '0';
        toast.style.transform = 'translateY(-8px)';
        setTimeout(() => toast.remove(), 300);
      }, 3800);
    }

    function renderStorefront() {
      const grid = document.getElementById('product-grid');
      const emptyState = document.getElementById('empty-store-state');
      const searchEl = document.getElementById('store-search');
      const filterEl = document.getElementById('store-filter');
      const searchQuery = searchEl ? (searchEl.value || '').toLowerCase().trim() : '';
      const filterValue = filterEl ? filterEl.value : 'all';

      const filtered = products.filter(item => {
        const matchesSearch = item.title.toLowerCase().includes(searchQuery) || item.description.toLowerCase().includes(searchQuery);
        const matchesFilter =
          filterValue === 'all' ? true :
          filterValue === 'available' ? !item.sold :
          item.sold;
        return matchesSearch && matchesFilter;
      });

      document.getElementById('catalog-count-label').textContent = `Showing ${filtered.length} listing${filtered.length === 1 ? '' : 's'}`;

      if (filtered.length === 0) {
        grid.innerHTML = '';
        emptyState.classList.remove('hidden');
        return;
      }

      emptyState.classList.add('hidden');
      grid.innerHTML = filtered.map(product => {
        const minDeposit = Math.ceil(product.price * 0.30);
        const isSold = Boolean(product.sold);

        return `
          <article class="bg-white rounded-2xl border ${isSold ? 'border-slate-200 opacity-90' : 'border-slate-200 hover:border-slate-300 hover:shadow-xl'} shadow-sm overflow-hidden flex flex-col transition-all duration-200">
            <div class="relative aspect-[16/10] bg-slate-100 overflow-hidden group">
              <img src="${product.image}"
                   alt="${escapeHtml(product.title)}"
                   onerror="this.src='https://placehold.co/800x500/1e293b/ffffff?text=Enterprise+Asset'"
                   ${isSold ? '' : `onclick="openFullView('${product.id}')"`}
                   class="w-full h-full object-cover transition-transform duration-300 ${isSold ? 'grayscale pointer-events-none select-none' : 'cursor-pointer group-hover:scale-105'}">

              <div class="absolute top-3 left-3 px-2.5 py-1 rounded-lg bg-slate-900/80 backdrop-blur-sm text-white text-[11px] font-semibold flex items-center gap-1.5">
                <i class="fa-regular fa-clock text-emerald-400"></i>
                <span>${formatTimeAgo(product.createdAt)}</span>
              </div>

              ${isSold ? `
                <div class="absolute inset-0 bg-slate-950/60 flex items-center justify-center pointer-events-none">
                  <span class="px-4 py-1.5 rounded-xl bg-rose-600 text-white font-extrabold text-sm tracking-wider uppercase shadow-lg border border-rose-400">
                    SOLD / BOOKED
                  </span>
                </div>
              ` : `
                <div class="absolute bottom-3 right-3 flex items-center gap-2">
                  <button type="button" onclick="openFullView('${product.id}')" title="View Full Size for Free"
                          class="px-2.5 py-1.5 rounded-lg bg-white/95 hover:bg-white text-slate-900 text-xs font-bold shadow flex items-center gap-1.5 transition">
                    <i class="fa-solid fa-eye text-indigo-600"></i>
                    <span>View Free</span>
                  </button>
                  <button type="button" onclick="downloadProductImage('${product.id}')" title="Download Image for Free"
                          class="px-2.5 py-1.5 rounded-lg bg-white/95 hover:bg-white text-slate-900 text-xs font-bold shadow flex items-center gap-1.5 transition">
                    <i class="fa-solid fa-download text-emerald-600"></i>
                    <span>Download</span>
                  </button>
                </div>
              `}
            </div>

            <div class="p-5 flex-1 flex flex-col justify-between">
              <div>
                <h3 class="font-bold text-slate-900 text-lg leading-snug line-clamp-2">${escapeHtml(product.title)}</h3>
                <p class="mt-2 text-xs sm:text-sm text-slate-600 line-clamp-2 leading-relaxed">${escapeHtml(product.description)}</p>
              </div>

              <div class="mt-5 pt-4 border-t border-slate-100">
                <div class="flex items-baseline justify-between mb-3">
                  <div>
                    <span class="text-[11px] font-semibold uppercase text-slate-400 block">Listed Price</span>
                    <span class="text-xl font-extrabold text-slate-900">${formatKES(product.price)}</span>
                  </div>
                  <div class="text-right">
                    <span class="text-[11px] font-semibold uppercase text-slate-400 block">30% Min. Deposit</span>
                    <span class="text-xs font-bold text-emerald-700">${formatKES(minDeposit)}</span>
                  </div>
                </div>

                ${isSold ? `
                  <button disabled aria-disabled="true"
                          class="w-full py-3 rounded-xl bg-slate-200 text-slate-500 font-bold text-sm cursor-not-allowed flex items-center justify-center gap-2 select-none">
                    <i class="fa-solid fa-ban"></i>
                    <span>Booked / Unavailable</span>
                  </button>
                ` : `
                  <button type="button" onclick="openCheckoutModal('${product.id}')"
                          class="w-full py-3 rounded-xl bg-slate-900 hover:bg-emerald-600 text-white font-bold text-sm shadow-sm transition flex items-center justify-center gap-2">
                    <i class="fa-solid fa-cart-shopping"></i>
                    <span>Buy Now</span>
                  </button>
                `}
              </div>
            </div>
          </article>
        `;
      }).join('');
    }

    function openFullView(productId) {
      const product = products.find(p => p.id === productId);
      if (!product || product.sold) return;
      document.getElementById('view-modal-title').textContent = product.title;
      document.getElementById('view-modal-meta').textContent = `${formatKES(product.price)} • Posted ${formatTimeAgo(product.createdAt)}`;
      document.getElementById('view-modal-img').src = product.image;
      document.getElementById('view-modal-desc').textContent = product.description;
      document.getElementById('view-modal-download-btn').onclick = () => downloadProductImage(product.id);
      document.getElementById('view-modal').classList.remove('hidden');
    }

    async function downloadProductImage(productId) {
      const product = products.find(p => p.id === productId);
      if (!product) return;
      const safeFilename = product.title.toLowerCase().replace(/[^a-z0-9]+/g, '-') + '.jpg';
      showToast('Downloading image for free...', 'info');
      try {
        if (product.image.startsWith('data:')) {
          triggerDownloadLink(product.image, safeFilename);
        } else {
          const response = await fetch(product.image);
          const blob = await response.blob();
          const blobUrl = URL.createObjectURL(blob);
          triggerDownloadLink(blobUrl, safeFilename);
          setTimeout(() => URL.revokeObjectURL(blobUrl), 5000);
        }
      } catch (err) {
        window.open(product.image, '_blank');
      }
    }

    function triggerDownloadLink(href, filename) {
      const a = document.createElement('a');
      a.href = href;
      a.download = filename;
      document.body.appendChild(a);
      a.click();
      document.body.removeChild(a);
    }

    function openCheckoutModal(productId) {
      const product = products.find(p => p.id === productId);
      if (!product || product.sold) return;

      activeCheckoutProduct = product;
      pendingOrderId = null;
      const minDeposit = Math.ceil(product.price * 0.30);

      document.getElementById('checkout-product-title').textContent = product.title;
      document.getElementById('checkout-full-price').textContent = formatKES(product.price);
      document.getElementById('deposit-min-tag').textContent = `Min 30%: ${formatKES(minDeposit)}`;

      document.getElementById('client-name').value = '';
      document.getElementById('client-phone').value = '';
      document.getElementById('client-location').value = '';

      const depositInput = document.getElementById('client-deposit');
      depositInput.value = '';
      depositInput.placeholder = `Min 30% deposit: ${formatKES(minDeposit)}`;

      document.getElementById('deposit-error-msg').classList.add('hidden');
      setButtonState('pay-now-btn', false, 'bg-slate-900 hover:bg-emerald-600 text-white cursor-pointer');

      document.getElementById('paybill-business-input').value = '';
      document.getElementById('paybill-account-input').value = '';
      document.getElementById('mpesa-pin-input').value = '';
      setButtonState('mpesa-ok-btn', false, 'mpesa-green mpesa-green-hover text-white cursor-pointer');
      setButtonState('mpesa-confirm-pin-btn', false, 'mpesa-green mpesa-green-hover text-white cursor-pointer');

      showCheckoutStep(1);
      document.getElementById('checkout-modal').classList.remove('hidden');
    }

    function showCheckoutStep(stepNum) {
      document.getElementById('checkout-step-1').classList.toggle('hidden', stepNum !== 1);
      document.getElementById('checkout-step-2').classList.toggle('hidden', stepNum !== 2);
      document.getElementById('checkout-step-3').classList.toggle('hidden', stepNum !== 3);
      document.getElementById('checkout-step-4').classList.toggle('hidden', stepNum !== 4);

      const labels = {
        1: 'Step 1 of 3 • Client Details & 30% Deposit',
        2: 'Step 2 of 3 • Lipa na M-Pesa (Paybill)',
        3: 'Step 3 of 3 • Authorize M-Pesa PIN',
        4: 'Completed • Official Booking Receipt'
      };
      document.getElementById('checkout-step-label').textContent = labels[stepNum];
    }

    function validateStep1() {
      if (!activeCheckoutProduct) return;
      const name = document.getElementById('client-name').value.trim();
      const phone = document.getElementById('client-phone').value.trim();
      const location = document.getElementById('client-location').value.trim();
      const depositRaw = document.getElementById('client-deposit').value;
      const deposit = parseFloat(depositRaw);
      const minDeposit = Math.ceil(activeCheckoutProduct.price * 0.30);
      const maxPrice = activeCheckoutProduct.price;

      const errorEl = document.getElementById('deposit-error-msg');
      if (depositRaw !== '' && (isNaN(deposit) || deposit < minDeposit)) {
        errorEl.textContent = `Minimum 30% deposit required is ${formatKES(minDeposit)}.`;
        errorEl.classList.remove('hidden');
      } else if (depositRaw !== '' && deposit > maxPrice) {
        errorEl.textContent = `Deposit cannot exceed the listed price of ${formatKES(maxPrice)}.`;
        errorEl.classList.remove('hidden');
      } else {
        errorEl.classList.add('hidden');
      }

      const isValid = name.length >= 2 && phone.length >= 7 && location.length >= 2 && !isNaN(deposit) && deposit >= minDeposit && deposit <= maxPrice;
      setButtonState('pay-now-btn', isValid, 'bg-slate-900 hover:bg-emerald-600 text-white cursor-pointer');
    }

    function backToStep1() {
      showCheckoutStep(1);
    }

    function goToMpesaStep() {
      const deposit = parseFloat(document.getElementById('client-deposit').value);
      const clientPhone = document.getElementById('client-phone').value.trim();
      document.getElementById('mpesa-payable-amount').textContent = formatKES(deposit);
      document.getElementById('paybill-client-phone-label').textContent = clientPhone;
      document.getElementById('paybill-business-input').value = '';
      document.getElementById('paybill-account-input').value = '';
      document.getElementById('paybill-hint-msg').innerHTML = 'Enter Business No. <strong>247247</strong> and Account No. <strong>0420187576902</strong> to enable <strong>OK</strong>.';
      setButtonState('mpesa-ok-btn', false, 'mpesa-green mpesa-green-hover text-white cursor-pointer');
      showCheckoutStep(2);
    }

    function copyValueToClipboard(valueText, labelId, friendlyName) {
      if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(valueText).catch(() => fallbackCopyText(valueText));
      } else {
        fallbackCopyText(valueText);
      }
      const btnText = document.getElementById(labelId);
      const prev = btnText.textContent;
      btnText.textContent = 'Copied!';
      showToast(`Copied ${friendlyName} — paste it below!`, 'info');
      setTimeout(() => { btnText.textContent = prev; }, 2000);
    }

    function fallbackCopyText(text) {
      const temp = document.createElement('textarea');
      temp.value = text;
      document.body.appendChild(temp);
      temp.select();
      document.execCommand('copy');
      document.body.removeChild(temp);
    }

    function validatePaybillDetails() {
      const bizVal = document.getElementById('paybill-business-input').value.replace(/\\s+/g, '');
      const accVal = document.getElementById('paybill-account-input').value.replace(/\\s+/g, '');
      const isBizMatch = bizVal === PAYBILL_NUMBER;
      const isAccMatch = accVal === ACCOUNT_NUMBER;
      const hint = document.getElementById('paybill-hint-msg');

      if (isBizMatch && isAccMatch) {
        hint.innerHTML = '<span class="text-emerald-700 font-bold"><i class="fa-solid fa-circle-check mr-1"></i> Paybill 247247 &amp; Account 0420187576902 verified. Click OK to prompt phone PIN.</span>';
      } else if (!isBizMatch && isAccMatch) {
        hint.innerHTML = 'Account number verified. Please enter Business Number <strong>247247</strong>.';
      } else if (isBizMatch && !isAccMatch) {
        hint.innerHTML = 'Business number verified. Please enter Account Number <strong>0420187576902</strong>.';
      } else {
        hint.innerHTML = 'Enter Business No. <strong>247247</strong> and Account No. <strong>0420187576902</strong> to enable <strong>OK</strong>.';
      }
      setButtonState('mpesa-ok-btn', isBizMatch && isAccMatch, 'mpesa-green mpesa-green-hover text-white cursor-pointer');
    }

    async function goToMpesaPinStep() {
      if (!activeCheckoutProduct) return;
      const deposit = parseFloat(document.getElementById('client-deposit').value);
      const clientPhone = document.getElementById('client-phone').value.trim();
      const clientName = document.getElementById('client-name').value.trim();
      const clientLocation = document.getElementById('client-location').value.trim();

      document.getElementById('pin-prompt-phone').textContent = clientPhone;
      document.getElementById('pin-prompt-amount').textContent = formatKES(deposit);
      document.getElementById('pin-prompt-item').textContent = activeCheckoutProduct.title;
      document.getElementById('pin-prompt-status-banner').textContent =
        `Sending M-Pesa prompt request to ${clientPhone} (Paybill ${PAYBILL_NUMBER}, Acc ${ACCOUNT_NUMBER})...`;
      document.getElementById('mpesa-pin-input').value = '';
      setButtonState('mpesa-confirm-pin-btn', false, 'mpesa-green mpesa-green-hover text-white cursor-pointer');
      showCheckoutStep(3);

      try {
        const res = await fetch('/api/mpesa/stkpush', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            product_id: activeCheckoutProduct.id,
            client_name: clientName,
            client_phone: clientPhone,
            client_location: clientLocation,
            deposit_amount: deposit,
            business_number: PAYBILL_NUMBER,
            account_number: ACCOUNT_NUMBER
          })
        });
        const data = await res.json();
        if (!res.ok) {
          document.getElementById('pin-prompt-status-banner').textContent = data.detail || 'STK Push notice — enter PIN below.';
          showToast(data.detail || 'STK Push notice', 'info');
        } else {
          pendingOrderId = data.order_id || null;
          document.getElementById('pin-prompt-status-banner').textContent = data.message;
          showToast(data.message, 'info');
        }
      } catch (err) {
        document.getElementById('pin-prompt-status-banner').textContent =
          `Prompt ready for ${clientPhone} — enter your 4-digit M-Pesa PIN below.`;
      }

      setTimeout(() => document.getElementById('mpesa-pin-input').focus(), 100);
    }

    function backToStep2() {
      showCheckoutStep(2);
    }

    function validateMpesaPin() {
      const pin = document.getElementById('mpesa-pin-input').value.trim();
      const isValidPin = /^\\d{4}$/.test(pin);
      setButtonState('mpesa-confirm-pin-btn', isValidPin, 'mpesa-green mpesa-green-hover text-white cursor-pointer');
    }

    async function completeMpesaPayment() {
      if (!activeCheckoutProduct) return;

      const clientName = document.getElementById('client-name').value.trim();
      const clientPhone = document.getElementById('client-phone').value.trim();
      const clientLocation = document.getElementById('client-location').value.trim();
      const depositPaid = parseFloat(document.getElementById('client-deposit').value);

      try {
        const res = await fetch('/api/orders/finalize', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            order_id: pendingOrderId,
            product_id: activeCheckoutProduct.id,
            client_name: clientName,
            client_phone: clientPhone,
            client_location: clientLocation,
            deposit_amount: depositPaid
          })
        });
        const savedOrder = await res.json();
        if (!res.ok) {
          showToast(savedOrder.detail || 'Could not finalize booking.', 'error');
          return;
        }

        lastCompletedOrder = savedOrder;
        await fetchProductsFromServer();
        renderStorefront();
        if (isAdminAuthenticated) {
          await fetchOrdersFromServer();
          renderAdminPanel();
        } else {
          updateAdminBadge();
        }

        document.getElementById('receipt-details-box').innerHTML = `
          <div class="flex justify-between"><span>Receipt No:</span><strong>${escapeHtml(savedOrder.id)}</strong></div>
          <div class="flex justify-between"><span>Paybill / Account:</span><strong class="text-emerald-700">${PAYBILL_NUMBER} / ${ACCOUNT_NUMBER}</strong></div>
          <div class="flex justify-between"><span>Item Booked:</span><strong class="text-right max-w-[200px] truncate">${escapeHtml(savedOrder.productTitle)}</strong></div>
          <div class="flex justify-between"><span>Client Name:</span><strong>${escapeHtml(savedOrder.clientName)}</strong></div>
          <div class="flex justify-between"><span>Client Phone:</span><strong>${escapeHtml(savedOrder.clientPhone)}</strong></div>
          <div class="flex justify-between"><span>Location:</span><strong>${escapeHtml(savedOrder.clientLocation)}</strong></div>
          <div class="flex justify-between border-t border-slate-200 pt-1.5 mt-1.5"><span>Deposit Paid:</span><strong class="text-emerald-700">${formatKES(savedOrder.depositPaid)}</strong></div>
          <div class="flex justify-between"><span>Remaining Balance:</span><strong>${formatKES(savedOrder.balance)}</strong></div>
        `;
        showCheckoutStep(4);
        showToast(`Booking confirmed for ${escapeHtml(savedOrder.productTitle)}!`);
      } catch (err) {
        showToast('Network error while confirming booking.', 'error');
      }
    }

    function downloadBookingReceipt() {
      if (!lastCompletedOrder) return;
      const o = lastCompletedOrder;
      const receiptText = [
        'I LOVE KUTUS - OFFICIAL BOOKING RECEIPT',
        '====================================================',
        `Receipt ID      : ${o.id}`,
        `Date & Time     : ${new Date(o.createdAt).toLocaleString()}`,
        `Payment Method  : ${o.paymentMethod}`,
        '----------------------------------------------------',
        `Product Booked  : ${o.productTitle}`,
        `Total Price     : ${formatKES(o.totalPrice)}`,
        `Deposit Paid    : ${formatKES(o.depositPaid)}`,
        `Balance Due     : ${formatKES(o.balance)}`,
        '----------------------------------------------------',
        `Client Name     : ${o.clientName}`,
        `Client Phone    : ${o.clientPhone}`,
        `Delivery Loc.   : ${o.clientLocation}`,
        '====================================================',
        'Business WhatsApp / Inquiries: 0717110825'
      ].join('\\n');

      const blob = new Blob([receiptText], { type: 'text/plain;charset=utf-8' });
      const url = URL.createObjectURL(blob);
      triggerDownloadLink(url, `${o.id}-receipt.txt`);
      setTimeout(() => URL.revokeObjectURL(url), 5000);
    }

    function setButtonState(btnId, enabled, enabledClasses) {
      const btn = document.getElementById(btnId);
      btn.disabled = !enabled;
      if (enabled) {
        btn.className = btn.className
          .replace(/bg-slate-200|text-slate-400|cursor-not-allowed/g, '')
          .trim() + ' ' + enabledClasses;
      } else {
        const isFlex1 = btn.classList.contains('flex-1');
        const isFull = btn.classList.contains('w-full');
        btn.className = `${isFull ? 'w-full py-3.5' : isFlex1 ? 'flex-1 py-3' : 'py-3'} rounded-xl font-bold text-sm transition flex items-center justify-center gap-2 bg-slate-200 text-slate-400 cursor-not-allowed`;
      }
    }

    async function switchView(view) {
      const storeEl = document.getElementById('storefront-view');
      const adminEl = document.getElementById('admin-view');
      const storeBtn = document.getElementById('nav-store-btn');
      const adminBtn = document.getElementById('nav-admin-btn');

      if (view === 'admin') {
        if (!isAdminAuthenticated) {
          openAdminLoginModal();
          return;
        }
        storeEl.classList.add('hidden');
        adminEl.classList.remove('hidden');
        storeBtn.className = 'px-3 py-2 rounded-xl text-sm font-semibold bg-slate-100 hover:bg-slate-200 text-slate-800 transition flex items-center gap-2';
        adminBtn.className = 'relative px-3 py-2 rounded-xl text-sm font-semibold bg-slate-900 text-white transition flex items-center gap-2';
        await fetchProductsFromServer();
        await fetchOrdersFromServer();
        renderAdminPanel();
      } else {
        adminEl.classList.add('hidden');
        storeEl.classList.remove('hidden');
        storeBtn.className = 'px-3 py-2 rounded-xl text-sm font-semibold bg-slate-900 text-white transition flex items-center gap-2';
        adminBtn.className = 'relative px-3 py-2 rounded-xl text-sm font-semibold bg-slate-100 hover:bg-slate-200 text-slate-800 border border-slate-300 transition flex items-center gap-2';
        await fetchProductsFromServer();
        renderStorefront();
      }
    }

    function handleAdminNavClick() {
      if (isAdminAuthenticated) {
        switchView('admin');
      } else {
        openAdminLoginModal();
      }
    }

    function openAdminLoginModal() {
      document.getElementById('admin-password-input').value = '';
      document.getElementById('admin-login-error').classList.add('hidden');
      document.getElementById('admin-login-modal').classList.remove('hidden');
      setTimeout(() => document.getElementById('admin-password-input').focus(), 100);
    }

    async function submitAdminLogin(e) {
      e.preventDefault();
      const entered = document.getElementById('admin-password-input').value;
      const res = await fetch('/api/admin/orders', {
        headers: { 'x-admin-password': entered }
      });

      if (res.ok) {
        adminPassword = entered;
        orders = await res.json();
        isAdminAuthenticated = true;
        document.getElementById('admin-lock-icon').className = 'fa-solid fa-lock-open text-emerald-500';
        closeModal('admin-login-modal');
        switchView('admin');
        showToast('Welcome back, Business Owner!');
      } else {
        document.getElementById('admin-login-error').classList.remove('hidden');
      }
    }

    function logoutAdmin() {
      isAdminAuthenticated = false;
      adminPassword = '';
      document.getElementById('admin-lock-icon').className = 'fa-solid fa-lock text-slate-600';
      switchView('storefront');
      showToast('Admin Portal locked.', 'info');
    }

    async function changeAdminPassword(e) {
      e.preventDefault();
      if (!isAdminAuthenticated) return;

      const currentPassword = document.getElementById('admin-current-password').value;
      const newPassword = document.getElementById('admin-new-password').value;
      const errorEl = document.getElementById('admin-password-change-error');
      errorEl.classList.add('hidden');

      const res = await fetch('/api/admin/change-password', {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          'x-admin-password': adminPassword
        },
        body: JSON.stringify({
          current_password: currentPassword,
          new_password: newPassword
        })
      });

      if (!res.ok) {
        const data = await res.json().catch(() => ({ detail: 'Unable to change password.' }));
        errorEl.textContent = data.detail || 'Unable to change password.';
        errorEl.classList.remove('hidden');
        return;
      }

      adminPassword = newPassword;
      document.getElementById('admin-password-form').reset();
      showToast('Admin password changed successfully.');
    }

    function updateAdminDepositPreview() {
      const price = parseFloat(document.getElementById('prod-price').value);
      const preview = document.getElementById('admin-deposit-preview');
      preview.textContent = (!isNaN(price) && price > 0) ? formatKES(Math.ceil(price * 0.30)) : 'KES 0';
    }

    function handleImageFileSelect(event) {
      const file = event.target.files[0];
      if (!file) return;
      const reader = new FileReader();
      reader.onload = function(e) {
        uploadedBase64Image = e.target.result;
        document.getElementById('file-upload-label').textContent = `Selected: ${file.name}`;
        document.getElementById('admin-image-preview').src = uploadedBase64Image;
        document.getElementById('admin-image-preview-wrap').classList.remove('hidden');
      };
      reader.readAsDataURL(file);
    }

    function handleImageUrlPreview(event) {
      const url = event.target.value.trim();
      if (url && !uploadedBase64Image) {
        document.getElementById('admin-image-preview').src = url;
        document.getElementById('admin-image-preview-wrap').classList.remove('hidden');
      } else if (!url && !uploadedBase64Image) {
        document.getElementById('admin-image-preview-wrap').classList.add('hidden');
      }
    }

    async function handleProductUpload(e) {
      e.preventDefault();
      if (!isAdminAuthenticated) return;

      const title = document.getElementById('prod-title').value.trim();
      const price = parseFloat(document.getElementById('prod-price').value);
      const description = document.getElementById('prod-desc').value.trim();
      const urlInput = document.getElementById('prod-image-url').value.trim();
      const finalImage = uploadedBase64Image || urlInput || 'https://placehold.co/800x500/0f172a/34d399?text=' + encodeURIComponent(title);

      const res = await fetch('/api/products', {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          'x-admin-password': adminPassword
        },
        body: JSON.stringify({ title, price, description, image: finalImage })
      });

      if (!res.ok) {
        showToast('Failed to publish product to backend.', 'error');
        return;
      }

      document.getElementById('admin-upload-form').reset();
      uploadedBase64Image = '';
      document.getElementById('file-upload-label').textContent = 'Click to upload photo from device';
      document.getElementById('admin-image-preview-wrap').classList.add('hidden');
      document.getElementById('admin-deposit-preview').textContent = 'KES 0';

      await fetchProductsFromServer();
      renderAdminPanel();
      showToast('Product published live to the storefront!');
    }

    function renderAdminPanel() {
      const totalDeposits = orders.reduce((sum, o) => sum + Number(o.depositPaid || 0), 0);
      document.getElementById('kpi-deposits').textContent = formatKES(totalDeposits);
      document.getElementById('kpi-orders').textContent = orders.length;
      document.getElementById('kpi-posts').textContent = products.length;
      updateAdminBadge();

      const ordersList = document.getElementById('admin-orders-list');
      if (orders.length === 0) {
        ordersList.innerHTML = `
          <div class="text-center py-10 bg-slate-50 rounded-xl border border-dashed border-slate-200">
            <i class="fa-regular fa-bell-slash text-slate-400 text-2xl mb-2"></i>
            <p class="text-sm font-semibold text-slate-700">No client bookings yet</p>
            <p class="text-xs text-slate-500 mt-0.5">When a client pays a 30%+ deposit via M-Pesa, their full contact details appear here immediately.</p>
          </div>
        `;
      } else {
        ordersList.innerHTML = orders.map(order => {
          const cleanPhone = String(order.clientPhone || '').replace(/[^0-9]/g, '');
          const waPhone = cleanPhone.startsWith('0') ? '254' + cleanPhone.slice(1) : cleanPhone;
          const waMsg = encodeURIComponent(`Hello ${order.clientName}, thank you for booking "${order.productTitle}" and paying ${formatKES(order.depositPaid)} deposit. Let's coordinate delivery to ${order.clientLocation}.`);

          return `
            <div class="p-4 rounded-xl border ${order.unread ? 'border-emerald-300 bg-emerald-50/40' : 'border-slate-200 bg-white'} transition">
              <div class="flex flex-wrap items-center justify-between gap-2 mb-2">
                <div class="flex items-center gap-2">
                  <span class="px-2 py-0.5 rounded bg-slate-900 text-white text-[11px] font-bold">${escapeHtml(order.id)}</span>
                  <span class="px-2 py-0.5 rounded bg-indigo-100 text-indigo-800 text-[10px] font-bold uppercase">${escapeHtml(order.status || 'CONFIRMED')}</span>
                  ${order.mpesaReceipt ? `<span class="px-2 py-0.5 rounded bg-emerald-600 text-white text-[10px] font-bold">${escapeHtml(order.mpesaReceipt)}</span>` : ''}
                  ${order.unread ? '<span class="px-2 py-0.5 rounded bg-rose-600 text-white text-[10px] font-bold uppercase">New</span>' : ''}
                  <span class="text-xs text-slate-500">${formatTimeAgo(order.createdAt)}</span>
                </div>
                <span class="text-xs font-extrabold text-emerald-700 bg-emerald-100 px-2.5 py-1 rounded-lg">
                  Deposit Paid: ${formatKES(order.depositPaid)}
                </span>
              </div>

              <h4 class="font-bold text-slate-900 text-sm">${escapeHtml(order.productTitle)}</h4>

              <div class="grid grid-cols-1 sm:grid-cols-3 gap-2 mt-3 p-3 rounded-lg bg-slate-50 border border-slate-200 text-xs">
                <div>
                  <span class="text-slate-400 block text-[10px] uppercase font-bold">Client Name</span>
                  <strong class="text-slate-800">${escapeHtml(order.clientName)}</strong>
                </div>
                <div>
                  <span class="text-slate-400 block text-[10px] uppercase font-bold">Phone Number</span>
                  <strong class="text-slate-800">${escapeHtml(order.clientPhone)}</strong>
                </div>
                <div>
                  <span class="text-slate-400 block text-[10px] uppercase font-bold">Location</span>
                  <strong class="text-slate-800">${escapeHtml(order.clientLocation)}</strong>
                </div>
              </div>

              <div class="mt-3 flex flex-wrap items-center justify-between gap-2 text-xs">
                <span class="text-slate-500">Total Price: <strong>${formatKES(order.totalPrice)}</strong> &bull; Balance: <strong>${formatKES(order.balance)}</strong></span>
                <div class="flex items-center gap-2">
                  <a href="tel:${escapeHtml(order.clientPhone)}" class="px-3 py-1.5 rounded-lg bg-slate-900 hover:bg-slate-800 text-white font-semibold flex items-center gap-1.5">
                    <i class="fa-solid fa-phone"></i> Call Client
                  </a>
                  <a href="https://wa.me/${waPhone}?text=${waMsg}" target="_blank" rel="noopener noreferrer"
                     class="px-3 py-1.5 rounded-lg whatsapp-green whatsapp-green-hover text-white font-semibold flex items-center gap-1.5">
                    <i class="fa-brands fa-whatsapp"></i> WhatsApp Client
                  </a>
                </div>
              </div>
            </div>
          `;
        }).join('');
      }

      const invList = document.getElementById('admin-inventory-list');
      invList.innerHTML = products.map(item => `
        <div class="py-3.5 flex items-center justify-between gap-3">
          <div class="flex items-center gap-3 min-w-0">
            <img src="${item.image}" alt="" class="w-12 h-12 rounded-xl object-cover bg-slate-100 shrink-0">
            <div class="min-w-0">
              <p class="font-bold text-sm text-slate-900 truncate">${escapeHtml(item.title)}</p>
              <p class="text-xs text-slate-500">${formatKES(item.price)} &bull; Posted ${formatTimeAgo(item.createdAt)}</p>
            </div>
          </div>
          <div class="flex items-center gap-2 shrink-0">
            <button onclick="toggleProductSoldStatus('${item.id}', ${!item.sold})"
                    class="px-2.5 py-1.5 rounded-lg text-xs font-bold border ${item.sold ? 'bg-amber-50 text-amber-800 border-amber-200 hover:bg-amber-100' : 'bg-emerald-50 text-emerald-700 border-emerald-200 hover:bg-emerald-100'}">
              ${item.sold ? 'Sold (Click to Re-list)' : 'Available'}
            </button>
            <button onclick="deleteProduct('${item.id}')" title="Delete Post"
                    class="w-8 h-8 rounded-lg bg-rose-50 hover:bg-rose-100 text-rose-600 flex items-center justify-center">
              <i class="fa-solid fa-trash-can text-xs"></i>
            </button>
          </div>
        </div>
      `).join('');
    }

    async function markAllOrdersRead() {
      if (!isAdminAuthenticated) return;
      await fetch('/api/admin/orders/mark-read', {
        method: 'POST',
        headers: { 'x-admin-password': adminPassword }
      });
      orders.forEach(o => o.unread = false);
      renderAdminPanel();
    }

    function updateAdminBadge() {
      const unreadCount = orders.filter(o => o.unread).length;
      const badge = document.getElementById('admin-unread-badge');
      if (unreadCount > 0) {
        badge.textContent = unreadCount;
        badge.classList.remove('hidden');
      } else {
        badge.classList.add('hidden');
      }
    }

    async function toggleProductSoldStatus(productId, nextSold) {
      if (!isAdminAuthenticated) return;
      const res = await fetch(`/api/products/${productId}/sold`, {
        method: 'PATCH',
        headers: {
          'Content-Type': 'application/json',
          'x-admin-password': adminPassword
        },
        body: JSON.stringify({ sold: nextSold })
      });
      if (res.ok) {
        await fetchProductsFromServer();
        renderAdminPanel();
        showToast(nextSold ? 'Marked as Sold / Unclickable.' : 'Item re-listed as Available.');
      }
    }

    async function deleteProduct(productId) {
      if (!isAdminAuthenticated) return;
      const res = await fetch(`/api/products/${productId}`, {
        method: 'DELETE',
        headers: { 'x-admin-password': adminPassword }
      });
      if (res.ok) {
        await fetchProductsFromServer();
        renderAdminPanel();
        showToast('Post deleted.', 'info');
      }
    }

    function closeModal(modalId) {
      document.getElementById(modalId).classList.add('hidden');
    }

    function escapeHtml(str) {
      return String(str || '')
        .replace(/&/g, '&amp;')
        .replace(/</g, '&lt;')
        .replace(/>/g, '&gt;')
        .replace(/"/g, '&quot;')
        .replace(/'/g, '&#039;');
    }
  </script>
</body>
</html>
"""


@app.get("/", response_class=HTMLResponse)
def serve_storefront():
    initial_products = json.dumps(
        get_products(),
        separators=(",", ":"),
    ).replace("<", "\\u003c")
    return HTMLResponse(content=HTML_TEMPLATE.replace("__INITIAL_PRODUCTS__", initial_products))