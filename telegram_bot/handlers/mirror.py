"""Handler for /mirror: copy a SourceForge release into Google Drive."""
import asyncio
import logging
import time
import uuid

from telegram import Update
from telegram.ext import ContextTypes

from ..config import DRIVE_FOLDER_ID
from ..services.job_tracker import (
    add_job,
    get_download_semaphore,
    remove_job,
    update_job,
)
from ..services.sourceforge import (
    SourceForgeUrlError,
    download_sourceforge_file,
    is_sourceforge_url,
    mirror_error_text,
    parse_sourceforge_url,
    remove_downloaded_file,
)
from .drive import deliver_fresh_message
from .media import _safe_edit_text, _safe_user, _upload_to_drive_guarded

FORMAT_HINT = (
    "Format: /mirror <link sourceforge>\n"
    "· example: /mirror https://sourceforge.net/projects/sevenzip/files/7-Zip/26.06/7z2606-linux-x64.tar.xz/download"
)


def _format_size(num: int | None) -> str:
    val = float(max(0, num or 0))
    for unit in ("B", "KB", "MB", "GB"):
        if val < 1024:
            return f"{val:.1f} {unit}"
        val /= 1024
    return f"{val:.1f} TB"


async def mirror(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.message:
        return

    args = list(context.args or [])
    if not args:
        return await update.message.reply_text(FORMAT_HINT)

    url = args[0].strip()
    if not is_sourceforge_url(url):
        return await update.message.reply_text(f"✗ Send a SourceForge link.\n{FORMAT_HINT}")
    try:
        info = parse_sourceforge_url(url)
    except SourceForgeUrlError as exc:
        return await update.message.reply_text(f"✗ {exc}\n{FORMAT_HINT}")

    if not DRIVE_FOLDER_ID:
        return await update.message.reply_text(
            "✗ Google Drive folder is not configured. Set DRIVE_FOLDER_ID in .env."
        )

    user_tag = _safe_user(update)
    chat_id = getattr(update.message, "chat_id", None)
    reply_to = getattr(update.message, "message_id", None)
    job_id = uuid.uuid4().hex[:4]
    label = info["fileName"]

    logging.info("[MIRROR] %s requested %s/%s", user_tag, info["project"], info["path"])
    status = await update.message.reply_text("· Resolving SourceForge link...")
    add_job(job_id, user_tag, label)

    loop = asyncio.get_running_loop()
    last_edit = [0.0]

    def _on_progress(written: int, total: int | None) -> None:
        now = time.time()
        if now - last_edit[0] < 4.0 and not (total and written >= total):
            return
        last_edit[0] = now
        if total:
            pct = min(100, int(written * 100 / total))
            update_job(job_id, stage="Downloading", progress=pct)
            text = f"· Downloading from SourceForge... {pct}% ({_format_size(written)} / {_format_size(total)})"
        else:
            update_job(job_id, stage="Downloading")
            text = f"· Downloading from SourceForge... {_format_size(written)}"
        asyncio.run_coroutine_threadsafe(_safe_edit_text(status, text), loop)

    download = None
    try:
        async with get_download_semaphore():
            update_job(job_id, stage="Downloading", progress=0)
            await _safe_edit_text(status, "· Starting SourceForge download...")
            download = await asyncio.to_thread(
                download_sourceforge_file,
                url,
                on_progress=_on_progress,
            )

        update_job(job_id, stage="Queued for Drive", progress=0)
        link = await _upload_to_drive_guarded(
            download["filePath"],
            status,
            label,
            job_id=job_id,
            custom_name=label,
        )
    except Exception as exc:
        logging.error("[MIRROR] %s failed: %s", user_tag, exc)
        return await _safe_edit_text(status, mirror_error_text(exc))
    finally:
        remove_job(job_id)
        if download:
            remove_downloaded_file(download["filePath"])

    if not download:
        return await _safe_edit_text(status, "✗ The SourceForge download produced no file.")

    size = _format_size(download["size"])
    text = (
        f"Done ({user_tag}): {label}\n"
        f"· {size} · {info['project']}\n"
        f"Saved to Google Drive:\n{link}"
    )
    await deliver_fresh_message(
        status,
        text,
        bot=getattr(context, "bot", None),
        chat_id=chat_id,
        reply_to_message_id=reply_to,
    )
    logging.info("[MIRROR] Uploaded %s for %s: %s", label, user_tag, link)
