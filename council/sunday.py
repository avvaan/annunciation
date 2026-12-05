""""This Sunday" for the council dashboard: the coming Sunday's services from
the parish schedule, its Scripture readings, and the week's birthdays.

The readings come from orthocal.info (``COUNCIL_READINGS_API``), cached for
six hours; a failure there only blanks the readings, never the page. The
services come from the ``services`` app's published schedule. Birthdays come
from ``ParishProfile`` (imported from ChMeetings).
"""

import logging
from datetime import date, timedelta

from django.conf import settings
from django.core.cache import cache
from django.utils import timezone

logger = logging.getLogger(__name__)

SUNDAY_WEEKDAY = 6
BIRTHDAY_WINDOW_DAYS = 7


def next_sunday(today=None):
    today = today or timezone.localdate()
    return today + timedelta(days=(SUNDAY_WEEKDAY - today.weekday()) % 7)


# ── birthdays ─────────────────────────────────────────────────────────────────

def _birthday_observed_on(birthdate, year):
    try:
        return birthdate.replace(year=year)
    except ValueError:
        # Keep leap-day birthdays visible in non-leap years.
        return date(year, 2, 28)


def week_birthdays(service_date):
    """Active people whose birthday falls in the week starting ``service_date``."""
    from .models import ParishProfile

    week_end = service_date + timedelta(days=BIRTHDAY_WINDOW_DAYS - 1)
    reminders = []
    profiles = ParishProfile.objects.select_related("user").filter(
        birthdate__isnull=False, user__is_active=True,
    )
    for profile in profiles:
        occurrence = _birthday_observed_on(profile.birthdate, service_date.year)
        if occurrence < service_date:
            occurrence = _birthday_observed_on(profile.birthdate, service_date.year + 1)
        if occurrence > week_end:
            continue
        user = profile.user
        name = user.get_full_name() or user.get_username()
        if profile.nickname and profile.nickname.lower() not in name.lower():
            name = f"{name} ({profile.nickname})"
        reminders.append({
            "profile": profile,
            "user": user,
            "name": name,
            "date": occurrence,
            "is_service_day": occurrence == service_date,
        })
    reminders.sort(key=lambda item: (
        item["date"], item["user"].last_name.lower(), item["user"].first_name.lower(),
        item["user"].get_username().lower(),
    ))
    return reminders


# ── services ──────────────────────────────────────────────────────────────────

def sunday_services(service_date):
    """The published schedule for that day: feast title and the services."""
    try:
        from services.models import ServiceDay
    except ImportError:  # pragma: no cover
        return None
    day = (
        ServiceDay.objects.filter(date=service_date, is_published=True)
        .prefetch_related("items__service_type").first()
    )
    if day is None:
        return None
    return {
        "feast": day.feast_title,
        "items": [
            {"time": item.time, "name": str(item.service_type), "note": item.note}
            for item in day.items.all()
        ],
    }


# ── readings ──────────────────────────────────────────────────────────────────

def _reading_entry(reading):
    paragraphs = []
    current = []
    for verse in reading.get("passage") or []:
        if verse.get("paragraph_start") and current:
            paragraphs.append(current)
            current = []
        chapter = verse.get("chapter")
        verse_num = verse.get("verse")
        current.append({
            "reference": (
                f"{chapter}:{verse_num}" if chapter is not None and verse_num is not None else ""
            ),
            "content": verse.get("content") or "",
        })
    if current:
        paragraphs.append(current)
    return {
        "source": reading.get("source") or "",
        "display": reading.get("display") or reading.get("short_display") or "",
        "paragraphs": paragraphs,
    }


def reading_plain_text(readings):
    lines = []
    for reading in readings or []:
        if reading.get("display"):
            lines.append(reading["display"])
        for paragraph in reading.get("paragraphs") or []:
            verses = []
            for verse in paragraph:
                ref = f"{verse['reference']} " if verse.get("reference") else ""
                verses.append(f"{ref}{verse.get('content', '')}".strip())
            if verses:
                lines.append(" ".join(verses))
    return "\n\n".join(lines).strip()


def _readings_for_liturgy(readings):
    epistles, gospels, matins_gospels = [], [], []
    epistle_readings, gospel_readings = [], []
    for reading in readings or []:
        source = (reading.get("source") or "").lower()
        display = reading.get("display") or reading.get("short_display") or ""
        if not display:
            continue
        if "gospel" in source:
            if "matins" in source:
                matins_gospels.append(display)
            else:
                gospels.append(display)
                gospel_readings.append(_reading_entry(reading))
        elif source in {"epistle", "apostle"} or "epistle" in source:
            epistles.append(display)
            epistle_readings.append(_reading_entry(reading))
    return {
        "epistle": " · ".join(epistles),
        "gospel": " · ".join(gospels),
        "matins_gospel": " · ".join(matins_gospels),
        "epistle_readings": epistle_readings,
        "gospel_readings": gospel_readings,
    }


def liturgical_calendar(service_date):
    """The day's title, saints, fast and readings from orthocal.info (cached)."""
    data = {
        "date": service_date, "title": "", "feasts": [], "saints": [], "fast": "",
        "epistle": "", "gospel": "", "matins_gospel": "",
        "epistle_readings": [], "gospel_readings": [], "error": "",
    }
    base = (getattr(settings, "COUNCIL_READINGS_API", "") or "").rstrip("/")
    if not base:
        return data
    cache_key = f"council:sunday-liturgical:{service_date.isoformat()}"
    cached = cache.get(cache_key)
    if cached is not None:
        return cached
    try:
        import requests

        response = requests.get(
            f"{base}/{service_date.year}/{service_date.month}/{service_date.day}/", timeout=6,
        )
        response.raise_for_status()
        payload = response.json()
        fast = [payload.get("fast_level_desc"), payload.get("fast_exception_desc")]
        data.update({
            "title": payload.get("summary_title") or "",
            "feasts": payload.get("feasts") or [],
            "saints": payload.get("saints") or [],
            "fast": " — ".join(part for part in fast if part),
            **_readings_for_liturgy(payload.get("readings")),
        })
    except Exception as exc:  # noqa: BLE001 — the card must not break the page
        logger.warning("Could not load the Sunday liturgical calendar: %s", exc)
        data["error"] = "Не удалось загрузить чтения дня."
    cache.set(cache_key, data, 60 * 60 * 6)
    return data


def sunday_brief(service_date):
    return {
        "date": service_date,
        "services": sunday_services(service_date),
        "calendar": liturgical_calendar(service_date),
    }
