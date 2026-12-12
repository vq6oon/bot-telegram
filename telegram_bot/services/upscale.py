"""Bounded local Lanczos image enlargement and unsharp masking."""
import io
import warnings
from PIL import Image, ImageFilter, ImageOps, UnidentifiedImageError

MAX_BYTES = 20 * 1024 * 1024
MAX_PIXELS = 16_000_000
MAX_EDGE = 8192


def upscale_image(data: bytes, factor: int = 2) -> bytes:
    if factor not in (2, 4):
        raise ValueError("Scale must be 2 or 4.")
    if not data or len(data) > MAX_BYTES:
        raise ValueError("Image must be at most 20 MB.")
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(data), formats=("JPEG", "PNG", "WEBP")) as source:
                width, height = source.size
                if width * height * factor * factor > MAX_PIXELS or max(width, height) * factor > MAX_EDGE:
                    raise ValueError("Output exceeds 16 megapixels or 8192 pixels per side. Try 2 or a smaller image.")
                if getattr(source, "n_frames", 1) != 1:
                    raise ValueError("Animated images are not supported.")
                image = ImageOps.exif_transpose(source).convert("RGBA" if "A" in source.getbands() or "transparency" in source.info else "RGB")
                image = image.resize((image.width * factor, image.height * factor), Image.Resampling.LANCZOS)
                image = image.filter(ImageFilter.UnsharpMask(radius=1.5, percent=120, threshold=3))
                output = io.BytesIO()
                image.save(output, "PNG")
                result = output.getvalue()
                if len(result) > MAX_BYTES:
                    raise ValueError("Output exceeds 20 MB. Try 2 or a smaller image.")
                return result
    except (UnidentifiedImageError, OSError, Image.DecompressionBombWarning, Image.DecompressionBombError) as error:
        raise ValueError("Invalid or oversized image. Use a static JPEG, PNG or WebP.") from error
