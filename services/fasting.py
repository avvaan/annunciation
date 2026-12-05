"""Fasting guidance on the old (Julian) church calendar, computed offline.

A small, dependency-free module so that anything on the site can ask "what is
the fasting rule for this day?" without a network call or a database row: the
Coffee Hour rota (what may be brought to the table this Sunday), and later a
chat assistant or an app API.

Two layers:

* :func:`fasting_for_day` — pure calculation. The Paschalion is computed
  (Meeus' Julian algorithm) and the fixed fasts are written in church dates
  and moved onto the civil calendar by the Julian gap, so the Dormition Fast
  (1–14 August old style) lands on 14–27 August civil and the Nativity Fast on
  28 November – 6 January, as Russian church calendars print them.
* :func:`fasting_for_date` — the same, but a published ``ServiceDay`` whose
  ``fasting_level`` the secretary has set wins over the calculation. A day
  left at the default level ("Обычный день") falls back to the calculation,
  because that is the field's default and generated days carry the rule's
  default rather than a decision.

Sundays are never strict fast days, so the notes describe what a fasting
*Sunday* allows (wine and oil; fish where the rule permits it). Everything
here is a default that a person can override; the wording is the site's own.

Every result is a plain dict::

    {"key", "is_fast", "label_ru", "label_en", "note_ru", "note_en",
     "is_custom", "source"}

``source`` is ``"calendar"``, ``"service_day"`` or (from callers that layer
hand-written notes on top) ``"note"``.
"""

from datetime import date, timedelta

# The Julian gap is 13 days until 28 February 2100 (old style), 14 after.
_GAP_CHANGE = date(2100, 3, 1)


def julian_gap(day):
    return 13 if day < _GAP_CHANGE else 14


# Stable keys — safe to use as CSS modifiers or API values.
ORDINARY = "ordinary"
FAST_FREE = "fast_free"
MEATFARE = "meatfare"
CHEESEFARE = "cheesefare"
FORGIVENESS = "forgiveness"
GREAT_LENT = "great_lent"
ANNUNCIATION = "annunciation"
PALM_SUNDAY = "palm_sunday"
HOLY_WEEK = "holy_week"
PASCHA = "pascha"
ALL_SAINTS = "all_saints"
APOSTLES = "apostles"
DORMITION = "dormition"
TRANSFIGURATION = "transfiguration"
NATIVITY = "nativity"
NATIVITY_STRICT = "nativity_strict"
BEHEADING = "beheading"
CROSS = "cross"
THEOPHANY_EVE = "theophany_eve"

# key → (label_ru, label_en, note_ru, note_en, is_fast)
_GUIDANCE = {
    ORDINARY: (
        "Седмица без поста",
        "Non-fasting week",
        "Особых ограничений нет — на стол можно приносить любые блюда. "
        "Помните, что среда и пятница постные.",
        "No special rule this week; any dish may be brought. Wednesday and "
        "Friday remain fast days.",
        False,
    ),
    FAST_FREE: (
        "Сплошная седмица",
        "Fast-free week",
        "Поста нет всю седмицу, включая среду и пятницу.",
        "No fasting all week, Wednesday and Friday included.",
        False,
    ),
    MEATFARE: (
        "Неделя о Страшном суде (мясопустная)",
        "Meatfare Sunday",
        "Сегодня последний день перед Великим постом, когда едят мясо. "
        "Всю следующую седмицу — молочное, яйца и рыба, но без мяса.",
        "The last day for meat before Lent. All next week dairy, eggs and "
        "fish are eaten, but no meat.",
        False,
    ),
    CHEESEFARE: (
        "Сырная седмица",
        "Cheesefare week",
        "Мясо уже не едят, но молочное, яйца и рыба разрешены. "
        "Блины и творожная выпечка — к месту.",
        "No meat, but dairy, eggs and fish are allowed. Pancakes and cheese "
        "pastries are fitting.",
        True,
    ),
    FORGIVENESS: (
        "Прощёное воскресенье",
        "Forgiveness Sunday",
        "Завтра начинается Великий пост. Сегодня ещё можно молочное, яйца и "
        "рыбу; мяса нет.",
        "Great Lent begins tomorrow. Dairy, eggs and fish are still allowed "
        "today; no meat.",
        True,
    ),
    GREAT_LENT: (
        "Великий пост",
        "Great Lent",
        "Без мяса, молочного, яиц и рыбы. В воскресенье разрешены вино и "
        "растительное масло: овощи, крупы, бобовые, салаты, хлеб, фрукты.",
        "No meat, dairy, eggs or fish. Wine and oil are allowed on Sunday: "
        "vegetables, grains, beans, salads, bread and fruit.",
        True,
    ),
    ANNUNCIATION: (
        "Благовещение: разрешается рыба",
        "Annunciation: fish allowed",
        "Пост продолжается, но в праздник разрешены рыба, вино и масло. "
        "Мяса, молочного и яиц нет.",
        "The fast continues, but fish, wine and oil are allowed for the "
        "feast. No meat, dairy or eggs.",
        True,
    ),
    PALM_SUNDAY: (
        "Вход Господень в Иерусалим: разрешается рыба",
        "Palm Sunday: fish allowed",
        "Пост продолжается, но в праздник разрешены рыба, вино и масло. "
        "Мяса, молочного и яиц нет.",
        "The fast continues, but fish, wine and oil are allowed for the "
        "feast. No meat, dairy or eggs.",
        True,
    ),
    HOLY_WEEK: (
        "Страстная седмица",
        "Holy Week",
        "Самые строгие дни поста: только постная пища, по большей части без "
        "масла. В Великую пятницу трапезы нет.",
        "The strictest days of the fast: lenten food only, mostly without "
        "oil. There is no meal on Great Friday.",
        True,
    ),
    PASCHA: (
        "Светлая седмица",
        "Bright Week",
        "Христос воскресе! Поста нет всю седмицу. Куличи, крашеные яйца и "
        "творожная пасха — по обычаю.",
        "Christ is risen! No fasting all week. Kulich, dyed eggs and cheese "
        "paskha are customary.",
        False,
    ),
    ALL_SAINTS: (
        "Неделя всех святых",
        "All Saints Sunday",
        "Сегодня поста нет. С завтрашнего дня начинается Петров пост.",
        "No fast today. The Apostles' Fast begins tomorrow.",
        False,
    ),
    APOSTLES: (
        "Петров пост",
        "Apostles' Fast",
        "Без мяса, молочного и яиц. В воскресенье разрешены рыба, вино и "
        "масло: рыбные блюда, салаты, овощная выпечка.",
        "No meat, dairy or eggs. Fish, wine and oil are allowed on Sunday: "
        "fish dishes, salads, vegetable bakes.",
        True,
    ),
    DORMITION: (
        "Успенский пост",
        "Dormition Fast",
        "Строгий пост: без мяса, молочного, яиц и рыбы. В воскресенье "
        "разрешены вино и масло. Рыба — только на Преображение (19 августа).",
        "A strict fast: no meat, dairy, eggs or fish. Wine and oil are "
        "allowed on Sunday. Fish only on the Transfiguration (19 August).",
        True,
    ),
    TRANSFIGURATION: (
        "Преображение: разрешается рыба",
        "Transfiguration: fish allowed",
        "Успенский пост продолжается, но в праздник разрешены рыба, вино и "
        "масло. После Литургии освящают виноград и плоды.",
        "The Dormition Fast continues, but fish, wine and oil are allowed "
        "for the feast. Grapes and fruit are blessed after the Liturgy.",
        True,
    ),
    NATIVITY: (
        "Рождественский пост",
        "Nativity Fast",
        "Без мяса, молочного и яиц. По воскресеньям (до 1 января) разрешены "
        "рыба, вино и масло.",
        "No meat, dairy or eggs. On Sundays until 1 January fish, wine and "
        "oil are allowed.",
        True,
    ),
    NATIVITY_STRICT: (
        "Рождественский пост: последние дни",
        "Nativity Fast: final days",
        "Со 2 по 6 января пост строже — рыбы уже нет. В воскресенье "
        "разрешены вино и масло.",
        "From 2 to 6 January the fast is stricter: no fish. Wine and oil are "
        "allowed on Sunday.",
        True,
    ),
    BEHEADING: (
        "Усекновение главы Иоанна Предтечи",
        "Beheading of St John the Baptist",
        "Строгий постный день, даже в воскресенье: без мяса, молочного, яиц "
        "и рыбы.",
        "A strict fast day, even on a Sunday: no meat, dairy, eggs or fish.",
        True,
    ),
    CROSS: (
        "Воздвижение Креста Господня",
        "Exaltation of the Cross",
        "Постный день, даже в воскресенье: без мяса, молочного, яиц и рыбы; "
        "вино и масло разрешены.",
        "A fast day, even on a Sunday: no meat, dairy, eggs or fish; wine "
        "and oil are allowed.",
        True,
    ),
    THEOPHANY_EVE: (
        "Крещенский сочельник",
        "Eve of Theophany",
        "Строгий постный день: только постная пища, скромный стол до "
        "освящения воды.",
        "A strict fast day: lenten food only, a light table until the "
        "blessing of water.",
        True,
    ),
}

KEYS = tuple(_GUIDANCE)


def orthodox_pascha(year):
    """Orthodox Pascha for ``year`` on the civil (Gregorian) calendar."""
    a = year % 4
    b = year % 7
    c = year % 19
    d = (19 * c + 15) % 30
    e = (2 * a + 4 * b - d + 34) % 7
    month = (d + e + 114) // 31
    day = ((d + e + 114) % 31) + 1
    julian = date(year, month, day)
    return julian + timedelta(days=julian_gap(julian))


def church_date(day):
    """The old-style date of a civil day (fixed feasts are written in these)."""
    return day - timedelta(days=julian_gap(day))


def _paschal_key(day):
    """Key from the day's distance to Pascha, or ``None`` outside that cycle.

    A week is named after the Sunday that opens it, since Sunday is the day
    the parish meal is served.
    """
    for year in (day.year, day.year - 1, day.year + 1):
        offset = (day - orthodox_pascha(year)).days
        if not -70 <= offset <= 57:
            continue
        if -70 <= offset <= -64:
            return FAST_FREE  # week of the Publican and the Pharisee
        if offset == -56:
            return MEATFARE
        if offset == -49:
            return FORGIVENESS
        if -55 <= offset <= -50:
            return CHEESEFARE
        if offset == -7:
            return PALM_SUNDAY
        if -6 <= offset <= -1:
            return HOLY_WEEK
        if -48 <= offset <= -8:
            old = church_date(day)
            if (old.month, old.day) == (3, 25):
                return ANNUNCIATION
            return GREAT_LENT
        if 0 <= offset <= 6:
            return PASCHA
        if 49 <= offset <= 55:
            return FAST_FREE  # Trinity week
        if offset == 56:
            return ALL_SAINTS
        if offset == 57:
            return APOSTLES
    return None


def _in_apostles_fast(day):
    """From the day after All Saints to 28 June old style (11 July civil).

    The length follows Pascha; in a late-Pascha year it can vanish, so both
    ends are checked.
    """
    start = orthodox_pascha(day.year) + timedelta(days=57)
    end_old = date(day.year, 6, 28)
    end = end_old + timedelta(days=julian_gap(end_old))
    return start <= day <= end


def fasting_key(day):
    """The fasting key for one civil day."""
    key = _paschal_key(day)
    if key is not None:
        return key
    old = church_date(day)
    month, mday = old.month, old.day
    # One-day fasts that keep their rule even on a Sunday.
    if (month, mday) == (8, 29):
        return BEHEADING
    if (month, mday) == (9, 14):
        return CROSS
    if (month, mday) == (1, 5):
        return THEOPHANY_EVE
    if _in_apostles_fast(day):
        return APOSTLES
    if (month, mday) == (8, 6):
        return TRANSFIGURATION
    if month == 8 and 1 <= mday <= 14:
        return DORMITION
    if month == 12 and 20 <= mday <= 24:
        return NATIVITY_STRICT
    if (month == 11 and mday >= 15) or (month == 12 and mday <= 19):
        return NATIVITY
    if (month == 12 and mday >= 25) or (month == 1 and mday <= 4):
        return FAST_FREE  # Christmastide
    return ORDINARY


def guidance_for(key):
    label_ru, label_en, note_ru, note_en, is_fast = _GUIDANCE.get(key, _GUIDANCE[ORDINARY])
    return {
        "key": key if key in _GUIDANCE else ORDINARY,
        "is_fast": is_fast,
        "label_ru": label_ru,
        "label_en": label_en,
        "note_ru": note_ru,
        "note_en": note_en,
        "is_custom": False,
        "source": "calendar",
    }


def fasting_for_day(day):
    """Computed guidance for ``day``; never touches the database."""
    return guidance_for(fasting_key(day))


# What a fasting level set on the service schedule means for the table.
# Keyed by ``services.models.FastingLevel`` values.
_LEVEL_NOTES = {
    "fast": (
        "Постный день: без мяса, молочного и яиц.",
        "A fast day: no meat, dairy or eggs.",
    ),
    "fish_wine_oil": (
        "Разрешены рыба, вино и растительное масло; без мяса, молочного и яиц.",
        "Fish, wine and oil are allowed; no meat, dairy or eggs.",
    ),
    "wine_oil": (
        "Разрешены вино и растительное масло; без мяса, молочного, яиц и рыбы.",
        "Wine and oil are allowed; no meat, dairy, eggs or fish.",
    ),
    "dry": (
        "Сухоядение: пища без масла и без варки — хлеб, овощи, фрукты, орехи.",
        "Dry eating: food without oil and uncooked: bread, vegetables, fruit, nuts.",
    ),
    "strict": (
        "Строгий пост: трапеза не устраивается или только самая простая постная пища.",
        "A strict fast: no meal, or only the simplest lenten food.",
    ),
}

_LEVEL_LABELS_EN = {
    "fast": "Fast day",
    "fish_wine_oil": "Fish, wine and oil",
    "wine_oil": "Wine and oil",
    "dry": "Dry eating",
    "strict": "Strict fast",
}


def guidance_for_service_day(service_day):
    """Guidance from a ``ServiceDay`` whose fasting level is set, else ``None``."""
    level = getattr(service_day, "fasting_level", "") or "none"
    if level == "none" or level not in _LEVEL_NOTES:
        return None
    label_ru = str(service_day.get_fasting_level_display())
    label_en = _LEVEL_LABELS_EN[level]
    title = (service_day.feast_title or "").strip()
    if title:
        label_ru = f"{title}: {label_ru.lower()}"
        label_en = f"{title}: {label_en.lower()}"
    note_ru, note_en = _LEVEL_NOTES[level]
    return {
        "key": f"level_{level}",
        "is_fast": True,
        "label_ru": label_ru,
        "label_en": label_en,
        "note_ru": note_ru,
        "note_en": note_en,
        "is_custom": False,
        "source": "service_day",
    }


def service_days_by_date(start, end):
    """``{date: ServiceDay}`` of published days in ``[start, end]``."""
    from services.models import ServiceDay

    return {
        d.date: d
        for d in ServiceDay.objects.filter(date__range=(start, end), is_published=True)
    }


def fasting_for_date(day, service_days=None):
    """Guidance for ``day``: the service schedule when it says, else the calendar.

    ``service_days`` is an optional ``{date: ServiceDay}`` map (see
    :func:`service_days_by_date`) so a caller rendering many weeks makes one
    query instead of one per day.
    """
    if service_days is None:
        service_days = service_days_by_date(day, day)
    service_day = service_days.get(day)
    if service_day is not None:
        guidance = guidance_for_service_day(service_day)
        if guidance is not None:
            return guidance
    return fasting_for_day(day)
