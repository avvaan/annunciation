# -*- coding: utf-8 -*-
"""What the chat bot knows about the parish.

Three layers, smallest first:

1. :func:`parish_facts` — the handful of things every answer may need: the
   parish's name, address, phone, e-mail, jurisdiction and calendar. Read from
   ``SiteSettings`` (the same row the footer and the contact page show) and
   from settings, never written into the code.
2. :func:`live_context` — a short snapshot built from the database for every
   answer: today in the church calendar, the next great feasts, the parish's
   upcoming services from the ``services`` schedule and its standing weekly
   round, the clergy, the announcements, and — once those apps exist — the
   next events, the latest news, sermons and newsletters. Small enough to sit
   in the system prompt, so "when is the next Liturgy?" needs no tool call.
3. :func:`search_site` / :func:`read_article` — the rest of the public site on
   demand: the parish pages (first visit, trebas, commemoration notes,
   donations, the Russian school, the building project, the history, the
   calendar and bulletin PDFs, the ministries) and the guarded content of the
   apps being built in parallel (``chat.integrations``).

**Only public content is reachable.** Nothing from the council or ministry
portals, no commemoration notes or requests people submitted, no contact
messages or inquiries, no member records — none of those models is read here,
and the prompt says so as well.
"""
from __future__ import annotations

import html
import logging
import re
from datetime import timedelta

from django.conf import settings
from django.core.exceptions import FieldError
from django.urls import NoReverseMatch, reverse
from django.utils import timezone
from django.utils.html import strip_tags

from . import integrations

logger = logging.getLogger(__name__)


def plain_text(value):
    """Prose from stored HTML: tags stripped, entities decoded, spaces collapsed."""
    text = strip_tags(str(value or ""))
    text = html.unescape(text)
    text = re.sub(r"[ \t\r\f\v]+", " ", text)
    text = re.sub(r"\n\s*\n+", "\n\n", text)
    return text.strip()


def site_url(url_name, args=None):
    """Absolute-path URL for a named route, or '' when it cannot be reversed.

    Reversing happens under the active language, so a visitor on an English
    page is handed ``/en/…`` links and a Russian one the unprefixed ones.
    """
    try:
        return reverse(url_name, args=list(args or []))
    except NoReverseMatch:
        return ""


def _site():
    from core.models import SiteSettings

    return SiteSettings.get_solo()


def _both(obj, attr):
    return integrations.text_in_both(obj, attr)


# ── Layer 1: the fixed parish facts ────────────────────────────────────────

def parish_facts():
    """The parish's standing facts, from SiteSettings and settings."""
    site = _site()
    name_ru = getattr(site, "parish_name_ru", None) or site.parish_name
    name_en = getattr(site, "parish_name_en", None) or ""
    city_en = getattr(site, "city_en", None) or ""
    city = site.city + (f" ({city_en})" if city_en and city_en != site.city else "")
    lines = [
        f"{name_ru}" + (f" (in English: {name_en})" if name_en and name_en != name_ru else "")
        + f" is an Orthodox parish of the Orthodox Church in America (OCA) in {city}."
        " Its patronal feast is the Annunciation of the Most Holy Theotokos.",
        "",
    ]
    if site.address:
        lines.append(f"- Address: {site.address}, {site.city}.")
    if site.phone:
        lines.append(f"- Phone: {site.phone}.")
    if site.email:
        lines.append(f"- Email: {site.email}.")
    site_address = getattr(settings, "SITE_URL", "")
    if site_address:
        lines.append(f"- Website: {site_address}/")
    lines += [
        "- Most parishioners speak Russian. The website is published in Russian "
        "(the main language) and in English.",
        "- THE PARISH KEEPS THE OLD (JULIAN) CALENDAR. Church dates run thirteen "
        "days behind the civil calendar: a feast the church calendar prints on 29 "
        "August is kept on 11 September of the civil year, Christmas (25 December "
        "in church dates) on 7 January, the Annunciation (25 March) on 7 April. "
        "Never tell a visitor that a feast \"has passed\" from its church date "
        "alone. The church_calendar tool gives both dates for any day, and the "
        "feast list below is already converted.",
        "- The parish's own service schedule (published on the website by the "
        "secretary) is the authority on what is served when. Do not promise a "
        "service that is not on it.",
        "- Everyone is welcome at the services, Orthodox or not.",
    ]
    if site.realm_giving_url:
        lines.append(f"- Online giving goes through the parish's Realm page: {site.realm_giving_url}")
    if site.realm_membership_url:
        lines.append(f"- Parish membership is handled through Realm: {site.realm_membership_url}")
    socials = [u for u in (site.facebook_url, site.instagram_url, site.youtube_url) if u]
    if socials:
        lines.append("- The parish online: " + " · ".join(socials))
    return "\n".join(lines)


# The pages a visitor is most often sent to. url_name → what it is for.
KEY_PAGES = [
    ("core:home", "the parish home page"),
    ("services:schedule", "the service schedule — every service with its time"),
    ("core:first_visit", "first time at an Orthodox service? what to expect, and a form to write to the clergy"),
    ("core:trebas", "trebas and sacraments: baptism, wedding, funeral, moleben, panikhida, house blessing"),
    ("commemorations:submit", "submit names for commemoration at the Liturgy (o zdravii / o upokoenii, sorokoust)"),
    ("requests:service_request", "ask for a treba online: moleben, panikhida, house or car blessing, baptism, wedding, funeral"),
    ("requests:newcomer", "new to the parish? leave your details so the parish can welcome you"),
    ("core:contact", "address, how to find the church, and the contact form"),
    ("core:clergy", "the clergy"),
    ("core:about", "about the parish"),
    ("history:page", "the parish history"),
    ("core:donation", "how to donate"),
    ("building:project", "the building project and its fund"),
    ("school:page", "the Russian school for children"),
    ("publications:list", "the monthly calendar and the bulletin as PDF"),
    ("ministries:ministry_list", "the parish ministries"),
    ("newsletter:subscribe", "sign up for the parish newsletter"),
]


def key_page_links():
    lines = []
    for name, what in KEY_PAGES:
        url = site_url(name)
        if url:
            lines.append(f"- {url} — {what}")
    for key, what in (("news", "parish news"), ("events", "upcoming parish events"),
                      ("albums", "the photo gallery"), ("blog", "articles and sermons")):
        if integrations.available(key):
            url = integrations.index_url(key)
            if url:
                lines.append(f"- {url} — {what}")
    return "\n".join(lines)


# ── Layer 2: the live snapshot ─────────────────────────────────────────────

def _church_day_lines():
    """Today in the church calendar — old-style date, feast, fast, saints."""
    from .church_calendar import describe_day, parish_days

    today = timezone.localdate()
    day = describe_day(today, parish_days(today, 1).get(today))
    lines = [f"- Church (old-style) date: {day['church_date']}"]
    if day["great_feast"]:
        lines.append(f"- Great feast today: {day['great_feast']}")
    if day["parish_feast"]:
        lines.append(f"- In the parish schedule: {day['parish_feast']}")
    if day["saints"]:
        lines.append(f"- Commemorated today: {day['saints']}")
    lines.append(f"- Fasting: {day['fast']} ({day['fast_source']})")
    if day["fast_note"] and day["fast_source"].startswith("computed"):
        lines.append(f"- What that means at table: {day['fast_note']}")
    if day["services"]:
        lines.append("- Services today: " + " · ".join(day["services"]))
    if day["readings"]:
        lines.append("- Appointed readings: " + " · ".join(day["readings"]))
    return lines


def _feast_lines(count=6):
    """The next great feasts, on the civil dates they are actually kept."""
    from .church_calendar import MONTHS_EN, civil_display, great_feasts

    out = []
    for feast in great_feasts(timezone.localdate(), count):
        civil = civil_display(feast["civil_date"])
        name = f"{feast['name_ru']} / {feast['name_en']}"
        if feast["movable"]:
            out.append(f"- {name}: {civil} (movable, from Pascha)")
        else:
            church = feast["church_date"]
            out.append(f"- {name}: {civil} (church date {church.day} "
                       f"{MONTHS_EN[church.month - 1]})")
    return out


def _upcoming_service_lines(days=21, limit=14):
    """The parish's own schedule: the next published days that have services."""
    from services.models import ServiceDay

    from .church_calendar import (PARISH_FASTING_EN, church_date_display,
                                  civil_display, service_lines)

    today = timezone.localdate()
    qs = (ServiceDay.objects
          .filter(is_published=True, date__gte=today, date__lte=today + timedelta(days=days))
          .prefetch_related("items__service_type").order_by("date"))
    out = []
    for day in qs:
        services = service_lines(day)
        if not services and not day.feast_title:
            continue
        line = f"- {civil_display(day.date)} (church date {church_date_display(day.date)})"
        if day.feast_title:
            line += f" — {day.feast_title}" + (" [great feast]" if day.is_major else "")
        if services:
            line += ": " + " · ".join(services)
        if day.fasting_level and day.fasting_level != "none":
            line += f" [fasting: {PARISH_FASTING_EN.get(day.fasting_level, day.fasting_level)}]"
        if day.note:
            line += f" — note: {plain_text(day.note)[:200]}"
        out.append(line)
        if len(out) >= limit:
            break
    return out


def _weekly_lines():
    """The standing week (services.RecurringServiceRule) — the usual round."""
    from services.models import RecurringServiceRule

    from .church_calendar import WEEKDAYS_EN

    out = []
    rules = (RecurringServiceRule.objects.filter(is_active=True)
             .prefetch_related("items__service_type").order_by("weekday"))
    for rule in rules:
        items = list(rule.items.all())
        if not items:
            continue
        parts = [f"{i.time:%H:%M} {i.service_type.name}" + (f" ({i.note})" if i.note else "")
                 for i in items]
        out.append(f"- {WEEKDAYS_EN[rule.weekday]}s: " + " · ".join(parts))
    return out


def _clergy_lines():
    from core.models import ClergyMember

    return [f"- {c.name} — {c.title}"
            for c in ClergyMember.objects.filter(is_active=True).order_by("order", "id")[:8]]


def _announcement_lines():
    from core.models import Announcement

    out = []
    for a in Announcement.objects.filter(is_active=True).order_by("order", "-created_at")[:6]:
        line = f"- {a.title}: {plain_text(a.content)[:300]}"
        if a.link_url:
            line += f" ({a.link_url})"
        out.append(line)
    return out


def _first_visit_lines():
    from core.models import FirstVisitPage

    page = FirstVisitPage.get_solo()
    out = []
    if page.when_text:
        out.append(f"- When to come: {plain_text(page.when_text)}")
    if page.practical:
        out.append(f"- Practical: {plain_text(page.practical)[:400]}")
    return out


def _event_lines(limit=8):
    qs = integrations.public("events")
    if qs is None:
        return []
    today = timezone.localdate()
    date_field = integrations.field("events", "date")
    out = []
    for e in qs.filter(**{f"{date_field}__gte": today})[:limit]:
        out.append(f"- {_event_line(e)}")
    return out


def _event_line(e):
    from .church_calendar import civil_display

    title = integrations.value("events", e, "title")
    when = integrations.value("events", e, "date", None)
    text = f"{title}: {civil_display(when)}" if when else str(title)
    t = integrations.value("events", e, "time", None)
    if t:
        text += f" at {t:%H:%M}"
    where = integrations.value("events", e, "location")
    if where:
        text += f" — {where}"
    return text


def events_by_date(start, days):
    """``{date: ['Title at 18:00 — place', …]}`` from the events app, if any."""
    qs = integrations.public("events")
    if qs is None:
        return {}
    date_field = integrations.field("events", "date")
    out = {}
    try:
        for e in qs.filter(**{f"{date_field}__gte": start,
                              f"{date_field}__lt": start + timedelta(days=days)}):
            when = integrations.value("events", e, "date", None)
            if when:
                title = integrations.value("events", e, "title")
                out.setdefault(when, []).append(f"{title}{_event_suffix(e)}")
    except Exception:
        logger.warning("chat knowledge: events could not be read", exc_info=True)
        return {}
    return out


def _event_suffix(e):
    t = integrations.value("events", e, "time", None)
    where = integrations.value("events", e, "location")
    return (f" at {t:%H:%M}" if t else "") + (f" — {where}" if where else "")


def _news_lines(limit=5):
    qs = integrations.public("news")
    if qs is None:
        return []
    out = []
    for n in qs[:limit]:
        when = integrations.value("news", n, "date", None)
        stamp = f" ({when:%d.%m.%Y})" if when else ""
        out.append(f"- {integrations.value('news', n, 'title')}{stamp} "
                   f"{integrations.detail_url('news', n)}".rstrip())
    return out


def _blog_lines(limit=4):
    qs = integrations.public("blog")
    if qs is None:
        return []
    sermon = integrations.SOURCES["blog"].get("sermon_value")
    out = []
    for b in qs[:limit]:
        kind = "sermon" if integrations.value("blog", b, "category") == sermon else "article"
        out.append(f"- [{kind}] {integrations.value('blog', b, 'title')} "
                   f"{integrations.detail_url('blog', b)}".rstrip())
    return out


def _campaign_lines(limit=3):
    qs = integrations.public("campaigns")
    if qs is None:
        return []
    out = []
    for c in qs[:limit]:
        when = integrations.value("campaigns", c, "date", None) or \
            integrations.value("campaigns", c, "created", None)
        line = f"- {integrations.value('campaigns', c, 'title')}"
        if when:
            line += f" (sent {when:%d.%m.%Y})"
        pre = integrations.value("campaigns", c, "preheader")
        if pre:
            line += f" — {pre}"
        out.append(line)
    return out


def live_context():
    """A compact, current picture of the parish for the system prompt.

    Each section is gathered behind its own guard: a source that is down, not
    migrated yet or shaped differently than assumed must cost only its own
    lines, not the whole snapshot.
    """
    from .church_calendar import civil_display

    today = timezone.localdate()
    parts = [f"Today's civil date is {civil_display(today)}."]

    sections = (
        ("Today in the church calendar (the parish keeps the old / Julian calendar)",
         _church_day_lines),
        ("The next great feasts, on the civil dates the parish keeps them",
         _feast_lines),
        ("Upcoming services from the parish schedule (this is the real schedule; "
         "times are local, 24-hour)", _upcoming_service_lines),
        ("The usual weekly round of services (the template the schedule is made "
         "from — feasts and fasts change it, so prefer the schedule above)", _weekly_lines),
        ("Clergy", _clergy_lines),
        ("Current parish announcements", _announcement_lines),
        ("For newcomers (from the first-visit page)", _first_visit_lines),
        ("Upcoming parish events", _event_lines),
        ("Recent parish news", _news_lines),
        ("Recent articles and sermons", _blog_lines),
        ("Recent parish newsletters (search for the full text)", _campaign_lines),
    )
    for heading, gather in sections:
        try:
            lines = gather()
        except Exception:
            logger.warning("chat knowledge: section %r failed", heading, exc_info=True)
            continue
        if lines:
            parts.append(heading + ":\n" + "\n".join(lines))

    links = key_page_links()
    if links:
        parts.append("Useful pages on the website:\n" + links)
    return "\n\n".join(parts)


# ── Layer 3: the searchable site ───────────────────────────────────────────

# The parish pages. key → (url name, Russian title, English title, keywords).
# The keywords carry both languages, because a visitor asks in either and most
# of the text is Russian.
PAGES = {
    "home": ("core:home", "Главная страница прихода", "The parish home page",
             "главная приход храм церковь home parish church"),
    "first_visit": ("core:first_visit", "Впервые здесь?", "Your first visit",
                    "впервые новичок первый раз прийти что ожидать служба одежда "
                    "first visit newcomer new visitor what to expect"),
    "schedule": ("services:schedule", "Расписание богослужений", "Service schedule",
                 "расписание служба службы богослужение литургия всенощная вечерня "
                 "утреня часы акафист время schedule service services liturgy vigil "
                 "vespers matins time when"),
    "trebas": ("core:trebas", "Требы и таинства", "Trebas and sacraments",
               "требы треба таинство крещение венчание отпевание молебен панихида "
               "освящение дом машина sacrament baptism wedding marriage funeral "
               "moleben panikhida memorial blessing house car"),
    "commemorations": ("commemorations:submit", "Записки о поминовении",
                       "Commemoration notes",
                       "записка записки поминовение поминать здравие здравии упокоение "
                       "упокоении сорокоуст обедня проскомидия имена commemoration names "
                       "living departed sorokoust prayer list"),
    "clergy": ("core:clergy", "Духовенство", "Clergy",
               "духовенство священник настоятель батюшка отец диакон клир "
               "clergy priest rector father deacon"),
    "about": ("core:about", "О церкви", "About the parish",
              "о церкви о храме приход about parish church"),
    "history": ("history:page", "История прихода", "Parish history",
                "история основание годы прихода history founded"),
    "donation": ("core:donation", "Пожертвования", "Donations",
                 "пожертвование пожертвования пожертвовать помочь деньги "
                 "donation donate give giving support money"),
    "building": ("building:project", "Строительство храма", "The building project",
                 "строительство стройка новый храм сбор фонд building construction "
                 "new church fund"),
    "school": ("school:page", "Русская школа", "The Russian school",
               "школа русская дети язык занятия уроки school russian children "
               "language classes"),
    "publications": ("publications:list", "Календарь и бюллетень", "Calendar and bulletin",
                     "календарь бюллетень листок pdf calendar bulletin"),
    "ministries": ("ministries:ministry_list", "Служения прихода", "Parish ministries",
                   "служения служение хор трапеза помощь добровольцы "
                   "ministries ministry choir volunteer"),
    "contact": ("core:contact", "Как нас найти", "Contact and directions",
                "адрес контакты как добраться найти телефон почта карта "
                "address contact directions phone email map"),
    "newsletter": ("newsletter:subscribe", "Подписка на рассылку", "Newsletter sign-up",
                   "рассылка подписка письма новости newsletter subscribe email"),
}

_TOKEN_RE = re.compile(r"[^\W\d_]+|\d+", re.UNICODE)
_STOP = {
    "the", "a", "an", "of", "and", "or", "to", "in", "on", "at", "is", "are",
    "do", "does", "what", "when", "where", "how", "who", "i", "we", "you",
    "for", "my", "me", "can", "about", "it", "that", "this", "your",
    "и", "в", "во", "на", "у", "с", "со", "к", "по", "что", "как", "где", "когда",
    "кто", "это", "а", "ли", "же", "бы", "не", "о", "об", "за", "из", "вы", "мы",
    "я", "ты", "мне", "вас", "нас", "есть", "можно", "ваш", "ваша", "ваши",
}


def _stem(token):
    """A crude stem, so 'крещение' finds 'крещения' and 'baptism' 'baptise'.

    Russian is inflected and the site is mostly Russian; a whole-word match
    would miss most of it. Cutting the last two letters of a long word is
    rough, but it is exactly enough for a keyword search over a small site.
    """
    return token[:-2] if len(token) >= 6 else token


def _tokens(text):
    return [_stem(t) for t in (w.lower() for w in _TOKEN_RE.findall(text or ""))
            if len(t) > 1 and t not in _STOP]


def _page_title(key):
    from django.utils.translation import get_language

    _url, title_ru, title_en, _kw = PAGES[key]
    return title_en if (get_language() or "").startswith("en") else title_ru


def _iter_page_docs():
    for key, (url_name, title_ru, title_en, keywords) in PAGES.items():
        url = site_url(url_name)
        if not url:
            continue
        try:
            body = _page_body(key)
        except Exception:
            logger.warning("chat knowledge: page %s could not be read", key, exc_info=True)
            body = ""
        yield {
            "ref": f"page:{key}", "kind": "page", "title": _page_title(key),
            "summary": body[:200], "url": url,
            "body": f"{title_ru} {title_en} {keywords} {body[:3000]}",
        }


def _iter_treba_docs():
    from core.trebas import TREBAS

    url = site_url("core:trebas")
    for t in TREBAS:
        title, body = treba_text(t)
        yield {
            "ref": f"treba:{t['slug']}", "kind": "treba", "title": title,
            "summary": str(t["blurb"]), "url": f"{url}#{t['slug']}" if url else "",
            "body": f"{title} {t['slug'].replace('-', ' ')} {body}",
        }


def treba_text(t):
    """A treba's title and prose: the office's edited PageText, else the default."""
    from core.models import PageText

    title = str(t["title"])
    edited = PageText.objects.filter(page="trebas", block=t["slug"]).first()
    if edited and plain_text(edited.body):
        return title, plain_text(edited.body)
    return title, "\n\n".join(str(p) for p in t["body"])


def _iter_building_docs():
    from building.models import BuildingProjectUpdate

    url = site_url("building:project")
    for u in BuildingProjectUpdate.objects.filter(is_published=True).order_by("-date")[:30]:
        yield {
            "ref": f"building:{u.pk}", "kind": "building update", "title": u.title,
            "summary": f"{u.date:%d.%m.%Y} — {plain_text(u.body)[:160]}", "url": url,
            "body": f"строительство building {_both(u, 'title')} {plain_text(_both(u, 'body'))[:2000]}",
        }


def _iter_ministry_docs():
    from ministries.models import Ministry

    for m in Ministry.objects.filter(is_active=True, is_private=False).order_by("order", "name"):
        url = site_url("ministries:ministry_detail", [m.slug]) if m.slug else ""
        yield {
            "ref": f"ministry:{m.slug}", "kind": "ministry", "title": m.name,
            "summary": plain_text(m.description)[:200],
            "url": url or site_url("ministries:ministry_list"),
            "body": f"служение ministry {m.name} {plain_text(m.description)[:1500]}",
        }


def _iter_news_docs():
    qs = integrations.public("news")
    if qs is None:
        return
    for n in qs[:100]:
        body = plain_text(integrations.value("news", n, "body"))
        summary = plain_text(integrations.value("news", n, "summary")) or body[:200]
        yield {
            "ref": f"news:{integrations.value('news', n, 'slug') or n.pk}", "kind": "news",
            "title": integrations.value("news", n, "title"), "summary": summary[:200],
            "url": integrations.detail_url("news", n),
            "body": f"новости news {integrations.both_languages('news', n, 'title')} "
                    f"{plain_text(integrations.both_languages('news', n, 'body'))[:2000]}",
        }


def _iter_blog_docs():
    qs = integrations.public("blog")
    if qs is None:
        return
    sermon = integrations.SOURCES["blog"].get("sermon_value")
    for b in qs[:100]:
        is_sermon = integrations.value("blog", b, "category") == sermon
        excerpt = plain_text(integrations.value("blog", b, "excerpt"))
        yield {
            "ref": f"blog:{integrations.value('blog', b, 'slug') or b.pk}",
            "kind": "sermon" if is_sermon else "article",
            "title": integrations.value("blog", b, "title"), "summary": excerpt[:200],
            "url": integrations.detail_url("blog", b),
            "body": ("проповедь sermon " if is_sermon else "статья article ")
                    + f"{integrations.both_languages('blog', b, 'title')} {excerpt} "
                    f"{plain_text(integrations.both_languages('blog', b, 'body'))[:2000]}",
        }


def _iter_event_docs():
    qs = integrations.public("events")
    if qs is None:
        return
    date_field = integrations.field("events", "date")
    for e in qs.filter(**{f"{date_field}__gte": timezone.localdate()})[:40]:
        desc = plain_text(integrations.value("events", e, "body"))
        yield {
            "ref": f"event:{e.pk}", "kind": "event",
            "title": integrations.value("events", e, "title"), "summary": _event_line(e),
            "url": integrations.detail_url("events", e),
            "body": f"событие мероприятие event {integrations.both_languages('events', e, 'title')} "
                    f"{desc[:1500]} {integrations.value('events', e, 'location')}",
        }


def _iter_album_docs():
    qs = integrations.public("albums")
    if qs is None:
        return
    for a in qs[:60]:
        desc = plain_text(integrations.value("albums", a, "body"))
        yield {
            "ref": f"album:{a.pk}", "kind": "photo album",
            "title": integrations.value("albums", a, "title"), "summary": desc[:200],
            "url": integrations.detail_url("albums", a),
            "body": f"фото фотографии альбом галерея photos album gallery "
                    f"{integrations.both_languages('albums', a, 'title')} {desc}",
        }


def _campaign_blog_post(c):
    attr = integrations.field("campaigns", "blog_post")
    try:
        return getattr(c, attr, None)
    except Exception:  # RelatedObjectDoesNotExist
        return None


def _iter_campaign_docs():
    """The parish's sent newsletters.

    A campaign that was also published as a blog post is skipped here and
    indexed as the post, which has a page of its own to link to.
    """
    qs = integrations.public("campaigns")
    if qs is None:
        return
    for c in qs[:100]:
        if _campaign_blog_post(c) is not None:
            continue
        text = plain_text(integrations.value("campaigns", c, "body"))
        title = integrations.value("campaigns", c, "title")
        pre = integrations.value("campaigns", c, "preheader")
        yield {
            "ref": f"campaign:{c.pk}", "kind": "newsletter", "title": title,
            "summary": pre or text[:200], "url": integrations.index_url("campaigns"),
            "body": f"рассылка newsletter {title} {pre} {text[:2000]}",
        }


def _all_docs():
    for source in (_iter_page_docs, _iter_treba_docs, _iter_building_docs,
                   _iter_ministry_docs, _iter_news_docs, _iter_blog_docs,
                   _iter_event_docs, _iter_album_docs, _iter_campaign_docs):
        try:
            yield from source()
        except Exception:  # a missing table or a bad row must not kill the chat
            logger.warning("chat knowledge: %s failed", source.__name__, exc_info=True)


def search_site(query, limit=6):
    """Rank the public site against ``query``.

    Returns a list of ``{'ref', 'kind', 'title', 'summary', 'url'}``.
    """
    tokens = _tokens(query)
    if not tokens:
        return []
    try:
        limit = max(1, min(int(limit or 6), 10))
    except (TypeError, ValueError):
        limit = 6

    scored = []
    for doc in _all_docs():
        title = str(doc["title"] or "").lower()
        body = str(doc["body"] or "").lower()
        score = 0
        for t in tokens:
            if t in title:
                score += 10
            if t in body:
                score += 3
        if not score:
            continue
        # Reward documents that match every word of the question.
        if all(t in title or t in body for t in tokens):
            score += 15
        scored.append((score, doc))

    scored.sort(key=lambda p: p[0], reverse=True)
    return [
        {"ref": d["ref"], "kind": d["kind"], "title": str(d["title"]),
         "summary": str(d["summary"] or "")[:300], "url": d["url"]}
        for _, d in scored[:limit]
    ]


MAX_ARTICLE_CHARS = 12000


def _page_text(page, block):
    from core.models import PageText

    row = PageText.objects.filter(page=page, block=block).first()
    return plain_text(row.body) if row else ""


def _page_body(key):
    """The prose of one parish page, from wherever that page keeps it."""
    from core.models import (ClergyMember, DonationPage, FirstVisitPage)

    site = _site()
    if key == "home":
        from core.worship import PARISH_LIFE, WORSHIP

        parts = [_page_text("home", "about")]
        parts += [f"{c['title']}: {c['text']}" for c in (*PARISH_LIFE, *WORSHIP)]
        return "\n\n".join(str(p) for p in parts if p)

    if key == "first_visit":
        page = FirstVisitPage.get_solo()
        labelled = (("", page.intro), ("When to come", page.when_text),
                    ("How the service goes", page.what_to_expect),
                    ("Practical", page.practical), ("About communion", page.communion_note))
        return "\n\n".join(f"{label}: {plain_text(text)}" if label else plain_text(text)
                           for label, text in labelled if text)

    if key == "schedule":
        upcoming = _upcoming_service_lines(days=45, limit=30)
        weekly = _weekly_lines()
        out = []
        if upcoming:
            out.append("Upcoming services:\n" + "\n".join(upcoming))
        if weekly:
            out.append("The usual weekly round:\n" + "\n".join(weekly))
        return "\n\n".join(out)

    if key == "trebas":
        from core.trebas import TREBAS

        return "\n\n".join("{}\n{}".format(*treba_text(t)) for t in TREBAS)

    if key == "commemorations":
        return _commemorations_text()

    if key == "clergy":
        rows = ClergyMember.objects.filter(is_active=True).order_by("order", "id")
        return "\n\n".join(f"{c.name} — {c.title}\n{plain_text(c.bio)}".strip() for c in rows)

    if key == "about":
        names = ", ".join(f"{c.name} ({c.title})"
                          for c in ClergyMember.objects.filter(is_active=True)[:8])
        return "\n\n".join(x for x in (_page_text("about", "intro"),
                                       f"Clergy: {names}" if names else "") if x)

    if key == "history":
        from history.models import HistoryMilestone

        parts = [_page_text("history", "intro")]
        parts += [f"{m.year} — {m.title}: {plain_text(m.description)}".rstrip(": ")
                  for m in HistoryMilestone.objects.all()]
        return "\n\n".join(p for p in parts if p)

    if key == "donation":
        page = DonationPage.get_solo()
        parts = [plain_text(page.intro)]
        for m in page.methods.filter(is_active=True):
            line = f"{m.title}: {plain_text(m.description)}"
            if m.url:
                line += f" ({m.url})"
            parts.append(line)
        if site.realm_giving_url:
            parts.append(f"Online giving (Realm): {site.realm_giving_url}")
        return "\n\n".join(p for p in parts if p)

    if key == "building":
        from building.models import BuildingProject

        project = BuildingProject.get_solo()
        parts = [project.title, plain_text(project.description)]
        if project.goal_amount:
            parts.append(f"Goal: ${project.goal_amount:,.0f}; raised so far: "
                         f"${project.raised_amount:,.0f} ({project.percent_raised}%).")
        for u in project.updates.filter(is_published=True).order_by("-date")[:5]:
            parts.append(f"{u.date:%d.%m.%Y} — {u.title}: {plain_text(u.body)[:500]}")
        return "\n\n".join(p for p in parts if p)

    if key == "school":
        from school.models import RussianSchoolPage

        page = RussianSchoolPage.get_solo()
        parts = [plain_text(page.description)]
        if page.schedule_text:
            parts.append(f"When: {page.schedule_text}")
        parts.append(f"Children from the age of {page.age_from}.")
        if page.term_start and page.term_end:
            parts.append(f"Term: {page.term_start:%d.%m.%Y} – {page.term_end:%d.%m.%Y}.")
        if page.tuition_note:
            parts.append(f"Tuition: {page.tuition_note}")
        parts.append("Enrolment is open." if page.enrollment_open else "Enrolment is closed at the moment.")
        contact = " · ".join(x for x in (page.contact_email, page.contact_phone) if x)
        if contact:
            parts.append(f"Contact: {contact}")
        return "\n\n".join(p for p in parts if p)

    if key == "publications":
        from publications.models import Publication

        rows = Publication.objects.filter(is_published=True).order_by("-published_at")[:12]
        return "\n".join(f"{p.get_kind_display()}: {p.title} — {p.period_label} ({p.pdf_file.url})"
                         for p in rows if p.pdf_file)

    if key == "ministries":
        from ministries.models import Ministry

        rows = Ministry.objects.filter(is_active=True, is_private=False).order_by("order", "name")
        return "\n\n".join(f"{m.name}: {plain_text(m.description)[:400]}".rstrip(": ") for m in rows)

    if key == "contact":
        parts = [site.parish_name, site.address, site.city, site.phone, site.email]
        return "\n".join(p for p in parts if p)

    if key == "newsletter":
        return ("Sign up with your e-mail to receive the parish newsletter; the "
                "subscription is confirmed by a link sent to that address.")
    return ""


def _commemorations_text():
    """What the commemoration-notes page tells people — no submitted note is read."""
    from commemorations.forms import CommemorationForm
    from commemorations.models import Commemoration

    form = CommemorationForm()
    kinds = "; ".join(str(label) for _value, label in Commemoration.Kind.choices)
    parts = [
        "Names of the living (o zdravii) and the departed (o upokoenii) are "
        "submitted on this page and commemorated at the proskomedia before the "
        "next Divine Liturgy.",
        f"Kinds: {kinds}. A sorokoust is commemoration at "
        f"{Commemoration.SOROKOUST_LITURGIES} Liturgies in a row; the names are read "
        "to the end of the cycle and need not be submitted again.",
        f"Names (living): {form.fields['living_names'].help_text}",
        f"Names (departed): {form.fields['departed_names'].help_text}",
        "An e-mail or a phone number is asked for, in case the names need checking.",
    ]
    return "\n\n".join(str(p) for p in parts)


def read_article(ref):
    """Full plain text of one search result.

    ``ref`` is a value handed out by :func:`search_site`. Returns
    ``{'title', 'url', 'text'}``, or ``{'error': …}`` when the reference does
    not resolve.
    """
    ref = (ref or "").strip()
    kind, _sep, rest = ref.partition(":")
    title = url = text = ""

    try:
        if kind == "page" and rest in PAGES:
            title, url, text = _page_title(rest), site_url(PAGES[rest][0]), _page_body(rest)

        elif kind == "treba":
            from core.trebas import TREBAS

            t = next((x for x in TREBAS if x["slug"] == rest), None)
            if t:
                title, text = treba_text(t)
                url = site_url("core:trebas") + f"#{t['slug']}"

        elif kind == "building":
            from building.models import BuildingProjectUpdate

            u = BuildingProjectUpdate.objects.filter(is_published=True, pk=_int(rest)).first()
            if u:
                title, url = u.title, site_url("building:project")
                text = f"{u.date:%d.%m.%Y}\n\n{plain_text(u.body)}"

        elif kind == "ministry":
            from ministries.models import Ministry

            m = Ministry.objects.filter(is_active=True, is_private=False, slug=rest).first()
            if m:
                title = m.name
                url = site_url("ministries:ministry_detail", [m.slug]) or site_url("ministries:ministry_list")
                text = plain_text(m.description)

        elif kind == "news":
            title, url, text = _read_guarded("news", "slug", rest)

        elif kind == "blog":
            title, url, text = _read_guarded("blog", "slug", rest, prefix_field="excerpt")

        elif kind == "event":
            qs = integrations.public("events")
            e = qs.filter(pk=_int(rest)).first() if qs is not None else None
            if e:
                title, url = integrations.value("events", e, "title"), integrations.detail_url("events", e)
                text = _event_line(e) + "\n\n" + plain_text(integrations.value("events", e, "body"))

        elif kind == "album":
            qs = integrations.public("albums")
            a = qs.filter(pk=_int(rest)).first() if qs is not None else None
            if a:
                title, url = integrations.value("albums", a, "title"), integrations.detail_url("albums", a)
                text = plain_text(integrations.value("albums", a, "body"))

        elif kind == "campaign":
            qs = integrations.public("campaigns")
            c = qs.filter(pk=_int(rest)).first() if qs is not None else None
            if c:
                title = integrations.value("campaigns", c, "title")
                url = integrations.index_url("campaigns")
                when = integrations.value("campaigns", c, "date", None)
                text = (f"Parish newsletter{f', sent {when:%d.%m.%Y}' if when else ''}\n"
                        f"{integrations.value('campaigns', c, 'preheader')}\n\n"
                        + plain_text(integrations.value("campaigns", c, "body")))
    except Exception:
        logger.warning("chat knowledge: could not read %r", ref, exc_info=True)
        return {"error": "Could not read that page."}

    if not title:
        return {"error": "No such page. Use search_site first and pass a ref it returned."}
    return {
        "title": str(title),
        "url": url,
        "text": (text or "").strip()[:MAX_ARTICLE_CHARS] or "(This page has no text of its own.)",
    }


def _int(raw):
    try:
        return int(raw)
    except (TypeError, ValueError):
        return -1


def _read_guarded(key, lookup, raw, prefix_field=None):
    qs = integrations.public(key)
    if qs is None:
        return "", "", ""
    attr = integrations.field(key, lookup)
    try:
        obj = qs.filter(**{attr: raw}).first()
    except (FieldError, ValueError):  # the model has no such field after all
        obj = None
    if obj is None and raw.isdigit():
        obj = qs.filter(pk=int(raw)).first()
    if obj is None:
        return "", "", ""
    text = plain_text(integrations.value(key, obj, "body"))
    if prefix_field:
        text = plain_text(integrations.value(key, obj, prefix_field)) + "\n\n" + text
    when = integrations.value(key, obj, "date", None)
    if when:
        text = f"{when:%d.%m.%Y}\n\n{text}"
    return integrations.value(key, obj, "title"), integrations.detail_url(key, obj), text


# ── The church calendar, for the tool ──────────────────────────────────────

def church_calendar(start_date="", days=7):
    """Day-by-day church calendar with the parish's own schedule folded in.

    ``start_date`` is an ISO date (blank for today); ``days`` is capped at
    :data:`chat.church_calendar.MAX_WINDOW_DAYS`. Every entry carries both
    dates — the civil one and the old-style church one — because this parish
    keeps the old calendar and the two are thirteen days apart.
    """
    from datetime import date as _date

    from .church_calendar import describe_days

    start = None
    if start_date:
        try:
            start = _date.fromisoformat(str(start_date).strip()[:10])
        except ValueError:
            return {"error": "start_date must be an ISO date like 2026-09-11."}
    return {"days": describe_days(start or timezone.localdate(), days)}
