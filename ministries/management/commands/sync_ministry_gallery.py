"""Mirror every open ministry photo into the public gallery.

The signals in ``ministries/gallery_sync.py`` keep new photos in step on their
own; this is the pass for photos that were already there when the feature
arrived, and the repair for anything that drifted. Idempotent.
"""

from django.core.management.base import BaseCommand

from ministries import gallery_sync
from ministries.models import Ministry


class Command(BaseCommand):
    help = "Публикует открытые фотографии служений в фотогалерее сайта: по альбому на служение."

    def add_arguments(self, parser):
        parser.add_argument("--ministry", dest="slug", default="", help="Только это служение (по адресу).")
        parser.add_argument("--dry-run", action="store_true", help="Показать, что будет опубликовано, ничего не меняя.")

    def handle(self, *args, **options):
        qs = Ministry.objects.order_by("order", "name")
        if options["slug"]:
            qs = qs.filter(slug=options["slug"])
            if not qs.exists():
                self.stderr.write(f"Служения с адресом «{options['slug']}» нет.")
                return

        if options["dry_run"]:
            self._preview(qs)
            return

        published = albums = 0
        for ministry in qs:
            n = gallery_sync.sync_ministry(ministry)
            published += n
            if n:
                albums += 1
                self.stdout.write(f"  {ministry.name}: фотографий в альбоме — {n}")
            elif gallery_sync.ministry_publishes(ministry):
                self.stdout.write(f"  {ministry.name}: публиковать нечего")
            else:
                self.stdout.write(self.style.WARNING(f"  {ministry.name}: не публикуется ({self._why(ministry)})"))
        self.stdout.write(self.style.SUCCESS(f"Опубликовано фотографий: {published}, альбомов: {albums}."))

    def _preview(self, qs):
        for ministry in qs:
            if not gallery_sync.ministry_publishes(ministry):
                self.stdout.write(self.style.WARNING(f"  {ministry.name}: не публикуется ({self._why(ministry)})"))
                continue
            photos = list(ministry.photos.all())
            would = [p for p in photos if gallery_sync.photo_publishes(p)]
            held = len(photos) - len(would)
            note = f" (только для участников: {held})" if held else ""
            self.stdout.write(f"  {ministry.name}: будет в альбоме — {len(would)}{note}")
        self.stdout.write("Пробный прогон — ничего не изменено.")

    @staticmethod
    def _why(ministry):
        if not ministry.is_active:
            return "служение неактивно"
        if ministry.is_private:
            return "закрытое служение"
        return "публикация фотографий выключена"
