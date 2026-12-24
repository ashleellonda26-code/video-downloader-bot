
import os
import asyncio
import tempfile
from pathlib import Path
from urllib.parse import urlparse

import yt_dlp
from telegram import Update
from telegram.ext import (
    Application,
    CommandHandler,
    MessageHandler,
    ContextTypes,
    filters,
)

TOKEN = os.getenv("BOT_TOKEN")
MAX_SIZE = 45 * 1024 * 1024


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "👋 Welcome to Video Downloader Bot!\n\n"
        "Send me a supported public video link.\n\n"
        "Only download videos you have permission to use."
    )


def download_video(url, folder):
    options = {
        "format": "best[filesize<45000000]/best",
        "outtmpl": str(Path(folder) / "video.%(ext)s"),
        "noplaylist": True,
        "max_filesize": MAX_SIZE,
        "quiet": True,
        "no_warnings": True,
    }

    with yt_dlp.YoutubeDL(options) as ydl:
        ydl.download([url])

    files = list(Path(folder).glob("video.*"))

    if not files:
        raise Exception("Video could not be downloaded.")

    file_path = files[0]

    if file_path.stat().st_size > MAX_SIZE:
        raise Exception("Video is too large (maximum 45 MB).")

    return file_path


async def handle_link(update: Update, context: ContextTypes.DEFAULT_TYPE):
    url = update.message.text.strip()

    parsed = urlparse(url)

    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        await update.message.reply_text("Please send a valid HTTP or HTTPS link.")
        return

    status = await update.message.reply_text("⏳ Processing your video...")

    try:
        with tempfile.TemporaryDirectory() as folder:
            file_path = await asyncio.to_thread(
                download_video, url, folder
            )

            with open(file_path, "rb") as video:
                if file_path.suffix.lower() == ".mp4":
                    await update.message.reply_video(
                        video=video,
                        caption="✅ Your video is ready!"
                    )
                else:
                    await update.message.reply_document(
                        document=video,
                        caption="✅ Your video is ready!"
                    )

        await status.delete()

    except Exception:
        await status.edit_text(
            "❌ Download failed.\n"
            "The link may be unsupported, restricted, "
            "or the video may be too large. Please try another link."
        )


def main():
    if not TOKEN:
        raise RuntimeError("BOT_TOKEN is missing!")

    app = Application.builder().token(TOKEN).build()

    app.add_handler(CommandHandler("start", start))
    app.add_handler(
        MessageHandler(filters.TEXT & ~filters.COMMAND, handle_link)
    )

    print("Video Downloader Bot is running...")
    app.run_polling()


if __name__ == "__main__":
    main()
