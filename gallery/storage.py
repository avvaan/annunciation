"""ImageKit.io storage backend for gallery photos (ported from St Nina).

When the ImageKit env vars are configured, uploaded files are pushed to the
ImageKit.io CDN and the returned `file_path` is stored as the FileField value.
`url()` rebuilds the public CDN URL from that path. When the keys are blank
(local development, and the home server until the parish opens an ImageKit
account), `gallery_storage()` falls back to Django's default FileSystem
storage — MEDIA_ROOT, a Docker volume on the server — so the site keeps
working without one.

Other apps may use the same storage for public pictures:

    from gallery.storage import gallery_storage, imagekit_transform
    image = models.ImageField(upload_to="...", storage=gallery_storage)

Two FileFields that share it can point at the *same* stored file by copying
its name — the ministry photo mirror relies on that (see gallery.models.Photo).
"""
import logging
import os

import requests
from django.conf import settings
from django.core.files.base import ContentFile
from django.core.files.storage import Storage, default_storage
from django.utils.deconstruct import deconstructible

logger = logging.getLogger(__name__)


def _setting(name, default=""):
    return getattr(settings, name, default) or default


def imagekit_enabled():
    """True when enough ImageKit config is present to upload + serve files."""
    return bool(_setting("IMAGEKIT_PRIVATE_KEY") and _setting("IMAGEKIT_URL_ENDPOINT"))


def get_imagekit_client():
    """Build a server-side ImageKit client (private-key auth)."""
    from imagekitio import ImageKit
    return ImageKit(private_key=_setting("IMAGEKIT_PRIVATE_KEY"))


def gallery_storage():
    """Storage callable used by the gallery FileFields.

    Returns ImageKit storage when configured, otherwise the default local
    storage. Used as a *callable* so migrations don't bake in a hard dependency
    on ImageKit being configured at migration time.
    """
    if imagekit_enabled():
        return ImageKitStorage()
    return default_storage


@deconstructible
class ImageKitStorage(Storage):
    """Uploads files to ImageKit.io and serves them from the ImageKit CDN."""

    def __init__(self):
        self.endpoint = _setting("IMAGEKIT_URL_ENDPOINT").rstrip("/")
        self.folder = _setting("IMAGEKIT_UPLOAD_FOLDER").rstrip("/")

    # ── upload ──────────────────────────────────────────────────────────
    def _save(self, name, content):
        ik = get_imagekit_client()
        sub = os.path.dirname(name)
        folder = "/" + "/".join(p for p in [self.folder.lstrip("/"), sub] if p)
        content.seek(0)
        result = ik.files.upload(
            file=content.read(),
            file_name=os.path.basename(name),
            folder=folder or "/",
            use_unique_file_name=True,
        )
        # file_path comes back like '/annunciation/gallery/photos/foo_ab12.jpg'.
        # Store it without the leading slash; url() rebuilds the full URL.
        return result.file_path.lstrip("/")

    # ── read back ───────────────────────────────────────────────────────
    def _open(self, name, mode="rb"):
        """Fetch the file's bytes from the CDN. ImageKit has no private read
        API for arbitrary paths, but every file is served at a public URL, so
        this just downloads it — used when code needs to process an existing
        image (e.g. rotating it) rather than just linking to it."""
        resp = requests.get(self.url(name), timeout=20)
        resp.raise_for_status()
        return ContentFile(resp.content, name=name)

    # ── serve ───────────────────────────────────────────────────────────
    def url(self, name):
        if not name:
            return ""
        if name.startswith(("http://", "https://")):
            return name
        return f"{self.endpoint}/{name.lstrip('/')}"

    # ── housekeeping ────────────────────────────────────────────────────
    def exists(self, name):
        # ImageKit assigns unique names (use_unique_file_name), so never treat
        # a name as already taken — that would make Django mangle the path.
        return False

    def delete(self, name):
        """Best-effort delete: look the file up by path, then remove it."""
        if not name:
            return
        try:
            ik = get_imagekit_client()
            assets = ik.assets.list(path="/" + name.lstrip("/"))
            items = getattr(assets, "data", assets) or []
            for item in items:
                file_id = getattr(item, "file_id", None)
                if file_id:
                    ik.files.delete(file_id)
        except Exception:  # pragma: no cover - deletion is non-critical
            logger.warning("ImageKit delete failed for %s", name, exc_info=True)

    def size(self, name):
        return 0

    def get_accessed_time(self, name):
        raise NotImplementedError("ImageKit storage does not track access time.")

    def get_created_time(self, name):
        raise NotImplementedError("ImageKit storage does not track created time.")

    def get_modified_time(self, name):
        raise NotImplementedError("ImageKit storage does not track modified time.")


def imagekit_transform(url, transform):
    """Append an ImageKit transformation (e.g. 'w-1400,q-82') to a CDN URL.

    Returns the url unchanged for non-ImageKit (local) URLs so the same
    template code works in development and on the server without a CDN.
    """
    endpoint = _setting("IMAGEKIT_URL_ENDPOINT")
    if not transform or not endpoint or not url or not url.startswith(endpoint):
        return url
    sep = "&" if "?" in url else "?"
    return f"{url}{sep}tr={transform}"
