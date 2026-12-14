import os
import io
import hmac
import base64
import hashlib
import time
import html
import asyncio
import threading
import uuid
import json
from urllib.parse import parse_qs
import certifi
import pymongo
import dns.resolver
import requests
from datetime import datetime, timezone, timedelta
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import (
    ApplicationBuilder, CommandHandler, CallbackQueryHandler, MessageHandler, ContextTypes, filters
)

# ----------------- SERVER KEEP-ALIVE & WEBHOOK -----------------
BOT_APP = None
BOT_LOOP = None


class SimpleHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"Bot is active and running!")

    def do_POST(self):
        if self.path.split("?", 1)[0] != "/webhook/upi":
            self.send_response(404)
            self.end_headers()
            return
        if BOT_APP is None or BOT_LOOP is None or not BOT_LOOP.is_running():
            self.send_response(503)
            self.end_headers()
            self.wfile.write(b"Bot is not ready")
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if length <= 0 or length > 1024 * 1024:
                self.send_response(413)
                self.end_headers()
                return
            raw_body = self.rfile.read(length)
            timestamp = self.headers.get("X-Timestamp") or self.headers.get("X-Webhook-Timestamp")
            signature = self.headers.get("X-Signature") or self.headers.get("X-Webhook-Signature")
            future = asyncio.run_coroutine_threadsafe(
                handle_verified_webhook_event(BOT_APP, raw_body, timestamp, signature),
                BOT_LOOP
            )
            ok, reason = future.result(timeout=10)
            self.send_response(200 if ok else 401)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.end_headers()
            self.wfile.write(b"OK" if ok else str(reason).encode("utf-8")[:300])
        except Exception as exc:
            self.send_response(400)
            self.end_headers()
            self.wfile.write(str(exc).encode("utf-8")[:300])

    def log_message(self, format, *args):
        return


def run_web_server():
    port = int(os.environ.get("PORT", 10000))
    server = ThreadingHTTPServer(("0.0.0.0", port), SimpleHandler)
    server.serve_forever()


threading.Thread(target=run_web_server, daemon=True).start()

# DNS Fix
try:
    dns.resolver.default_resolver = dns.resolver.Resolver(configure=False)
    dns.resolver.default_resolver.nameservers = ["8.8.8.8", "8.8.4.4"]
except Exception:
    pass

# ----------------- CONFIGURATION -----------------
TOKEN = (os.environ.get("BOT_TOKEN") or "9204754797:AAElb-r23G33eX4RTr5WJL5uWGhD2LaeDFM").strip()
BOT_USERNAME = (os.environ.get("BOT_USERNAME") or "").strip().lstrip("@")
MINI_APP_URL = (os.environ.get("MINI_APP_URL") or "").strip()

MONGO_URI = (os.environ.get("MONGO_URI") or "mongodb+srv://n2665099_db_user:sagar_sagr@cluster0.2h1q2w8.mongodb.net/?appName=Cluster0&tlsAllowInvalidCertificates=true").strip()
ADMIN_ID = int(os.environ.get("ADMIN_ID") or "2065836523")

UPI_GATEWAY_URL = (os.environ.get("UPI_GATEWAY_URL") or "https://sukiuspanelshop.vipsite.in/v1").strip()
PAY_API_KEY = (os.environ.get("PAY_API_KEY") or "").strip()
UPI_WEBHOOK_SECRET = (os.environ.get("UPI_WEBHOOK_SECRET") or "").strip()

UPI_EXPIRY_MINUTES = 5
UPI_MIN_AMOUNT = 1.0
UPI_MAX_AMOUNT = 50000.0
DEFAULT_ITEM_PRICE = None

IST = timezone(timedelta(hours=5, minutes=30))
DELETE_TIME_SECONDS = 86400
CLEANUP_AGE_SECONDS = 3 * 86400

WARNING_TEXT = (
    "⚠️ <b>WARNING</b> ⚠️\n\n"
    "Before downloading the file(s), please forward them to "
    "<b>Saved Messages</b> or another chat. Here they will be auto-deleted in "
    "<b>24 hours</b>."
)

# ----------------- DATABASE SETUP -----------------
mongo_client = pymongo.MongoClient(
    MONGO_URI,
    tls=True,
    tlsCAFile=certifi.where(),
    tlsAllowInvalidCertificates=True,
    serverSelectionTimeoutMS=5000
)
db = mongo_client["FileBotDB"]
files_col = db["files"]
batch_col = db["batches"]
users_col = db["users"]
paid_access_col = db["paid_access"]
upi_orders_col = db["upi_gateway_orders"]


def ensure_indexes():
    try:
        upi_orders_col.create_index("gateway_order_id", unique=True, sparse=True)
        upi_orders_col.create_index([("user_id", 1), ("status", 1)])
        upi_orders_col.create_index([("created_at", -1)])
    except Exception as e:
        print(f"DB Init Warning: {e}")


ensure_indexes()

admin_states = {}
batch_sessions = {}


def is_admin(user_id: int) -> bool:
    return ADMIN_ID != 0 and int(user_id) == int(ADMIN_ID)


def fmt_ist(ts: float | None = None) -> str:
    dt = datetime.fromtimestamp(ts or time.time(), tz=IST)
    return dt.strftime("%d %b %Y, %I:%M %p IST")


def fmt_money(val) -> str:
    try:
        return f"₹{float(val):.2f}"
    except Exception:
        return "₹0.00"


def clean_label(raw_text: str, fallback: str, max_len: int = 45) -> str:
    txt = (raw_text or "").replace("\n", " ").replace("**", "").replace("`", "").strip()
    if not txt or txt.startswith(("http://", "https://", "t.me/")):
        txt = fallback
    return txt[:max_len]


def format_user_tag(user) -> str:
    if not user:
        return "Unknown User"
    name = (user.full_name or "").strip()
    if user.username and name:
        return f"{name} (@{user.username})"
    if user.username:
        return f"@{user.username}"
    return name if name else f"User {user.id}"


def item_exists(item_id: str):
    fdoc = files_col.find_one({"_id": item_id})
    if fdoc:
        return "single", fdoc
    bdoc = batch_col.find_one({"_id": item_id})
    if bdoc:
        return "batch", bdoc
    return None, None


def get_item_title_and_price(item_id: str, item_type: str):
    title = item_id
    price = None
    if item_type == "single":
        doc = files_col.find_one({"_id": item_id})
        if doc:
            title = clean_label(doc.get("title") or doc.get("caption") or doc.get("text") or "", f"File ({item_id})", 45)
            price = doc.get("price")
    elif item_type == "batch":
        bdoc = batch_col.find_one({"_id": item_id})
        if bdoc:
            title = clean_label(bdoc.get("title") or "", f"Batch ({item_id})", 45)
            price = bdoc.get("price")

    if price is None or price == "":
        price = DEFAULT_ITEM_PRICE
    else:
        try:
            price = float(price)
        except Exception:
            price = None
    return title, price


def has_paid_access(user_id: int, item_id: str) -> bool:
    doc = paid_access_col.find_one({"user_id": int(user_id), "item_id": str(item_id)})
    return bool(doc and doc.get("granted") is not False)


def grant_paid_access(user_id: int, item_id: str, item_type: str):
    paid_access_col.update_one(
        {"user_id": int(user_id), "item_id": str(item_id)},
        {
            "$set": {
                "user_id": int(user_id),
                "item_id": str(item_id),
                "item_type": item_type,
                "paid_at": time.time(),
                "granted": True,
            }
        },
        upsert=True
    )


# ----------------- AUTOMATIC UPI GATEWAY HELPERS -----------------
def _api_headers() -> dict:
    return {
        "Authorization": f"Bearer {PAY_API_KEY}",
        "Content-Type": "application/json",
        "Accept": "application/json",
    }


def _http_gateway_request(method: str, path: str, json_payload: dict | None = None):
    base_clean = UPI_GATEWAY_URL.rstrip("/")
    if not base_clean or not PAY_API_KEY:
        return None, {"code": "not_configured", "message": "UPI gateway URL or API key is not set."}
    url = f"{base_clean}{path}"
    try:
        resp = requests.request(
            method=method.upper(),
            url=url,
            headers=_api_headers(),
            json=json_payload,
            timeout=(3, 5)
        )
        data = resp.json() if resp.content else {}
        if not isinstance(data, dict):
            return None, {"code": "invalid_response", "message": "Invalid gateway response."}

        if isinstance(data.get("data"), dict):
            outer = dict(data)
            nested = dict(data["data"])
            for k, v in outer.items():
                if k not in ("data", "status") and k not in nested:
                    nested[k] = v
            data = nested

        if resp.status_code >= 400 or data.get("error"):
            err_obj = data.get("error")
            if isinstance(err_obj, dict):
                return None, {
                    "code": err_obj.get("code") or f"http_{resp.status_code}",
                    "message": err_obj.get("message") or "Gateway error"
                }
            return None, {"code": f"http_{resp.status_code}", "message": str(err_obj or "Gateway error")}
        return data, None
    except Exception as e:
        return None, {"code": "network_error", "message": str(e)}


def _gateway_payment_status(payload: dict) -> str:
    if not isinstance(payload, dict):
        return ""
    candidates = [payload.get("payment_status"), payload.get("order_status"), payload.get("status")]
    for parent_key in ("payment", "order", "transaction"):
        parent = payload.get(parent_key)
        if isinstance(parent, dict):
            candidates.extend([parent.get("payment_status"), parent.get("status")])
    for val in candidates:
        if val is not None and str(val).strip():
            return str(val).strip().lower()
    return ""


def _gateway_amount_matches(payload: dict, expected: float) -> bool:
    if not isinstance(payload, dict):
        return True
    raw = payload.get("amount")
    if raw is None:
        raw = payload.get("final_amount")
    if raw is None and isinstance(payload.get("payment"), dict):
        raw = payload["payment"].get("amount")
    if raw is None:
        return True
    try:
        return abs(float(raw) - float(expected)) <= 0.01
    except (TypeError, ValueError):
        return False


async def gw_create_order(amount: float, order_id: str, expires_in: int, user_id: int, item_id: str):
    payload = {
        "amount": amount,
        "order_id": order_id,
        "expires_in": expires_in,
        "metadata": {"user_id": int(user_id), "item_id": item_id},
    }
    return await asyncio.to_thread(_http_gateway_request, "POST", "/orders", payload)


async def gw_get_order(order_ref: str):
    return await asyncio.to_thread(_http_gateway_request, "GET", f"/orders/{order_ref}", None)


async def gw_cancel_order(order_ref: str):
    return await asyncio.to_thread(_http_gateway_request, "POST", f"/orders/{order_ref}/cancel", None)


def verify_webhook_signature(raw_body: bytes, timestamp_header: str | None, signature_header: str | None) -> tuple[bool, str]:
    if not UPI_WEBHOOK_SECRET:
        return False, "Webhook secret not set"
    if not timestamp_header or not signature_header:
        return False, "Missing signature headers"
    try:
        ts_num = float(timestamp_header.strip())
    except ValueError:
        return False, "Invalid timestamp"
    if abs(time.time() - ts_num) > 300:
        return False, "Timestamp expired"
    signed_payload = f"{timestamp_header.strip()}.".encode("utf-8") + raw_body
    expected_hex = hmac.new(UPI_WEBHOOK_SECRET.encode("utf-8"), signed_payload, hashlib.sha256).hexdigest()
    provided_hex = signature_header.strip().lower().removeprefix("sha256=")
    if not hmac.compare_digest(expected_hex, provided_hex):
        return False, "Invalid signature"
    return True, "OK"


def _extract_qr_photo_from_gw(gw_data: dict):
    if not isinstance(gw_data, dict):
        return None

    for key in ("qr_png_url", "qr_url", "qr_image_url", "image_url"):
        qr_url = (gw_data.get(key) or "").strip()
        if qr_url.startswith(("http://", "https://")):
            try:
                r = requests.get(qr_url, timeout=(3, 5))
                if r.status_code == 200 and r.content:
                    buf = io.BytesIO(r.content)
                    buf.name = "upi_qr.png"
                    buf.seek(0)
                    return buf
            except Exception:
                pass

    for key in ("qr_base64", "qr_image", "qr_code"):
        raw_val = (gw_data.get(key) or "").strip()
        if not raw_val:
            continue
        b64 = raw_val.split("base64,", 1)[1].strip() if "base64," in raw_val else raw_val
        try:
            raw_bytes = base64.b64decode(b64, validate=False)
            if len(raw_bytes) > 100:
                buf = io.BytesIO(raw_bytes)
                buf.name = "upi_qr.png"
                buf.seek(0)
                return buf
        except Exception:
            pass

    upi_uri = (
        gw_data.get("upi_intent")
        or gw_data.get("upi_uri")
        or gw_data.get("intent_url")
        or gw_data.get("upi_link")
        or ""
    ).strip()
    if upi_uri:
        try:
            import qrcode
            img = qrcode.make(upi_uri)
            buf = io.BytesIO()
            img.save(buf, format="PNG")
            buf.name = "upi_qr.png"
            buf.seek(0)
            return buf
        except Exception:
            pass
    return None


def _mark_upi_order_paid_once_sync(order_doc_id: str, gateway_order_id: str, utr: str = ""):
    updated = upi_orders_col.find_one_and_update(
        {"_id": order_doc_id, "status": {"$ne": "paid"}},
        {
            "$set": {
                "status": "paid",
                "gateway_order_id": gateway_order_id,
                "utr": utr,
                "paid_at": time.time(),
            }
        },
        return_document=pymongo.ReturnDocument.AFTER
    )
    return updated is not None


async def start_auto_upi_payment(
    context: ContextTypes.DEFAULT_TYPE,
    user,
    item_id: str,
    item_type: str,
    title: str,
    price_val: float,
    send_response_fn,
):
    uid = user.id
    if float(price_val) < UPI_MIN_AMOUNT or float(price_val) > UPI_MAX_AMOUNT:
        await send_response_fn(
            f"⚠️ Amount <code>{fmt_money(price_val)}</code> allowed limit se bahar hai."
        )
        return

    now = time.time()
    open_orders = await asyncio.to_thread(
        lambda: list(upi_orders_col.find({"user_id": uid, "status": "pending"}))
    )
    if len(open_orders) >= 3:
        await send_response_fn("⚠️ Aapke 3 pending orders pehle se open hain. Pehle unhe complete ya cancel karein.")
        return

    exp_sec = max(120, min(3600, int(UPI_EXPIRY_MINUTES) * 60))
    local_order_id = f"UPI-{item_id}-{uid}-{uuid.uuid4().hex[:6].upper()}"[:64]

    gw_data, err = await gw_create_order(float(price_val), local_order_id, exp_sec, uid, item_id)
    if err:
        await send_response_fn(
            f"❌ Automatic UPI QR generate nahi ho saka: <code>{html.escape(str(err.get('message', 'Error')))}</code>"
        )
        return

    gw_id = str(gw_data.get("id") or gw_data.get("order_id") or local_order_id)
    exact_amt = float(gw_data.get("amount") or gw_data.get("final_amount") or price_val)
    expires_at_str = gw_data.get("expires_at") or fmt_ist(now + exp_sec)
    pay_url_str = (gw_data.get("payment_url") or gw_data.get("pay_url") or gw_data.get("upi_intent") or "").strip()

    order_doc = {
        "_id": local_order_id,
        "local_order_id": local_order_id,
        "gateway_order_id": gw_id,
        "user_id": uid,
        "user_tag": format_user_tag(user),
        "item_id": item_id,
        "item_type": item_type,
        "item_title": title,
        "exact_amount": exact_amt,
        "status": "pending",
        "utr": "",
        "qr_msg_id": None,
        "expires_at": str(expires_at_str),
        "created_at": now,
        "paid_at": None,
    }
    await asyncio.to_thread(upi_orders_col.insert_one, order_doc)

    caption = (
        f"💳 <b>Automatic UPI Payment</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━━━\n"
        f"<b>Item:</b> {html.escape(title)}\n"
        f"<b>Exact Amount:</b> <code>{fmt_money(exact_amt)}</code>\n"
        f"<b>Expires:</b> {html.escape(str(expires_at_str))}\n"
        f"━━━━━━━━━━━━━━━━━━━━━━\n"
        f"QR scan karke exact amount pay karein. Payment verify hote hi file automatically mil jayegi."
    )

    kb_rows = [
        [
            InlineKeyboardButton("🔄 Check Payment", callback_data=f"upi_chk:{local_order_id}"),
            InlineKeyboardButton("❌ Cancel", callback_data=f"upi_can:{local_order_id}"),
        ]
    ]
    if pay_url_str.startswith(("http://", "https://")):
        kb_rows.insert(0, [InlineKeyboardButton("💳 Open UPI Link", url=pay_url_str)])
    kb = InlineKeyboardMarkup(kb_rows)

    qr_photo = await asyncio.to_thread(_extract_qr_photo_from_gw, gw_data)
    sent_msg = None
    if qr_photo:
        try:
            sent_msg = await context.bot.send_photo(
                chat_id=uid,
                photo=qr_photo,
                caption=caption,
                reply_markup=kb,
                parse_mode="HTML"
            )
        except Exception as e:
            print(f"QR photo send error: {e}")

    if not sent_msg:
        sent_msg = await context.bot.send_message(
            chat_id=uid,
            text=caption,
            reply_markup=kb,
            parse_mode="HTML"
        )

    if sent_msg:
        await asyncio.to_thread(
            lambda: upi_orders_col.update_one({"_id": local_order_id}, {"$set": {"qr_msg_id": sent_msg.message_id}})
        )


async def finalize_upi_order_paid(context: ContextTypes.DEFAULT_TYPE, order: dict, gw_payload: dict | None = None):
    local_id = order["_id"]
    gw_id = (gw_payload or {}).get("id") or order.get("gateway_order_id") or local_id
    uid = int(order["user_id"])
    item_id = order["item_id"]
    item_type = order["item_type"]
    item_title = order.get("item_title") or item_id
    paid_amt = float(
        (gw_payload or {}).get("amount")
        or (gw_payload or {}).get("final_amount")
        or order.get("exact_amount")
        or 0.0
    )
    utr = (
        (gw_payload or {}).get("utr")
        or (gw_payload or {}).get("txn_id")
        or (gw_payload or {}).get("upi_txn_id")
        or order.get("utr")
        or "Auto-Verified"
    )

    first_time = await asyncio.to_thread(_mark_upi_order_paid_once_sync, local_id, gw_id, str(utr))
    if not first_time:
        return

    await asyncio.to_thread(grant_paid_access, uid, item_id, item_type)

    qr_msg_id = order.get("qr_msg_id")
    if qr_msg_id:
        try:
            await context.bot.delete_message(chat_id=uid, message_id=int(qr_msg_id))
        except Exception:
            pass

    try:
        await context.bot.send_message(
            chat_id=uid,
            text=(
                f"✅ <b>Payment Verified!</b>\n"
                f"<b>Item:</b> {html.escape(item_title)}\n"
                f"<b>Amount:</b> <code>{fmt_money(paid_amt)}</code>\n"
                f"<b>UTR:</b> <code>{html.escape(str(utr))}</code>\n\n"
                f"📥 Aapki file bheji ja rahi hai..."
            ),
            parse_mode="HTML"
        )
    except Exception:
        pass

    await send_requested_item_direct(context, uid, item_id, item_type)


async def finalize_upi_order_expired(context: ContextTypes.DEFAULT_TYPE, order: dict):
    local_id = order["_id"]
    uid = int(order["user_id"])
    item_id = order.get("item_id", "")
    await asyncio.to_thread(
        lambda: upi_orders_col.update_one({"_id": local_id, "status": "pending"}, {"$set": {"status": "expired"}})
    )
    exp_text = (
        f"⌛ <b>Payment Time Expired</b>\n"
        f"<b>Item:</b> {html.escape(order.get('item_title') or item_id)}\n"
        f"Naya QR generate karne ke liye niche button dabayein."
    )
    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton("🔄 New Payment QR", callback_data=f"upi_new_pay:{item_id}")]
    ])
    qr_msg_id = order.get("qr_msg_id")
    if qr_msg_id:
        try:
            await context.bot.edit_message_caption(
                chat_id=uid,
                message_id=int(qr_msg_id),
                caption=exp_text,
                reply_markup=kb,
                parse_mode="HTML"
            )
            return
        except Exception:
            pass
    try:
        await context.bot.send_message(chat_id=uid, text=exp_text, reply_markup=kb, parse_mode="HTML")
    except Exception:
        pass


async def poll_open_upi_orders(context: ContextTypes.DEFAULT_TYPE):
    open_orders = await asyncio.to_thread(
        lambda: list(upi_orders_col.find({"status": "pending"}).sort("created_at", 1).limit(15))
    )
    semaphore = asyncio.Semaphore(4)

    async def check_one(order):
        async with semaphore:
            ref_id = order.get("gateway_order_id") or order["_id"]
            data, err = await gw_get_order(ref_id)
            if err:
                return
            st = _gateway_payment_status(data)
            if st in ("paid", "completed", "success", "verified", "captured"):
                expected = float(order.get("exact_amount") or 0)
                if _gateway_amount_matches(data, expected):
                    await finalize_upi_order_paid(context, order, data)
            elif st in ("expired", "timeout"):
                await finalize_upi_order_expired(context, order)
            elif st in ("cancelled", "canceled", "failed"):
                await asyncio.to_thread(
                    lambda: upi_orders_col.update_one(
                        {"_id": order["_id"], "status": "pending"},
                        {"$set": {"status": "cancelled"}}
                    )
                )

    if open_orders:
        await asyncio.gather(*(check_one(order) for order in open_orders), return_exceptions=True)


async def handle_verified_webhook_event(context: ContextTypes.DEFAULT_TYPE, raw_body: bytes, timestamp_hdr: str | None, sig_hdr: str | None):
    ok, reason = verify_webhook_signature(raw_body, timestamp_hdr, sig_hdr)
    if not ok:
        return False, reason
    payload = json.loads(raw_body.decode("utf-8"))
    event = (payload.get("event") or "").strip()
    order_ref = payload.get("order_id") or payload.get("id")
    if event == "payment.verified" and order_ref:
        order = await asyncio.to_thread(
            lambda: upi_orders_col.find_one({"$or": [{"_id": order_ref}, {"gateway_order_id": payload.get("id") or order_ref}]})
        )
        if order:
            await finalize_upi_order_paid(context, order, payload)
    elif event == "order.expired" and order_ref:
        order = await asyncio.to_thread(
            lambda: upi_orders_col.find_one({"$or": [{"_id": order_ref}, {"gateway_order_id": payload.get("id") or order_ref}]})
        )
        if order and order.get("status") == "pending":
            await finalize_upi_order_expired(context, order)
    return True, "OK"


# ----------------- FILE DELIVERY -----------------
async def delete_message_after_delay(context: ContextTypes.DEFAULT_TYPE, chat_id: int, message_id: int, delay: int):
    await asyncio.sleep(delay)
    try:
        await context.bot.delete_message(chat_id=chat_id, message_id=message_id)
    except Exception:
        pass


async def cleanup_old_records(context: ContextTypes.DEFAULT_TYPE):
    cutoff = time.time() - CLEANUP_AGE_SECONDS
    try:
        upi_orders_col.delete_many({"status": {"$in": ["expired", "cancelled"]}, "created_at": {"$lt": cutoff}})
    except Exception as e:
        print(f"Cleanup Error: {e}")


async def _send_single_file_doc(context, user_id: int, doc: dict) -> bool:
    itype = (doc.get("item_type") or "").lower()
    orig_cap = doc.get("caption") or None
    file_id = doc.get("file_id")

    if itype == "text":
        txt_val = doc.get("text") or ""
        if not txt_val:
            return False
        sent_msg = await context.bot.send_message(chat_id=user_id, text=txt_val)
    elif itype == "photo":
        if not file_id:
            return False
        sent_msg = await context.bot.send_photo(chat_id=user_id, photo=file_id, caption=orig_cap)
    elif itype == "video":
        if not file_id:
            return False
        sent_msg = await context.bot.send_video(chat_id=user_id, video=file_id, caption=orig_cap)
    else:
        if not file_id:
            return False
        sent_msg = await context.bot.send_document(chat_id=user_id, document=file_id, caption=orig_cap)

    if sent_msg:
        asyncio.create_task(delete_message_after_delay(context, user_id, sent_msg.message_id, DELETE_TIME_SECONDS))
    return True


async def send_requested_item_direct(context, user_id: int, item_id: str, item_type: str):
    exists_type, _ = await asyncio.to_thread(item_exists, item_id)
    if not exists_type:
        try:
            await context.bot.send_message(chat_id=user_id, text="⚠️ Yeh file ya batch ab available nahi hai.")
        except Exception:
            pass
        return

    warn_msg = await context.bot.send_message(chat_id=user_id, text=WARNING_TEXT, parse_mode="HTML")
    if warn_msg:
        asyncio.create_task(delete_message_after_delay(context, user_id, warn_msg.message_id, DELETE_TIME_SECONDS))

    if item_type == "single":
        doc = await asyncio.to_thread(files_col.find_one, {"_id": item_id})
        if doc:
            await _send_single_file_doc(context, user_id, doc)
    elif item_type == "batch":
        batch_doc = await asyncio.to_thread(batch_col.find_one, {"_id": item_id})
        if batch_doc:
            file_ids = batch_doc.get("files", [])
            docs = await asyncio.to_thread(lambda: list(files_col.find({"_id": {"$in": file_ids}})))
            docs_by_id = {doc["_id"]: doc for doc in docs}
            for f_id in file_ids:
                doc = docs_by_id.get(f_id)
                if doc:
                    await _send_single_file_doc(context, user_id, doc)
                    await asyncio.sleep(0.08)


# ----------------- COMMANDS: /start, /help, /genlink, /batch -----------------
async def start_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    if not user:
        return
    uid = user.id

    try:
        await asyncio.to_thread(
            users_col.update_one,
            {"_id": uid},
            {"$set": {"username": (user.username or "").lower(), "full_name": user.full_name or ""}},
            upsert=True
        )
    except Exception:
        pass

    async def send_msg(text_str, reply_markup=None):
        await context.bot.send_message(chat_id=uid, text=text_str, reply_markup=reply_markup, parse_mode="HTML")

    args = context.args if context.args else []
    if args and args[0] not in ("NO_PARAM", "None"):
        base_id = args[0].split("_")[0]
        item_type, _ = await asyncio.to_thread(item_exists, base_id)
        if item_type:
            title, price = await asyncio.to_thread(get_item_title_and_price, base_id, item_type)
            already_paid = await asyncio.to_thread(has_paid_access, uid, base_id)

            if already_paid or price is None or float(price) <= 0:
                await send_requested_item_direct(context, uid, base_id, item_type)
                return

            await start_auto_upi_payment(context, user, base_id, item_type, title, float(price), send_msg)
            return

    await send_msg("👋 <b>Welcome!</b> Apni file ya batch link open karein ya /help dekhein.")


async def help_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.message:
        return
    text = (
        "📌 <b>Available Commands:</b>\n"
        "• /start - Start bot ya file/payment link open karein\n"
        "• /help - Commands ki list dekhein\n"
        "• /genlink - Single file/message ka link banayein\n"
        "• /batch - Multiple files ka batch link banayein"
    )
    await update.message.reply_text(text, parse_mode="HTML")


async def genlink_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.message or not is_admin(update.effective_user.id):
        return
    msg = update.message.reply_to_message
    bot_user = BOT_USERNAME or (await context.bot.get_me()).username

    if msg:
        unique_id = str(uuid.uuid4())[:8]
        item_type, file_id = "text", None
        if msg.document:
            item_type, file_id = "document", msg.document.file_id
        elif msg.video:
            item_type, file_id = "video", msg.video.file_id
        elif msg.photo:
            item_type, file_id = "photo", msg.photo[-1].file_id
        elif msg.text:
            item_type = "text"

        title = clean_label(msg.caption or msg.text or (msg.document.file_name if msg.document else "") or "", unique_id, 50)
        await asyncio.to_thread(
            files_col.insert_one,
            {
                "_id": unique_id,
                "title": title,
                "price": None,
                "item_type": item_type,
                "file_id": file_id,
                "caption": msg.caption or "",
                "text": msg.text or "",
            }
        )
        await update.message.reply_text(
            f"✅ <b>Link Created:</b> {html.escape(title)}\n<code>https://t.me/{bot_user}?start={unique_id}</code>",
            parse_mode="HTML"
        )
        return

    batch_sessions.pop(update.effective_user.id, None)
    admin_states[update.effective_user.id] = "WAITING_FOR_SINGLE_FILE"
    await update.message.reply_text("📥 File, photo, video ya text bhejein...")


async def batch_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.message or not is_admin(update.effective_user.id):
        return
    uid = update.effective_user.id
    bot_user = BOT_USERNAME or (await context.bot.get_me()).username

    if uid in batch_sessions:
        items = batch_sessions.pop(uid)
        if not items:
            await update.message.reply_text("❌ Batch cancelled.")
            return
        batch_id = str(uuid.uuid4())[:8]
        await asyncio.to_thread(
            batch_col.insert_one,
            {"_id": batch_id, "title": f"Batch ({len(items)} items)", "price": None, "files": items}
        )
        await update.message.reply_text(
            f"🎉 <b>Batch Created ({len(items)} items):</b>\n<code>https://t.me/{bot_user}?start={batch_id}</code>",
            parse_mode="HTML"
        )
    else:
        admin_states.pop(uid, None)
        batch_sessions[uid] = []
        await update.message.reply_text("📦 <b>Batch Started!</b> Files bhejein aur finish karne ke liye dobara /batch likhein.", parse_mode="HTML")


# ----------------- CALLBACKS & FILE COLLECTOR -----------------
async def callback_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if not query or not query.data:
        return
    try:
        await query.answer(cache_time=0)
    except Exception:
        pass

    data = query.data
    uid = query.from_user.id

    if data.startswith("upi_new_pay:"):
        item_id = data.split(":", 1)[1].strip()
        itype, _ = await asyncio.to_thread(item_exists, item_id)
        if not itype:
            await context.bot.send_message(chat_id=uid, text="⚠️ Item not found.")
            return
        title, price = await asyncio.to_thread(get_item_title_and_price, item_id, itype)
        if price is None or float(price) <= 0:
            await context.bot.send_message(chat_id=uid, text="⚠️ Price not set.")
            return
        async def _send_fn(t, rm=None):
            await context.bot.send_message(chat_id=uid, text=t, reply_markup=rm, parse_mode="HTML")
        await start_auto_upi_payment(context, query.from_user, item_id, itype, title, float(price), _send_fn)
        return

    if data.startswith("upi_chk:"):
        local_id = data.split(":", 1)[1].strip()
        order = await asyncio.to_thread(lambda: upi_orders_col.find_one({"_id": local_id}))
        if not order or int(order.get("user_id", 0)) != int(uid):
            return
        if order.get("status") == "paid":
            await context.bot.send_message(chat_id=uid, text="✅ Payment already verified.")
            return
        if order.get("status") == "expired":
            await finalize_upi_order_expired(context, order)
            return

        ref_id = order.get("gateway_order_id") or local_id
        gw_data, err = await gw_get_order(ref_id)
        if err:
            await context.bot.send_message(chat_id=uid, text="⏳ Payment abhi pending hai.")
            return
        st = _gateway_payment_status(gw_data)
        if st in ("paid", "completed", "success", "verified", "captured"):
            if _gateway_amount_matches(gw_data, float(order.get("exact_amount") or 0)):
                await finalize_upi_order_paid(context, order, gw_data)
        elif st in ("expired", "timeout"):
            await finalize_upi_order_expired(context, order)
        else:
            await context.bot.send_message(chat_id=uid, text="⏳ Payment abhi receive nahi hui hai.")
        return

    if data.startswith("upi_can:"):
        local_id = data.split(":", 1)[1].strip()
        order = await asyncio.to_thread(lambda: upi_orders_col.find_one({"_id": local_id}))
        if not order or int(order.get("user_id", 0)) != int(uid):
            return
        if order.get("status") == "pending":
            ref_id = order.get("gateway_order_id") or local_id
            await gw_cancel_order(ref_id)
            await asyncio.to_thread(
                lambda: upi_orders_col.update_one({"_id": local_id}, {"$set": {"status": "cancelled"}})
            )
            try:
                await query.message.edit_text("❌ Payment order cancel kar diya gaya hai.")
            except Exception:
                await context.bot.send_message(chat_id=uid, text="❌ Payment order cancel kar diya gaya hai.")


async def handle_messages(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.message
    if not msg or not msg.from_user:
        return
    uid = msg.from_user.id
    if not is_admin(uid):
        return

    item_type, file_id = "text", None
    if msg.document:
        item_type, file_id = "document", msg.document.file_id
    elif msg.video:
        item_type, file_id = "video", msg.video.file_id
    elif msg.photo:
        item_type, file_id = "photo", msg.photo[-1].file_id
    elif msg.text:
        item_type = "text"

    if admin_states.get(uid) == "WAITING_FOR_SINGLE_FILE":
        unique_id = str(uuid.uuid4())[:8]
        title = clean_label(msg.caption or msg.text or (msg.document.file_name if msg.document else "") or "", unique_id, 50)
        await asyncio.to_thread(
            files_col.insert_one,
            {
                "_id": unique_id,
                "title": title,
                "price": None,
                "item_type": item_type,
                "file_id": file_id,
                "caption": msg.caption or "",
                "text": msg.text or "",
            }
        )
        admin_states.pop(uid, None)
        bot_user = BOT_USERNAME or (await context.bot.get_me()).username
        await msg.reply_text(
            f"✅ <b>Link Created:</b> {html.escape(title)}\n<code>https://t.me/{bot_user}?start={unique_id}</code>",
            parse_mode="HTML"
        )
        return

    if uid in batch_sessions:
        unique_id = str(uuid.uuid4())[:8]
        title = clean_label(msg.caption or msg.text or (msg.document.file_name if msg.document else "") or "", unique_id, 50)
        await asyncio.to_thread(
            files_col.insert_one,
            {
                "_id": unique_id,
                "title": title,
                "price": None,
                "item_type": item_type,
                "file_id": file_id,
                "caption": msg.caption or "",
                "text": msg.text or "",
            }
        )
        batch_sessions[uid].append(unique_id)
        await msg.reply_text(f"➕ Item #{len(batch_sessions[uid])} added to batch.")


# ----------------- MAIN -----------------
def main():
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)

    async def maintenance_loop(application):
        last_cleanup = 0.0
        while True:
            try:
                await poll_open_upi_orders(application)
                if time.time() - last_cleanup >= 43200:
                    await cleanup_old_records(application)
                    last_cleanup = time.time()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                print(f"Maintenance loop error: {exc}")
            await asyncio.sleep(8)

    async def post_init(application):
        global BOT_APP, BOT_LOOP
        BOT_APP = application
        BOT_LOOP = asyncio.get_running_loop()
        application.bot_data["maintenance_task"] = application.create_task(
            maintenance_loop(application), name="auto-upi-poll-loop"
        )

    async def post_shutdown(application):
        global BOT_APP, BOT_LOOP
        BOT_APP = None
        BOT_LOOP = None
        task = application.bot_data.get("maintenance_task")
        if task:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

    app = (
        ApplicationBuilder()
        .token(TOKEN)
        .concurrent_updates(8)
        .post_init(post_init)
        .post_shutdown(post_shutdown)
        .build()
    )

    app.add_handler(CommandHandler("start", start_cmd))
    app.add_handler(CommandHandler("help", help_cmd))
    app.add_handler(CommandHandler("genlink", genlink_cmd))
    app.add_handler(CommandHandler("batch", batch_cmd))
    app.add_handler(CallbackQueryHandler(callback_handler))
    app.add_handler(MessageHandler(filters.ALL & (~filters.COMMAND), handle_messages))

    print("Bot started.")
    app.run_polling(drop_pending_updates=True)


if __name__ == "__main__":
    main()
