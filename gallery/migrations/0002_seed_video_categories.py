"""Create the standard video shelves once, so /videos/ and /videos/talks/
have their sections on the first deploy without anyone running a command.

Only fills gaps: a shelf whose slug exists is left as the office edited it.
The list is frozen here (not imported from the seed_video_categories
command), so a later change to the command cannot change what this did.
"""
from django.db import migrations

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
    ("talks", "Беседы и изучение Писания", "Talks & Bible Study",
     "Беседы о вере и занятия по Священному Писанию.",
     "Talks on the faith and Bible study."),
    ("lectures", "Лекции", "Lectures",
     "Записи лекций.",
     "Recorded lectures."),
]


def forwards(apps, schema_editor):
    VideoCategory = apps.get_model("gallery", "VideoCategory")
    for order, (slug, ru, en, desc_ru, desc_en) in enumerate(CATEGORIES):
        if VideoCategory.objects.filter(slug=slug).exists():
            continue
        VideoCategory.objects.create(
            slug=slug, order=order,
            title=ru, title_ru=ru, title_en=en,
            description=desc_ru, description_ru=desc_ru, description_en=desc_en,
        )


class Migration(migrations.Migration):
    dependencies = [("gallery", "0001_initial")]
    operations = [migrations.RunPython(forwards, migrations.RunPython.noop)]
