"""Fasting guidance for the Coffee Hour Sundays.

Three sources, in order of authority:

1. a hand-written ``FastingWeekNote`` for that Sunday (a leader's word);
2. the service schedule — a published ``services.ServiceDay`` whose
   ``fasting_level`` the secretary set to anything but the default;
3. the old-calendar computation in ``services.fasting``.

The first is this app's; the other two live in ``services.fasting`` so other
parts of the site can ask the same question.
"""

from django.utils.translation import get_language

from services import fasting as calendar


def computed_guidance(day, service_days=None):
    """Service schedule if it says, else the calendar — no hand notes."""
    return calendar.fasting_for_date(day, service_days=service_days)


def guidance_map(days):
    """``{date: guidance}`` for many days, in three queries at most."""
    from .models import FastingWeekNote

    days = sorted(set(days))
    if not days:
        return {}
    service_days = calendar.service_days_by_date(days[0], days[-1])
    notes = {n.date: n for n in FastingWeekNote.objects.filter(date__in=days)}
    result = {}
    for day in days:
        computed = computed_guidance(day, service_days)
        note = notes.get(day)
        result[day] = localized(note.as_guidance(computed) if note else computed)
    return result


def sunday_guidance(day):
    return guidance_map([day])[day]


def localized(guidance, lang=None):
    """Add ``label`` and ``note`` in the active language."""
    lang = (lang or get_language() or "ru")[:2]
    english = lang == "en"
    guidance = dict(guidance)
    guidance["label"] = guidance["label_en"] if english else guidance["label_ru"]
    guidance["note"] = guidance["note_en"] if english else guidance["note_ru"]
    return guidance
