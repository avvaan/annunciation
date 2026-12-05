"""Diagnose why gallery images may be broken.

Run on the server:  python manage.py gallery_check

Prints whether ImageKit is configured, the endpoint in use, and a few sample
photo URLs — flagging any that are served from local /media/ while ImageKit
is configured. The usual cause of broken gallery images after a host change
is missing IMAGEKIT_* env vars: the DB rows survive, but URLs fall back to
/media/ while the files live on the ImageKit CDN.
"""
from django.conf import settings
from django.core.management.base import BaseCommand

from gallery.models import Album, Photo
from gallery.storage import imagekit_enabled


def _mask(value):
    if not value:
        return "(blank)"
    return f"set ({len(value)} chars, …{value[-4:]})"


class Command(BaseCommand):
    help = "Diagnose broken gallery images (ImageKit config + sample URLs)."

    def handle(self, *args, **opts):
        endpoint = getattr(settings, "IMAGEKIT_URL_ENDPOINT", "")

        self.stdout.write("── ImageKit configuration ──────────────────────────")
        self.stdout.write(f"  imagekit_enabled()      : {imagekit_enabled()}")
        self.stdout.write(f"  IMAGEKIT_PRIVATE_KEY    : {_mask(getattr(settings, 'IMAGEKIT_PRIVATE_KEY', ''))}")
        self.stdout.write(f"  IMAGEKIT_PUBLIC_KEY     : {_mask(getattr(settings, 'IMAGEKIT_PUBLIC_KEY', ''))}")
        self.stdout.write(f"  IMAGEKIT_URL_ENDPOINT   : {endpoint or '(blank)'}")
        self.stdout.write(f"  IMAGEKIT_UPLOAD_FOLDER  : {getattr(settings, 'IMAGEKIT_UPLOAD_FOLDER', '')}")

        self.stdout.write("")
        self.stdout.write(f"  Albums: {Album.objects.count()}   Photos: {Photo.objects.count()}")

        photos = list(Photo.objects.exclude(image="")[:5])
        if not photos:
            self.stdout.write(self.style.WARNING("  No photos with an image to sample."))
        else:
            self.stdout.write("")
            self.stdout.write("── Sample photo URLs ───────────────────────────────")
            for p in photos:
                url = p.thumb_url
                is_cdn = bool(endpoint) and url.startswith(endpoint)
                if imagekit_enabled():
                    flag = "CDN ✓" if is_cdn else "LOCAL /media (uploaded before ImageKit?)"
                else:
                    flag = "local /media"
                self.stdout.write(f"  [{p.pk}] {flag}")
                self.stdout.write(f"        stored: {p.image.name}")
                self.stdout.write(f"        url:    {url}")

        self.stdout.write("")
        if imagekit_enabled():
            self.stdout.write(self.style.SUCCESS(
                "ImageKit is configured. Photos uploaded before it was switched on "
                "still live in MEDIA_ROOT; `migrate_media_to_imagekit` moves them."
            ))
        else:
            self.stdout.write(
                "ImageKit is not configured — photos are stored in MEDIA_ROOT and "
                "served by the site itself. To use the CDN set IMAGEKIT_PRIVATE_KEY, "
                "IMAGEKIT_PUBLIC_KEY, IMAGEKIT_URL_ENDPOINT (and optionally "
                "IMAGEKIT_UPLOAD_FOLDER) in deploy/.env.prod."
            )
