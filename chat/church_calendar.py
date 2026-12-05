# -*- coding: utf-8 -*-
"""The church calendar, as this parish keeps it.

The parish keeps the **old (Julian) calendar**: a feast written on 29 August
in the church calendar falls on 11 September of the civil year, thirteen days
later. St Nina's bot got exactly this wrong before its calendar module existed
— asked about the Beheading of St John the Baptist on 5 September it answered
that 29 August "has already passed", which is true on the civil calendar and
false in an old-calendar church.

Four sources, in order of how much they can be trusted to be there:

* **the parish's own schedule** (``services.ServiceDay``) — what the secretary
  actually entered: the feast title, the services and their times, and the
  fasting level when she set one. It wins wherever it says something.
* **offline arithmetic** — the old-style date (``services.models``' own
  ``gregorian_to_julian_label``, so the bot and the schedule page never
  disagree), the Paschalion and the fasting periods. Needs no network and
  cannot fail.
* :func:`great_feasts` — the fixed and movable feasts, written in church dates
  with the civil date computed per year, so the table never goes stale.
* orthocal.info's Julian feed (``settings.CHAT_ORTHOCAL_URL``) for the saints
  and readings of the day. Best effort and cached: when it cannot be reached
  the day is still fully described from the three sources above.

All of this stays inside the ``chat`` app on purpose; nothing else depends on it
except the phone app's API, which reads it so the two can never disagree.
"""
from __future__ import annotations

import logging
from datetime import date, timedelta

import requests
from django.conf import settings
from django.core.cache import cache

from services.models import gregorian_to_julian_label

logger = logging.getLogger(__name__)

# Julian → Gregorian gap: 13 days from 1900 to 2099, which is every year this
# site will ever look at. (services.models switches to 14 for 2100.)
JULIAN_OFFSET_DAYS = 13

ORTHOCAL_TIMEOUT = 6
ORTHOCAL_CACHE_SECONDS = 6 * 3600

MAX_WINDOW_DAYS = 60

WEEKDAYS_EN = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
MONTHS_EN = ["January", "February", "March", "April", "May", "June", "July",
             "August", "September", "October", "November", "December"]
MONTHS_RU_GENITIVE = ["января", "февраля", "марта", "апреля", "мая", "июня", "июля",
                      "августа", "сентября", "октября", "ноября", "декабря"]


def old_style(day):
    """The old-style (Julian) date of a civil day — 23 August for 5 September."""
    return gregorian_to_julian_label(day)


def civil_date(month, day, year):
    """The civil (Gregorian) day on which a church date falls in ``year``."""
    return date(year, month, day) + timedelta(days=JULIAN_OFFSET_DAYS)


def church_date_display(day, lang="en"):
    """'24 November' / '24 ноября' — the old-style date as the parish writes it."""
    old = old_style(day)
    if lang == "ru":
        return f"{old.day} {MONTHS_RU_GENITIVE[old.month - 1]}"
    return f"{old.day} {MONTHS_EN[old.month - 1]}"


def civil_display(day):
    """'Sunday, December 7, 2026' — English, independent of the server locale."""
    return f"{WEEKDAYS_EN[day.weekday()]}, {MONTHS_EN[day.month - 1]} {day.day}, {day.year}"


def orthodox_pascha(year):
    """Orthodox Pascha for ``year``, on the civil (Gregorian) calendar.

    Meeus' Julian algorithm gives the Julian date; the 13-day offset holds for
    1900–2099.
    """
    a = year % 4
    b = year % 7
    c = year % 19
    d = (19 * c + 15) % 30
    e = (2 * a + 4 * b - d + 34) % 7
    month = (d + e + 114) // 31
    day = ((d + e + 114) % 31) + 1
    return date(year, month, day) + timedelta(days=JULIAN_OFFSET_DAYS)


# ── The feasts, written in church dates ────────────────────────────────────
# The civil date is computed from these, never stored, so the table stays right
# every year. Church dates are what the service books print, which is also how
# parishioners ask about them. Russian first, English beside it — the phone app
# shows the name as it is, the bot reads both.
FIXED_FEASTS = [
    ((9, 8), "Рождество Пресвятой Богородицы", "The Nativity of the Most Holy Theotokos"),
    ((9, 14), "Воздвижение Креста Господня", "The Exaltation of the Holy Cross"),
    ((10, 1), "Покров Пресвятой Богородицы", "The Protection of the Most Holy Theotokos"),
    ((11, 21), "Введение во храм Пресвятой Богородицы",
     "The Entrance of the Theotokos into the Temple"),
    ((12, 6), "Святитель Николай Чудотворец", "Saint Nicholas the Wonderworker"),
    ((12, 25), "Рождество Христово", "The Nativity of Christ (Christmas)"),
    ((1, 6), "Крещение Господне (Богоявление)", "The Theophany (Baptism) of the Lord"),
    ((2, 2), "Сретение Господне", "The Meeting of the Lord in the Temple"),
    ((3, 25), "Благовещение Пресвятой Богородицы", "The Annunciation of the Most Holy Theotokos"),
    ((6, 24), "Рождество Иоанна Предтечи", "The Nativity of Saint John the Baptist"),
    ((6, 29), "Святые первоверховные апостолы Петр и Павел", "The Holy Apostles Peter and Paul"),
    ((8, 6), "Преображение Господне", "The Transfiguration of the Lord"),
    ((8, 15), "Успение Пресвятой Богородицы", "The Dormition of the Most Holy Theotokos"),
    ((8, 29), "Усекновение главы Иоанна Предтечи", "The Beheading of Saint John the Baptist"),
]

# Movable feasts, as an offset in days from Pascha.
MOVABLE_FEASTS = [
    (-7, "Вход Господень в Иерусалим (Вербное воскресенье)", "Palm Sunday (the Entry into Jerusalem)"),
    (0, "ПАСХА — Светлое Христово Воскресение", "PASCHA — the Resurrection of Christ"),
    (39, "Вознесение Господне", "The Ascension of the Lord"),
    (49, "День Святой Троицы (Пятидесятница)", "Pentecost (Holy Trinity)"),
]

PATRONAL_SUFFIX = {
    "ru": " — престольный праздник нашего храма",
    "en": " — the patronal feast of this parish",
}


def _patronal():
    raw = getattr(settings, "PARISH_PATRONAL_FEAST", None)
    try:
        return (int(raw[0]), int(raw[1])) if raw else None
    except (TypeError, ValueError, IndexError):
        return None


def great_feasts(start=None, count=8):
    """The next ``count`` great feasts on or after ``start``, soonest first.

    Each entry: ``{'name_ru', 'name_en', 'civil_date', 'church_date',
    'movable', 'patronal'}``. Only the civil date moves from year to year —
    that is the whole point of computing it rather than writing it down.
    """
    start = start or date.today()
    patronal = _patronal()
    found = []
    # A church date late in December falls in the next civil year (25 December
    # old style is 7 January), so the year before ``start`` is searched too —
    # otherwise in the first week of January Christmas is missed entirely.
    for year in (start.year - 1, start.year, start.year + 1):
        for (month, day), name_ru, name_en in FIXED_FEASTS:
            when = civil_date(month, day, year)
            if when >= start:
                is_patronal = (month, day) == patronal
                found.append({
                    "name_ru": name_ru + (PATRONAL_SUFFIX["ru"] if is_patronal else ""),
                    "name_en": name_en + (PATRONAL_SUFFIX["en"] if is_patronal else ""),
                    "civil_date": when,
                    "church_date": date(year, month, day),
                    "movable": False,
                    "patronal": is_patronal,
                })
        pascha = orthodox_pascha(year)
        for offset, name_ru, name_en in MOVABLE_FEASTS:
            when = pascha + timedelta(days=offset)
            if when >= start:
                found.append({
                    "name_ru": name_ru, "name_en": name_en,
                    "civil_date": when, "church_date": old_style(when),
                    "movable": True, "patronal": False,
                })
    found.sort(key=lambda f: f["civil_date"])
    return found[:count]


def feast_on(day):
    """The great feast kept on ``day``, or None."""
    return next((f for f in great_feasts(day, 3) if f["civil_date"] == day), None)


def feast_name(feast, lang):
    return feast["name_ru"] if lang == "ru" else feast["name_en"]


# ── Fasting, computed ──────────────────────────────────────────────────────
# Ported from St Nina's council/fasting.py (there written for a Sunday coffee
# hour) and rewritten as a rule for any day. Fixed dates are church dates and
# move with JULIAN_OFFSET_DAYS; movable ones hang off Pascha. This is the
# default only: where the secretary set a fasting level on the parish's own
# ServiceDay, that level wins (see describe_day).
ORDINARY = "ordinary"
WED_FRI = "wed_fri"
FAST_FREE = "fast_free"
MEATFARE = "meatfare"
CHEESEFARE = "cheesefare"
FORGIVENESS = "forgiveness"
GREAT_LENT = "great_lent"
ANNUNCIATION = "annunciation"
PALM_SUNDAY = "palm_sunday"
HOLY_WEEK = "holy_week"
BRIGHT_WEEK = "bright_week"
ALL_SAINTS = "all_saints"
APOSTLES = "apostles"
DORMITION = "dormition"
TRANSFIGURATION = "transfiguration"
NATIVITY = "nativity"
NATIVITY_STRICT = "nativity_strict"
CHRISTMASTIDE = "christmastide"
BEHEADING = "beheading"
CROSS = "cross"
THEOPHANY_EVE = "theophany_eve"

# key → (label_ru, label_en, note_ru, note_en, is_fast)
_GUIDANCE = {
    ORDINARY: ("Обычный день", "Ordinary day",
               "Не постный день.", "Not a fast day.", False),
    WED_FRI: ("Постный день (среда или пятница)", "Fast day (Wednesday or Friday)",
              "Без мяса, молочного и яиц.", "No meat, dairy or eggs.", True),
    FAST_FREE: ("Сплошная седмица", "Fast-free week",
                "Поста нет, в том числе в среду и пятницу.",
                "No fasting, Wednesday and Friday included.", False),
    MEATFARE: ("Неделя мясопустная", "Meatfare Sunday",
               "Последний день, когда вкушается мясо.", "The last day for meat.", False),
    CHEESEFARE: ("Сырная седмица (Масленица)", "Cheesefare week (Maslenitsa)",
                 "Мясо не вкушается; молочное, яйца и рыба разрешены.",
                 "No meat; dairy, eggs and fish are allowed.", True),
    FORGIVENESS: ("Прощёное воскресенье", "Forgiveness Sunday",
                  "Последний день перед Великим постом: без мяса, молочное ещё разрешено.",
                  "The last day before Great Lent: no meat, dairy still allowed.", True),
    GREAT_LENT: ("Великий пост", "Great Lent",
                 "Без мяса, молочного, яиц и рыбы; в субботу и воскресенье разрешаются "
                 "вино и елей. Рыба — на Благовещение и в Вербное воскресенье.",
                 "No meat, dairy, eggs or fish; wine and oil on Saturday and Sunday. "
                 "Fish on the Annunciation and Palm Sunday.", True),
    ANNUNCIATION: ("Благовещение — разрешается рыба", "Annunciation — fish allowed",
                   "Пост продолжается, но сегодня разрешаются рыба, вино и елей.",
                   "The fast continues, but fish, wine and oil are allowed today.", True),
    PALM_SUNDAY: ("Вербное воскресенье — разрешается рыба", "Palm Sunday — fish allowed",
                  "Пост продолжается, но сегодня разрешаются рыба, вино и елей.",
                  "The fast continues, but fish, wine and oil are allowed today.", True),
    HOLY_WEEK: ("Страстная седмица", "Holy Week",
                "Самые строгие дни года; в Великую пятницу до выноса Плащаницы не едят.",
                "The strictest days of the year; on Great Friday nothing is eaten "
                "until the Shroud is brought out.", True),
    BRIGHT_WEEK: ("Светлая седмица", "Bright Week",
                  "Христос воскресе! Поста нет всю седмицу.",
                  "Christ is risen! No fasting all week.", False),
    ALL_SAINTS: ("Неделя всех святых", "All Saints Sunday",
                 "Не постный день; завтра начинается Петров пост.",
                 "Not a fast day; the Apostles' Fast begins tomorrow.", False),
    APOSTLES: ("Петров пост", "Apostles' Fast",
               "Без мяса, молочного и яиц; рыба разрешается, кроме среды и пятницы.",
               "No meat, dairy or eggs; fish is allowed except on Wednesday and Friday.", True),
    DORMITION: ("Успенский пост", "Dormition Fast",
                "Строгий, как Великий пост: без мяса, молочного, яиц и рыбы; в субботу "
                "и воскресенье — вино и елей. Рыба — только на Преображение.",
                "As strict as Great Lent: no meat, dairy, eggs or fish; wine and oil on "
                "Saturday and Sunday. Fish only on the Transfiguration.", True),
    TRANSFIGURATION: ("Преображение — разрешается рыба", "Transfiguration — fish allowed",
                      "Успенский пост продолжается, но сегодня разрешаются рыба, вино и елей.",
                      "The Dormition Fast continues, but fish, wine and oil are allowed today.",
                      True),
    NATIVITY: ("Рождественский пост", "Nativity Fast",
               "Без мяса, молочного и яиц. Рыба — в субботу и воскресенье, а до "
               "Николина дня (19 декабря) также во вторник и четверг.",
               "No meat, dairy or eggs. Fish on Saturday and Sunday, and until "
               "St Nicholas (19 December) on Tuesday and Thursday too.", True),
    NATIVITY_STRICT: ("Рождественский пост — последние дни", "Nativity Fast — final days",
                      "Со 2 по 6 января строже: рыба не разрешается.",
                      "Stricter from 2 to 6 January: no fish.", True),
    CHRISTMASTIDE: ("Святки", "Christmastide",
                    "Поста нет, в том числе в среду и пятницу.",
                    "No fasting, Wednesday and Friday included.", False),
    BEHEADING: ("Усекновение главы Иоанна Предтечи", "Beheading of St John the Baptist",
                "Строгий постный день: без мяса, молочного, яиц и рыбы.",
                "A strict fast day: no meat, dairy, eggs or fish.", True),
    CROSS: ("Воздвижение Креста Господня", "Exaltation of the Cross",
            "Постный день: без мяса, молочного, яиц и рыбы; вино и елей разрешены.",
            "A fast day: no meat, dairy, eggs or fish; wine and oil allowed.", True),
    THEOPHANY_EVE: ("Крещенский сочельник", "Eve of Theophany",
                    "Строгий постный день — до великого освящения воды.",
                    "A strict fast day, until the Great Blessing of Water.", True),
}


def _paschal_key(day):
    """Fasting key from the day's distance to Pascha, or None."""
    for pascha_year in (day.year, day.year - 1, day.year + 1):
        offset = (day - orthodox_pascha(pascha_year)).days
        if not -70 <= offset <= 57:
            continue
        if -70 <= offset <= -64:
            return FAST_FREE  # the week of the Publican and the Pharisee
        if offset == -56:
            return MEATFARE
        if -55 <= offset <= -50:
            return CHEESEFARE
        if offset == -49:
            return FORGIVENESS
        if offset == -7:
            return PALM_SUNDAY
        if -6 <= offset <= -1:
            # The Annunciation in Holy Week still allows fish, except on Great
            # Friday and Great Saturday.
            old = old_style(day)
            if (old.month, old.day) == (3, 25) and offset <= -3:
                return ANNUNCIATION
            return HOLY_WEEK
        if -48 <= offset <= -8:
            # The Annunciation keeps its own rule inside Lent — fish is allowed.
            old = old_style(day)
            return ANNUNCIATION if (old.month, old.day) == (3, 25) else GREAT_LENT
        if 0 <= offset <= 6:
            return BRIGHT_WEEK
        if 49 <= offset <= 55:
            return FAST_FREE  # Trinity week
        if offset == 56:
            return ALL_SAINTS
        if offset == 57:
            return APOSTLES  # the fast opens the day after All Saints
    return None


def _apostles_fast(day):
    """From the day after All Saints to 28 June (church date) — 11 July civil.

    Its length depends on Pascha, and in a late-Pascha year it can vanish
    entirely, so both ends are checked.
    """
    start = orthodox_pascha(day.year) + timedelta(days=57)
    end = civil_date(6, 28, day.year)
    return start <= day <= end


def fasting_key(day):
    """The computed fasting key for one civil day."""
    key = _paschal_key(day)
    if key is not None:
        return key

    old = old_style(day)
    month, monthday = old.month, old.day

    # One-day fasts that keep their rule whatever the weekday.
    if (month, monthday) == (8, 29):
        return BEHEADING
    if (month, monthday) == (9, 14):
        return CROSS
    if (month, monthday) == (1, 5):
        return THEOPHANY_EVE

    if _apostles_fast(day):
        return APOSTLES
    if (month, monthday) == (8, 6):
        return TRANSFIGURATION
    if month == 8 and 1 <= monthday <= 14:
        return DORMITION
    if month == 12 and 20 <= monthday <= 24:
        return NATIVITY_STRICT
    if (month == 11 and monthday >= 15) or (month == 12 and monthday <= 19):
        return NATIVITY
    if (month == 12 and monthday >= 25) or (month == 1 and monthday <= 4):
        return CHRISTMASTIDE
    if day.weekday() in (2, 4):
        return WED_FRI
    return ORDINARY


def fasting_for_day(day):
    """``{'key', 'is_fast', 'label_ru', 'label_en', 'note_ru', 'note_en'}``."""
    key = fasting_key(day)
    label_ru, label_en, note_ru, note_en, is_fast = _GUIDANCE[key]
    return {"key": key, "is_fast": is_fast, "label_ru": label_ru, "label_en": label_en,
            "note_ru": note_ru, "note_en": note_en}


# The six levels the secretary marks on a ServiceDay (services.FastingLevel),
# in English for the prompt. "none" is the model's default and does not mean
# the secretary decided "no fast" — see describe_day.
PARISH_FASTING_EN = {
    "none": "no fast",
    "fast": "fast day",
    "fish_wine_oil": "fast — fish, wine and oil allowed",
    "wine_oil": "fast — wine and oil allowed",
    "dry": "fast — dry eating (xerophagy)",
    "strict": "strict fast",
}


# ── orthocal.info ──────────────────────────────────────────────────────────

def orthocal_day(day=None):
    """The orthocal.info entry for a civil day, or None.

    Cached for six hours per day, so a busy chat costs one request a day.
    Never raises: the caller falls back to the offline description.
    """
    url_template = getattr(settings, "CHAT_ORTHOCAL_URL", "")
    if not url_template:
        return None
    day = day or date.today()
    key = f"chat:orthocal:{day.isoformat()}"
    cached = cache.get(key)
    if cached is not None:
        return cached or None  # an empty dict is a cached failure

    data = None
    try:
        resp = requests.get(
            url_template.format(year=day.year, month=day.month, day=day.day),
            timeout=ORTHOCAL_TIMEOUT, headers={"Accept": "application/json"},
        )
        resp.raise_for_status()
        raw = resp.json()
        readings = [r.get("display", "") for r in (raw.get("readings") or [])]
        fast = " — ".join(x for x in (raw.get("fast_level_desc"),
                                      raw.get("fast_exception_desc")) if x)
        data = {
            "title": (raw.get("summary_title") or "").strip(),
            "fast": fast,
            "readings": [r for r in readings if r],
        }
    except Exception as exc:
        # One line, no traceback: an unreachable feed is an expected outcome,
        # and the day is still described from the offline sources.
        logger.warning("orthocal: could not read %s (%s)", day, exc)

    # Cache a failure too, briefly, so a dead feed is not retried per message.
    cache.set(key, data or {}, ORTHOCAL_CACHE_SECONDS if data else 600)
    return data


# ── The parish's own schedule ──────────────────────────────────────────────

def parish_days(start, days):
    """``{date: ServiceDay}`` for the published days of the parish schedule."""
    from services.models import ServiceDay

    end = start + timedelta(days=days - 1)
    qs = (ServiceDay.objects.filter(is_published=True, date__gte=start, date__lte=end)
          .prefetch_related("items__service_type"))
    return {d.date: d for d in qs}


def service_lines(service_day):
    """'09:30 Литургия (примечание)' for every service of a day, in order."""
    out = []
    for item in service_day.items.all():
        line = f"{item.time:%H:%M} {item.service_type.name}"
        if item.note:
            line += f" ({item.note})"
        out.append(line)
    return out


def describe_day(day=None, service_day=None, with_orthocal=True):
    """Everything known about one civil day, parish schedule first.

    The church date, the computed fast and the great feast are always present;
    the parish entry, when there is one, adds what the parish actually serves
    and overrides the fast with the level the secretary set; orthocal adds the
    saints and readings when it can be reached.
    """
    day = day or date.today()
    computed = fasting_for_day(day)
    feast = feast_on(day)
    out = {
        "civil_date": day.isoformat(),
        "weekday": WEEKDAYS_EN[day.weekday()],
        "church_date": church_date_display(day, "en") + " (old style)",
        "church_date_ru": church_date_display(day, "ru") + " (ст. ст.)",
        "great_feast": f"{feast['name_ru']} / {feast['name_en']}" if feast else "",
        "fast": f"{computed['label_ru']} / {computed['label_en']}",
        "fast_note": computed["note_en"],
        "fast_source": "computed from the church calendar",
        "parish_feast": "",
        "services": [],
        "parish_note": "",
        "saints": "",
        "readings": [],
    }
    if service_day is not None:
        out["parish_feast"] = service_day.feast_title or ""
        out["services"] = service_lines(service_day)
        out["parish_note"] = service_day.note or ""
        level = service_day.fasting_level
        # "none" is the field's default, so it cannot be told from "the
        # secretary did not say". Only a level she actually chose overrides
        # the computed fast.
        if level and level != "none":
            out["fast"] = (f"{service_day.get_fasting_level_display()} / "
                           f"{PARISH_FASTING_EN.get(level, level)}")
            out["fast_source"] = "the parish schedule"
    if with_orthocal:
        extra = orthocal_day(day)
        if extra:
            out["saints"] = extra.get("title", "")
            out["readings"] = extra.get("readings", [])
    return out


def describe_days(start=None, days=7, with_orthocal=True):
    """:func:`describe_day` over a window, with the parish's own events folded in.

    This is what the bot needs to answer "is there a service on the 11th?" —
    the church day and the parish schedule are two different things and a
    visitor's question usually spans both.
    """
    start = start or date.today()
    try:
        days = int(days or 7)
    except (TypeError, ValueError):
        days = 7
    days = max(1, min(days, MAX_WINDOW_DAYS))

    try:
        schedule = parish_days(start, days)
    except Exception:
        logger.warning("chat calendar: the parish schedule could not be read", exc_info=True)
        schedule = {}

    from .knowledge import events_by_date
    events = events_by_date(start, days)

    out = []
    for offset in range(days):
        day = start + timedelta(days=offset)
        # orthocal is asked for the first week only: a sixty-day window would
        # otherwise cost sixty requests on a cold cache.
        entry = describe_day(day, schedule.get(day), with_orthocal=with_orthocal and offset < 7)
        entry["parish_events"] = events.get(day, [])
        out.append(entry)
    return out
