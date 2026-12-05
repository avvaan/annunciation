"""Product photos on the way in: checked, turned upright, and shrunk.

St Nina stored the original and let ImageKit serve resized copies. Here the
files are served from the site's own disk, so the resize happens once, on
upload: a 4000px phone photo becomes at most ``MAX_SIDE`` px, upright (EXIF
orientation applied), re-encoded at a sensible quality. Anything Pillow
cannot open is refused with a message for the admin.
"""
import os
from io import BytesIO

from django.core.files.base import ContentFile

MAX_SIDE = 1600
JPEG_QUALITY = 85
MAX_UPLOAD_BYTES = 25 * 1024 * 1024


class ImageRejected(ValueError):
    """The upload is not an image this store can use (message for the admin)."""


def prepare_upload(uploaded):
    """Return a ``ContentFile`` ready for ``ProductImage.image``."""
    from PIL import Image, ImageOps, UnidentifiedImageError

    if uploaded.size and uploaded.size > MAX_UPLOAD_BYTES:
        raise ImageRejected("файл больше 25 МБ")
    try:
        with Image.open(uploaded) as im:
            im.load()
            fmt = (im.format or "JPEG").upper()
            im = ImageOps.exif_transpose(im)
            im.thumbnail((MAX_SIDE, MAX_SIDE))
            if fmt not in ("PNG", "WEBP"):
                fmt = "JPEG"
            if fmt == "JPEG" and im.mode not in ("RGB", "L"):
                im = im.convert("RGB")
            buf = BytesIO()
            options = {"quality": JPEG_QUALITY, "optimize": True} if fmt == "JPEG" else {}
            im.save(buf, format=fmt, **options)
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError) as exc:
        raise ImageRejected("это не изображение или файл повреждён") from exc

    stem = os.path.splitext(os.path.basename(uploaded.name or "photo"))[0] or "photo"
    extension = {"JPEG": "jpg", "PNG": "png", "WEBP": "webp"}[fmt]
    return ContentFile(buf.getvalue(), name=f"{stem}.{extension}")
