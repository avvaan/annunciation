"""Upload existing local gallery media to ImageKit.io.

For every Album.cover_image, Photo.image and Video.poster whose file still
lives on the local filesystem (under MEDIA_ROOT), this uploads the file to
ImageKit and rewrites the stored field value to the ImageKit file path. After
running, every picture is served from the ImageKit CDN. For the day the
parish switches ImageKit on after photos were already uploaded locally.

Usage:
    python manage.py migrate_media_to_imagekit          # do it
    python manage.py migrate_media_to_imagekit --dry-run # just report

Photos mirrored from a ministry share the ministry photo's file by name; once
moved they point at the CDN copy, so the ministry photo field should use
gallery_storage too before running this.
"""
import os

from django.conf import settings
from django.core.files import File
from django.core.management.base import BaseCommand, CommandError

from gallery.models import Album, Photo, Video
from gallery.storage import ImageKitStorage, imagekit_enabled


class Command(BaseCommand):
    help = "Upload existing local gallery media to ImageKit.io and update the DB."

    def add_arguments(self, parser):
        parser.add_argument(
            "--dry-run", action="store_true",
            help="List what would be uploaded without changing anything.",
        )

    def handle(self, *args, **options):
        if not imagekit_enabled():
            raise CommandError(
                "ImageKit is not configured. Set IMAGEKIT_PRIVATE_KEY and "
                "IMAGEKIT_URL_ENDPOINT in deploy/.env.prod first."
            )

        dry = options["dry_run"]
        storage = ImageKitStorage()
        media_root = str(settings.MEDIA_ROOT)

        targets = [
            (Photo.objects.exclude(image=""), "image"),
            (Album.objects.exclude(cover_image="").exclude(cover_image__isnull=True), "cover_image"),
            (Video.objects.exclude(poster="").exclude(poster__isnull=True), "poster"),
        ]

        moved = skipped = failed = 0
        for queryset, field_name in targets:
            for obj in queryset.iterator():
                name = getattr(obj, field_name).name
                if not name:
                    continue

                local_path = os.path.join(media_root, name)
                if not os.path.exists(local_path):
                    # Already on ImageKit (or a remote URL) — nothing to do.
                    skipped += 1
                    continue

                label = f"{obj._meta.model_name} #{obj.pk} {field_name}: {name}"
                if dry:
                    self.stdout.write(f"  would upload  {label}")
                    moved += 1
                    continue

                try:
                    with open(local_path, "rb") as fh:
                        new_name = storage._save(name, File(fh))
                except Exception as exc:  # noqa: BLE001
                    self.stderr.write(self.style.ERROR(f"  FAILED  {label} — {exc}"))
                    failed += 1
                    continue

                type(obj).objects.filter(pk=obj.pk).update(**{field_name: new_name})
                self.stdout.write(self.style.SUCCESS(f"  uploaded  {label} -> {new_name}"))
                moved += 1

        verb = "would migrate" if dry else "migrated"
        self.stdout.write(self.style.SUCCESS(
            f"\nDone. {verb} {moved} file(s); {skipped} already remote; {failed} failed."
        ))
        if not dry and moved:
            self.stdout.write(
                "Local files under MEDIA_ROOT were left in place; you can delete "
                "them once you've confirmed the CDN URLs work."
            )
