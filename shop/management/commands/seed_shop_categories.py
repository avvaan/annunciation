from django.core.management.base import BaseCommand

from shop.models import Category

# The usual departments of a parish church store, in sidebar order, with
# their English names. Safe to re-run: existing categories are left alone.
CATEGORIES = [
    ("Иконы", "Icons"),
    ("Книги", "Books"),
    ("Свечи", "Candles"),
    ("Кресты и чётки", "Crosses and prayer ropes"),
    ("Ладан и уголь", "Incense and charcoal"),
    ("Крестильные наборы", "Baptismal sets"),
    ("Платки", "Headscarves"),
    ("Календари и подарки", "Calendars and gifts"),
]


class Command(BaseCommand):
    help = "Создать обычные разделы церковной лавки (повторный запуск ничего не дублирует)."

    def handle(self, *args, **options):
        created = 0
        for order, (name_ru, name_en) in enumerate(CATEGORIES):
            if Category.objects.filter(name_ru=name_ru).exists():
                continue
            Category.objects.create(name_ru=name_ru, name_en=name_en, order=order)
            created += 1
            self.stdout.write(f"Создан раздел «{name_ru}».")
        self.stdout.write(self.style.SUCCESS(
            f"Готово: создано {created}, уже было {len(CATEGORIES) - created}."))
