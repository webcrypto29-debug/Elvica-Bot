import os
import io
import hmac
import hashlib
import re
import time
import html
import asyncio
import threading
import uuid
import json
import certifi
import pymongo
import dns.resolver
import qrcode
import requests
from datetime import timezone, timedelta
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup, BotCommand
from telegram.error import RetryAfter, TimedOut, Conflict
from telegram.ext import (
    ApplicationBuilder, CommandHandler, CallbackQueryHandler, MessageHandler, ContextTypes, filters
)

# ----------------- SERVER KEEP-ALIVE & WEBHOOK -----------------
BOT_APP = None
BOT_LOOP = None
SERVER_STARTED_AT = time.time()


class SimpleHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        path = self.path.split("?", 1)[0]
        if path in ("/", "/health"):
            ready = BOT_APP is not None and BOT_LOOP is not None and BOT_LOOP.is_running()
            body = json.dumps({
                "status": "ok",
                "bot_ready": ready,
                "uptime_sec": int(time.time() - SERVER_STARTED_AT),
            }).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        self.send_response(404)
        self.end_headers()

    def do_POST(self):
        if self.path.split("?", 1)[0] != "/webhook/upi":
            self.send_response(404)
            self.end_headers()
            return
        if BOT_APP is None or BOT_LOOP is None or not BOT_LOOP.is_running():
            self.send_response(503)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.end_headers()
            self.wfile.write(b"Bot is starting up, please retry")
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
                BOT_LOOP,
            )
            ok, reason = future.result(timeout=10)
            self.send_response(200 if ok else 401)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.end_headers()
            self.wfile.write(b"OK" if ok else str(reason).encode("utf-8")[:300])
        except Exception as exc:
            self.send_response(400)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.end_headers()
            self.wfile.write(str(exc).encode("utf-8")[:300])

    def log_message(self, format, *args):
        return


def run_web_server():
    port = int(os.environ.get("PORT", 10000))
    while True:
        try:
            server = ThreadingHTTPServer(("0.0.0.0", port), SimpleHandler)
            server.serve_forever()
        except Exception as exc:
            print(f"HTTP server error, restarting socket: {exc}")
            time.sleep(2)


def _get_self_ping_url() -> str:
    url = (os.environ.get("SELF_PING_URL") or os.environ.get("RENDER_EXTERNAL_URL") or "").strip()
    if url:
        return url.rstrip("/") + "/health"
    port = int(os.environ.get("PORT", 10000))
    return f"http://127.0.0.1:{port}/health"


def run_keepalive_pinger():
    interval = int(os.environ.get("PING_INTERVAL_SEC", "240"))
    interval = max(60, min(interval, 600))
    time.sleep(10)
    while True:
        try:
            ping_url = _get_self_ping_url()
            requests.get(ping_url, timeout=8)
        except Exception:
            pass
        time.sleep(interval)


threading.Thread(target=run_web_server, daemon=True, name="web-server-thread").start()
threading.Thread(target=run_keepalive_pinger, daemon=True, name="keepalive-pinger-thread").start()

# DNS Fix
try:
    dns.resolver.default_resolver = dns.resolver.Resolver(configure=False)
    dns.resolver.default_resolver.nameservers = ["8.8.8.8", "8.8.4.4"]
except Exception:
    pass

# ----------------- CONFIGURATION -----------------
TOKEN = (os.environ.get("BOT_TOKEN") or "9204754797:AAElb-r23G33eX4RTr5WJL5uWGhD2LaeDFM").strip()
BOT_USERNAME = (os.environ.get("BOT_USERNAME") or "").strip().lstrip("@")
MONGO_URI = (
    os.environ.get("MONGO_URI")
    or "mongodb+srv://n2665099_db_user:sagar_sagr@cluster0.2h1q2w8.mongodb.net/?appName=Cluster0&tlsAllowInvalidCertificates=true"
).strip()
ADMIN_ID = int(os.environ.get("ADMIN_ID") or "2065836523")

UPI_ID = (os.environ.get("UPI_ID") or "8810588464@fam").strip()
PAYEE_NAME = (os.environ.get("PAYEE_NAME") or "Elvica Store").strip()

UPI_GATEWAY_URL = (os.environ.get("UPI_GATEWAY_URL") or "https://gateway.anujbots.in").strip()
PAY_API_KEY = (os.environ.get("PAY_API_KEY") or "FAM_f9a515fd8607f12041ae6482d57b3f1604893ffd427eaa63").strip()
UPI_WEBHOOK_SECRET = (os.environ.get("UPI_WEBHOOK_SECRET") or "").strip()

PAID_STATUSES = {"paid", "completed", "success", "succeeded", "verified", "captured", "approved", "true", "1"}

IST = timezone(timedelta(hours=5, minutes=30))

COMMANDS_HELP_TEXT = (
    "📌 <b>All Bot Commands:</b>\n"
    "• /start — Start bot ya file/batch link open karein\n"
    "• /help — Saari commands ki list dekhein\n"
    "• /genlink — Single file, photo, video ya text ka link banayein\n"
    "• /batch — Multiple files ka batch link banayein (start/finish ke liye /batch)\n"
    "• /setprice &lt;id&gt; &lt;amount&gt; — File ya batch ka price set karein (0 = free)\n"
    "• /unlock &lt;user_id&gt; &lt;id&gt; — Kisi user ko file ya batch ka access manually dein"
)

# ----------------- DATABASE SETUP -----------------
mongo_client = pymongo.MongoClient(
    MONGO_URI,
    tls=True,
    tlsCAFile=certifi.where(),
    tlsAllowInvalidCertificates=True,
    serverSelectionTimeoutMS=5000,
)
db = mongo_client["FileBotDB"]
files_col = db["files"]
batch_col = db["batches"]
users_col = db["users"]
paid_access_col = db["paid_access"]
payment_requests_col = db["payment_requests"]

admin_states = {}
batch_sessions = {}
awaiting_manual_proof = {}


def _resolve_bot(bot_or_ctx):
    if hasattr(bot_or_ctx, "bot"):
        return bot_or_ctx.bot
    return bot_or_ctx


def is_admin(user_id: int) -> bool:
    return ADMIN_ID != 0 and int(user_id) == int(ADMIN_ID)


def fmt_money(val) -> str:
    try:
        num = float(val)
        if num.is_integer():
            return f"₹{int(num)}"
        return f"₹{num:.2f}"
    except Exception:
        return "₹0"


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


def _extract_12_digit_utr(text: str) -> str | None:
    if not text:
        return None
    matches = re.findall(r"(?<!\d)\d{12}(?!\d)", text.strip())
    return matches[0] if matches else None


async def save_message_as_file_doc(msg) -> tuple[str, str]:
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

    title = clean_label(
        msg.caption or msg.text or (msg.document.file_name if msg.document else "") or "",
        unique_id,
        50,
    )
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
        },
    )
    return unique_id, title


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
            title = clean_label(
                doc.get("title") or doc.get("caption") or doc.get("text") or "",
                f"File ({item_id})",
                45,
            )
            price = doc.get("price")
    elif item_type == "batch":
        bdoc = batch_col.find_one({"_id": item_id})
        if bdoc:
            title = clean_label(bdoc.get("title") or "", f"Batch ({item_id})", 45)
            price = bdoc.get("price")

    if price is None or price == "":
        price = None
    else:
        try:
            price = float(price)
        except Exception:
            price = None
    return title, price


def set_item_price_sync(item_id: str, price_val: float | None):
    if files_col.find_one({"_id": item_id}):
        files_col.update_one({"_id": item_id}, {"$set": {"price": price_val}})
        return "single"
    if batch_col.find_one({"_id": item_id}):
        batch_col.update_one({"_id": item_id}, {"$set": {"price": price_val}})
        return "batch"
    return None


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
        upsert=True,
    )


def build_upi_qr_image(amount: float, note: str, order_ref: str = "") -> io.BytesIO:
    amt_str = f"{float(amount):.2f}"
    safe_payee = PAYEE_NAME.replace("&", " ")
    safe_note = clean_label(f"{note} {order_ref}".strip(), "File Payment", 35).replace("&", " ")
    upi_link = f"upi://pay?pa={UPI_ID}&pn={safe_payee}&am={amt_str}&cu=INR&tn={safe_note}"
    qr = qrcode.QRCode(version=1, box_size=8, border=3)
    qr.add_data(upi_link)
    qr.make(fit=True)
    img = qr.make_image(fill_color="black", back_color="white")
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    buf.name = "upi_qr.png"
    buf.seek(0)
    return buf


# ----------------- AUTO-VERIFY GATEWAY & WEBHOOK -----------------
def _api_headers() -> dict:
    return {
        "Authorization": f"Bearer {PAY_API_KEY}",
        "X-API-Key": PAY_API_KEY,
        "Content-Type": "application/json",
        "Accept": "application/json",
    }


def _extract_gateway_order_id(payload: dict, fallback_id: str) -> str:
    if not isinstance(payload, dict):
        return fallback_id
    for container in (payload, payload.get("data"), payload.get("order"), payload.get("payment")):
        if isinstance(container, dict):
            for key in ("id", "order_id", "txn_id", "transaction_id", "reference_id"):
                val = container.get(key)
                if val is not None and str(val).strip():
                    return str(val).strip()
    return fallback_id


def _http_gateway_request(method: str, path: str, json_payload: dict | None = None):
    base_clean = UPI_GATEWAY_URL.rstrip("/")
    if not base_clean or not PAY_API_KEY:
        return None, {"code": "not_configured", "message": "Gateway URL or API key not configured"}
    url = f"{base_clean}{path}"
    try:
        resp = requests.request(
            method=method.upper(),
            url=url,
            headers=_api_headers(),
            json=json_payload,
            timeout=(4, 8),
        )
        raw_text = resp.text or ""
        try:
            data = resp.json() if raw_text.strip() else {}
        except Exception:
            return None, {"code": "invalid_json", "message": raw_text[:200]}

        if not isinstance(data, dict):
            return None, {"code": "invalid_response", "message": "Response is not a JSON object"}

        if resp.status_code >= 400:
            return None, {"code": f"http_{resp.status_code}", "message": str(data.get("message") or data.get("error") or raw_text[:200])}

        return data, None
    except Exception as e:
        return None, {"code": "network_error", "message": str(e)}


def _is_gateway_paid(payload: dict) -> bool:
    if not isinstance(payload, dict):
        return False

    containers = [payload]
    for parent_key in ("data", "payment", "order", "transaction"):
        parent = payload.get(parent_key)
        if isinstance(parent, dict):
            containers.append(parent)
            nested_data = parent.get("data")
            if isinstance(nested_data, dict):
                containers.append(nested_data)

    for box in containers:
        for field in ("payment_status", "order_status", "status", "txn_status"):
            val = box.get(field)
            if val is not None and str(val).strip().lower() in PAID_STATUSES:
                return True
        for bool_field in ("paid", "is_paid", "verified", "is_verified", "success"):
            bval = box.get(bool_field)
            if bval is True or str(bval).strip().lower() in {"true", "1", "yes"}:
                return True
    return False


async def gw_create_order(amount: float, req_id: str, user_id: int, item_id: str):
    payload = {
        "amount": amount,
        "order_id": req_id,
        "metadata": {"user_id": int(user_id), "item_id": item_id},
    }
    return await asyncio.to_thread(_http_gateway_request, "POST", "/orders", payload)


async def gw_get_order(order_ref: str):
    data, err = await asyncio.to_thread(_http_gateway_request, "GET", f"/orders/{order_ref}", None)
    if err and err.get("code") == "http_404":
        return await asyncio.to_thread(_http_gateway_request, "GET", f"/order/{order_ref}", None)
    return data, err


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


def _mark_request_paid_once_sync(req_id: str, gw_id: str = ""):
    updated = payment_requests_col.find_one_and_update(
        {"_id": req_id, "status": {"$ne": "paid"}},
        {
            "$set": {
                "status": "paid",
                "gateway_order_id": gw_id or req_id,
                "paid_at": time.time(),
            }
        },
        return_document=pymongo.ReturnDocument.AFTER,
    )
    return updated is not None


async def auto_fulfill_payment_request(bot_or_ctx, req_doc: dict, gw_id: str = ""):
    bot = _resolve_bot(bot_or_ctx)
    req_id = req_doc["_id"]
    uid = int(req_doc["user_id"])
    item_id = req_doc["item_id"]
    item_type = req_doc["item_type"]

    awaiting_manual_proof.pop(uid, None)
    first_time = await asyncio.to_thread(_mark_request_paid_once_sync, req_id, gw_id)
    await asyncio.to_thread(grant_paid_access, uid, item_id, item_type)

    if first_time:
        try:
            await bot.send_message(
                chat_id=uid,
                text="✅ Payment confirm ho gayi hai! Aapki file/batch bheji ja rahi hai...",
            )
        except Exception:
            pass
    await send_requested_item_direct(bot, uid, item_id, item_type)
    return True


async def check_and_fulfill_single_request(bot_or_ctx, req_doc: dict) -> bool:
    req_id = req_doc["_id"]
    uid = int(req_doc["user_id"])
    item_id = req_doc["item_id"]

    if await asyncio.to_thread(has_paid_access, uid, item_id):
        await auto_fulfill_payment_request(bot_or_ctx, req_doc, req_doc.get("gateway_order_id") or req_id)
        return True

    if not UPI_GATEWAY_URL or not PAY_API_KEY:
        return False

    refs = []
    for candidate in (req_doc.get("gateway_order_id"), req_id):
        if candidate and str(candidate).strip() and str(candidate).strip() not in refs:
            refs.append(str(candidate).strip())

    for ref_id in refs:
        data, err = await gw_get_order(ref_id)
        if err:
            continue
        if _is_gateway_paid(data):
            gw_id = _extract_gateway_order_id(data, ref_id)
            await auto_fulfill_payment_request(bot_or_ctx, req_doc, gw_id)
            return True

    return False


async def poll_pending_auto_payments(bot_or_ctx):
    if not UPI_GATEWAY_URL or not PAY_API_KEY:
        return
    pending_docs = await asyncio.to_thread(
        lambda: list(
            payment_requests_col.find({"status": {"$in": ["awaiting_user_payment", "pending_auto"]}})
            .sort("created_at", 1)
            .limit(20)
        )
    )
    for doc in pending_docs:
        await check_and_fulfill_single_request(bot_or_ctx, doc)


async def handle_verified_webhook_event(app, raw_body: bytes, timestamp_hdr: str | None, sig_hdr: str | None):
    ok, reason = verify_webhook_signature(raw_body, timestamp_hdr, sig_hdr)
    if not ok:
        return False, reason
    payload = json.loads(raw_body.decode("utf-8"))
    event = (payload.get("event") or "").strip().lower()
    order_ref = payload.get("order_id") or payload.get("id")
    if event in ("payment.verified", "payment.success", "order.paid") and order_ref:
        doc = await asyncio.to_thread(
            lambda: payment_requests_col.find_one(
                {"$or": [{"_id": order_ref}, {"gateway_order_id": payload.get("id") or order_ref}]}
            )
        )
        if doc:
            await auto_fulfill_payment_request(app.bot, doc, str(payload.get("id") or order_ref))
    return True, "OK"


async def send_upi_payment_box(
    context: ContextTypes.DEFAULT_TYPE,
    user,
    item_id: str,
    item_type: str,
    title: str,
    price_val: float,
):
    uid = user.id
    req_id = f"REQ-{uuid.uuid4().hex[:8].upper()}"
    gw_id = req_id

    if UPI_GATEWAY_URL and PAY_API_KEY:
        gw_data, _ = await gw_create_order(float(price_val), req_id, uid, item_id)
        if isinstance(gw_data, dict):
            gw_id = _extract_gateway_order_id(gw_data, req_id)

    doc = {
        "_id": req_id,
        "gateway_order_id": gw_id,
        "user_id": uid,
        "user_tag": format_user_tag(user),
        "username": user.username or "",
        "item_id": item_id,
        "item_type": item_type,
        "item_title": title,
        "amount": float(price_val),
        "upi_id": UPI_ID,
        "status": "awaiting_user_payment",
        "created_at": time.time(),
    }
    await asyncio.to_thread(payment_requests_col.insert_one, doc)
    awaiting_manual_proof[uid] = req_id

    caption = (
        f"💳 <b>UPI Payment</b>\n"
        f"Item: <b>{html.escape(title)}</b>\n"
        f"Amount: <code>{fmt_money(price_val)}</code>\n"
        f"UPI ID: <code>{html.escape(UPI_ID)}</code>\n\n"
        f"Payment ke baad pehle <b>Check Status</b> dabayein.\n"
        f"Agar auto-verify na ho paye to apna <b>12-digit UTR number</b> ya <b>payment screenshot</b> yahan bhej dein."
    )

    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton("🔍 Check Status", callback_data=f"chk_st:{req_id}")]
    ])

    qr_buf = await asyncio.to_thread(build_upi_qr_image, float(price_val), title, req_id)
    try:
        await context.bot.send_photo(
            chat_id=uid,
            photo=qr_buf,
            caption=caption,
            reply_markup=kb,
            parse_mode="HTML",
        )
    except Exception:
        await context.bot.send_message(
            chat_id=uid,
            text=caption,
            reply_markup=kb,
            parse_mode="HTML",
        )


async def _notify_admin_manual_proof(
    bot,
    req_doc: dict,
    user,
    utr_code: str | None = None,
    raw_text: str | None = None,
    photo_file_id: str | None = None,
):
    if not ADMIN_ID:
        return
    uid = user.id
    user_tag = format_user_tag(user)
    username_display = f"@{user.username}" if user.username else "No Username"
    item_title = req_doc.get("item_title") or req_doc.get("item_id") or "Unknown Item"
    item_id = req_doc.get("item_id") or "-"
    item_type = req_doc.get("item_type") or "single"
    amount_str = fmt_money(req_doc.get("amount", 0))
    req_id = req_doc.get("_id") or "-"

    proof_lines = []
    if utr_code:
        proof_lines.append(f"🔢 <b>12-Digit UTR:</b> <code>{html.escape(utr_code)}</code>")
    elif raw_text:
        proof_lines.append(f"📝 <b>User Message:</b> <code>{html.escape(raw_text[:200])}</code>")
    if photo_file_id:
        proof_lines.append("🖼️ <b>Screenshot:</b> Attached below")

    admin_msg = (
        f"🔔 <b>Manual Verification Request</b>\n"
        f"• <b>Request ID:</b> <code>{html.escape(req_id)}</code>\n"
        f"• <b>User ID:</b> <code>{uid}</code>\n"
        f"• <b>Username:</b> {html.escape(username_display)} ({html.escape(user_tag)})\n"
        f"• <b>File/Batch:</b> <b>{html.escape(item_title)}</b> (ID: <code>{html.escape(item_id)}</code> | {html.escape(item_type)})\n"
        f"• <b>Amount:</b> <code>{amount_str}</code>\n"
        + ("\n".join(proof_lines) + "\n\n" if proof_lines else "\n")
        + f"Approve karne ke liye bhejein:\n<code>/unlock {uid} {html.escape(item_id)}</code>"
    )

    try:
        if photo_file_id:
            await bot.send_photo(
                chat_id=ADMIN_ID,
                photo=photo_file_id,
                caption=admin_msg,
                parse_mode="HTML",
            )
        else:
            await bot.send_message(
                chat_id=ADMIN_ID,
                text=admin_msg,
                parse_mode="HTML",
            )
    except Exception as exc:
        print(f"Failed to notify admin: {exc}")


# ----------------- FILE DELIVERY -----------------
async def _send_single_file_doc(bot_or_ctx, user_id: int, doc: dict) -> bool:
    bot = _resolve_bot(bot_or_ctx)
    itype = (doc.get("item_type") or "").lower()
    orig_cap = doc.get("caption") or None
    file_id = doc.get("file_id")

    if itype == "text":
        txt_val = doc.get("text") or ""
        if not txt_val:
            return False
        await bot.send_message(chat_id=user_id, text=txt_val)
    elif itype == "photo":
        if not file_id:
            return False
        await bot.send_photo(chat_id=user_id, photo=file_id, caption=orig_cap)
    elif itype == "video":
        if not file_id:
            return False
        await bot.send_video(chat_id=user_id, video=file_id, caption=orig_cap)
    else:
        if not file_id:
            return False
        await bot.send_document(chat_id=user_id, document=file_id, caption=orig_cap)
    return True


async def safe_send_single_file_doc(bot_or_ctx, user_id: int, doc: dict) -> bool:
    for _ in range(3):
        try:
            return await _send_single_file_doc(bot_or_ctx, user_id, doc)
        except RetryAfter as exc:
            await asyncio.sleep(float(exc.retry_after) + 1.0)
        except TimedOut:
            await asyncio.sleep(1.5)
    return False


async def send_requested_item_direct(bot_or_ctx, user_id: int, item_id: str, item_type: str):
    bot = _resolve_bot(bot_or_ctx)
    exists_type, _ = await asyncio.to_thread(item_exists, item_id)
    if not exists_type:
        try:
            await bot.send_message(chat_id=user_id, text="⚠️ Yeh file ya batch ab available nahi hai.")
        except Exception:
            pass
        return

    if item_type == "single":
        doc = await asyncio.to_thread(files_col.find_one, {"_id": item_id})
        if doc:
            await safe_send_single_file_doc(bot, user_id, doc)
    elif item_type == "batch":
        batch_doc = await asyncio.to_thread(batch_col.find_one, {"_id": item_id})
        if batch_doc:
            file_ids = batch_doc.get("files", [])
            docs = await asyncio.to_thread(lambda: list(files_col.find({"_id": {"$in": file_ids}})))
            docs_by_id = {doc["_id"]: doc for doc in docs}
            for f_id in file_ids:
                doc = docs_by_id.get(f_id)
                if doc:
                    await safe_send_single_file_doc(bot, user_id, doc)
                    await asyncio.sleep(0.12)


# ----------------- COMMANDS -----------------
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
            upsert=True,
        )
    except Exception as exc:
        print(f"DB user save warning: {exc}")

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

            await send_upi_payment_box(context, user, base_id, item_type, title, float(price))
            return

    await context.bot.send_message(
        chat_id=uid,
        text=f"👋 <b>Welcome!</b> Apni file ya batch link open karein.\n\n{COMMANDS_HELP_TEXT}",
        parse_mode="HTML",
    )


async def help_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.message:
        return
    await update.message.reply_text(COMMANDS_HELP_TEXT, parse_mode="HTML")


async def genlink_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.message or not is_admin(update.effective_user.id):
        return
    msg = update.message.reply_to_message
    bot_user = BOT_USERNAME or (await context.bot.get_me()).username

    if msg:
        unique_id, title = await save_message_as_file_doc(msg)
        await update.message.reply_text(
            f"✅ <b>Link Created:</b> {html.escape(title)}\n"
            f"<b>ID:</b> <code>{unique_id}</code>\n"
            f"<code>https://t.me/{bot_user}?start={unique_id}</code>",
            parse_mode="HTML",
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
            {"_id": batch_id, "title": f"Batch ({len(items)} items)", "price": None, "files": items},
        )
        await update.message.reply_text(
            f"🎉 <b>Batch Created ({len(items)} items):</b>\n"
            f"<b>ID:</b> <code>{batch_id}</code>\n"
            f"<code>https://t.me/{bot_user}?start={batch_id}</code>",
            parse_mode="HTML",
        )
    else:
        admin_states.pop(uid, None)
        batch_sessions[uid] = []
        await update.message.reply_text(
            "📦 <b>Batch Started!</b> Files bhejein aur finish karne ke liye dobara /batch likhein.",
            parse_mode="HTML",
        )


async def setprice_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.message or not is_admin(update.effective_user.id):
        return
    args = context.args or []
    if len(args) < 2:
        await update.message.reply_text(
            "Usage: <code>/setprice &lt;item_id&gt; &lt;amount&gt;</code>\n"
            "Free karne ke liye: <code>/setprice &lt;item_id&gt; 0</code>",
            parse_mode="HTML",
        )
        return

    item_id = args[0].strip()
    raw_amt = args[1].strip()
    try:
        amt = float(raw_amt)
        if amt < 0:
            raise ValueError()
    except ValueError:
        await update.message.reply_text("⚠️ Sahi amount daalein (jaise `29` ya `0`).")
        return

    price_to_save = None if amt <= 0 else amt
    kind = await asyncio.to_thread(set_item_price_sync, item_id, price_to_save)
    if not kind:
        await update.message.reply_text("❌ Yeh ID kisi file ya batch mein nahi mili.")
        return

    if price_to_save is None:
        await update.message.reply_text(f"✅ <code>{html.escape(item_id)}</code> ab FREE kar diya gaya hai.", parse_mode="HTML")
    else:
        await update.message.reply_text(
            f"✅ <code>{html.escape(item_id)}</code> ka price <b>{fmt_money(price_to_save)}</b> set ho gaya hai.",
            parse_mode="HTML",
        )


async def unlock_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.message or not is_admin(update.effective_user.id):
        return
    args = context.args or []
    if len(args) < 2:
        await update.message.reply_text("Usage: <code>/unlock &lt;user_id&gt; &lt;item_id&gt;</code>", parse_mode="HTML")
        return
    try:
        target_uid = int(args[0].strip())
    except ValueError:
        await update.message.reply_text("⚠️ Valid User ID daalein.")
        return

    item_id = args[1].strip()
    itype, _ = await asyncio.to_thread(item_exists, item_id)
    if not itype:
        await update.message.reply_text("❌ Item ID nahi mili.")
        return

    await asyncio.to_thread(grant_paid_access, target_uid, item_id, itype)
    await asyncio.to_thread(
        payment_requests_col.update_many,
        {"user_id": target_uid, "item_id": item_id, "status": {"$ne": "paid"}},
        {"$set": {"status": "paid", "verified_by": "admin", "paid_at": time.time()}},
    )
    awaiting_manual_proof.pop(target_uid, None)
    await send_requested_item_direct(context, target_uid, item_id, itype)

    await update.message.reply_text(
        f"✅ User <code>{target_uid}</code> ko <code>{html.escape(item_id)}</code> ka access de diya gaya hai.",
        parse_mode="HTML",
    )


# ----------------- CALLBACKS, MANUAL PROOF & FILE COLLECTOR -----------------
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

    if data.startswith("chk_st:"):
        req_id = data.split(":", 1)[1].strip()
        req_doc = await asyncio.to_thread(lambda: payment_requests_col.find_one({"_id": req_id}))
        if not req_doc or int(req_doc.get("user_id", 0)) != int(uid):
            return

        verified = await check_and_fulfill_single_request(context, req_doc)
        if not verified:
            awaiting_manual_proof[uid] = req_id
            await asyncio.to_thread(
                payment_requests_col.update_one,
                {"_id": req_id, "status": {"$ne": "paid"}},
                {"$set": {"status": "pending_manual_proof"}},
            )
            await context.bot.send_message(
                chat_id=uid,
                text=(
                    "⚠️ Payment abhi auto-verify nahi ho paayi hai.\n"
                    "Kripya apna <b>12-digit UTR number</b> ya <b>payment screenshot</b> yahan bhej dein. "
                    "Admin verify karte hi aapko file/batch mil jayegi."
                ),
                parse_mode="HTML",
            )


async def _handle_user_manual_proof(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    msg = update.message
    user = update.effective_user
    if not msg or not user or is_admin(user.id):
        return False

    uid = user.id
    req_id = awaiting_manual_proof.get(uid)
    if not req_id:
        latest_doc = await asyncio.to_thread(
            lambda: payment_requests_col.find_one(
                {"user_id": uid, "status": {"$in": ["awaiting_user_payment", "pending_manual_proof", "pending_manual"]}},
                sort=[("created_at", -1)],
            )
        )
        if latest_doc:
            req_id = latest_doc["_id"]

    if not req_id:
        return False

    req_doc = await asyncio.to_thread(lambda: payment_requests_col.find_one({"_id": req_id}))
    if not req_doc:
        return False

    photo_id = msg.photo[-1].file_id if msg.photo else None
    raw_txt = (msg.text or msg.caption or "").strip()
    utr_code = _extract_12_digit_utr(raw_txt)

    if not utr_code and not photo_id and not raw_txt:
        return False

    update_fields = {
        "status": "pending_manual",
        "user_tag": format_user_tag(user),
        "username": user.username or "",
        "proof_submitted_at": time.time(),
    }
    if utr_code:
        update_fields["utr_number"] = utr_code
    if raw_txt:
        update_fields["last_proof_text"] = raw_txt[:300]
    if photo_id:
        update_fields["screenshot_file_id"] = photo_id

    await asyncio.to_thread(
        payment_requests_col.update_one,
        {"_id": req_id},
        {"$set": update_fields},
    )
    awaiting_manual_proof[uid] = req_id

    await _notify_admin_manual_proof(
        context.bot,
        req_doc,
        user,
        utr_code=utr_code,
        raw_text=raw_txt or None,
        photo_file_id=photo_id,
    )

    if utr_code:
        reply_txt = (
            f"✅ Aapka 12-digit UTR (<code>{html.escape(utr_code)}</code>) admin ko bhej diya gaya hai.\n"
            f"Verify hote hi aapko file/batch mil jayegi."
        )
    elif photo_id:
        reply_txt = (
            "✅ Aapka payment screenshot admin ko bhej diya gaya hai.\n"
            "Verify hote hi aapko file/batch mil jayegi."
        )
    else:
        reply_txt = (
            "✅ Aapki payment detail admin ko bhej di gayi hai.\n"
            "Verify hote hi aapko file/batch mil jayegi."
        )

    await msg.reply_text(reply_txt, parse_mode="HTML")
    return True


async def handle_messages(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.message
    if not msg or not msg.from_user:
        return
    uid = msg.from_user.id

    if not is_admin(uid):
        await _handle_user_manual_proof(update, context)
        return

    if admin_states.get(uid) == "WAITING_FOR_SINGLE_FILE":
        unique_id, title = await save_message_as_file_doc(msg)
        admin_states.pop(uid, None)
        bot_user = BOT_USERNAME or (await context.bot.get_me()).username
        await msg.reply_text(
            f"✅ <b>Link Created:</b> {html.escape(title)}\n"
            f"<b>ID:</b> <code>{unique_id}</code>\n"
            f"<code>https://t.me/{bot_user}?start={unique_id}</code>",
            parse_mode="HTML",
        )
        return

    if uid in batch_sessions:
        unique_id, _ = await save_message_as_file_doc(msg)
        batch_sessions[uid].append(unique_id)
        await msg.reply_text(f"➕ Item #{len(batch_sessions[uid])} added to batch.")


# ----------------- MAIN -----------------
async def poll_payments_job(context: ContextTypes.DEFAULT_TYPE):
    try:
        await poll_pending_auto_payments(context)
    except Exception as exc:
        print(f"Auto-verify poll error: {exc}")


async def maintenance_loop(application):
    while True:
        try:
            await poll_pending_auto_payments(application)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            print(f"Auto-verify poll error: {exc}")
        await asyncio.sleep(8)


async def post_init(application):
    global BOT_APP, BOT_LOOP
    BOT_APP = application
    BOT_LOOP = asyncio.get_running_loop()
    try:
        await application.bot.delete_webhook(drop_pending_updates=True)
    except Exception as exc:
        print(f"delete_webhook warning: {exc}")

    try:
        await application.bot.set_my_commands([
            BotCommand("start", "Start bot or open link"),
            BotCommand("help", "Show all commands"),
            BotCommand("genlink", "Create link for single item"),
            BotCommand("batch", "Create batch link for multiple files"),
            BotCommand("setprice", "Set price for a file or batch"),
            BotCommand("unlock", "Manually grant access to a user"),
        ])
    except Exception as exc:
        print(f"set_my_commands warning: {exc}")

    if application.job_queue is not None:
        application.job_queue.run_repeating(
            poll_payments_job,
            interval=8,
            first=5,
            name="auto-verify-poll-job",
        )
    else:
        application.bot_data["maintenance_task"] = asyncio.create_task(
            maintenance_loop(application), name="auto-verify-poll-loop"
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


def build_application():
    return (
        ApplicationBuilder()
        .token(TOKEN)
        .concurrent_updates(8)
        .post_init(post_init)
        .post_shutdown(post_shutdown)
        .build()
    )


def register_handlers(app):
    app.add_handler(CommandHandler("start", start_cmd))
    app.add_handler(CommandHandler("help", help_cmd))
    app.add_handler(CommandHandler("genlink", genlink_cmd))
    app.add_handler(CommandHandler("batch", batch_cmd))
    app.add_handler(CommandHandler("setprice", setprice_cmd))
    app.add_handler(CommandHandler("unlock", unlock_cmd))
    app.add_handler(CallbackQueryHandler(callback_handler))
    app.add_handler(MessageHandler(filters.ALL & (~filters.COMMAND), handle_messages))


def main():
    while True:
        try:
            app = build_application()
            register_handlers(app)
            print("Bot started.")
            app.run_polling(drop_pending_updates=True, close_loop=False)
        except Conflict as exc:
            print(f"Bot Conflict (another instance with same BOT_TOKEN is running): {exc}. Retrying in 5s...")
            time.sleep(5)
        except Exception as exc:
            print(f"Bot polling stopped unexpectedly: {exc}. Restarting in 3s...")
            time.sleep(3)


if __name__ == "__main__":
    main()
