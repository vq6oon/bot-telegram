"""Application setup, handler registration, and global error handling."""
import logging
from telegram.ext import (
    ApplicationBuilder,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)
from telegram.request import HTTPXRequest
from .config import BOT_TOKEN, TELEGRAM_API_BASE_URL, TELEGRAM_FILE_BASE_URL
from .handlers import admin, anime, changelog, drive, general, media, mirror, upscale, xdl
from .logging_setup import configure_logging
from .services import drive as drive_service


async def _global_error_handler(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    if context.error is None:
        return
    update_id = getattr(update, "update_id", "none")
    logging.error(
        "Unhandled error processing update %s: %s",
        update_id,
        drive_service.sanitize_error(context.error),
        exc_info=context.error if isinstance(context.error, BaseException) else True,
    )


def build_application():
    configure_logging()
    request = HTTPXRequest(connect_timeout=30, read_timeout=300, write_timeout=300)
    app = (
        ApplicationBuilder()
        .token(BOT_TOKEN)
        .base_url(TELEGRAM_API_BASE_URL)
        .base_file_url(TELEGRAM_FILE_BASE_URL)
        .request(request)
        .concurrent_updates(8)
        .build()
    )

    app.add_handler(CommandHandler("start", general.start))
    app.add_handler(CommandHandler("menu", general.menu))
    app.add_handler(CommandHandler("rules", general.rules))
    app.add_handler(CommandHandler("shorten", general.shorten))
    app.add_handler(CallbackQueryHandler(media.tiktok_callback_handler, pattern="^tt\\|"))
    app.add_handler(CommandHandler("convert", media.convert))
    app.add_handler(CommandHandler("yt", media.download_youtube_command))
    app.add_handler(CommandHandler("ytm", media.download_youtube_music_command))
    app.add_handler(CommandHandler("ig", media.download_instagram_command))
    app.add_handler(CommandHandler("tt", media.download_tiktok_command))
    app.add_handler(CommandHandler("anime", anime.download_anime_command))
    app.add_handler(CommandHandler("mirror", mirror.mirror))
    app.add_handler(CommandHandler("xdl", xdl.xdl))
    app.add_handler(CommandHandler("status", media.active_downloads_status))
    app.add_handler(CallbackQueryHandler(media.yt_callback_handler, pattern="^yt\\|"))
    app.add_handler(CallbackQueryHandler(anime.anime_callback_handler, pattern="^anime\\|"))
    app.add_handler(CommandHandler("id", general.get_id))
    app.add_handler(CommandHandler("github", general.github_command))
    app.add_handler(CommandHandler("contributor", general.contributor))
    app.add_handler(CommandHandler("changelog", changelog.changelog))
    app.add_handler(CommandHandler("uptime", admin.uptime))
    app.add_handler(CommandHandler("clearcache", admin.clearcache))
    app.add_handler(CommandHandler("whois", admin.whois))
    app.add_handler(CommandHandler("list", drive.list_drive_files))
    app.add_handler(CommandHandler("cleardrive", drive.clear_drive))
    app.add_handler(CommandHandler("checkdrive", drive.check_drive))
    app.add_handler(CommandHandler("upload", drive.upload))
    if hasattr(filters, "CaptionRegex"):
        app.add_handler(
            MessageHandler(
                filters.CaptionRegex(r"^/upload(?:@[A-Za-z0-9_]+)?(?:\s|$)"),
                drive.upload,
            )
        )
    app.add_handler(
        CallbackQueryHandler(
            drive.clear_drive_callback,
            pattern="^(confirm_clear_drive|cancel_clear_drive)$",
        )
    )

    app.add_handler(CommandHandler("upscale", upscale.upscale))
    if hasattr(filters, "CaptionRegex"):
        app.add_handler(MessageHandler(
            filters.CaptionRegex(r"^/upscale(?:@[A-Za-z0-9_]+)?(?:\s|$)"),
            upscale.upscale,
        ))

    if hasattr(app, "add_error_handler"):
        app.add_error_handler(_global_error_handler)

    return app


def main():
    app = build_application()
    logging.info("Bot started.")
    app.run_polling()
