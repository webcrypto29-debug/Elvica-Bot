import os
import html
import string
import random
import logging
from datetime import datetime
from aiohttp import web
from pymongo import MongoClient
from telegram import (
    Update,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
)
from telegram.ext import (
    ApplicationBuilder,
    CommandHandler,
    MessageHandler,
    CallbackQueryHandler,
    ContextTypes,
    filters,
)

# ================= CONFIG =================
BOT_TOKEN = os.getenv("BOT_TOKEN", "9204754797:AAElb-r23G33eX4RTr5WJL5uWGhD2LaeDFM")
MONGO_URI = os.getenv(
    "MONGO_URI",
    "mongodb+srv://n2665099_db_user:sagar_sagr@cluster0.2h1q2w8.mongodb.net/?appName=Cluster0&tlsAllowInvalidCertificates=true",
)
ADMIN_ID = int(os.getenv("ADMIN_ID", "2065836523"))
# ==========================================

logging.basicConfig(level=logging.INFO)

# MongoDB Connection
mongo = MongoClient(MONGO_URI, tlsAllowInvalidCertificates=True)
db = mongo["ManualPayBot"]
links_col = db["links"]
users_col = db["users"]
settings_col = db["settings"]
orders_col = db["orders"]


def get_setting(key, default=None):
    doc = settings_col.find_one({"_id": key})
    return doc["value"] if doc else default


def set_setting(key, value):
    settings_col.update_one({"_id": key}, {"$set": {"value": value}}, upsert=True)


def gen_id(length=8):
    chars = string.ascii_letters + string.digits
    return "".join(random.choice(chars) for _ in range(length))


def esc(text) -> str:
    return html.escape(str(text or ""))


# ================= RENDER HEALTH SERVER =================

async def start_health_server():
    async def health(request):
        return web.Response(text="Bot is alive")

    web_app = web.Application()
    web_app.router.add_get("/", health)
    runner = web.AppRunner(web_app)
    await runner.setup()
    port = int(os.environ.get("PORT", 10000))
    site = web.TCPSite(runner, "0.0.0.0", port)
    await site.start()
    logging.info(f"Health server listening on port {port}")


async def post_init(application):
    await start_health_server()


# ================= COMMANDS =================

async def start_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    users_col.update_one(
        {"_id": user.id},
        {"$set": {"name": user.first_name, "username": user.username}},
        upsert=True,
    )

    if context.args:
        link_id = context.args[0].strip()
        link_data = links_col.find_one({"_id": link_id})
        if not link_data:
            await update.message.reply_text("❌ This link is invalid or has expired.")
            return

        upi_id = get_setting("upi_id", "Not configured yet")
        qr_photo = get_setting("qr_photo")
        amount = link_data.get("amount", get_setting("amount", 10))
        batch_name = link_data["name"]

        caption = (
            f"📁 <b>File / Batch:</b> <code>{esc(batch_name)}</code>\n"
            f"💰 <b>Amount to Pay:</b> <b>₹{esc(amount)}</b>\n\n"
            f"📲 <b>UPI ID:</b> <code>{esc(upi_id)}</code>\n"
            f"<i>Tap the UPI ID to copy or scan the QR code and pay ₹{esc(amount)}.</i>\n\n"
            f"✅ After payment, tap <b>Check Status / Confirm Payment</b> below."
        )

        keyboard = InlineKeyboardMarkup([
            [InlineKeyboardButton("✅ Check Status / Confirm Payment", callback_data=f"checkpay_{link_id}")]
        ])

        if qr_photo:
            await update.message.reply_photo(
                photo=qr_photo,
                caption=caption,
                parse_mode="HTML",
                reply_markup=keyboard,
            )
        else:
            await update.message.reply_text(
                caption,
                parse_mode="HTML",
                reply_markup=keyboard,
            )
    else:
        await update.message.reply_text(
            f"👋 Hello <b>{esc(user.first_name)}</b>!\n\n"
            "Please open a valid file or batch link to proceed with payment.\n"
            "Send /help for instructions.",
            parse_mode="HTML",
        )


async def help_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    if uid == ADMIN_ID:
        text = (
            "<b>🤖 Admin Commands:</b>\n\n"
            "🔹 /start - Start bot or open link\n"
            "🔹 /genlink - Create a single file/item payment link\n"
            "🔹 /batch - Create a multi-item batch payment link\n"
            "🔹 /done - Finish batch creation and generate link\n"
            "🔹 /setupi &lt;upi_id&gt; - Set UPI ID\n"
            "🔹 /setqr - Set QR code image\n"
            "🔹 /setamount &lt;amount&gt; - Set payment amount\n"
            "🔹 /approve &lt;OrderID / UserID / @username / TxnID&gt; - Force approve &amp; deliver files\n"
            "🔹 /stats - View total users, links, and orders\n"
            "🔹 /cancel - Cancel active operation"
        )
    else:
        text = (
            "<b>👋 Help &amp; Instructions / सहायता:</b>\n\n"
            "1. Open the file or batch link.\n"
            "2. Pay the exact amount via UPI ID or QR code.\n"
            "3. Tap <b>Check Status / Confirm Payment</b>.\n"
            "4. Send your <b>12-digit UTR number</b> OR <b>payment screenshot (SS)</b>.\n"
            "5. Wait for admin approval to receive your files."
        )
    await update.message.reply_text(text, parse_mode="HTML")


async def cancel_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data.clear()
    await update.message.reply_text("✅ Current operation cancelled / प्रक्रिया रद्द कर दी गई।")


async def setupi_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        return
    if not context.args:
        current = get_setting("upi_id", "Not set")
        await update.message.reply_text(f"Usage: /setupi name@upi\nCurrent UPI: <code>{esc(current)}</code>", parse_mode="HTML")
        return
    upi_id = context.args[0].strip()
    set_setting("upi_id", upi_id)
    await update.message.reply_text(f"✅ UPI ID updated:\n<code>{esc(upi_id)}</code>", parse_mode="HTML")


async def setamount_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        return
    if not context.args or not context.args[0].isdigit():
        current = get_setting("amount", 10)
        await update.message.reply_text(f"Usage: /setamount 10\nCurrent Amount: <b>₹{esc(current)}</b>", parse_mode="HTML")
        return
    amt = int(context.args[0])
    set_setting("amount", amt)
    await update.message.reply_text(f"✅ Payment amount set to: <b>₹{amt}</b>", parse_mode="HTML")


async def setqr_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        return
    if update.message.reply_to_message and update.message.reply_to_message.photo:
        file_id = update.message.reply_to_message.photo[-1].file_id
        set_setting("qr_photo", file_id)
        await update.message.reply_text("✅ QR code image saved successfully!")
    else:
        context.user_data["state"] = "awaiting_qr"
        await update.message.reply_text("Please send your <b>QR code photo</b> now. (Send /cancel to abort)", parse_mode="HTML")


async def genlink_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        return
    context.user_data["state"] = "genlink_name"
    await update.message.reply_text("📝 Enter a <b>name</b> for this file/link:", parse_mode="HTML")


async def batch_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        return
    context.user_data["state"] = "batch_name"
    await update.message.reply_text("📝 Enter a <b>name</b> for this batch:", parse_mode="HTML")


async def done_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        return
    if context.user_data.get("state") != "batch_items":
        await update.message.reply_text("No active batch creation. Use /batch to start.")
        return

    items = context.user_data.get("batch_items", [])
    if not items:
        await update.message.reply_text("❌ No items added to the batch yet. Send items first or /cancel.")
        return

    link_id = gen_id(8)
    name = context.user_data.get("batch_name", "Batch")
    amount = get_setting("amount", 10)

    links_col.insert_one({
        "_id": link_id,
        "name": name,
        "items": items,
        "amount": amount,
    })
    context.user_data.clear()

    bot_username = context.bot.username
    link = f"https://t.me/{bot_username}?start={link_id}"
    await update.message.reply_text(
        f"✅ <b>Batch Link Created!</b>\n\n"
        f"📁 <b>Name:</b> {esc(name)}\n"
        f"📦 <b>Total Items:</b> {len(items)}\n"
        f"💰 <b>Amount:</b> ₹{esc(amount)}\n"
        f"🔗 <b>Link:</b> <code>{esc(link)}</code>",
        parse_mode="HTML",
    )


async def stats_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        return
    total_users = users_col.count_documents({})
    total_links = links_col.count_documents({})
    pending = orders_col.count_documents({"status": "pending"})
    approved = orders_col.count_documents({"status": "approved"})
    await update.message.reply_text(
        f"<b>📊 Bot Statistics:</b>\n\n"
        f"👥 Total Users: <code>{total_users}</code>\n"
        f"🔗 Total Links/Batches: <code>{total_links}</code>\n"
        f"⏳ Pending Orders: <code>{pending}</code>\n"
        f"✅ Approved Orders: <code>{approved}</code>",
        parse_mode="HTML",
    )


async def _resolve_approve_target(context: ContextTypes.DEFAULT_TYPE, raw_query: str):
    """
    Resolves OrderID, UserID, @username, or Transaction/UTR ID into:
    (target_user_id, order_doc, link_data)
    """
    q = raw_query.strip()
    order = None
    target_user_id = None
    link_data = None

    # 1. Match Order ID or proof_value (UTR/Txn ID)
    order = orders_col.find_one(
        {"$or": [{"_id": q}, {"proof_value": q}]},
        sort=[("created_at", -1)],
    )
    if order:
        target_user_id = order.get("user_id")
        if order.get("link_id"):
            link_data = links_col.find_one({"_id": order["link_id"]})

    # 2. Match numeric User ID
    if not target_user_id and q.isdigit():
        target_user_id = int(q)
        if not order:
            order = orders_col.find_one({"user_id": target_user_id}, sort=[("created_at", -1)])
        if order and order.get("link_id"):
            link_data = links_col.find_one({"_id": order["link_id"]})

    # 3. Match @username (DB first, then Telegram API)
    if not target_user_id:
        uname = q[1:].lower() if q.startswith("@") else q.lower()
        user_doc = users_col.find_one({"username": {"$regex": f"^{uname}$", "$options": "i"}})
        if user_doc and user_doc.get("_id"):
            target_user_id = int(user_doc["_id"])
        elif q.startswith("@"):
            try:
                chat = await context.bot.get_chat(q)
                target_user_id = int(chat.id)
            except Exception:
                target_user_id = None

        if target_user_id and not order:
            order = orders_col.find_one({"user_id": target_user_id}, sort=[("created_at", -1)])
        if order and order.get("link_id"):
            link_data = links_col.find_one({"_id": order["link_id"]})

    # Fallback: latest created link/batch so force delivery still works even without prior order/check
    if not link_data:
        link_data = links_col.find_one(sort=[("_id", -1)])

    return target_user_id, order, link_data


async def approve_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        return
    if not context.args:
        await update.message.reply_text("Usage: /approve &lt;OrderID / UserID / @username / TxnID&gt;", parse_mode="HTML")
        return

    raw_query = " ".join(context.args).strip()
    target_user_id, order, link_data = await _resolve_approve_target(context, raw_query)

    if not target_user_id:
        await update.message.reply_text(
            f"❌ Could not resolve <code>{esc(raw_query)}</code>. Use numeric User ID or Order/Txn ID.",
            parse_mode="HTML",
        )
        return

    if not link_data or not link_data.get("items"):
        await update.message.reply_text("❌ No files/items found in database to deliver.", parse_mode="HTML")
        return

    if order:
        orders_col.update_one(
            {"_id": order["_id"]},
            {"$set": {"status": "approved", "force_approved_by_query": raw_query}},
        )
        order_ref = order["_id"]
    else:
        order_ref = f"MANUAL-{gen_id(6).upper()}"
        orders_col.insert_one({
            "_id": order_ref,
            "user_id": target_user_id,
            "username": "N/A",
            "name": "Manual Override",
            "link_id": link_data["_id"],
            "batch_name": link_data["name"],
            "amount": link_data.get("amount", get_setting("amount", 10)),
            "proof_value": raw_query,
            "status": "approved",
            "created_at": datetime.utcnow(),
        })

    users_col.update_one(
        {"_id": target_user_id},
        {"$set": {"manual_approved": True}},
        upsert=True,
    )

    try:
        await context.bot.send_message(
            chat_id=target_user_id,
            text=(
                f"🎉 <b>Your payment has been approved!</b>\n"
                f"📁 <b>File / Batch:</b> {esc(link_data['name'])}\n\n"
                f"Delivering your files below 👇"
            ),
            parse_mode="HTML",
        )

        for item in link_data.get("items", []):
            await context.bot.copy_message(
                chat_id=target_user_id,
                from_chat_id=item["chat_id"],
                message_id=item["message_id"],
            )

        await update.message.reply_text(
            f"✅ Force approved <code>{esc(order_ref)}</code> and files sent to user <code>{target_user_id}</code>!",
            parse_mode="HTML",
        )
    except Exception as e:
        await update.message.reply_text(
            f"⚠️ Force approved <code>{esc(order_ref)}</code>, but failed to deliver files: <code>{esc(e)}</code>",
            parse_mode="HTML",
        )


async def deliver_order(context: ContextTypes.DEFAULT_TYPE, order_id: str, reply_msg=None):
    order = orders_col.find_one({"_id": order_id})
    if not order:
        if reply_msg:
            await reply_msg.reply_text("❌ Order not found.")
        return False
    if order["status"] == "approved":
        if reply_msg:
            await reply_msg.reply_text("ℹ️ This order is already approved.")
        return False

    link_data = links_col.find_one({"_id": order["link_id"]})
    if not link_data:
        if reply_msg:
            await reply_msg.reply_text("❌ Associated file/batch data not found.")
        return False

    user_id = order["user_id"]
    orders_col.update_one({"_id": order_id}, {"$set": {"status": "approved"}})

    try:
        await context.bot.send_message(
            chat_id=user_id,
            text=(
                f"🎉 <b>Your payment has been approved!</b>\n"
                f"📁 <b>File / Batch:</b> {esc(link_data['name'])}\n\n"
                f"Delivering your files below 👇"
            ),
            parse_mode="HTML",
        )

        for item in link_data.get("items", []):
            await context.bot.copy_message(
                chat_id=user_id,
                from_chat_id=item["chat_id"],
                message_id=item["message_id"],
            )

        if reply_msg:
            await reply_msg.reply_text(f"✅ Order <code>{esc(order_id)}</code> approved and files sent to user <code>{user_id}</code>!", parse_mode="HTML")
        return True
    except Exception as e:
        if reply_msg:
            await reply_msg.reply_text(f"⚠️ Order approved, but failed to deliver files: <code>{esc(e)}</code>", parse_mode="HTML")
        return False


# ================= CALLBACKS =================

async def callback_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    data = query.data
    uid = query.from_user.id

    if data.startswith("checkpay_"):
        link_id = data.split("_", 1)[1]
        link_data = links_col.find_one({"_id": link_id})
        if not link_data:
            await query.answer("This link is invalid or expired.", show_alert=True)
            return

        user = query.from_user
        order_id = f"ORD{gen_id(6).upper()}"
        amount = link_data.get("amount", get_setting("amount", 10))
        batch_name = link_data["name"]

        orders_col.insert_one({
            "_id": order_id,
            "user_id": uid,
            "username": user.username or "N/A",
            "name": user.first_name or "User",
            "link_id": link_id,
            "batch_name": batch_name,
            "amount": amount,
            "status": "pending",
            "created_at": datetime.utcnow(),
        })

        context.user_data["state"] = "awaiting_proof"
        context.user_data["pending_order_id"] = order_id

        await query.answer("Please send UTR number or screenshot.", show_alert=True)
        await query.message.reply_text(
            f"📌 <b>Order ID:</b> <code>{order_id}</code>\n\n"
            "🇮🇳 <b>पेमेंट कन्फ़र्म करने के लिए कृपया:</b>\n"
            "• <b>12-अंकों का UTR / Ref नंबर</b> भेजें, <b>या</b>\n"
            "• <b>Payment Screenshot (SS)</b> अपलोड करें।\n\n"
            "🇬🇧 <b>To confirm your payment, please send:</b>\n"
            "• Your <b>12-digit UTR / Ref number</b>, <b>OR</b>\n"
            "• Your <b>Payment Screenshot (SS)</b>.\n\n"
            "<i>Send /cancel to abort.</i>",
            parse_mode="HTML",
        )
        return

    if uid != ADMIN_ID:
        await query.answer("Only the admin can use this button.", show_alert=True)
        return

    if data.startswith("approve_"):
        order_id = data.split("_", 1)[1]
        ok = await deliver_order(context, order_id)
        if ok:
            current_txt = query.message.text or query.message.caption or ""
            new_txt = current_txt + "\n\n✅ <b>APPROVED &amp; SENT</b>"
            if query.message.text:
                await query.message.edit_text(text=new_txt, parse_mode="HTML")
            else:
                await query.message.edit_caption(caption=new_txt, parse_mode="HTML")
            await query.answer("Approved! Files delivered.", show_alert=True)
        else:
            await query.answer("Already approved or an error occurred.", show_alert=True)

    elif data.startswith("reject_"):
        order_id = data.split("_", 1)[1]
        order = orders_col.find_one({"_id": order_id})
        if not order or order["status"] not in ("pending", "proof_submitted"):
            await query.answer("This order is not pending.", show_alert=True)
            return

        orders_col.update_one({"_id": order_id}, {"$set": {"status": "rejected"}})
        try:
            await context.bot.send_message(
                chat_id=order["user_id"],
                text=(
                    "❌ <b>Your payment was rejected by the admin.</b>\n"
                    "आपका पेमेंट अस्वीकार कर दिया गया है। कृपया सही UTR नंबर या स्पष्ट Screenshot के साथ पुनः प्रयास करें।"
                ),
                parse_mode="HTML",
            )
        except Exception:
            pass

        current_txt = query.message.text or query.message.caption or ""
        new_txt = current_txt + "\n\n❌ <b>REJECTED</b>"
        if query.message.text:
            await query.message.edit_text(text=new_txt, parse_mode="HTML")
        else:
            await query.message.edit_caption(caption=new_txt, parse_mode="HTML")
        await query.answer("Order rejected.", show_alert=True)


# ================= MESSAGE HANDLER =================

async def message_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.message
    if not msg:
        return
    uid = update.effective_user.id
    user = update.effective_user
    state = context.user_data.get("state")

    # --- ADMIN WORKFLOWS ---
    if uid == ADMIN_ID and state in ("awaiting_qr", "genlink_name", "genlink_item", "batch_name", "batch_items"):
        if state == "awaiting_qr":
            if msg.photo:
                set_setting("qr_photo", msg.photo[-1].file_id)
                context.user_data.clear()
                await msg.reply_text("✅ QR code updated successfully!")
            else:
                await msg.reply_text("❌ Please send a photo for the QR code.")
            return

        if state == "genlink_name":
            if not msg.text:
                await msg.reply_text("Please send a text name.")
                return
            context.user_data["gen_name"] = msg.text.strip()
            context.user_data["state"] = "genlink_item"
            await msg.reply_text(
                f"👍 Name saved: <b>{esc(context.user_data['gen_name'])}</b>\n"
                "Now send or forward the <b>file, video, document, or message</b>:",
                parse_mode="HTML",
            )
            return

        if state == "genlink_item":
            link_id = gen_id(8)
            name = context.user_data.get("gen_name", "File")
            amount = get_setting("amount", 10)
            links_col.insert_one({
                "_id": link_id,
                "name": name,
                "items": [{"chat_id": msg.chat_id, "message_id": msg.message_id}],
                "amount": amount,
            })
            context.user_data.clear()
            link = f"https://t.me/{context.bot.username}?start={link_id}"
            await msg.reply_text(
                f"✅ <b>Payment Link Ready!</b>\n\n"
                f"📁 <b>Name:</b> {esc(name)}\n"
                f"💰 <b>Amount:</b> ₹{esc(amount)}\n"
                f"🔗 <b>Link:</b> <code>{esc(link)}</code>",
                parse_mode="HTML",
            )
            return

        if state == "batch_name":
            if not msg.text:
                await msg.reply_text("Please send a text name for the batch.")
                return
            context.user_data["batch_name"] = msg.text.strip()
            context.user_data["batch_items"] = []
            context.user_data["state"] = "batch_items"
            await msg.reply_text(
                f"👍 Batch name saved: <b>{esc(context.user_data['batch_name'])}</b>\n"
                "Send each file/message one by one.\n"
                "Send /done when finished.",
                parse_mode="HTML",
            )
            return

        if state == "batch_items":
            context.user_data["batch_items"].append({
                "chat_id": msg.chat_id,
                "message_id": msg.message_id,
            })
            count = len(context.user_data["batch_items"])
            await msg.reply_text(f"📥 Item #{count} saved! Send more or type /done.")
            return

    # --- USER PROOF SUBMISSION (UTR OR SCREENSHOT) ---
    if state == "awaiting_proof":
        order_id = context.user_data.get("pending_order_id")
        order = orders_col.find_one({"_id": order_id, "user_id": uid})
        if not order:
            context.user_data.clear()
            await msg.reply_text("❌ Order not found. Please open the link again.")
            return

        proof_type = None
        proof_value = None

        if msg.photo:
            proof_type = "screenshot"
            proof_value = msg.photo[-1].file_id
        elif msg.text and msg.text.strip():
            candidate = msg.text.strip()
            if len(candidate) < 6:
                await msg.reply_text(
                    "⚠️ Please send a valid <b>UTR number</b> OR a <b>payment screenshot (SS)</b>.\n"
                    "कृपया सही <b>UTR नंबर</b> या <b>Screenshot (SS)</b> भेजें।",
                    parse_mode="HTML",
                )
                return
            proof_type = "utr"
            proof_value = candidate
        else:
            await msg.reply_text(
                "⚠️ Please send your <b>UTR number</b> or <b>payment screenshot (SS)</b>.\n"
                "कृपया अपना <b>UTR नंबर</b> या <b>Screenshot</b> भेजें।",
                parse_mode="HTML",
            )
            return

        orders_col.update_one(
            {"_id": order_id},
            {"$set": {
                "status": "proof_submitted",
                "proof_type": proof_type,
                "proof_value": proof_value,
                "proof_at": datetime.utcnow(),
            }},
        )
        context.user_data.clear()

        await msg.reply_text(
            f"✅ <b>Proof received!</b> / आपका प्रमाण प्राप्त हो गया है।\n"
            f"🆔 <b>Order ID:</b> <code>{esc(order_id)}</code>\n"
            "Admin will verify and deliver your files shortly.",
            parse_mode="HTML",
        )

        admin_text = (
            f"🔔 <b>Payment Proof Submitted</b>\n\n"
            f"📁 <b>File / Batch:</b> <code>{esc(order['batch_name'])}</code>\n"
            f"💰 <b>Amount:</b> ₹{esc(order['amount'])}\n"
            f"👤 <b>Name:</b> {esc(user.first_name or 'N/A')}\n"
            f"🔗 <b>Username:</b> @{esc(user.username) if user.username else 'N/A'}\n"
            f"🆔 <b>User ID:</b> <code>{uid}</code>\n"
            f"📦 <b>Order ID:</b> <code>{esc(order_id)}</code>\n"
            f"🧾 <b>Proof Type:</b> {esc(proof_type.upper())}"
        )
        if proof_type == "utr":
            admin_text += f"\n🔢 <b>UTR / Ref:</b> <code>{esc(proof_value)}</code>"

        admin_kb = InlineKeyboardMarkup([
            [
                InlineKeyboardButton("✅ Approve", callback_data=f"approve_{order_id}"),
                InlineKeyboardButton("❌ Reject", callback_data=f"reject_{order_id}"),
            ]
        ])

        if proof_type == "screenshot":
            await context.bot.send_photo(
                chat_id=ADMIN_ID,
                photo=proof_value,
                caption=admin_text,
                parse_mode="HTML",
                reply_markup=admin_kb,
            )
        else:
            await context.bot.send_message(
                chat_id=ADMIN_ID,
                text=admin_text,
                parse_mode="HTML",
                reply_markup=admin_kb,
            )


def main():
    app = ApplicationBuilder().token(BOT_TOKEN).post_init(post_init).build()

    app.add_handler(CommandHandler("start", start_cmd))
    app.add_handler(CommandHandler("help", help_cmd))
    app.add_handler(CommandHandler("cancel", cancel_cmd))
    app.add_handler(CommandHandler("setupi", setupi_cmd))
    app.add_handler(CommandHandler("setamount", setamount_cmd))
    app.add_handler(CommandHandler("setqr", setqr_cmd))
    app.add_handler(CommandHandler("genlink", genlink_cmd))
    app.add_handler(CommandHandler("batch", batch_cmd))
    app.add_handler(CommandHandler("done", done_cmd))
    app.add_handler(CommandHandler("stats", stats_cmd))
    app.add_handler(CommandHandler("approve", approve_cmd))

    app.add_handler(CallbackQueryHandler(callback_handler))
    app.add_handler(MessageHandler(~filters.COMMAND, message_handler))

    print("Bot is running...")
    app.run_polling()


if __name__ == "__main__":
    main()
