import re
import uuid
import string
import random
import logging
from datetime import datetime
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

# फर्जी या उदाहरण UTR ब्लॉक करने की लिस्ट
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

# ================= COMMANDS =================

async def start_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    users_col.update_one(
        {"_id": user.id},
        {"$set": {"name": user.first_name, "username": user.username}},
        upsert=True,
    )

    # अगर किसी लिंक के साथ /start <link_id> आया है
    if context.args:
        link_id = context.args[0].strip()
        link_data = links_col.find_one({"_id": link_id})
        if not link_data:
            await update.message.reply_text("❌ यह लिंक अमान्य (Invalid) या डिलीट हो चुका है।")
            return

        upi_id = get_setting("upi_id", "UPI अभी सेट नहीं है")
        qr_photo = get_setting("qr_photo")
        amount = link_data.get("amount", get_setting("amount", 10))
        batch_name = link_data["name"]

        caption = (
            f"📁 **फाइल / बैच:** `{batch_name}`\n"
            f"💰 **पेमेंट अमाउंट (Amount):** **₹{amount}**\n\n"
            f"📲 **UPI ID:** `{upi_id}`\n"
            f"*(ऊपर दी गई UPI ID कॉपी करें या QR कोड स्कैन करके ₹{amount} पे करें)*\n\n"
            f"✅ पेमेंट करने के बाद नीचे **'Check Status / Confirm Payment'** बटन पर क्लिक करें।"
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
            f"👋 नमस्ते **{user.first_name}**!\n\n"
            "फाइल या बैच पाने के लिए कृपया दिए गए लिंक पर क्लिक करें।\n"
            "कमांड्स जानने के लिए `/help` भेजें।",
            parse_mode="Markdown",
        )

async def help_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    if uid == ADMIN_ID:
        text = (
            "**🤖 एडमिन कमांड्स:**\n\n"
            "🔹 `/start` - बॉट शुरू करें\n"
            "🔹 `/genlink` - सिंगल फाइल/मैसेज का लिंक बनाएं (नाम के साथ)\n"
            "🔹 `/batch` - मल्टीपल फाइल्स/मैसेज का बैच लिंक बनाएं (नाम के साथ)\n"
            "🔹 `/done` - बैच की फाइल्स भेजने के बाद लिंक जनरेट करें\n"
            "🔹 `/setupi <upi_id>` - अपनी UPI ID सेट करें\n"
            "🔹 `/setqr` - QR कोड की फोटो सेट करें\n"
            "🔹 `/setamount <रकम>` - पेमेंट अमाउंट सेट करें (जैसे `/setamount 10`)\n"
            "🔹 `/approve <UTR / OrderID / UserID>` - मैन्युअली अप्रूव करें\n"
            "🔹 `/stats` - यूजर्स और ऑर्डर्स की जानकारी\n"
            "🔹 `/cancel` - चालू प्रोसेस कैंसिल करें"
        )
    else:
        text = (
            "**👋 मदद (Help):**\n\n"
            "1. फाइल/बैच लिंक पर क्लिक करें।\n"
            "2. दिए गए QR कोड या UPI ID पर तय अमाउंट पे करें।\n"
            "3. **'Check Status / Confirm Payment'** बटन दबाएं।\n"
            "4. अपना **12 अंकों का UTR नंबर** या **स्क्रीनशॉट** भेजें।\n"
            "5. अप्रूव होते ही फाइल/बैच आपको मिल जाएगा।"
        )
    await update.message.reply_text(text, parse_mode="Markdown")

async def cancel_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data.clear()
    await update.message.reply_text("✅ चालू प्रोसेस कैंसिल कर दिया गया है।")

async def setupi_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        return
    if not context.args:
        current = get_setting("upi_id", "सेट नहीं है")
        await update.message.reply_text(f"उपयोग: `/setupi name@upi`\nवर्तमान UPI: `{current}`", parse_mode="Markdown")
        return
    upi_id = context.args[0].strip()
    set_setting("upi_id", upi_id)
    await update.message.reply_text(f"✅ UPI ID सेव हो गई:\n`{upi_id}`", parse_mode="Markdown")

async def setamount_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        return
    if not context.args or not context.args[0].isdigit():
        current = get_setting("amount", 10)
        await update.message.reply_text(f"उपयोग: `/setamount 10`\nवर्तमान अमाउंट: `₹{current}`", parse_mode="Markdown")
        return
    amt = int(context.args[0])
    set_setting("amount", amt)
    await update.message.reply_text(f"✅ नया अमाउंट सेट हो गया: **₹{amt}**", parse_mode="Markdown")

async def setqr_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        return
    if update.message.reply_to_message and update.message.reply_to_message.photo:
        file_id = update.message.reply_to_message.photo[-1].file_id
        set_setting("qr_photo", file_id)
        await update.message.reply_text("✅ नया QR कोड सेव हो गया है!")
    else:
        context.user_data["state"] = "awaiting_qr"
        await update.message.reply_text("कृपया अब अपने **QR कोड की फोटो** भेजें। (रद्द करने के लिए `/cancel`)", parse_mode="Markdown")

async def genlink_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        return
    context.user_data["state"] = "genlink_name"
    await update.message.reply_text("📝 इस लिंक/फाइल का **नाम (Name)** लिखकर भेजें (ताकि पेमेंट आने पर पहचान हो सके):")

async def batch_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        return
    context.user_data["state"] = "batch_name"
    await update.message.reply_text("📝 इस बैच (Batch) का **नाम (Name)** लिखकर भेजें:")

async def done_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        return
    if context.user_data.get("state") != "batch_items":
        await update.message.reply_text("कोई बैच चालू नहीं है। पहले `/batch` भेजें।")
        return

    items = context.user_data.get("batch_items", [])
    if not items:
        await update.message.reply_text("❌ आपने कोई फाइल या मैसेज नहीं भेजा! पहले आइटम भेजें या `/cancel` करें।")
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
        f"✅ **बैच लिंक तैयार है!**\n\n"
        f"📁 **नाम:** {name}\n"
        f"📦 **कुल आइटम:** {len(items)}\n"
        f"💰 **अमाउंट:** ₹{amount}\n"
        f"🔗 **लिंक:** `{link}`",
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
        f"**📊 बॉट आँकड़े:**\n\n"
        f"👥 कुल यूजर्स: `{total_users}`\n"
        f"🔗 कुल लिंक्स/बैच: `{total_links}`\n"
        f"⏳ पेंडिंग ऑर्डर्स: `{pending}`\n"
        f"✅ अप्रूव्ड ऑर्डर्स: `{approved}`",
        parse_mode="Markdown",
    )

async def approve_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        return
    if not context.args:
        await update.message.reply_text("उपयोग: `/approve <UTR / OrderID / UserID>`", parse_mode="Markdown")
        return

    query = context.args[0].strip()
    or_conditions = [{"_id": query}, {"utr": query}]
    if query.isdigit():
        or_conditions.append({"user_id": int(query)})

    order = orders_col.find_one({"$or": or_conditions, "status": "pending"}, sort=[("created_at", -1)])
    if not order:
        await update.message.reply_text(f"❌ `{query}` के लिए कोई पेंडिंग ऑर्डर नहीं मिला।", parse_mode="Markdown")
        return

    await deliver_order(context, order["_id"], update.message)

async def deliver_order(context: ContextTypes.DEFAULT_TYPE, order_id: str, reply_msg=None):
    order = orders_col.find_one({"_id": order_id})
    if not order:
        if reply_msg:
            await reply_msg.reply_text("❌ ऑर्डर नहीं मिला।")
        return False
    if order["status"] == "approved":
        if reply_msg:
            await reply_msg.reply_text("ℹ️ यह ऑर्डर पहले ही अप्रूव हो चुका है।")
        return False

    link_data = links_col.find_one({"_id": order["link_id"]})
    if not link_data:
        if reply_msg:
            await reply_msg.reply_text("❌ इस ऑर्डर का लिंक/डेटा नहीं मिला।")
        return False

    user_id = order["user_id"]
    orders_col.update_one({"_id": order_id}, {"$set": {"status": "approved"}})

    try:
        await context.bot.send_message(
            chat_id=user_id,
            text=(
                f"🎉 **आपका पेमेंट अप्रूव हो गया है!**\n"
                f"📁 **फाइल / बैच:** {link_data['name']}\n\n"
                f"आपकी फाइल्स/मैसेज नीचे भेजे जा रहे हैं 👇"
            ),
            parse_mode="Markdown",
        )

        # स्टोर किए गए मैसेज/फाइल्स को यूजर को कॉपी करें
        for item in link_data.get("items", []):
            await context.bot.copy_message(
                chat_id=user_id,
                from_chat_id=item["chat_id"],
                message_id=item["message_id"],
            )

        if reply_msg:
            await reply_msg.reply_text(f"✅ ऑर्डर `{order_id}` अप्रूव हो गया और फाइल्स यूजर `{user_id}` को भेज दी गईं!", parse_mode="Markdown")
        return True
    except Exception as e:
        if reply_msg:
            await reply_msg.reply_text(f"⚠️ अप्रूव हुआ लेकिन यूजर को भेजने में एरर आया: `{e}`", parse_mode="Markdown")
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
            "🧾 **पेमेंट कन्फर्मेशन / स्टेटस चेक**\n\n"
            "कृपया अपना **12 अंकों का UTR नंबर** भेजें या **पेमेंट का स्क्रीनशॉट** भेजें।\n"
            "Please send your **12-digit UTR number** or **Payment Screenshot**.\n\n"
            "⚠️ *नोट: कृपया कोई उदाहरण (Example) या पुराना/रिपीट UTR न भेजें।*\n"
            "*(कैंसिल करने के लिए `/cancel` लिखें)*",
            parse_mode="Markdown",
        )
        return

    if uid != ADMIN_ID:
        await query.answer("केवल एडमिन इस बटन का उपयोग कर सकता है।", show_alert=True)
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
            await query.answer("अप्रूव हो गया! फाइल्स भेज दी गईं।", show_alert=True)
        else:
            await query.answer("पहले से अप्रूव है या कोई एरर आया।", show_alert=True)

    elif data.startswith("reject_"):
        order_id = data.split("_", 1)[1]
        order = orders_col.find_one({"_id": order_id})
        if not order or order["status"] != "pending":
            await query.answer("यह ऑर्डर पेंडिंग नहीं है।", show_alert=True)
            return

        orders_col.update_one({"_id": order_id}, {"$set": {"status": "rejected"}})
        try:
            await context.bot.send_message(
                chat_id=order["user_id"],
                text="❌ **आपका पेमेंट प्रूफ रिजेक्ट कर दिया गया है।**\nकृपया सही 12 अंकों का UTR नंबर या साफ स्क्रीनशॉट भेजें।",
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
        await query.answer("ऑर्डर रिजेक्ट कर दिया गया।", show_alert=True)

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
                await msg.reply_text("✅ नया QR कोड सफलतापूर्वक सेव हो गया है!")
            else:
                await msg.reply_text("❌ कृपया QR कोड की फोटो भेजें।")
            return

        if state == "genlink_name":
            if not msg.text:
                await msg.reply_text("कृपया टेक्स्ट में नाम लिखें।")
                return
            context.user_data["gen_name"] = msg.text.strip()
            context.user_data["state"] = "genlink_item"
            await msg.reply_text(
                f"👍 नाम सेव: **{context.user_data['gen_name']}**\n"
                "अब वह **फाइल, वीडियो, डॉक्यूमेंट या मैसेज** यहाँ भेजें या फॉरवर्ड करें:",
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
                f"✅ **लिंक तैयार है!**\n\n"
                f"📁 **नाम:** {name}\n"
                f"💰 **अमाउंट:** ₹{amount}\n"
                f"🔗 **लिंक:** `{link}`",
                parse_mode="Markdown",
            )
            return

        if state == "batch_name":
            if not msg.text:
                await msg.reply_text("कृपया टेक्स्ट में बैच का नाम लिखें।")
                return
            context.user_data["batch_name"] = msg.text.strip()
            context.user_data["batch_items"] = []
            context.user_data["state"] = "batch_items"
            await msg.reply_text(
                f"👍 बैच का नाम सेव: **{context.user_data['batch_name']}**\n"
                "अब एक-एक करके सारी फाइल्स/मैसेज यहाँ भेजें।\n"
                "पूरा होने पर **`/done`** भेजें।",
                parse_mode="Markdown",
            )
            return

        if state == "batch_items":
            context.user_data["batch_items"].append({
                "chat_id": msg.chat_id,
                "message_id": msg.message_id,
            })
            count = len(context.user_data["batch_items"])
            await msg.reply_text(f"📥 आइटम #{count} सेव हो गया! और भेजें या **`/done`** करें।", parse_mode="Markdown")
            return

    # --- USER PAYMENT PROOF WORKFLOW ---
    if state == "awaiting_proof":
        link_id = context.user_data.get("pay_link_id")
        link_data = links_col.find_one({"_id": link_id})
        if not link_data:
            context.user_data.clear()
            await msg.reply_text("❌ यह लिंक अब उपलब्ध नहीं है।")
            return

        utr_value = None
        is_photo = False

        if msg.photo:
            is_photo = True
            utr_value = f"Screenshot_{uuid.uuid4().hex[:6]}"
        elif msg.text:
            text_val = msg.text.strip()
            # सख्त जांच: बिल्कुल 12 अंकों का नंबर होना चाहिए
            if not re.fullmatch(r"\d{12}", text_val):
                await msg.reply_text(
                    "❌ **गलत UTR नंबर!**\n"
                    "कृपया ठीक **12 अंकों का नंबर** भेजें (बिना स्पेस/अक्षर के) या **पेमेंट का स्क्रीनशॉट** भेजें।",
                    parse_mode="Markdown",
                )
                return

            # एग्जांपल / फर्जी UTR ब्लॉक
            if text_val in BLOCKED_UTRS or len(set(text_val)) == 1:
                await msg.reply_text(
                    "🚫 **एग्जांपल या फर्जी UTR स्वीकार नहीं है!**\n"
                    "कृपया अपने पेमेंट ऐप से **असली 12 अंकों का UTR नंबर** भेजें।",
                    parse_mode="Markdown",
                )
                return

            # रिपीट / डुप्लीकेट UTR ब्लॉक
            if utr_col.find_one({"_id": text_val}):
                await msg.reply_text(
                    "⚠️ **यह UTR नंबर पहले ही इस्तेमाल किया जा चुका है!**\n"
                    "कृपया नया और सही UTR नंबर भेजें।",
                    parse_mode="Markdown",
                )
                return

            utr_value = text_val
            utr_col.insert_one({"_id": text_val, "user_id": uid})
        else:
            await msg.reply_text("❌ कृपया **12 अंकों का UTR नंबर** या **पेमेंट स्क्रीनशॉट** भेजें।")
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
            f"✅ **आपका पेमेंट प्रूफ सबमिट हो गया है!**\n"
            f"🆔 **Order ID:** `{order_id}`\n"
            f"कृपया प्रतीक्षा करें, एडमिन अप्रूव करते ही आपको फाइल/बैच मिल जाएगा।",
            parse_mode="Markdown",
        )

        # एडमिन को पूरी डिटेल्स के साथ नोटिफिकेशन
        admin_text = (
            f"🔔 **नया पेमेंट आया है!**\n\n"
            f"📁 **फाइल / बैच नाम:** `{batch_name}`\n"
            f"💰 **अमाउंट:** ₹{amount}\n"
            f"👤 **नाम:** {user.first_name or 'N/A'}\n"
            f"🔗 **यूजरनेम:** @{user.username if user.username else 'N/A'}\n"
            f"🆔 **User ID:** `{uid}`\n"
            f"🧾 **UTR / प्रूफ:** `{utr_value}`\n"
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
    app = ApplicationBuilder().token(BOT_TOKEN).build()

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
