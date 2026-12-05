"""The visits panel at the top of the admin's first page.

Ported from St Nina's visits app. Read from visits.PageView (see
middleware.py for what is counted and what is not). A *visit* here is one
person on one day — the visitor code changes every day on purpose — so
"visits in the last 7 days" is the sum of seven days' visitors, and somebody
who came on Saturday and on Sunday is two.

Every number is one GROUP BY over an indexed date, a handful of them per
opening of the admin, which at a parish's traffic is nothing. The panel is
built only for someone allowed to view page views; core.admin_site wraps the
call so a failure here loses the panel, never the admin.

Words are left to the template (admin/_site_visits.html), which formats the
dates and plural forms in the admin's language; this module hands it numbers,
dates and keys.
"""

from datetime import timedelta

from django.conf import settings
from django.core.cache import cache
from django.db.models import Count
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from .models import PageView

RANGES = (7, 30, 90)
DEFAULT_RANGE = 30
TOP_PAGES = 10
TOP_SOURCES = 8

DIRECT = _("Напрямую — набрали адрес, закладка или приложение")
LANGS = {"ru": _("Русский"), "en": _("Английский")}
DEVICES = dict(PageView.DEVICE_CHOICES)


def keep_days():
    return int(getattr(settings, "VISITS_KEEP_DAYS", 400))


def prune(today):
    """Drop the rows older than VISITS_KEEP_DAYS — at most once a day (per
    process: the cache is local memory, so a second gunicorn worker may run
    the same harmless DELETE once more)."""
    if not cache.add("visits:pruned:%s" % today.isoformat(), 1, 60 * 60 * 26):
        return 0
    deleted, _rows = PageView.objects.filter(day__lt=today - timedelta(days=keep_days())).delete()
    return deleted


def nice_top(value):
    """The top of the chart's scale: the first round, even number ≥ value, so
    the halfway gridline is a whole number too (4, 6, 10, 12, 20, 30, 150…)."""
    value = max(value, 4)
    power = 1
    while True:
        for step in (1, 1.2, 1.5, 2, 2.5, 3, 4, 5, 6, 8):
            top = step * power
            if top >= value and top == int(top) and int(top) % 2 == 0:
                return int(top)
        power *= 10


def share(part, whole):
    if not whole:
        return 0
    pct = round(part * 100 / whole)
    return 1 if part and not pct else pct


def _delta(now, before, complete):
    """The change on the period before — only when that period was counted in
    full and had something in it; a rise from nothing is not a percentage."""
    if not complete or not before:
        return None
    pct = round((now - before) * 100 / before)
    return {"pct": abs(pct), "up": pct > 0, "same": pct == 0}


def _x_label(day, days, index):
    """Which bars carry a date under them, and in what shape: every day
    across a week ('weekday': "Пн 7"), the Sundays across a month ('day':
    "7 дек"), the first of each month across three ('month': "Дек")."""
    if days <= 7:
        return "weekday"
    if days <= 31:
        return "day" if day.weekday() == 6 else ""
    # the first column names its month too, unless that month is nearly over
    # and its name would sit on top of the next one's
    if day.day == 1 or (index == 0 and day.day <= 15):
        return "month"
    return ""


def summary(days=DEFAULT_RANGE, today=None):
    today = today or timezone.localdate()
    days = days if days in RANGES else DEFAULT_RANGE

    first = PageView.objects.order_by("day").values_list("day", flat=True).first()
    base = {"range": days, "ranges": RANGES, "since": first,
            "keep_days": keep_days(), "empty": first is None}
    if first is None:
        return base

    # One query for the chart and all four figures: enough days for the
    # chosen range and for "the 30 days before the last 30".
    window = max(days, 60)
    daily = {
        row["day"]: row for row in
        PageView.objects.filter(day__gt=today - timedelta(days=window))
        .values("day").annotate(views=Count("id"), visitors=Count("visitor", distinct=True))
    }

    def span(length, back=0):
        end = today - timedelta(days=back)
        begin = end - timedelta(days=length - 1)
        rows = [r for d, r in daily.items() if begin <= d <= end]
        return (sum(r["visitors"] for r in rows), sum(r["views"] for r in rows),
                first <= begin)

    today_v, today_p, _full = span(1)
    yest_v, yest_p, _full = span(1, back=1)
    week_v, week_p, _full = span(7)
    prev_week_v, _p, prev_week_full = span(7, back=7)
    month_v, month_p, _full = span(30)
    prev_month_v, _p, prev_month_full = span(30, back=30)

    # 'unit' picks the noun in the template: a day counts visitors, a period
    # counts visits (one person on two days is two visits).
    tiles = [
        {"key": "today", "label": _("Сегодня, пока"), "value": today_v, "unit": "visitor",
         "views": today_p, "delta": None},
        {"key": "yesterday", "label": _("Вчера"), "value": yest_v, "unit": "visitor",
         "views": yest_p, "delta": None},
        {"key": "week", "label": _("За 7 дней"), "value": week_v, "unit": "visit",
         "views": week_p, "delta": _delta(week_v, prev_week_v, prev_week_full),
         "against": _("за предыдущие 7 дней")},
        {"key": "month", "label": _("За 30 дней"), "value": month_v, "unit": "visit",
         "views": month_p, "delta": _delta(month_v, prev_month_v, prev_month_full),
         "against": _("за предыдущие 30 дней")},
    ]

    # ── the chart: one column per day of the chosen range ──────────────────
    start = today - timedelta(days=days - 1)
    series = []
    for index in range(days):
        day = start + timedelta(days=index)
        row = daily.get(day, {})
        series.append({
            "day": day,
            "visitors": row.get("visitors", 0),
            "views": row.get("views", 0),
            "counted": day >= first,
            "is_today": day == today,
            "label": _x_label(day, days, index),
            # the tooltip hangs off the column; near the ends it is pinned to
            # the column's outer edge so it never runs off the panel
            "tip": "start" if index < days * .2 else ("end" if index >= days * .8 else ""),
            # and a date under the first or last column starts or ends there
            "edge": "start" if index < 2 else ("end" if index >= days - 2 else ""),
        })
    top = nice_top(max(d["visitors"] for d in series))
    peak = max(series, key=lambda d: (d["visitors"], d["day"]))
    for d in series:
        # A string, not a float: the admin speaks Russian, where Django would
        # print 50,00 — which is not a length CSS can read (St Nina's trap).
        d["height"] = "%.2f" % (d["visitors"] * 100 / top)
        d["marked"] = d["is_today"] or (d is peak and peak["visitors"] > 0)

    range_v = sum(d["visitors"] for d in series)
    range_p = sum(d["views"] for d in series)
    in_range = PageView.objects.filter(day__gte=start)

    # ── the most read pages ────────────────────────────────────────────────
    pages = list(
        in_range.values("path")
        .annotate(visitors=Count("visitor", distinct=True), views=Count("id"))
        .order_by("-visitors", "-views", "path")[:TOP_PAGES]
    )
    # The office reads Russian, so a page is named by its Russian title when
    # one was ever seen, and by any title otherwise.
    russian, any_title = {}, {}
    for path, title, lang in (in_range.filter(path__in=[p["path"] for p in pages])
                              .exclude(title="").order_by("-at")
                              .values_list("path", "title", "lang")[:5000]):
        any_title.setdefault(path, title)
        if lang == "ru":
            russian.setdefault(path, title)
    for page in pages:
        page["title"] = russian.get(page["path"]) or any_title.get(page["path"]) or page["path"]
        page["share"] = share(page["visitors"], range_v)
        # a link to the page itself, for a path that is plainly one of ours
        page["href"] = page["path"] if page["path"].startswith("/") and not page["path"].startswith("//") else ""

    # ── where the visits came from ─────────────────────────────────────────
    referred = in_range.exclude(source="")
    sources = [
        {"name": row["source"], "visits": row["visits"]}
        for row in referred.values("source").annotate(visits=Count("visitor", distinct=True))
        .order_by("-visits", "source")[:TOP_SOURCES]
    ]
    from_somewhere = referred.aggregate(n=Count("visitor", distinct=True))["n"] or 0
    direct = max(range_v - from_somewhere, 0)
    if direct:
        sources.append({"name": DIRECT, "visits": direct, "direct": True})
    sources.sort(key=lambda s: (-s["visits"], s.get("direct", False), str(s["name"])))
    for source in sources:
        source["share"] = share(source["visits"], range_v)

    # ── in which language, on what ─────────────────────────────────────────
    by_lang = {r["lang"]: r["views"] for r in in_range.values("lang").annotate(views=Count("id"))}
    langs = [{"name": LANGS.get(code, code), "share": share(n, range_p)}
             for code, n in sorted(by_lang.items(), key=lambda kv: (-kv[1], kv[0]))]
    by_device = {r["device"]: r["visits"] for r in
                 in_range.values("device").annotate(visits=Count("visitor", distinct=True))}
    devices_total = sum(by_device.values())
    devices = [{"name": DEVICES.get(code, code), "share": share(n, devices_total)}
               for code, n in sorted(by_device.items(), key=lambda kv: (-kv[1], kv[0]))]

    base.update({
        "tiles": tiles,
        "days": series,
        "top": top,
        "ticks": [top, top // 2],
        "peak": peak if peak["visitors"] else None,
        "range_visits": range_v,
        "range_views": range_p,
        "pages": pages,
        "sources": sources,
        "langs": langs,
        "devices": devices,
        "partial": first > start,
    })
    return base


def dashboard(request):
    """The panel for this request, or None for someone not allowed to see it."""
    if not request.user.has_perm("visits.view_pageview"):
        return None
    try:
        days = int(request.GET.get("visits", DEFAULT_RANGE))
    except (TypeError, ValueError):
        days = DEFAULT_RANGE
    today = timezone.localdate()
    prune(today)
    return summary(days, today)
