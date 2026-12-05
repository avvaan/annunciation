"""Counts the pages the public site shows, for the first page of the admin.

Ported from St Nina's visits app. Counted on the server, as each page goes
out, so there is no tracking script, no cookie and no outside service. What
counts as a page someone read:

  · a GET answered 200 with an HTML page — not a redirect, a 404, a form post,
    a picture or a JSON reply;
  · on the public site — not the admin, the members' portals (/ministries/,
    /council/), the editor's machinery or the machine endpoints;
  · from a browser — the user agent says Mozilla and no robot's name, and the
    request carries the Accept-Language every real browser sends. Search
    engines, link previews (WhatsApp, Telegram, Facebook) and uptime checkers
    are left out; a browser's speculative prefetch is too;
  · by somebody other than the office — a signed-in staff member reading their
    own site is not a visitor.

THE VISITOR CODE. sha256 of the site's secret, the day, the address and the
browser, cut to 16 characters. The day is inside the hash, so the same person
gets a new code tomorrow and nobody can be followed from one day to the next;
the secret is inside it, so the code cannot be turned back into an address.

THE ADDRESS. This site runs behind a Cloudflare Tunnel: `cloudflared`, in a
sibling Docker container, forwards every request to gunicorn, so REMOTE_ADDR
is the tunnel's private Docker address — the same for every visitor — and
the visitor's own address is in the CF-Connecting-IP header Cloudflare adds.
That header is believed only when the request really came through a private
or loopback peer (the tunnel, or a dev server); from anywhere else anyone
could send it. (The payments area has a similar helper; the two are meant to
be unified later.)

Whatever goes wrong here — the table not migrated yet, a database hiccup —
costs the count, never the page: the response has already been built.
"""

import hashlib
import html
import ipaddress
import logging
import re
from urllib.parse import urlsplit

from django.conf import settings
from django.db import transaction
from django.utils import timezone

log = logging.getLogger(__name__)

# Matched against the path with any /en prefix taken off.
SKIP_PREFIXES = (
    "/admin/", "/ministries/", "/council/",          # the office and the portals
    "/chat/", "/ckeditor5/", "/i18n/", "/api/",       # the machinery
    "/static/", "/media/", "/.well-known/", "/healthz/",
)

# Matched against the user agent of a request that already claims to be
# Mozilla. Careful with the short words: "duckduckgo" alone would throw out the
# DuckDuckGo *browser*, and "yandex" alone the Yandex browser a Russian-reading
# parishioner may well use — so only their crawlers are named. And "bot" must
# not be the end of "Cubot", a make of Android phone.
ROBOT = re.compile(
    r"(?<!cu)bot\b|crawl|spider|slurp|scrap|preview|fetch|monitor|headless|"
    r"phantom|lighthouse|pagespeed|pingdom|uptime|site24x7|check|scan|zgrab|"
    r"facebookexternalhit|facebookcatalog|meta-external|whatsapp|vkshare|"
    r"embedly|iframely|bitly|feed|archive|validator|google-|googleother|"
    r"mediapartners|yandex(?:images|metrika|webmaster|direct|favicons|video|media)|"
    r"chatgpt|perplexity|claude|anthropic|python|curl|wget|java/|okhttp|axios|"
    r"go-http|libwww|httpclient",
    re.I,
)

PHONE = re.compile(r"Mobi|iPhone|iPod|Android|Windows Phone")
TABLET = re.compile(r"iPad|Tablet|PlayBook|Silk|Kindle")

# A referring host → the name the office knows it by. First match wins, so the
# narrower names (Gmail) come before the broader ones (Google).
KNOWN_SOURCES = [
    (re.compile(r"(^|\.)mail\.google\.|^com\.google\.android\.gm$"), "Gmail"),
    (re.compile(r"(^|\.)google\.[a-z.]+$|^com\.google\."), "Google"),
    (re.compile(r"(^|\.)bing\.com$"), "Bing"),
    (re.compile(r"(^|\.)yandex\.[a-z.]+$|(^|\.)ya\.ru$"), "Яндекс"),
    (re.compile(r"(^|\.)mail\.ru$"), "Mail.ru"),
    (re.compile(r"(^|\.)duckduckgo\.com$"), "DuckDuckGo"),
    (re.compile(r"(^|\.)yahoo\.com$"), "Yahoo"),
    (re.compile(r"(^|\.)facebook\.com$|(^|\.)fb\.com$|^com\.facebook\."), "Facebook"),
    (re.compile(r"(^|\.)instagram\.com$"), "Instagram"),
    (re.compile(r"(^|\.)youtube\.com$|(^|\.)youtu\.be$"), "YouTube"),
    (re.compile(r"(^|\.)t\.co$|(^|\.)twitter\.com$|(^|\.)x\.com$"), "X (Twitter)"),
    (re.compile(r"(^|\.)vk\.com$"), "ВКонтакте"),
    (re.compile(r"(^|\.)ok\.ru$"), "Одноклассники"),
    (re.compile(r"(^|\.)t\.me$|telegram"), "Telegram"),
    (re.compile(r"(^|\.)chatgpt\.com$|(^|\.)openai\.com$"), "ChatGPT"),
    (re.compile(r"(^|\.)oca\.org$"), "OCA"),
    (re.compile(r"(^|\.)onrealm\.org$"), "Realm"),
]

TITLE = re.compile(rb"<title[^>]*>(.*?)</title>", re.I | re.S)
# "Расписание богослужений — Приход Благовещения Пресвятой Богородицы"
#   → "Расписание богослужений". Every page title here ends with the parish
# name after a dash (templates/base.html), in either language.
SITE_SUFFIX = re.compile(r"\s+[|—–-]\s+[^|—–]*(?:Благовещени|Annunciation)[^|—–]*$", re.I)


def _bare(host):
    host = (host or "").lower().split(":")[0]
    for prefix in ("www.", "m.", "l.", "lm.", "mobile.", "amp."):
        if host.startswith(prefix):
            host = host[len(prefix):]
    return host


def is_robot(request):
    agent = request.META.get("HTTP_USER_AGENT", "")
    if not agent.startswith("Mozilla/") or ROBOT.search(agent):
        return True
    return not request.META.get("HTTP_ACCEPT_LANGUAGE")


def is_prefetch(request):
    purpose = "%s %s %s" % (request.META.get("HTTP_SEC_PURPOSE", ""),
                            request.META.get("HTTP_PURPOSE", ""),
                            request.META.get("HTTP_X_MOZ", ""))
    return "prefetch" in purpose.lower() or "prerender" in purpose.lower()


def device_of(agent):
    if TABLET.search(agent) or ("Android" in agent and "Mobile" not in agent):
        return "tablet"
    if PHONE.search(agent):
        return "phone"
    return "desktop"


def _ip(value):
    try:
        address = ipaddress.ip_address((value or "").strip())
    except ValueError:
        return None
    # ::ffff:172.18.0.3 is an IPv4 peer seen through an IPv6 socket
    mapped = getattr(address, "ipv4_mapped", None)
    return mapped or address


def client_ip(request):
    """The visitor's address: CF-Connecting-IP when the request came through
    the tunnel (a private or loopback peer), otherwise the peer itself."""
    peer = request.META.get("REMOTE_ADDR", "")
    peer_ip = _ip(peer)
    if peer_ip is not None and (peer_ip.is_private or peer_ip.is_loopback):
        forwarded = _ip(request.META.get("HTTP_CF_CONNECTING_IP"))
        if forwarded is not None:
            return str(forwarded)
    return peer


def visitor_code(request, day):
    raw = "|".join((settings.SECRET_KEY, day.isoformat(), client_ip(request),
                    request.META.get("HTTP_USER_AGENT", "")))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def source_of(request):
    """Where the visit came from, or '' for inside this site / no referrer."""
    campaign = (request.GET.get("utm_source") or "").strip()
    if campaign:
        return campaign[:100]

    referrer = request.META.get("HTTP_REFERER", "")
    if not referrer:
        return ""
    host = _bare(urlsplit(referrer).hostname)
    if not host:
        return ""
    # the raw Host header is enough to compare against, and unlike get_host()
    # it cannot raise for a host this site would refuse
    ours = {_bare(urlsplit(getattr(settings, "SITE_URL", "")).hostname),
            _bare(request.META.get("HTTP_HOST"))} - {""}
    if host in ours:
        return ""
    for pattern, name in KNOWN_SOURCES:
        if pattern.search(host):
            return name
    return host[:100]


def title_of(response):
    found = TITLE.search(response.content[:20000])
    if not found:
        return ""
    title = html.unescape(found.group(1).decode("utf-8", "replace"))
    title = " ".join(title.split())
    shorter = SITE_SUFFIX.sub("", title)
    return (shorter or title)[:200]


def public_path(path):
    """('/about/', 'en') for '/en/about/', ('/about/', 'ru') for '/about/'.

    Russian is the site's unprefixed language; English lives under /en/.
    """
    if path == "/en" or path.startswith("/en/"):
        return (path[3:] or "/"), "en"
    return path, "ru"


def should_count(request, response):
    if request.method != "GET" or response.status_code != 200:
        return False
    if getattr(response, "streaming", False):
        return False
    if "text/html" not in response.get("Content-Type", ""):
        return False
    if public_path(request.path)[0].startswith(SKIP_PREFIXES):
        return False
    if is_robot(request) or is_prefetch(request):
        return False
    user = getattr(request, "user", None)
    if user is not None and user.is_authenticated and user.is_staff:
        return False
    return True


def record(request, response):
    from .models import PageView

    now = timezone.now()
    day = timezone.localdate(now)
    path, lang = public_path(request.path)
    with transaction.atomic():
        PageView.objects.create(
            at=now,
            day=day,
            path=path[:255],
            title=title_of(response),
            lang=lang,
            visitor=visitor_code(request, day),
            source=source_of(request),
            device=device_of(request.META.get("HTTP_USER_AGENT", "")),
        )


class VisitCounterMiddleware:
    """Last in MIDDLEWARE, so request.user and the language are already set."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        try:
            if getattr(settings, "VISITS_ENABLED", True) and should_count(request, response):
                record(request, response)
        except Exception:                 # the count is lost, the page is not
            log.warning("visits: could not record %s", request.path, exc_info=True)
        return response
