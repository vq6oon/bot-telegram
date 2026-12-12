"""Enlarge replied or captioned images without chat photo recompression."""
import asyncio
import io
import logging
from ..services.upscale import MAX_BYTES, upscale_image

_busy = False


async def upscale(update, context):
    global _busy
    message = update.effective_message
    if not message:
        return
    raw_args = getattr(context, "args", None)
    if raw_args is None:
        raw_args = (getattr(message, "caption", None) or "").split()[1:]
    args = list(raw_args)
    if args not in ([], ["2"], ["4"]):
        return await message.reply_text("Format: /upscale [2|4] · reply to an image or use an image caption.")
    factor = int(args[0]) if args else 2
    source = message.reply_to_message or message
    photos = getattr(source, "photo", None)
    media = photos[-1] if photos else getattr(source, "document", None)
    if not media or (not photos and not (getattr(media, "mime_type", "") or "").startswith("image/")):
        return await message.reply_text("Send or reply to an image with /upscale [2|4].")
    if (getattr(media, "file_size", 0) or 0) > MAX_BYTES:
        return await message.reply_text("Image must be at most 20 MB.")
    if _busy:
        return await message.reply_text("Another image is processing. Try again shortly.")
    _busy = True
    try:
        await message.reply_text(f"· Upscaling image {factor}×...")
        file = await media.get_file()
        data = bytes(await file.download_as_bytearray())
        result = await asyncio.to_thread(upscale_image, data, factor)
        await message.reply_document(document=io.BytesIO(result), filename=f"upscaled-{factor}x.png", caption=f"Upscaled {factor}× · Lanczos + sharpening · original PNG")
    except ValueError as error:
        await message.reply_text(str(error))
    except Exception:
        logging.exception("Image upscale failed")
        await message.reply_text("Failed to upscale the image. Use a static JPEG, PNG or WebP up to 20 MB.")
    finally:
        _busy = False
