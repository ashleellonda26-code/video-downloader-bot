import os
import re
import asyncio
import sqlite3
import tempfile
from pathlib import Path
from datetime import datetime, timezone
from urllib.parse import urlparse

import yt_dlp
from telegram import (
    Update,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    LabeledPrice,
)
from telegram.ext import (
    Application,
    CommandHandler,
    MessageHandler,
    CallbackQueryHandler,
    PreCheckoutQueryHandler,
    ContextTypes,
    filters,
)

TOKEN = os.getenv("BOT_TOKEN")
DB_PATH = os.getenv("DB_PATH", "/data/bot.db")

FREE_LIMIT = 3
PREMIUM_PRICE = 100
SUBSCRIPTION_PERIOD = 2592000
MAX_SIZE = 45 * 1024 * 1024

QUALITY_OPTIONS = {
    "360": "bestvideo[height<=360]+bestaudio/best[height<=360]/best",
    "480": "bestvideo[height<=480]+bestaudio/best[height<=480]/best",
    "720": "bestvideo[height<=720]+bestaudio/best[height<=720]/best",
    "1080": "bestvideo[height<=1080]+bestaudio/best[height<=1080]/best",
    "best": "bestvideo+bestaudio/best",
}


def db():
    Path(DB_PATH).parent.mkdir(parents=True, exist_ok=True)
    return sqlite3.connect(DB_PATH)


def init_db():
    with db() as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS users (
                user_id INTEGER PRIMARY KEY,
                downloads INTEGER DEFAULT 0,
                download_date TEXT
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS subscriptions (
                user_id INTEGER PRIMARY KEY,
                expires INTEGER DEFAULT 0,
                charge_id TEXT DEFAULT '',
                cancelled INTEGER DEFAULT 0
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS payments (
                charge_id TEXT PRIMARY KEY,
                user_id INTEGER,
                paid_at INTEGER
            )
        """)


def today():
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def subscription_status(user_id):
    with db() as conn:
        row = conn.execute(
            "SELECT expires FROM subscriptions WHERE user_id=?",
            (user_id,)
        ).fetchone()

    return bool(row and row[0] > int(datetime.now(timezone.utc).timestamp()))


def can_download(user_id):
    if subscription_status(user_id):
        return True

    with db() as conn:
        row = conn.execute(
            "SELECT downloads, download_date FROM users WHERE user_id=?",
            (user_id,)
        ).fetchone()

    if not row or row[1] != today():
        return True

    return row[0] < FREE_LIMIT


def record_download(user_id):
    with db() as conn:
        conn.execute("""
            INSERT INTO users (user_id, downloads, download_date)
            VALUES (?, 1, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                downloads = CASE
                    WHEN download_date = excluded.download_date
                    THEN downloads + 1 ELSE 1 END,
                download_date = excluded.download_date
        """, (user_id, today()))


def remaining_downloads(user_id):
    with db() as conn:
        row = conn.execute(
            "SELECT downloads, download_date FROM users WHERE user_id=?",
            (user_id,)
        ).fetchone()

    if not row or row[1] != today():
        return FREE_LIMIT

    return max(0, FREE_LIMIT - row[0])


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "👋 Welcome to Video Downloader Bot!\n\n"
        "Send me a public video link to begin.\n\n"
        "🎬 Video downloads\n"
        "🎵 MP3 audio downloads\n"
        "🎚 Quality selection\n\n"
        "🆓 Free: 3 successful downloads per day\n"
        "⭐ Premium: 100 Stars per month\n\n"
        "Commands:\n"
        "/plan - Check your plan\n"
        "/subscribe - Get Premium\n"
        "/cancel - Cancel Premium renewal\n\n"
        "Only download content you have permission to use."
    )


async def plan(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id

    if subscription_status(user_id):
        with db() as conn:
            row = conn.execute(
                "SELECT expires, cancelled FROM subscriptions WHERE user_id=?",
                (user_id,)
            ).fetchone()

        expiry = datetime.fromtimestamp(
            row[0], timezone.utc
        ).strftime("%Y-%m-%d %H:%M UTC")

        renewal = "Cancelled" if row[1] else "Active"
        await update.message.reply_text(
            f"⭐ Premium is active!\n"
            f"Expiry: {expiry}\n"
            f"Renewal: {renewal}"
        )
    else:
        await update.message.reply_text(
            "🆓 Your plan: Free\n"
            f"Downloads remaining today: {remaining_downloads(user_id)}/{FREE_LIMIT}\n\n"
            "⭐ Premium costs 100 Telegram Stars per month.\n"
            "Use /subscribe to upgrade."
        )


async def subscribe(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id

    if subscription_status(user_id):
        await update.message.reply_text(
            "⭐ You already have an active Premium subscription."
        )
        return

    try:
        link = await context.bot.create_invoice_link(
            title="Premium Monthly Subscription",
            description="Unlimited downloads for 30 days.",
            payload=f"premium:{user_id}",
            provider_token="",
            currency="XTR",
            prices=[LabeledPrice("Premium monthly plan", PREMIUM_PRICE)],
            subscription_period=SUBSCRIPTION_PERIOD,
        )

        keyboard = InlineKeyboardMarkup([[
            InlineKeyboardButton("⭐ Subscribe for 100 Stars", url=link)
        ]])

        await update.message.reply_text(
            "⭐ **Premium Subscription**\n\n"
            "Price: 100 Telegram Stars\n"
            "Duration: 30 days\n"
            "Benefits: Unlimited successful downloads\n\n"
            "Your subscription will renew automatically unless cancelled.",
            reply_markup=keyboard,
            parse_mode="Markdown"
        )

    except Exception as e:
        print("Invoice creation error:", e)
        await update.message.reply_text(
            "Sorry, I couldn't create the payment link. Please try again later."
        )


async def cancel_subscription(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE
):
    user_id = update.effective_user.id

    with db() as conn:
        row = conn.execute(
            "SELECT expires, charge_id, cancelled FROM subscriptions WHERE user_id=?",
            (user_id,)
        ).fetchone()

    if not row or row[0] <= int(datetime.now(timezone.utc).timestamp()):
        await update.message.reply_text("You don't have an active Premium subscription.")
        return

    if row[2]:
        await update.message.reply_text("Your renewal is already cancelled.")
        return

    if not row[1]:
        await update.message.reply_text(
            "Your subscription payment record is unavailable. Please contact the bot administrator."
        )
        return

    try:
        await context.bot.edit_user_star_subscription(
            user_id=user_id,
            telegram_payment_charge_id=row[1],
            is_canceled=True
        )

        with db() as conn:
            conn.execute(
                "UPDATE subscriptions SET cancelled=1 WHERE user_id=?",
                (user_id,)
            )

        await update.message.reply_text(
            "✅ Automatic renewal cancelled.\n"
            "Your Premium access remains active until its expiry date."
        )

    except Exception as e:
        print("Cancellation error:", e)
        await update.message.reply_text(
            "Unable to cancel renewal right now. Please try again later."
        )


async def pre_checkout(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE
):
    query = update.pre_checkout_query
    expected_payload = f"premium:{query.from_user.id}"

    if query.invoice_payload != expected_payload:
        await query.answer(
            ok=False,
            error_message="Invalid subscription payment."
        )
        return

    if query.currency != "XTR" or query.total_amount != PREMIUM_PRICE:
        await query.answer(
            ok=False,
            error_message="Incorrect payment amount."
        )
        return

    await query.answer(ok=True)


async def successful_payment(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE
):
    payment = update.message.successful_payment
    user_id = update.effective_user.id
    charge_id = payment.telegram_payment_charge_id

    if payment.invoice_payload != f"premium:{user_id}":
        await update.message.reply_text(
            "Payment received, but the subscription details could not be verified. Contact the administrator."
        )
        return

    if payment.currency != "XTR" or payment.total_amount != PREMIUM_PRICE:
        await update.message.reply_text(
            "Payment received, but the payment amount could not be verified. Contact the administrator."
        )
        return

    expiry = payment.subscription_expiration_date

    if not expiry:
        await update.message.reply_text(
            "Payment received, but Telegram did not provide a subscription expiry date. Contact the administrator."
        )
        return

    expiry_timestamp = int(expiry.timestamp())

    with db() as conn:
        existing = conn.execute(
            "SELECT charge_id FROM payments WHERE charge_id=?",
            (charge_id,)
        ).fetchone()

        if existing:
            await update.message.reply_text(
                "This payment has already been processed."
            )
            return

        conn.execute(
            "INSERT INTO payments (charge_id, user_id, paid_at) VALUES (?, ?, ?)",
            (charge_id, user_id, int(datetime.now(timezone.utc).timestamp()))
        )

        conn.execute("""
            INSERT INTO subscriptions (user_id, expires, charge_id, cancelled)
            VALUES (?, ?, ?, 0)
            ON CONFLICT(user_id) DO UPDATE SET
                expires=excluded.expires,
                charge_id=excluded.charge_id,
                cancelled=0
        """, (user_id, expiry_timestamp, charge_id))

    expiry_text = expiry.strftime("%Y-%m-%d %H:%M UTC")

    await update.message.reply_text(
        "🎉 Payment successful!\n\n"
        "⭐ Premium activated!\n"
        f"Your access expires: {expiry_text}\n\n"
        "You can now enjoy unlimited downloads."
    )


def download_media(url, folder, mode, quality):
    output = str(Path(folder) / "media.%(ext)s")

    options = {
        "outtmpl": output,
        "noplaylist": True,
        "max_filesize": MAX_SIZE,
        "quiet": True,
        "no_warnings": True,
        "socket_timeout": 30,
        "retries": 2,
    }

    if mode == "audio":
        options.update({
            "format": "bestaudio/best",
            "postprocessors": [{
                "key": "FFmpegExtractAudio",
                "preferredcodec": "mp3",
                "preferredquality": "192",
            }],
        })
    else:
        options.update({
            "format": QUALITY_OPTIONS.get(quality, QUALITY_OPTIONS["best"]),
            "merge_output_format": "mp4",
        })

    with yt_dlp.YoutubeDL(options) as ydl:
        ydl.download([url])

    files = [
        p for p in Path(folder).glob("media.*")
        if p.is_file()
    ]

    if not files:
        raise Exception("No output file was created.")

    file_path = files[0]

    if file_path.stat().st_size > MAX_SIZE:
        raise Exception("File is larger than 45 MB.")

    return file_path


async def handle_link(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE
):
    url = update.message.text.strip()
    parsed = urlparse(url)

    if (
        parsed.scheme not in ("http", "https")
        or not parsed.hostname
        or not re.match(r"^[a-zA-Z0-9.-]+$", parsed.hostname)
    ):
        await update.message.reply_text("Please send a valid public HTTP or HTTPS video link.")
        return

    context.user_data["download_url"] = url

    keyboard = InlineKeyboardMarkup([
        [
            InlineKeyboardButton("🎬 Video", callback_data="mode:video"),
            InlineKeyboardButton("🎵 MP3 Audio", callback_data="mode:audio"),
        ]
    ])

    await update.message.reply_text(
        "Choose your download type:",
        reply_markup=keyboard
    )


async def choose_mode(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE
):
    query = update.callback_query
    await query.answer()

    mode = query.data.split(":")[1]
    context.user_data["download_mode"] = mode

    if mode == "audio":
        await start_download(query, context, "audio", "best")
        return

    keyboard = InlineKeyboardMarkup([
        [
            InlineKeyboardButton("360p", callback_data="quality:360"),
            InlineKeyboardButton("480p", callback_data="quality:480"),
        ],
        [
            InlineKeyboardButton("720p", callback_data="quality:720"),
            InlineKeyboardButton("1080p", callback_data="quality:1080"),
        ],
        [
            InlineKeyboardButton("Best available", callback_data="quality:best"),
        ]
    ])

    await query.edit_message_text(
        "Select video quality:",
        reply_markup=keyboard
    )


async def choose_quality(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE
):
    query = update.callback_query
    await query.answer()

    quality = query.data.split(":")[1]
    await start_download(query, context, "video", quality)


async def start_download(query, context, mode, quality):
    user_id = query.from_user.id
    url = context.user_data.get("download_url")

    if not url:
        await query.edit_message_text("Please send your video link again.")
        return

    if not can_download(user_id):
        keyboard = InlineKeyboardMarkup([[
            InlineKeyboardButton("⭐ Get Premium - 100 Stars", callback_data="show_subscribe")
        ]])
        await query.edit_message_text(
            "🆓 You've used all 3 free downloads today.\n\n"
            "Upgrade to Premium for unlimited downloads!",
            reply_markup=keyboard
        )
        return

    await query.edit_message_text("⏳ Downloading your file. Please wait...")

    try:
        with tempfile.TemporaryDirectory() as folder:
            file_path = await asyncio.to_thread(
                download_media, url, folder, mode, quality
            )

            caption = (
                "🎵 Your MP3 is ready!"
                if mode == "audio"
                else f"🎬 Your video is ready! Quality: {quality}"
            )

            with open(file_path, "rb") as media:
                if mode == "audio":
                    await context.bot.send_audio(
                        chat_id=query.message.chat_id,
                        audio=media,
                        caption=caption,
                        filename="download.mp3"
                    )
                elif file_path.suffix.lower() == ".mp4":
                    await context.bot.send_video(
                        chat_id=query.message.chat_id,
                        video=media,
                        caption=caption
                    )
                else:
                    await context.bot.send_document(
                        chat_id=query.message.chat_id,
                        document=media,
                        caption=caption
                    )

        record_download(user_id)

        if not subscription_status(user_id):
            await context.bot.send_message(
                chat_id=query.message.chat_id,
                text=f"🆓 Free downloads remaining today: {remaining_downloads(user_id)}/{FREE_LIMIT}"
            )

        context.user_data.pop("download_url", None)

    except Exception as e:
        print("Download error:", e)
        await context.bot.send_message(
            chat_id=query.message.chat_id,
            text=(
                "❌ Download failed.\n"
                "The site may be unsupported, restricted, or the file may exceed 45 MB.\n"
                "Please try another public link."
            )
        )


async def show_subscribe(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE
):
    query = update.callback_query
    await query.answer()

    await subscribe_message(query, context)


async def subscribe_message(query, context):
    user_id = query.from_user.id

    try:
        link = await context.bot.create_invoice_link(
            title="Premium Monthly Subscription",
            description="Unlimited downloads for 30 days.",
            payload=f"premium:{user_id}",
            provider_token="",
            currency="XTR",
            prices=[LabeledPrice("Premium monthly plan", PREMIUM_PRICE)],
            subscription_period=SUBSCRIPTION_PERIOD,
        )

        keyboard = InlineKeyboardMarkup([[
            InlineKeyboardButton("⭐ Subscribe for 100 Stars", url=link)
        ]])

        await context.bot.send_message(
            chat_id=query.message.chat_id,
            text=(
                "⭐ Premium costs 100 Telegram Stars per month.\n"
                "Includes unlimited successful downloads."
            ),
            reply_markup=keyboard
        )

    except Exception as e:
        print("Invoice error:", e)
        await context.bot.send_message(
            chat_id=query.message.chat_id,
            text="Unable to create the subscription link. Please try again later."
        )


def main():
    if not TOKEN:
        raise RuntimeError("BOT_TOKEN environment variable is missing.")

    init_db()

    app = Application.builder().token(TOKEN).build()

    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("plan", plan))
    app.add_handler(CommandHandler("subscribe", subscribe))
    app.add_handler(CommandHandler("cancel", cancel_subscription))

    app.add_handler(PreCheckoutQueryHandler(pre_checkout))
    app.add_handler(
        MessageHandler(filters.SUCCESSFUL_PAYMENT, successful_payment)
    )

    app.add_handler(
        CallbackQueryHandler(choose_mode, pattern=r"^mode:")
    )
    app.add_handler(
        CallbackQueryHandler(choose_quality, pattern=r"^quality:")
    )
    app.add_handler(
        CallbackQueryHandler(show_subscribe, pattern=r"^show_subscribe$")
    )

    app.add_handler(
        MessageHandler(filters.TEXT & ~filters.COMMAND, handle_link)
    )

    print("Video Downloader Bot is running...")
    app.run_polling()


if __name__ == "__main__":
    main()
