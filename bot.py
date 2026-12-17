import os
import re
import uuid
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
BOT_TOKEN = "9204754797:AAElb-r23G33eX4RTr5WJL5uWGhD2LaeDFM"
MONGO_URI = "mongodb+srv://n2665099_db_user:sagar_sagr@cluster0.2h1q2w8.mongodb.net/?appName=Cluster0&tlsAllowInvalidCertificates=true"
ADMIN_ID = 2065836523
# ==========================================

logging.basicConfig(level=logging.INFO)

# MongoDB Connection
mongo = MongoClient(MONGO_URI, tlsAllowInvalidCertificates=True)
db = mongo["ManualPayBot"]
links_col = db["links"]
users_col = db["users"]
settings_col = db["settings"]
orders_col = db["orders"]
utr_col = db["used_utrs"]

# Blocked fake/example UTR numbers
BLOCKED_UTRS = {
    "123456789012",
    "000000000000",
    "111111111111",
    "222222222222",
    "999999999999",
    "987654321098",
}

def get_setting(key, default=None):
    doc = settings_col.find_one({"_id": key})
    return doc["value"] if doc else default

def set_setting(key, value):
    settings_col.update_one({"_id": key}, {"$set": {"value": value}}, upsert=True)

def gen_id(length=8):
    chars = string.ascii_letters + string.digits
    return "".join(random.choice(chars) for _ in range(length))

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
            f"📁 **File / Batch:** `{batch_name}`\n"
            f"💰 **Amount to Pay:** **₹{amount}**\n\n"
            f"📲 **UPI ID:** `{upi_id}`\n"
            f"*(Tap the UPI ID to copy or scan the QR code and pay ₹{amount})*\n\n"
            f"✅ After completing payment, tap **Check Status / Confirm Payment** below."
        )

        keyboard = InlineKeyboardMarkup([
            [InlineKeyboardButton("✅ Check Status / Confirm Payment", callback_data=f"checkpay_{link_id}")]
        ])

        if qr_photo:
            await update.message.reply_photo(
                photo=qr_photo,
                caption=caption,
                parse_mode="Markdown",
                reply_markup=keyboard,
            )
        else:
            await update.message.reply_text(
                caption,
                parse_mode="Markdown",
                reply_markup=keyboard,
            )
    else:
        await update.message.reply_text(
            f"👋 Hello **{user.first_name}**!\n\n"
            "Please open a valid file or batch link to proceed with payment.\n"
            "Send `/help` for instructions.",
            parse_mode="Markdown",
        )

async def help_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    if uid == ADMIN_ID:
        text = (
            "**🤖 Admin Commands:**\n\n"
            "🔹 `/start` - Start bot or open link\n"
            "🔹 `/genlink` - Create a single file/item payment link with a name\n"
            "🔹 `/batch` - Create a multi-item batch payment link with a name\n"
            "🔹 `/done` - Finish batch creation and generate link\n"
            "🔹 `/setupi <upi_id>` - Set your UPI ID\n"
            "🔹 `/setqr` - Set your QR code image\n"
            "🔹 `/setamount <amount>` - Set payment amount (e.g. `/setamount 10`)\n"
            "🔹 `/approve <UTR / OrderID / UserID>` - Manually approve an order\n"
            "🔹 `/stats` - View total users, links, and orders\n"
            "🔹 `/cancel` - Cancel the active operation"
        )
    else:
        text = (
            "**👋 Help & Instructions:**\n\n"
            "1. Open the file or batch link.\n"
            "2. Pay the required amount via the provided QR code or UPI ID.\n"
            "3. Tap **Check Status / Confirm Payment**.\n"
            "4. Send your **12-digit UTR number** or **Payment Screenshot**.\n"
            "5. Once approved by the admin, your files will be delivered here automatically."
        )
    await update.message.reply_text(text, parse_mode="Markdown")

async def cancel_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data.clear()
    await update.message.reply_text("✅ Current operation cancelled.")

async def setupi_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        return
    if not context.args:
        current = get_setting("upi_id", "Not set")
        await update.message.reply_text(f"Usage: `/setupi name@upi`\nCurrent UPI: `{current}`", parse_mode="Markdown")
        return
    upi_id = context.args[0].strip()
    set_setting("upi_id", upi_id)
    await update.message.reply_text(f"✅ UPI ID updated:\n`{upi_id}`", parse_mode="Markdown")

async def setamount_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        return
    if not context.args or not context.args[0].isdigit():
        current = get_setting("amount", 10)
        await update.message.reply_text(f"Usage: `/setamount 10`\nCurrent Amount: `₹{current}`", parse_mode="Markdown")
        return
    amt = int(context.args[0])
    set_setting("amount", amt)
    await update.message.reply_text(f"✅ Payment amount set to: **₹{amt}**", parse_mode="Markdown")

async def setqr_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        return
    if update.message.reply_to_message and update.message.reply_to_message.photo:
        file_id = update.message.reply_to_message.photo[-1].file_id
        set_setting("qr_photo", file_id)
        await update.message.reply_text("✅ QR code image saved successfully!")
    else:
        context.user_data["state"] = "awaiting_qr"
        await update.message.reply_text("Please send your **QR code photo** now. (Send `/cancel` to abort)", parse_mode="Markdown")

async def genlink_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        return
    context.user_data["state"] = "genlink_name"
    await update.message.reply_text("📝 Enter a **name** for this file/link (for order identification):")

async def batch_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        return
    context.user_data["state"] = "batch_name"
    await update.message.reply_text("📝 Enter a **name** for this batch:")

async def done_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        return
    if context.user_data.get("state") != "batch_items":
        await update.message.reply_text("No active batch creation. Use `/batch` to start.")
        return

    items = context.user_data.get("batch_items", [])
    if not items:
        await update.message.reply_text("❌ No items added to the batch yet. Send items first or `/cancel`.")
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
        f"✅ **Batch Link Created!**\n\n"
        f"📁 **Name:** {name}\n"
        f"📦 **Total Items:** {len(items)}\n"
        f"💰 **Amount:** ₹{amount}\n"
        f"🔗 **Link:** `{link}`",
        parse_mode="Markdown",
    )

async def stats_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        return
    total_users = users_col.count_documents({})
    total_links = links_col.count_documents({})
    pending = orders_col.count_documents({"status": "pending"})
    approved = orders_col.count_documents({"status": "approved"})
    await update.message.reply_text(
        f"**📊 Bot Statistics:**\n\n"
        f"👥 Total Users: `{total_users}`\n"
        f"🔗 Total Links/Batches: `{total_links}`\n"
        f"⏳ Pending Orders: `{pending}`\n"
        f"✅ Approved Orders: `{approved}`",
        parse_mode="Markdown",
    )

async def approve_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        return
    if not context.args:
        await update.message.reply_text("Usage: `/approve <UTR / OrderID / UserID>`", parse_mode="Markdown")
        return

    query = context.args[0].strip()
    or_conditions = [{"_id": query}, {"utr": query}]
    if query.isdigit():
        or_conditions.append({"user_id": int(query)})

    order = orders_col.find_one({"$or": or_conditions, "status": "pending"}, sort=[("created_at", -1)])
    if not order:
        await update.message.reply_text(f"❌ No pending order found matching `{query}`.", parse_mode="Markdown")
        return

    await deliver_order(context, order["_id"], update.message)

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
                f"🎉 **Your payment has been approved!**\n"
                f"📁 **File / Batch:** {link_data['name']}\n\n"
                f"Delivering your files below 👇"
            ),
            parse_mode="Markdown",
        )

        for item in link_data.get("items", []):
            await context.bot.copy_message(
                chat_id=user_id,
                from_chat_id=item["chat_id"],
                message_id=item["message_id"],
            )

        if reply_msg:
            await reply_msg.reply_text(f"✅ Order `{order_id}` approved and files sent to user `{user_id}`!", parse_mode="Markdown")
        return True
    except Exception as e:
        if reply_msg:
            await reply_msg.reply_text(f"⚠️ Order approved, but failed to deliver files: `{e}`", parse_mode="Markdown")
        return False

# ================= CALLBACKS =================

async def callback_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    data = query.data
    uid = query.from_user.id

    if data.startswith("checkpay_"):
        link_id = data.split("_", 1)[1]
        context.user_data["state"] = "awaiting_proof"
        context.user_data["pay_link_id"] = link_id
        await query.answer()
        await query.message.reply_text(
            "🧾 **Payment Confirmation**\n\n"
            "Please send your **12-digit UTR number** or **Payment Screenshot**.\n\n"
            "⚠️ *Note: Do not send example/dummy numbers or previously used UTRs.*\n"
            "*(Send `/cancel` to cancel)*",
            parse_mode="Markdown",
        )
        return

    if uid != ADMIN_ID:
        await query.answer("Only the admin can use this button.", show_alert=True)
        return

    if data.startswith("approve_"):
        order_id = data.split("_", 1)[1]
        ok = await deliver_order(context, order_id)
        if ok:
            current_txt = query.message.caption or query.message.text or ""
            new_txt = current_txt + "\n\n✅ **APPROVED & SENT**"
            if query.message.photo:
                await query.message.edit_caption(caption=new_txt, parse_mode="Markdown")
            else:
                await query.message.edit_text(text=new_txt, parse_mode="Markdown")
            await query.answer("Approved! Files delivered.", show_alert=True)
        else:
            await query.answer("Already approved or an error occurred.", show_alert=True)

    elif data.startswith("reject_"):
        order_id = data.split("_", 1)[1]
        order = orders_col.find_one({"_id": order_id})
        if not order or order["status"] != "pending":
            await query.answer("This order is not pending.", show_alert=True)
            return

        orders_col.update_one({"_id": order_id}, {"$set": {"status": "rejected"}})
        try:
            await context.bot.send_message(
                chat_id=order["user_id"],
                text="❌ **Your payment verification was rejected.**\nPlease send a valid 12-digit UTR number or a clear payment screenshot.",
                parse_mode="Markdown",
            )
        except Exception:
            pass

        current_txt = query.message.caption or query.message.text or ""
        new_txt = current_txt + "\n\n❌ **REJECTED**"
        if query.message.photo:
            await query.message.edit_caption(caption=new_txt, parse_mode="Markdown")
        else:
            await query.message.edit_text(text=new_txt, parse_mode="Markdown")
        await query.answer("Order rejected.", show_alert=True)

# ================= MESSAGE HANDLER =================

async def message_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.message
    if not msg:
        return
    user = update.effective_user
    uid = user.id
    state = context.user_data.get("state")

    # --- ADMIN WORKFLOWS ---
    if uid == ADMIN_ID and state:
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
                f"👍 Name saved: **{context.user_data['gen_name']}**\n"
                "Now send or forward the **file, video, document, or message**:",
                parse_mode="Markdown",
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
                f"✅ **Payment Link Ready!**\n\n"
                f"📁 **Name:** {name}\n"
                f"💰 **Amount:** ₹{amount}\n"
                f"🔗 **Link:** `{link}`",
                parse_mode="Markdown",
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
                f"👍 Batch name saved: **{context.user_data['batch_name']}**\n"
                "Send each file/message one by one.\n"
                "Send **`/done`** when finished.",
                parse_mode="Markdown",
            )
            return

        if state == "batch_items":
            context.user_data["batch_items"].append({
                "chat_id": msg.chat_id,
                "message_id": msg.message_id,
            })
            count = len(context.user_data["batch_items"])
            await msg.reply_text(f"📥 Item #{count} saved! Send more or type **`/done`**.", parse_mode="Markdown")
            return

    # --- USER PAYMENT PROOF WORKFLOW ---
    if state == "awaiting_proof":
        link_id = context.user_data.get("pay_link_id")
        link_data = links_col.find_one({"_id": link_id})
        if not link_data:
            context.user_data.clear()
            await msg.reply_text("❌ This link is no longer available.")
            return

        utr_value = None
        is_photo = False

        if msg.photo:
            is_photo = True
            utr_value = f"Screenshot_{uuid.uuid4().hex[:6]}"
        elif msg.text:
            text_val = msg.text.strip()
            if not re.fullmatch(r"\d{12}", text_val):
                await msg.reply_text(
                    "❌ **Invalid UTR Number!**\n"
                    "Please enter an exact **12-digit number** (no spaces or letters) or send a **payment screenshot**.",
                    parse_mode="Markdown",
                )
                return

            if text_val in BLOCKED_UTRS or len(set(text_val)) == 1:
                await msg.reply_text(
                    "🚫 **Example or dummy UTR numbers are not allowed!**\n"
                    "Please enter a real **12-digit UTR number** from your payment app.",
                    parse_mode="Markdown",
                )
                return

            if utr_col.find_one({"_id": text_val}):
                await msg.reply_text(
                    "⚠️ **This UTR number has already been used!**\n"
                    "Please enter a new, valid UTR number.",
                    parse_mode="Markdown",
                )
                return

            utr_value = text_val
            utr_col.insert_one({"_id": text_val, "user_id": uid})
        else:
            await msg.reply_text("❌ Please send a **12-digit UTR number** or a **payment screenshot**.")
            return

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
            "utr": utr_value,
            "status": "pending",
            "created_at": datetime.utcnow(),
        })
        context.user_data.clear()

        await msg.reply_text(
            f"✅ **Payment proof submitted!**\n"
            f"🆔 **Order ID:** `{order_id}`\n"
            f"Please wait while the admin verifies your payment.",
            parse_mode="Markdown",
        )

        admin_text = (
            f"🔔 **New Payment Request**\n\n"
            f"📁 **File / Batch:** `{batch_name}`\n"
            f"💰 **Amount:** ₹{amount}\n"
            f"👤 **Name:** {user.first_name or 'N/A'}\n"
            f"🔗 **Username:** @{user.username if user.username else 'N/A'}\n"
            f"🆔 **User ID:** `{uid}`\n"
            f"🧾 **UTR / Proof:** `{utr_value}`\n"
            f"📦 **Order ID:** `{order_id}`"
        )
        admin_kb = InlineKeyboardMarkup([
            [
                InlineKeyboardButton("✅ Approve", callback_data=f"approve_{order_id}"),
                InlineKeyboardButton("❌ Reject", callback_data=f"reject_{order_id}"),
            ]
        ])

        if is_photo:
            await context.bot.send_photo(
                chat_id=ADMIN_ID,
                photo=msg.photo[-1].file_id,
                caption=admin_text,
                parse_mode="Markdown",
                reply_markup=admin_kb,
            )
        else:
            await context.bot.send_message(
                chat_id=ADMIN_ID,
                text=admin_text,
                parse_mode="Markdown",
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
