"""Seed the Coffee Hour duty list — only into an empty table.

The list is the parish's to edit (admin → «Обязанности дежурных на трапезе»);
this only gives a new site something sensible to start from, written for this
site in neutral words.
"""

from django.db import migrations

DUTIES = [
    ("Прийти к концу Литургии и подготовить зал: столы и стулья.",
     "Arrive before the end of the Liturgy and set up the hall: tables and chairs."),
    ("Принести одно основное блюдо (в постный день — постное).",
     "Bring one main dish (a lenten one on a fasting day)."),
    ("Приготовить чай и кофе, поставить кипяток.",
     "Make tea and coffee and put water on to boil."),
    ("Накрыть на стол: еда, напитки, посуда, приборы, салфетки.",
     "Set the table: food, drinks, plates, cutlery and napkins."),
    ("Встретить гостей и тех, кто пришёл впервые.",
     "Welcome guests and anyone who has come for the first time."),
    ("Во время трапезы следить за столом и пополнять блюда.",
     "During the meal keep an eye on the table and refill the dishes."),
    ("Вымыть посуду и убрать её на место.",
     "Wash the dishes and put them away."),
    ("Убрать столы, вынести мусор и привести зал в порядок.",
     "Clear the tables, take out the rubbish and leave the hall tidy."),
]

CHECKLIST = [
    ("Подготовка зала", "Setting up"),
    ("Стол и угощение", "Table and food"),
    ("Чай, кофе и вода", "Tea, coffee and water"),
    ("Уборка", "Clearing up"),
]


def seed(apps, schema_editor):
    Duty = apps.get_model("ministries", "CoffeeHourDuty")
    if Duty.objects.exists():
        return
    for kind, rows in (("duty", DUTIES), ("checklist", CHECKLIST)):
        for order, (ru, en) in enumerate(rows):
            Duty.objects.create(kind=kind, order=order, text=ru, text_ru=ru, text_en=en)


class Migration(migrations.Migration):
    dependencies = [("ministries", "0004_portal_extension")]

    operations = [migrations.RunPython(seed, migrations.RunPython.noop)]
