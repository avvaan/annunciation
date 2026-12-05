"""Когда прочтут записку: ближайшая литургия по расписанию прихода."""

from datetime import timedelta

from django.utils import timezone

from .models import Commemoration, sorokoust_end


def next_liturgy_day(today=None):
    """Ближайший день, где в составе службы есть литургия: записку читают
    на проскомидии, а не на всенощной."""
    from services.models import ServiceDay

    today = today or timezone.localdate()
    for day in (
        ServiceDay.objects.filter(is_published=True, date__gte=today)
        .prefetch_related("items__service_type").order_by("date")[:30]
    ):
        for item in day.items.all():
            if "литург" in item.service_type.name.lower():
                return day
    return None


def next_sunday(today=None):
    today = today or timezone.localdate()
    return today + timedelta(days=(6 - today.weekday()) % 7)


def next_liturgy_date(today=None):
    """Дата ближайшей литургии; без расписания — ближайшее воскресенье,
    как считал донор."""
    day = next_liturgy_day(today)
    return day.date if day else next_sunday(today)


def sorokoust_span(first=None):
    """(первая, последняя) литургия сорокоуста, поданного сегодня."""
    first = first or next_liturgy_date()
    return first, sorokoust_end(first, Commemoration.SOROKOUST_LITURGIES)
