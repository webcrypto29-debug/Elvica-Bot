import os
import io
import time
import html
import asyncio
import threading
import uuid
import certifi
import pymongo
import dns.resolver
import qrcode
from datetime import datetime, timezone, timedelta
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import (
    ApplicationBuilder, CommandHandler, CallbackQueryHandler, MessageHandler, ContextTypes, filters
)

# ----------------- SERVER KEEP-ALIVE -----------------
class SimpleHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"Bot is active and running!")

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
MONGO_URI = (
    os.environ.get("MONGO_URI")
    or "mongodb+srv://n2665099_db_user:sagar_sagr@cluster0.2h1q2w8.mongodb.net/?appName=Cluster0&tlsAllowInvalidCertificates=true"
).strip()
ADMIN_ID = int(os.environ.get("ADMIN_ID") or "2065836523")

UPI_ID = (os.environ.get("UPI_ID") or "8810588464@fam").strip()
PAYEE_NAME = (os.environ.get("PAYEE_NAME") or "Elvica Store").strip()

IST = timezone(timedelta(hours=5, minutes=30))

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


def build_upi_qr_image(amount: float, note: str) -> io.BytesIO:
    amt_str = f"{float(amount):.2f}"
    safe_payee = PAYEE_NAME.replace("&", " ")
    safe_note = clean_label(note, "File Payment", 30).replace("&", " ")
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

    doc = {
        "_id": req_id,
        "user_id": uid,
        "user_tag": format_user_tag(user),
        "item_id": item_id,
        "item_type": item_type,
        "item_title": title,
        "amount": float(price_val),
        "upi_id": UPI_ID,
        "status": "awaiting_user_payment",
        "created_at": time.time(),
    }
    await asyncio.to_thread(payment_requests_col.insert_one, doc)

    caption = (
        f"💳 <b>UPI Payment</b>\n"
        f"Item: <b>{html.escape(title)}</b>\n"
        f"Amount: <code>{fmt_money(price_val)}</code>\n"
        f"UPI ID: <code>{html.escape(UPI_ID)}</code>"
    )

    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton("✅ I Have Paid", callback_data=f"paid_done:{req_id}")]
    ])

    qr_buf = await asyncio.to_thread(build_upi_qr_image, float(price_val), title)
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


# ----------------- FILE DELIVERY -----------------
async def _send_single_file_doc(context, user_id: int, doc: dict) -> bool:
    itype = (doc.get("item_type") or "").lower()
    orig_cap = doc.get("caption") or None
    file_id = doc.get("file_id")

    if itype == "text":
        txt_val = doc.get("text") or ""
        if not txt_val:
            return False
        await context.bot.send_message(chat_id=user_id, text=txt_val)
    elif itype == "photo":
        if not file_id:
            return False
        await context.bot.send_photo(chat_id=user_id, photo=file_id, caption=orig_cap)
    elif itype == "video":
        if not file_id:
            return False
        await context.bot.send_video(chat_id=user_id, video=file_id, caption=orig_cap)
    else:
        if not file_id:
            return False
        await context.bot.send_document(chat_id=user_id, document=file_id, caption=orig_cap)
    return True


async def send_requested_item_direct(context, user_id: int, item_id: str, item_type: str):
    exists_type, _ = await asyncio.to_thread(item_exists, item_id)
    if not exists_type:
        try:
            await context.bot.send_message(chat_id=user_id, text="⚠️ Yeh file ya batch ab available nahi hai.")
        except Exception:
            pass
        return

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
    except Exception:
        pass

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
        text="👋 <b>Welcome!</b> Apni file ya batch link open karein ya /help dekhein.",
        parse_mode="HTML",
    )


async def help_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.message:
        return
    text = (
        "📌 <b>Commands:</b>\n"
        "• /start - Start bot ya link open karein\n"
        "• /help - Commands ki list dekhein\n"
        "• /genlink - Single file/message ka link banayein\n"
        "• /batch - Multiple files ka batch link banayein\n"
        "• /setprice &lt;id&gt; &lt;price&gt; - File/batch ka price set karein\n"
        "• /unlock &lt;user_id&gt; &lt;id&gt; - User ko access dein"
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
    await send_requested_item_direct(context, target_uid, item_id, itype)
    await update.message.reply_text(
        f"✅ User <code>{target_uid}</code> ko <code>{html.escape(item_id)}</code> ka access de diya gaya hai.",
        parse_mode="HTML",
    )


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

    if data.startswith("paid_done:"):
        req_id = data.split(":", 1)[1].strip()
        req_doc = await asyncio.to_thread(lambda: payment_requests_col.find_one({"_id": req_id}))
        if not req_doc or int(req_doc.get("user_id", 0)) != int(uid):
            return

        if await asyncio.to_thread(has_paid_access, uid, req_doc["item_id"]):
            await send_requested_item_direct(context, uid, req_doc["item_id"], req_doc["item_type"])
            return

        await asyncio.to_thread(
            lambda: payment_requests_col.update_one({"_id": req_id}, {"$set": {"status": "pending_admin"}})
        )
        await context.bot.send_message(
            chat_id=uid,
            text="⏳ Aapki payment request bhej di gayi hai. Confirm hote hi file mil jayegi.",
        )

        if ADMIN_ID:
            admin_text = (
                f"💰 <b>Payment Request</b>\n"
                f"User: {html.escape(req_doc.get('user_tag') or str(uid))} (<code>{uid}</code>)\n"
                f"Item: <b>{html.escape(req_doc.get('item_title') or req_doc['item_id'])}</b>\n"
                f"Amount: <code>{fmt_money(req_doc.get('amount', 0))}</code>\n"
                f"UPI ID: <code>{html.escape(req_doc.get('upi_id') or UPI_ID)}</code>"
            )
            admin_kb = InlineKeyboardMarkup([
                [
                    InlineKeyboardButton("✅ Approve", callback_data=f"adm_ok:{req_id}"),
                    InlineKeyboardButton("❌ Reject", callback_data=f"adm_no:{req_id}"),
                ]
            ])
            try:
                await context.bot.send_message(
                    chat_id=ADMIN_ID,
                    text=admin_text,
                    reply_markup=admin_kb,
                    parse_mode="HTML",
                )
            except Exception:
                pass
        return

    if data.startswith("adm_ok:"):
        if not is_admin(uid):
            return
        req_id = data.split(":", 1)[1].strip()
        req_doc = await asyncio.to_thread(lambda: payment_requests_col.find_one({"_id": req_id}))
        if not req_doc:
            return

        target_uid = int(req_doc["user_id"])
        item_id = req_doc["item_id"]
        item_type = req_doc["item_type"]

        await asyncio.to_thread(grant_paid_access, target_uid, item_id, item_type)
        await asyncio.to_thread(
            lambda: payment_requests_col.update_one({"_id": req_id}, {"$set": {"status": "approved"}})
        )
        try:
            await query.edit_message_text(
                f"✅ Approved for <code>{target_uid}</code> — <b>{html.escape(req_doc.get('item_title') or item_id)}</b>",
                parse_mode="HTML",
            )
        except Exception:
            pass

        try:
            await context.bot.send_message(chat_id=target_uid, text="✅ Payment approved! Aapki file bheji ja rahi hai.")
        except Exception:
            pass
        await send_requested_item_direct(context, target_uid, item_id, item_type)
        return

    if data.startswith("adm_no:"):
        if not is_admin(uid):
            return
        req_id = data.split(":", 1)[1].strip()
        req_doc = await asyncio.to_thread(lambda: payment_requests_col.find_one({"_id": req_id}))
        if not req_doc:
            return

        target_uid = int(req_doc["user_id"])
        await asyncio.to_thread(
            lambda: payment_requests_col.update_one({"_id": req_id}, {"$set": {"status": "rejected"}})
        )
        try:
            await query.edit_message_text(f"❌ Rejected request from <code>{target_uid}</code>.", parse_mode="HTML")
        except Exception:
            pass
        try:
            await context.bot.send_message(chat_id=target_uid, text="❌ Payment verify nahi ho saki.")
        except Exception:
            pass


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
        unique_id = str(uuid.uuid4())[:8]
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
        batch_sessions[uid].append(unique_id)
        await msg.reply_text(f"➕ Item #{len(batch_sessions[uid])} added to batch.")


# ----------------- MAIN -----------------
def main():
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)

    app = ApplicationBuilder().token(TOKEN).concurrent_updates(8).build()

    app.add_handler(CommandHandler("start", start_cmd))
    app.add_handler(CommandHandler("help", help_cmd))
    app.add_handler(CommandHandler("genlink", genlink_cmd))
    app.add_handler(CommandHandler("batch", batch_cmd))
    app.add_handler(CommandHandler("setprice", setprice_cmd))
    app.add_handler(CommandHandler("unlock", unlock_cmd))
    app.add_handler(CallbackQueryHandler(callback_handler))
    app.add_handler(MessageHandler(filters.ALL & (~filters.COMMAND), handle_messages))

    print("Bot started.")
    app.run_polling(drop_pending_updates=True)


if __name__ == "__main__":
    main()
