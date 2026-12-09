"""Send X/Twitter media directly to Telegram."""
import asyncio
import logging
import shutil

from ..services.x import QUALITIES, download_x, status_id
from ..services.job_tracker import get_download_semaphore

FORMAT_HINT = "Format: /xdl <url> [360|480|720|1080|best]"


async def xdl(update, context):
    if not update.message:
        return
    args = list(context.args or [])
    if not 1 <= len(args) <= 2:
        return await update.message.reply_text(FORMAT_HINT)
    url = args[0]
    quality = args[1] if len(args) == 2 else "best"
    try:
        status_id(url)
        if quality not in QUALITIES:
            raise ValueError("Quality must be 360, 480, 720, 1080, or best.")
    except ValueError as exc:
        return await update.message.reply_text(f"✗ {exc}\n{FORMAT_HINT}")
    status = await update.message.reply_text("· Downloading X media...")
    result = None
    try:
        async with get_download_semaphore():
            result = await asyncio.to_thread(download_x, url, quality)
        await status.edit_text("· Sending media...")
        for index, item in enumerate(result["items"]):
            with open(item["filePath"], "rb") as media:
                caption = result["text"] if index == 0 else None
                if item["type"] == "video":
                    await update.message.reply_video(video=media, caption=caption, supports_streaming=True, read_timeout=120, write_timeout=120)
                else:
                    await update.message.reply_photo(photo=media, caption=caption, read_timeout=120, write_timeout=120)
        await status.delete()
    except Exception as exc:
        logging.warning("[XDL] Failed: %s", exc)
        detail = str(exc) if isinstance(exc, ValueError) else "Failed to download or send X media. Try again later."
        await status.edit_text(f"✗ {detail}")
    finally:
        if result:
            shutil.rmtree(result["directory"], ignore_errors=True)
