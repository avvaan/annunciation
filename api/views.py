# -*- coding: utf-8 -*-
"""The JSON a phone app reads — /api/v1/.

Everything here is read from the same places the public site reads, through
the same helpers, so the app can never say something the site does not: the
parish schedule (``services``), the church calendar the chat bot keeps
(``chat.church_calendar``: the old-style date, the great feasts, the fast),
the Announcement / ClergyMember / SiteSettings rows the office edits, the
news through ``chat.integrations``, and the site's own forms for names and
treba requests.

Each response is in one language, chosen by ``?lang=ru|en`` (Russian by
default, as on the site). Reads are public and cacheable; the writes take
JSON, are rate-limited per address behind the Cloudflare Tunnel
(``chat.ratelimit``) and, when ``MOBILE_APP_KEY`` is set, ask for it in
``X-App-Key``.

Ported from St Nina's api/views.py; the prayer book is not ported.
"""
from __future__ import annotations

import importlib
import json
import logging
import re
import time
from datetime import date, datetime, timedelta

import bleach
from django.apps import apps
from django.conf import settings
from django.core.paginator import EmptyPage, Paginator
from django.http import JsonResponse
from django.urls import NoReverseMatch, reverse
from django.utils import timezone, translation
from django.utils.html import strip_tags
from django.utils.text import Truncator
from django.utils.translation import gettext as _
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from chat import integrations, ratelimit

from .models import Device

logger = logging.getLogger(__name__)

API_VERSION = 1
LANGS = ("ru", "en")
READ_MAX_AGE = 5 * 60          # seconds a phone or a proxy may keep a read
STANDING_MAX_AGE = 60 * 60     # the parish facts and the list of trebas
DEFAULT_SERVICE_DAYS = 60
MAX_SERVICE_DAYS = 120
NEXT_SERVICE_DAYS = 14
NEWS_PAGE_SIZE = 20
# orthocal.info (saints and readings) is asked only for days near today, so a
# script walking ?date= across the years cannot turn the API into its client.
ORTHOCAL_WINDOW_DAYS = 31

# Per address, per hour. A family sends its names once a week; a robot does not.
WRITES_PER_HOUR = 10
DEVICE_WRITES_PER_HOUR = 30

TOKEN_RE = re.compile(r"^(ExponentPushToken|ExpoPushToken)\[[A-Za-z0-9_\-]{10,120}\]$")

# The site's pages the app opens in a browser, by URL name. Reversed under
# the asked language, so English links carry /en/.
SITE_PAGES = {
    "home": "core:home",
    "first_visit": "core:first_visit",
    "schedule": "services:schedule",
    "trebas": "core:trebas",
    "commemorations": "commemorations:submit",
    "clergy": "core:clergy",
    "about": "core:about",
    "donation": "core:donation",
    "contact": "core:contact",
    "newsletter": "newsletter:subscribe",
}
# Pages of apps the API only reads through a guard: the first name that
# reverses wins, a missing one is left out.
GUARDED_PAGES = {
    "news": ("news:list",),
    "events": ("events:list",),
    "gallery": ("gallery:list",),
    "blog": ("blog:list",),
    "sermons": ("sermons:list",),
    "service_requests": ("requests:service_request", "commemorations:service_request"),
}

NEWS_TAGS = ["p", "br", "strong", "b", "em", "i", "u", "a", "ul", "ol", "li",
             "h2", "h3", "h4", "blockquote", "img", "figure", "figcaption", "hr"]
NEWS_ATTRS = {"a": ["href"], "img": ["src", "alt", "width", "height"]}


# ── plumbing ────────────────────────────────────────────────────────────────

def _lang(request):
    lang = (request.GET.get("lang") or "").lower()[:2]
    return lang if lang in LANGS else "ru"


def _base(request):
    """The site's absolute address: SITE_URL, else the address asked."""
    return (getattr(settings, "SITE_URL", "") or request.build_absolute_uri("/")).rstrip("/")


def _absolute(request, url):
    """A path (a page, a media file) as a full address the phone can open."""
    if not url:
        return ""
    if url.startswith(("http://", "https://")):
        return url
    if url.startswith("//"):
        return "https:" + url
    return _base(request) + (url if url.startswith("/") else "/" + url)


def _page(request, name, args=None):
    """The absolute address of a named page under the active language, or ''."""
    try:
        return _absolute(request, reverse(name, args=list(args or [])))
    except NoReverseMatch:
        return ""


def _ok(payload, max_age=READ_MAX_AGE):
    resp = JsonResponse(payload, json_dumps_params={"ensure_ascii": False})
    resp["Cache-Control"] = f"public, max-age={max_age}" if max_age else "no-store"
    return resp


def _error(message, status=400, errors=None):
    body = {"ok": False, "error": str(message)}
    if errors:
        body["errors"] = errors
    resp = JsonResponse(body, status=status, json_dumps_params={"ensure_ascii": False})
    resp["Cache-Control"] = "no-store"
    return resp


def _json_body(request):
    try:
        data = json.loads(request.body or b"{}")
    except (ValueError, UnicodeDecodeError):
        return None
    return data if isinstance(data, dict) else None


def _app_key_ok(request):
    expected = getattr(settings, "MOBILE_APP_KEY", "")
    return not expected or request.headers.get("X-App-Key", "") == expected


def _form_errors(form):
    """``{'field': ['message', …], '__all__': [...]}`` — for the phone to show."""
    return {field: [str(e["message"]) for e in errs]
            for field, errs in form.errors.get_json_data().items()}


def _names(value):
    """A list of names or one string of them, as the site's textarea takes it."""
    if isinstance(value, (list, tuple)):
        return "\n".join(str(v) for v in value if str(v).strip())
    return str(value or "")


def _text(data, key, limit):
    return str(data.get(key) or "")[:limit]


def _parse_day(raw):
    try:
        return date.fromisoformat(raw) if raw else None
    except (TypeError, ValueError):
        return None


def _church_date(day, lang):
    """The old-style date, as ISO and as the parish writes it ('27 сентября')."""
    from chat.church_calendar import church_date_display, old_style

    return {"iso": old_style(day).isoformat(), "display": church_date_display(day, lang)}


def _weekday(day):
    from services.models import WEEKDAY_NAMES

    return str(WEEKDAY_NAMES[day.weekday()])


def _hhmm(value):
    return value.strftime("%H:%M") if value else ""


# ── the parish schedule ─────────────────────────────────────────────────────

def _service_items(day):
    """The services of one ServiceDay, in order."""
    return [{
        "time": _hhmm(item.time),
        "title": item.service_type.name,
        "note": item.note,
        "starts_at": f"{day.date.isoformat()}T{_hhmm(item.time)}",
    } for item in day.items.all()]


def _fasting(day):
    """The fast the secretary marked on a ServiceDay, or None for 'not said'."""
    level = day.fasting_level
    if not level or level == "none":
        return None
    return {"level": level, "label": str(day.get_fasting_level_display()),
            "tier": day.fasting_tier}


def _schedule(start, days):
    """``{date: ServiceDay}`` for every day the secretary entered, published or not.

    An unpublished day is kept on purpose: it means "nothing to show here", and
    the weekly round must not fill it in.
    """
    from services.models import ServiceDay

    end = start + timedelta(days=days - 1)
    qs = (ServiceDay.objects.filter(date__gte=start, date__lte=end)
          .prefetch_related("items__service_type"))
    return {d.date: d for d in qs}


def _weekly_rules():
    from services.models import RecurringServiceRule

    return [r for r in RecurringServiceRule.objects.filter(is_active=True)
            .prefetch_related("items__service_type").order_by("weekday")
            if r.items.all()]


def _weekly():
    """The ordinary week, from the template the secretary fills the schedule from."""
    from services.models import WEEKDAY_NAMES

    return [{
        # ISO weekday, Monday = 1 … Sunday = 7.
        "weekday": rule.weekday + 1,
        "day": str(WEEKDAY_NAMES[rule.weekday]),
        "services": [{"time": _hhmm(i.time), "title": i.service_type.name, "note": i.note}
                     for i in rule.items.all()],
    } for rule in _weekly_rules()]


def _next_service(lang):
    """The next service from now: the parish schedule first, then the weekly
    round for days the secretary has not entered yet (marked as such)."""
    now = timezone.localtime()
    today = now.date()
    schedule = _schedule(today, NEXT_SERVICE_DAYS)
    rules = None
    for offset in range(NEXT_SERVICE_DAYS):
        day = today + timedelta(days=offset)
        entered = schedule.get(day)
        if entered is not None:
            if not entered.is_published:
                continue
            candidates = [(i.time, i.service_type.name, i.note) for i in entered.items.all()]
            from_weekly = False
        else:
            if rules is None:
                rules = _weekly_rules()
            candidates = [(i.time, i.service_type.name, i.note)
                          for r in rules if r.weekday == day.weekday() for i in r.items.all()]
            from_weekly = True
        for when, title, note in sorted(candidates, key=lambda c: c[0]):
            if offset == 0 and when < now.time().replace(second=0, microsecond=0):
                continue
            item = {
                "date": day.isoformat(),
                "weekday": _weekday(day),
                "time": _hhmm(when),
                "title": title,
                "note": note,
                "starts_at": f"{day.isoformat()}T{_hhmm(when)}",
                "church_date": _church_date(day, lang),
                "feast_title": entered.feast_title if entered is not None else "",
            }
            if from_weekly:
                item["from_weekly_schedule"] = True
            return item
    return None


def _events(request, start, days):
    """Parish events (not services) in the window, when the events app is there."""
    qs = integrations.public("events")
    if qs is None:
        return []
    date_field = integrations.field("events", "date")
    out = []
    try:
        for e in qs.filter(**{f"{date_field}__gte": start,
                              f"{date_field}__lt": start + timedelta(days=days)}):
            when = integrations.value("events", e, "date", None)
            t = integrations.value("events", e, "time", None)
            out.append({
                "id": e.pk,
                "title": str(integrations.value("events", e, "title")),
                "date": when.isoformat() if when else "",
                "time": _hhmm(t),
                "location": str(integrations.value("events", e, "location")),
                "url": _absolute(request, integrations.detail_url("events", e)),
            })
    except Exception:
        logger.warning("api: the events could not be read", exc_info=True)
        return []
    return out


# ── reads ───────────────────────────────────────────────────────────────────

@require_GET
def index(request):
    endpoints = ["today", "services", "announcements", "parish", "service-types",
                 "commemorations", "devices"]
    if integrations.available("news"):
        endpoints.insert(3, "news")
    if _service_request_tools() is not None:
        endpoints.insert(-1, "service-requests")
    return _ok({"ok": True, "version": API_VERSION, "langs": list(LANGS), "endpoints": endpoints})


@require_GET
def today(request):
    """The church's account of one day (today unless ``?date=YYYY-MM-DD``)."""
    from chat import church_calendar as cc

    lang = _lang(request)
    local_today = timezone.localdate()
    day = _parse_day(request.GET.get("date")) or local_today

    with translation.override(lang):
        try:
            entered = _schedule(day, 1).get(day)
        except Exception:
            logger.warning("api: the parish schedule could not be read", exc_info=True)
            entered = None
        if entered is not None and not entered.is_published:
            entered = None

        computed = cc.fasting_for_day(day)
        fast = {"key": computed["key"], "is_fast": computed["is_fast"],
                "label": computed[f"label_{lang}"], "note": computed[f"note_{lang}"],
                "source": "calendar"}
        marked = _fasting(entered) if entered is not None else None
        if marked:
            # The secretary's mark wins over the computed fast.
            fast.update(is_fast=True, label=marked["label"], level=marked["level"],
                        tier=marked["tier"], source="parish")

        feasts = cc.great_feasts(start=day, count=4)
        feast = next((f for f in feasts if f["civil_date"] == day), None)
        extra = (cc.orthocal_day(day) or {}) if abs((day - local_today).days) <= ORTHOCAL_WINDOW_DAYS else {}

        payload = {
            "ok": True,
            "lang": lang,
            "date": day.isoformat(),
            "weekday": _weekday(day),
            "church_date": _church_date(day, lang),
            "feast": cc.feast_name(feast, lang) if feast else "",
            "patronal": bool(feast and feast.get("patronal")),
            "feast_title": entered.feast_title if entered is not None else "",
            "note": entered.note if entered is not None else "",
            # orthocal.info names the day's saints in English only.
            "saints": {"text": extra.get("title", ""), "lang": "en"},
            "readings": extra.get("readings", []),
            "fast": fast,
            "services": _service_items(entered) if entered is not None else [],
            "next_feasts": [{
                "name": cc.feast_name(f, lang),
                "date": f["civil_date"].isoformat(),
                "church_date": f["church_date"].isoformat(),
                "patronal": f["patronal"],
            } for f in feasts if f["civil_date"] > day][:3],
            "next_service": _safe_next_service(lang) if day == local_today else None,
        }
    return _ok(payload)


def _safe_next_service(lang):
    try:
        return _next_service(lang)
    except Exception:
        logger.warning("api: the next service could not be worked out", exc_info=True)
        return None


@require_GET
def services(request):
    """The parish schedule for the next ``?days=`` (60 by default), the
    ordinary week, and the parish events in the same window."""
    lang = _lang(request)
    try:
        days = max(1, min(int(request.GET.get("days", DEFAULT_SERVICE_DAYS)), MAX_SERVICE_DAYS))
    except (TypeError, ValueError):
        days = DEFAULT_SERVICE_DAYS
    start = timezone.localdate()

    with translation.override(lang):
        entered = _schedule(start, days)
        out_days = [{
            "date": d.date.isoformat(),
            "weekday": _weekday(d.date),
            "church_date": _church_date(d.date, lang),
            "feast_title": d.feast_title,
            "is_major": d.is_major,
            "fasting": _fasting(d),
            "note": d.note,
            "services": _service_items(d),
        } for _day, d in sorted(entered.items()) if d.is_published]
        payload = {
            "ok": True,
            "lang": lang,
            "days": days,
            "schedule": out_days,
            # Empty schedule with a weekly round: the secretary has not filled
            # the coming weeks in yet — the phone shows the ordinary week.
            "weekly": _weekly(),
            "events": _events(request, start, days),
        }
    return _ok(payload)


@require_GET
def announcements(request):
    from core.models import Announcement

    lang = _lang(request)
    with translation.override(lang):
        items = [{
            "id": a.pk,
            "title": a.title,
            "text": a.content,
            "link_url": a.link_url or "",
            "link_text": a.link_text or "",
            "created_at": a.created_at.isoformat(),
        } for a in Announcement.objects.filter(is_active=True)]
    return _ok({"ok": True, "lang": lang, "announcements": items})


def _tel(phone):
    digits = re.sub(r"[^\d+]", "", phone or "")
    return digits if len(re.sub(r"\D", "", digits)) >= 7 else ""


@require_GET
def parish(request):
    """The standing facts: who, where, how to reach, and the pages the app opens."""
    from core.models import ClergyMember, SiteSettings

    lang = _lang(request)
    with translation.override(lang):
        site = SiteSettings.get_solo()
        clergy = [{
            "name": c.name,
            "title": c.title,
            "bio": c.bio,
            "photo": _absolute(request, c.photo.url) if c.photo else "",
        } for c in ClergyMember.objects.filter(is_active=True)]
        links = {key: _page(request, name) for key, name in SITE_PAGES.items()}
        for key, names in GUARDED_PAGES.items():
            url = integrations.first_url(names)
            if url:
                links[key] = _absolute(request, url)
        payload = {
            "ok": True,
            "lang": lang,
            "name": site.parish_name,
            "short_name": site.parish_name_short,
            "city": site.city,
            "address": site.address,
            "phone": site.phone,
            "phone_tel": _tel(site.phone),
            "email": site.email,
            "website": links.get("home", ""),
            "social": {k: v for k, v in (("facebook", site.facebook_url),
                                         ("instagram", site.instagram_url),
                                         ("youtube", site.youtube_url)) if v},
            "clergy": clergy,
            "weekly": _weekly(),
            "links": {k: v for k, v in links.items() if v},
        }
    return _ok(payload, max_age=STANDING_MAX_AGE)


@require_GET
def service_types(request):
    """The trebas the site describes, and — when the site takes treba requests —
    the kinds one can ask for and what each needs."""
    from chat.knowledge import treba_text
    from core.trebas import TREBAS

    lang = _lang(request)
    with translation.override(lang):
        trebas_url = _page(request, "core:trebas")
        described = []
        for t in TREBAS:
            title, text = treba_text(t)
            described.append({
                "key": t["slug"],
                "title": title,
                "summary": str(t["blurb"]),
                "text": text,
                "url": f"{trebas_url}#{t['slug']}" if trebas_url else "",
            })
        requestable = []
        tools = _service_request_tools()
        if tools is not None:
            model = tools["form"]._meta.model
            address = set(getattr(model, "ADDRESS_TYPES", ()))
            names = set(getattr(model, "NAMES_TYPES", ()))
            choices = model._meta.get_field("service_type").choices or []
            requestable = [{
                "key": key,
                "label": str(label),
                "needs_address": key in address,
                "needs_names": key in names,
            } for key, label in choices]
    return _ok({"ok": True, "lang": lang, "service_types": described,
                "requests_open": tools is not None, "request_types": requestable},
               max_age=STANDING_MAX_AGE)


def _news_html(request, html):
    clean = bleach.clean(html or "", tags=NEWS_TAGS, attributes=NEWS_ATTRS,
                         protocols=["http", "https", "mailto", "tel"], strip=True)
    # Site-relative links and pictures become full addresses the phone can open.
    base = _base(request)
    return re.sub(r'(href|src)="/(?!/)', lambda m: f'{m.group(1)}="{base}/', clean)


def _news_card(request, post):
    body = integrations.value("news", post, "body")
    summary = str(integrations.value("news", post, "summary")) or \
        Truncator(strip_tags(body or "")).chars(220).strip()
    image = integrations.value("news", post, "image", None)
    when = integrations.value("news", post, "date", None)
    return {
        "slug": str(integrations.value("news", post, "slug")),
        "title": str(integrations.value("news", post, "title")),
        "summary": summary,
        "image": _absolute(request, image.url) if image else "",
        "author": str(integrations.value("news", post, "author")),
        "published_at": when.isoformat() if isinstance(when, datetime) else "",
        "url": _absolute(request, integrations.detail_url("news", post)),
    }


@require_GET
def news(request):
    lang = _lang(request)
    with translation.override(lang):
        qs = integrations.public("news")
        if qs is None:
            return _error(_("Этого раздела на сайте нет."), status=404)
        paginator = Paginator(qs, NEWS_PAGE_SIZE)
        try:
            page = paginator.page(int(request.GET.get("page", 1)))
        except (EmptyPage, ValueError):
            return _error(_("Такой страницы нет."), status=404)
        items = [_news_card(request, p) for p in page.object_list]
    return _ok({"ok": True, "lang": lang, "page": page.number,
                "pages": paginator.num_pages, "news": items})


@require_GET
def news_detail(request, slug):
    lang = _lang(request)
    with translation.override(lang):
        qs = integrations.public("news")
        if qs is None:
            return _error(_("Этого раздела на сайте нет."), status=404)
        post = qs.filter(**{integrations.field("news", "slug"): slug}).first()
        if post is None:
            return _error(_("Такой страницы нет."), status=404)
        item = _news_card(request, post)
        item["html"] = _news_html(request, integrations.value("news", post, "body"))
    return _ok({"ok": True, "lang": lang, "news": item})


# ── writes ──────────────────────────────────────────────────────────────────

def _guarded(request, bucket, ceiling):
    """The checks every write shares. Returns (data, None) or (None, response)."""
    if not _app_key_ok(request):
        return None, _error(_("Неизвестное приложение."), status=403)
    if ratelimit.hit(f"api-{bucket}", request, ceiling):
        return None, _error(_("Слишком много запросов. Попробуйте позже."), status=429)
    data = _json_body(request)
    if data is None:
        return None, _error(_("Ожидался JSON-объект."))
    return data, None


def _anti_bot_fields(form_class):
    """Values for the site form's own bot screening, which the app passes by
    other means (the key and the rate limit): an empty honeypot and a
    timestamp from a minute ago — plain for the note form, signed for the
    forms built on the anti-bot mixin."""
    fields = {}
    declared = getattr(form_class, "base_fields", {})
    if "website" in declared:
        fields["website"] = ""
    if "form_timestamp" in declared:
        fields["form_timestamp"] = str(time.time() - 60)
    if "ts" in declared:
        signer = _find(form_class.__module__, "signed_timestamp")
        if signer is not None:
            fields["ts"] = signer(time.time() - 60)
    return fields


def _find(module_name, attr):
    """``attr`` from a module or from its package's ``antibot`` module, or None."""
    package = module_name.rpartition(".")[0]
    for name in (module_name, f"{package}.antibot" if package else ""):
        if not name:
            continue
        try:
            found = getattr(importlib.import_module(name), attr, None)
        except ImportError:
            continue
        if found is not None:
            return found
    return None


def _save(form, lang, prepare=None):
    """Save a site form's record as the site's view does: noting the language
    it came in (when the model keeps one) and anything ``prepare`` sets."""
    obj = form.save(commit=False)
    if any(f.name == "language" for f in obj._meta.get_fields()):
        obj.language = lang
    if prepare is not None:
        prepare(obj)
    obj.save()
    form.save_m2m()
    return obj


def _notify_commemoration(note, request):
    """The office's letter, the same as for the site's form; the subject says
    the note came from the app."""
    from commemorations.services import notify_commemoration

    notify_commemoration(note, source="из приложения", request=request)


def _commemorations_helper(name):
    """A helper from ``commemorations.dates`` (where the site's own view gets
    it), or None if that area has moved it."""
    try:
        return getattr(importlib.import_module("commemorations.dates"), name, None)
    except ImportError:
        return None


def _prepare_note(note):
    """As the site's form does: a sorokoust is counted from the day it is
    handed in, and the person is told its first and last Liturgy."""
    span = _commemorations_helper("sorokoust_span")
    if span is not None and note.kind == "sorokoust" and hasattr(note, "first_service_date"):
        note.first_service_date, note.last_service_date = span()


def _next_liturgy():
    find = _commemorations_helper("next_liturgy_day")
    day = find() if find is not None else None
    return day.date.isoformat() if day else None


def _iso(value):
    return value.isoformat() if value else None


@csrf_exempt
@require_POST
def commemorations(request):
    """Names for the Liturgy — the same record, and the same letter to the
    office, as the site's own form."""
    from commemorations.forms import CommemorationForm
    from commemorations.models import Commemoration

    lang = _lang(request)
    with translation.override(lang):
        data, refusal = _guarded(request, "commemorations", WRITES_PER_HOUR)
        if refusal:
            return refusal
        kind = str(data.get("kind") or Commemoration.Kind.LITURGY)
        form = CommemorationForm({
            "kind": kind,
            "requester_name": _text(data, "requester_name", 200),
            "email": _text(data, "email", 254),
            "phone": _text(data, "phone", 50),
            "living_names": _names(data.get("living_names")),
            "departed_names": _names(data.get("departed_names")),
            "notes": _text(data, "notes", 2000),
            **_anti_bot_fields(CommemorationForm),
        })
        if not form.is_valid():
            return _error(_("Проверьте, пожалуйста, форму."), errors=_form_errors(form))
        note = _save(form, lang, prepare=_prepare_note)
        try:
            _notify_commemoration(note, request)
        except Exception as exc:                  # the names are saved either way
            logger.warning("api: the commemoration letter failed (%s)", exc)
        try:
            next_liturgy = _next_liturgy()
        except Exception:
            next_liturgy = None
    return _ok({
        "ok": True,
        "id": note.pk,
        "kind": note.kind,
        "next_liturgy": next_liturgy,
        # A sorokoust's first and last Liturgy; null for a single Liturgy.
        "first_service_date": _iso(getattr(note, "first_service_date", None)),
        "last_service_date": _iso(getattr(note, "last_service_date", None)),
    }, max_age=0)


def _service_request_tools():
    """The site's treba-request form and its notifier, or None.

    Treba requests live in ``commemorations`` (an app labelled ``requests``
    is looked at too): ``ServiceRequestForm`` in its ``forms`` and
    ``notify_new_request(service_request, request)`` in its
    ``service_requests``. Without them the endpoint answers 404.
    """
    for label in ("commemorations", "requests"):
        config = apps.app_configs.get(label)
        if config is None:
            continue
        try:
            form = getattr(importlib.import_module(f"{config.name}.forms"),
                           "ServiceRequestForm", None)
        except ImportError:
            form = None
        if form is None:
            continue
        try:
            notify = getattr(importlib.import_module(f"{config.name}.service_requests"),
                             "notify_new_request", None)
        except ImportError:
            notify = None
        return {"form": form, "notify": notify}
    return None


@csrf_exempt
@require_POST
def service_requests(request):
    """A treba request — the same record and the same letters as the site's form."""
    lang = _lang(request)
    with translation.override(lang):
        tools = _service_request_tools()
        if tools is None:
            return _error(_("Этого раздела на сайте нет."), status=404)
        data, refusal = _guarded(request, "service-requests", WRITES_PER_HOUR)
        if refusal:
            return refusal
        form_class = tools["form"]
        form = form_class({
            "service_type": _text(data, "service_type", 40),
            "requester_name": _text(data, "requester_name", 200),
            "email": _text(data, "email", 254),
            "phone": _text(data, "phone", 50),
            "address": _text(data, "address", 300),
            "names": _names(data.get("names")),
            "preferred_date": _text(data, "preferred_date", 10),
            "preferred_time_notes": _text(data, "preferred_time_notes", 200),
            "notes": _text(data, "notes", 2000),
            **_anti_bot_fields(form_class),
        })
        if not form.is_valid():
            return _error(_("Проверьте, пожалуйста, форму."), errors=_form_errors(form))
        service_request = _save(form, lang)
        if tools["notify"] is not None:
            try:
                tools["notify"](service_request, request)
            except Exception as exc:              # the request is saved either way
                logger.warning("api: the treba letters failed (%s)", exc)
    return _ok({"ok": True, "id": service_request.pk}, max_age=0)


@csrf_exempt
@require_http_methods(["POST", "DELETE"])
def devices(request):
    """Register a phone for notices (POST), or forget it (DELETE)."""
    with translation.override(_lang(request)):
        data, refusal = _guarded(request, "devices", DEVICE_WRITES_PER_HOUR)
        if refusal:
            return refusal

        token = str(data.get("token") or "").strip()
        if not TOKEN_RE.match(token):
            return _error(_("Нужен действительный адрес для уведомлений Expo."),
                          errors={"token": [_("Неверный адрес.")]})

    if request.method == "DELETE":
        Device.objects.filter(token=token).update(is_active=False)
        return _ok({"ok": True}, max_age=0)

    topics = data.get("topics") if isinstance(data.get("topics"), dict) else {}
    defaults = {
        "platform": data.get("platform") if data.get("platform") in ("ios", "android") else "ios",
        "lang": data.get("lang") if data.get("lang") in LANGS else "ru",
        "is_active": True,
        "last_error": "",
    }
    for topic in ("announcements", "services", "feasts"):
        if topic in topics:
            defaults[topic] = bool(topics[topic])
    device, created = Device.objects.update_or_create(token=token, defaults=defaults)
    return _ok({"ok": True, "created": created, "topics": {
        "announcements": device.announcements,
        "services": device.services,
        "feasts": device.feasts,
    }}, max_age=0)
