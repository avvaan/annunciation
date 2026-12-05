"""Create the parish's usual ministries, if they are not there yet.

The list is a neutral starting point, written for this site: rename,
reword or retire any of them in the admin. Run again at any time — an
existing ministry (matched by its address) is never overwritten; only an
empty description is filled in.
"""

from django.core.management.base import BaseCommand
from django.utils import translation

from ministries.models import Ministry

# (address, name, description, switches)
MINISTRIES = [
    ("khor", "Хор",
     "Поёт за богослужениями. Спевки, ноты и репертуар; кто поёт на какой службе "
     "и кто заменит в будний день.", {}),
    ("altar", "Алтарники",
     "Помогают священнику в алтаре за богослужением, следят за облачениями и порядком "
     "в алтаре, готовят к службе всё нужное.", {}),
    ("ubranstvo", "Убранство храма",
     "Цветы, ткани и убранство храма к праздникам и временам церковного года.", {}),
    ("sestrichestvo", "Сестричество",
     "Помощь больным и пожилым прихожанам, приходские трапезы по праздникам, "
     "забота о тех, кому сейчас трудно.", {}),
    ("trapeza", "Трапеза после Литургии",
     "Общая трапеза после воскресной Литургии: дежурные накрывают столы, приносят "
     "угощение и убирают после. Очередь дежурств ведётся в портале.",
     {"tracks_coffee_hour": True}),
    ("katekhizatsiya", "Катехизация",
     "Беседы для готовящихся к Крещению и для всех, кто хочет лучше узнать веру. "
     "Катехизаторы ведут занятия и держат связь с оглашаемыми.",
     {"tracks_catechumens": True}),
    ("voskresnaya-shkola", "Воскресная школа",
     "Занятия для детей по воскресеньям, детские праздники и поездки.", {}),
    ("pisanie", "Чтение Священного Писания",
     "Встречи для чтения и обсуждения Священного Писания.", {}),
    ("vstrecha", "Встреча гостей",
     "Встречают у дверей тех, кто пришёл впервые, отвечают на вопросы и знакомят "
     "с жизнью прихода.", {}),
    ("zabota", "Забота о прихожанах",
     "Отмечает, кто был на субботней и воскресной службе, и звонит тем, кого давно "
     "не видно.", {"tracks_attendance": True}),
    ("lavka", "Церковная лавка",
     "Книги, иконы, свечи и крестики; приём записок.", {}),
    ("prazdniki", "Праздники и ярмарки",
     "Готовит приходские праздники и благотворительные ярмарки: бюджет, спонсоры, "
     "реклама, участники.", {"tracks_sponsors": True}),
    ("khozyaystvo", "Хозяйственная служба",
     "Ремонт, уборка и порядок в храме и вокруг него.", {}),
]


class Command(BaseCommand):
    help = "Создаёт обычные служения прихода (если их ещё нет). Существующие не перезаписывает."

    def handle(self, *args, **options):
        created = filled = 0
        with translation.override("ru"):
            for order, (slug, name, description, switches) in enumerate(MINISTRIES, start=1):
                ministry = Ministry.objects.filter(slug=slug).first()
                if ministry is None:
                    Ministry.objects.create(slug=slug, name=name, description=description,
                                            order=order * 10, **switches)
                    created += 1
                    self.stdout.write(f"  + {name}")
                elif not (ministry.description_ru or "").strip():
                    ministry.description_ru = description
                    ministry.save(update_fields=["description_ru"])
                    filled += 1
                    self.stdout.write(f"  ~ {ministry.name}: добавлено описание")
        self.stdout.write(self.style.SUCCESS(
            f"Готово. Создано служений: {created}, дополнено описаний: {filled}."))
