"""Create the video shelves the site expects, in Russian and English.

    python manage.py seed_video_categories

Idempotent — matched on the slug, so it is safe to run on every deploy and
never overwrites a title the office has edited. The `talks` and `lectures`
slugs are the ones that matter beyond the Videos page: the Talks page
(/videos/talks/) asks for them by name.

Unlike St Nina's command it adds no video: the shelves start empty and the
office fills them in the admin. Migration gallery/0002 runs the same seed
once on deploy, so this command is only needed to restore a shelf someone
deleted.
"""
from django.conf import settings
from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils import translation

from gallery.models import VideoCategory

# (slug, Russian title, English title, Russian description, English description)
CATEGORIES = [
    ("services", "Богослужения", "Divine Services",
     "Записи богослужений нашего храма.",
     "Services recorded in our church."),
    ("sermons", "Проповеди", "Sermons",
     "Проповеди, сказанные в нашем храме.",
     "Homilies preached in our church."),
    ("choir", "Хор", "Choir",
     "Наш хор за богослужением и в праздничные дни.",
     "Our choir at the services and on feast days."),
    ("parish-life", "Приходская жизнь", "Parish Life",
     "Праздники, трапезы, паломничества и будни прихода.",
     "Feasts, parish meals, pilgrimages and everyday parish life."),
    # The two shelves the Talks page is built from; the slugs are load-bearing.
    ("talks", "Беседы и изучение Писания", "Talks & Bible Study",
     "Беседы о вере и занятия по Священному Писанию.",
     "Talks on the faith and Bible study."),
    ("lectures", "Лекции", "Lectures",
     "Записи лекций.",
     "Recorded lectures."),
]


def seed(category_model):
    """Create the missing shelves; returns how many were created. Takes the
    model so the data migration can pass its historical one."""
    created = 0
    for order, (slug, ru, en, desc_ru, desc_en) in enumerate(CATEGORIES):
        if category_model.objects.filter(slug=slug).exists():
            continue
        category_model.objects.create(
            slug=slug, order=order,
            title=ru, title_ru=ru, title_en=en,
            description=desc_ru, description_ru=desc_ru, description_en=desc_en,
        )
        created += 1
    return created


class Command(BaseCommand):
    help = "Create the standard video shelves (Богослужения, Проповеди, Хор…)."

    @transaction.atomic
    def handle(self, *args, **options):
        with translation.override(settings.MODELTRANSLATION_DEFAULT_LANGUAGE):
            created = seed(VideoCategory)
        if options["verbosity"] > 0:
            for cat in VideoCategory.objects.all():
                self.stdout.write(f"  {cat.slug} — {cat.title_ru}")
            self.stdout.write(self.style.SUCCESS(f"Создано разделов: {created}."))
