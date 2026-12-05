"""Content from the parish's other apps: news, events, the photo gallery, the
blog with its sermons, and the newsletters that were sent.

The chat bot (and the phone app's API) read them. They were built in
parallel with this app, so every read still goes through this module, which:

* checks ``apps.is_installed(...)`` and ``apps.get_model(...)`` inside a
  ``try``, so an app that is switched off is simply an empty source, never an
  error;
* keeps the **field names it relies on in one place** — ``SOURCES`` below,
  checked against the real models (``chat/tests/test_integrations.py`` fails
  when one of them is renamed);
* asks each app for its own idea of "public" (``queryset``: the app's own
  queryset method, e.g. ``NewsPost.objects.published()``), so a post held back
  until next week or the event of a closed ministry never reaches the bot.

A source whose table is not migrated yet, or whose fields differ from what is
written here, fails only its own lines: callers wrap each source in a guard
(see ``chat.knowledge``) and log the error.
"""
from __future__ import annotations

import logging

from django.apps import apps
from django.urls import NoReverseMatch, reverse

logger = logging.getLogger(__name__)


# ── The assumptions, in one place ──────────────────────────────────────────
# ``model``     app_label.ModelName
# ``queryset``  the app's own queryset method that keeps what the public site
#               shows (called first, when the model has it)
# ``public``    an extra filter on top of it
# ``order``     newest / soonest first
# ``fields``    our name → the model's field name
# ``detail``    URL names to try for one item, first that reverses wins
#               (used only when the model has no get_absolute_url())
# ``detail_arg`` which of our fields is the URL argument
# ``index``     URL names to try for the list page
SOURCES = {
    "news": {
        # NewsPost.objects.published(): ticked and already due.
        "model": "news.NewsPost",
        "queryset": "published",
        "order": ("-published_at", "-created_at"),
        "fields": {"title": "title", "summary": "summary", "body": "content",
                   "slug": "slug", "date": "published_at", "image": "image",
                   "author": "author"},
        "detail": ("news:detail",),
        "detail_arg": "slug",
        "index": ("news:list",),
    },
    "events": {
        # Event.objects.public(): shown, and not a closed ministry's event.
        "model": "events.Event",
        "queryset": "public",
        "order": ("date", "time"),
        "fields": {"title": "title", "body": "description", "date": "date",
                   "time": "time", "location": "location"},
        # Events have no page of their own: one list.
        "index": ("events:list",),
    },
    "blog": {
        # BlogPost.objects.published(): ticked and already due. Sermons are
        # the same model with category "sermon" and live under /sermons/.
        "model": "blog.BlogPost",
        "queryset": "published",
        "order": ("-published_at",),
        "fields": {"title": "title", "excerpt": "excerpt", "body": "html_content",
                   "slug": "slug", "date": "published_at", "category": "category"},
        "sermon_value": "sermon",
        "detail": ("blog:post",),
        "detail_arg": "slug",
        "index": ("blog:list",),
    },
    "albums": {
        # Album.objects.public(): shown, and with an approved photo or a cover.
        "model": "gallery.Album",
        "queryset": "public",
        "order": ("order", "-created_at"),
        "fields": {"title": "title", "body": "description", "slug": "slug"},
        "detail": ("gallery:album",),
        "detail_arg": "slug",
        "index": ("gallery:list",),
    },
    "photos": {
        # Photo.is_approved is the gallery's own moderation flag: an
        # unapproved photo waits in the office's queue and is not shown. The
        # image field carries the gallery's storage (ImageKit when set up).
        "model": "gallery.Photo",
        "public": {"is_approved": True},
        "order": ("-created_at",),
        "fields": {"album": "album", "image": "image", "caption": "caption",
                   "approved": "is_approved", "uploader_name": "uploader_name",
                   "uploader_email": "uploader_email", "uploaded_by": "uploaded_by"},
    },
    "campaigns": {
        # Only campaigns actually sent: a draft is not parish news yet.
        "model": "newsletter.EmailCampaign",
        "public": {"status": "sent"},
        "order": ("-sent_at", "-created_at"),
        "fields": {"title": "subject", "preheader": "preheader",
                   "body": "html_content", "date": "sent_at",
                   "created": "created_at",
                   # BlogPost.campaign's reverse one-to-one: a mailing also
                   # published as a blog post is indexed once, as the post.
                   "blog_post": "blog_post"},
        # A mailing the office chose not to publish in the blog has no page
        # of its own: the bot points to where one signs up for the next.
        "index": ("newsletter:subscribe",),
    },
}


def model(key):
    """The model class behind a source, or None when its app is absent."""
    spec = SOURCES.get(key)
    if not spec:
        return None
    app_label, _, model_name = spec["model"].partition(".")
    try:
        if not apps.is_installed(app_label) and app_label not in apps.app_configs:
            return None
        return apps.get_model(app_label, model_name)
    except (LookupError, ValueError):
        return None


def available(key):
    return model(key) is not None


def field(key, name):
    """The model's field name for one of our names."""
    return SOURCES[key]["fields"].get(name, name)


def value(key, obj, name, default=""):
    """``obj``'s value for one of our field names, or ``default``."""
    attr = field(key, name)
    try:
        val = getattr(obj, attr, default)
    except Exception:  # e.g. a reverse one-to-one with no row
        return default
    return default if val is None else val


def both_languages(key, obj, name):
    """The Russian and English text of a (possibly translated) field.

    The site is Russian first and English falls back to Russian, so search
    should match a query in either language. A field that is not translated
    simply gives its one value.
    """
    attr = field(key, name)
    return text_in_both(obj, attr)


def text_in_both(obj, attr):
    values = []
    for suffix in ("_ru", "_en"):
        val = getattr(obj, attr + suffix, None)
        if val and val not in values:
            values.append(str(val))
    if not values:
        val = getattr(obj, attr, None)
        if val:
            values.append(str(val))
    return " ".join(values)


def public(key):
    """The public queryset of a source, newest/soonest first, or None."""
    cls = model(key)
    if cls is None:
        return None
    spec = SOURCES[key]
    qs = cls._default_manager.all()
    method = spec.get("queryset")
    if method and callable(getattr(qs, method, None)):
        qs = getattr(qs, method)()
    return qs.filter(**spec.get("public", {})).order_by(*spec.get("order", ()))


def first_url(names, args=None):
    """The first URL name in ``names`` that reverses, or ''."""
    for name in names or ():
        try:
            return reverse(name, args=list(args or []))
        except NoReverseMatch:
            continue
    return ""


def detail_url(key, obj):
    """Where one item lives on the site, under the active language."""
    get_url = getattr(obj, "get_absolute_url", None)
    if callable(get_url):
        try:
            return get_url()
        except Exception:
            pass
    spec = SOURCES[key]
    arg_name = spec.get("detail_arg", "pk")
    arg = obj.pk if arg_name == "pk" else value(key, obj, arg_name)
    return first_url(spec.get("detail"), [arg]) or index_url(key)


def index_url(key):
    return first_url(SOURCES[key].get("index"))
