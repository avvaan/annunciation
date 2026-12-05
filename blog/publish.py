"""Publishing blog posts from outside the site — e.g. a daily Gospel or the
Sunday sermon prepared by a script on the priest's computer.

`POST /blog/api/publish/` (see `views.publish_api`) hands a JSON payload to
`publish_post()`, which upserts a bilingual article-format `BlogPost` by slug.
An optional `"category": "sermon"` files the post under /sermons/ instead of
the blog; left out, it is an ordinary blog post. Everything here is plain
functions so the tests can drive it directly.

Languages: Russian is this site's source language (modeltranslation's
default), so `title_ru` and `body_ru` are required and the English fields are
optional — an empty English field stays NULL and the /en/ page falls back to
the Russian text.

Security model: the caller authenticates with `Authorization: Bearer <token>`;
only the token's SHA-256 is stored (`settings.BLOG_PUBLISH_TOKEN_SHA256`).
The body HTML is our own content, but it is still passed through an allowlist
sanitizer before it is stored, because it is rendered unescaped in the page.
"""
import logging
from dataclasses import dataclass, field
from datetime import datetime
from urllib.parse import urlparse

import bleach
import requests
from django.conf import settings
from django.core.files.base import ContentFile
from django.utils import timezone, translation
from django.utils.dateparse import parse_date, parse_datetime
from django.utils.html import strip_tags
from django.utils.text import slugify

from newsletter.bearer import bearer_matches

from .models import BlogPost

logger = logging.getLogger(__name__)

ALLOWED_TAGS = {
    "p", "br", "hr", "h2", "h3", "h4", "h5", "strong", "b", "em", "i", "u", "s",
    "blockquote", "ul", "ol", "li", "a", "img", "figure", "figcaption", "span",
    "sup", "sub", "small", "cite", "abbr", "div", "pre", "code",
    "table", "thead", "tbody", "tr", "th", "td",
}
ALLOWED_ATTRS = {
    "*": ["class", "lang", "dir"],
    "a": ["href", "title", "rel", "target"],
    "img": ["src", "alt", "title", "width", "height", "loading"],
    "abbr": ["title"],
    "th": ["colspan", "rowspan"],
    "td": ["colspan", "rowspan"],
}
CREDIT_TAGS = {"a", "em", "i", "strong", "b", "span", "br"}
CREDIT_ATTRS = {"a": ["href", "title", "rel", "target"]}
ALLOWED_PROTOCOLS = {"http", "https", "mailto"}

IMAGE_EXTENSIONS = {
    "image/jpeg": ".jpg", "image/jpg": ".jpg", "image/png": ".png",
    "image/webp": ".webp", "image/gif": ".gif",
}
USER_AGENT = "ParishBlogPublisher/1.0 (+https://www.djangoproject.com/)"


class PublishError(Exception):
    """A payload problem the caller can fix — reported back as HTTP 400."""


def token_is_valid(auth_header):
    """True when the `Authorization: Bearer …` header matches the stored hash."""
    return bearer_matches(auth_header, getattr(settings, "BLOG_PUBLISH_TOKEN_SHA256", ""))


def sanitize_body(html):
    return bleach.clean(html or "", tags=ALLOWED_TAGS, attributes=ALLOWED_ATTRS,
                        protocols=ALLOWED_PROTOCOLS, strip=True, strip_comments=True)


def sanitize_credit(html):
    return bleach.clean(html or "", tags=CREDIT_TAGS, attributes=CREDIT_ATTRS,
                        protocols=ALLOWED_PROTOCOLS, strip=True, strip_comments=True).strip()


def plain(text):
    """Titles and excerpts are plain text; the template escapes them."""
    return " ".join(strip_tags(text or "").split())


def absolute(url, base_url):
    """A root-relative URL made absolute with the site's base, when known."""
    if url and url.startswith("/") and not url.startswith("//") and base_url:
        return base_url.rstrip("/") + url
    return url


def post_urls(post, base_url):
    """Absolute Russian and English URLs of a post (Russian is unprefixed,
    English under /en/)."""
    urls = {}
    for lang in ("ru", "en"):
        with translation.override(lang):
            urls[lang] = absolute(post.get_absolute_url(), base_url)
    return urls


def parse_published_at(value):
    if not value:
        return None
    if not isinstance(value, str):
        raise PublishError("published_at must be an ISO date or datetime string")
    dt = parse_datetime(value)
    if dt is None:
        d = parse_date(value)
        if d is None:
            raise PublishError(f"published_at is not an ISO date/datetime: {value!r}")
        dt = datetime(d.year, d.month, d.day, 7, 0)
    if timezone.is_naive(dt):
        dt = timezone.make_aware(dt)
    return dt


def _is_http_url(url):
    try:
        p = urlparse(url)
    except ValueError:
        return False
    return p.scheme in ("http", "https") and bool(p.netloc)


def download_image(url):
    """Fetch an image: an image/* response, not too large. Returns
    ``(extension, bytes)``. Raises on any problem — the caller falls back to
    linking the remote URL."""
    max_bytes = settings.BLOG_PUBLISH_MAX_IMAGE_BYTES
    with requests.get(url, stream=True, timeout=25,
                      headers={"User-Agent": USER_AGENT}) as resp:
        resp.raise_for_status()
        ctype = resp.headers.get("Content-Type", "").split(";")[0].strip().lower()
        if not ctype.startswith("image/"):
            raise ValueError(f"not an image (Content-Type {ctype or 'missing'})")
        ext = IMAGE_EXTENSIONS.get(ctype)
        if not ext:
            raise ValueError(f"unsupported image type {ctype}")
        declared = resp.headers.get("Content-Length")
        if declared and declared.isdigit() and int(declared) > max_bytes:
            raise ValueError(f"image too large ({declared} bytes)")
        chunks, total = [], 0
        for chunk in resp.iter_content(64 * 1024):
            total += len(chunk)
            if total > max_bytes:
                raise ValueError(f"image larger than {max_bytes} bytes")
            chunks.append(chunk)
    if not total:
        raise ValueError("empty image")
    return ext, b"".join(chunks)


def _drop_stored_image(post):
    """Forget the stored copy (and delete its file) — it is being replaced."""
    if post.featured_image:
        try:
            post.featured_image.delete(save=False)
        except Exception as exc:  # a missing file must not stop a publish
            logger.warning("Blog publish: could not delete %s: %s", post.featured_image.name, exc)
        post.featured_image = None


@dataclass
class PublishResult:
    action: str                      # 'created' | 'updated'
    post: BlogPost
    dry_run: bool
    notes: list = field(default_factory=list)

    def as_json(self, base_url=""):
        urls = post_urls(self.post, base_url)
        return {
            "ok": True,
            "dry_run": self.dry_run,
            "action": ("would_" if self.dry_run else "") + self.action,
            "id": self.post.pk,
            "slug": self.post.slug,
            "category": self.post.category,
            "url_ru": urls["ru"],
            "url_en": urls["en"],
            "featured_image_url": absolute(self.post.image_src, base_url),
            "notes": self.notes,
        }


def publish_post(data):
    """Validate the payload and create or update the post with its slug."""
    if not isinstance(data, dict):
        raise PublishError("body must be a JSON object")

    for key in ("slug", "title_ru", "title_en", "excerpt_ru", "excerpt_en",
                "body_ru", "body_en", "image_url", "image_credit", "category"):
        if data.get(key) is not None and not isinstance(data.get(key), str):
            raise PublishError(f"{key} must be text")

    slug = (data.get("slug") or "").strip()
    if not slug or slugify(slug) != slug or len(slug) > 220:
        raise PublishError("slug is required and must be a lowercase slug (a-z, 0-9, -)")

    title_ru = plain(data.get("title_ru"))
    title_en = plain(data.get("title_en"))
    body_ru = sanitize_body(data.get("body_ru"))
    body_en = sanitize_body(data.get("body_en"))
    if not title_ru or not body_ru.strip():
        raise PublishError("title_ru and body_ru are required (Russian is the site's source language)")
    if len(title_ru) > 200 or len(title_en) > 200:
        raise PublishError("titles are limited to 200 characters")

    excerpt_ru = plain(data.get("excerpt_ru"))
    excerpt_en = plain(data.get("excerpt_en"))
    published_at = parse_published_at(data.get("published_at"))
    image_url = (data.get("image_url") or "").strip()
    if image_url and not _is_http_url(image_url):
        raise PublishError("image_url must be an http(s) URL")
    if len(image_url) > 500:
        raise PublishError("image_url is limited to 500 characters")
    image_credit = sanitize_credit(data.get("image_credit"))
    category = data.get("category") or BlogPost.CATEGORY_POST
    if category not in dict(BlogPost.CATEGORY_CHOICES):
        raise PublishError('category must be "post" or "sermon"')
    dry_run = bool(data.get("dry_run"))

    post = BlogPost.objects.filter(slug=slug).first()
    action = "updated" if post else "created"
    if post and post.campaign_id:
        raise PublishError("that slug belongs to a newsletter post; choose another slug")
    if post is None:
        post = BlogPost(slug=slug)

    with translation.override(settings.MODELTRANSLATION_DEFAULT_LANGUAGE):
        post.title = title_ru
        post.excerpt = excerpt_ru
        post.html_content = body_ru
    post.title_ru, post.excerpt_ru, post.html_content_ru = title_ru, excerpt_ru, body_ru
    # Empty English fields stay NULL so modeltranslation falls back to Russian.
    post.title_en = title_en or None
    post.excerpt_en = excerpt_en or None
    post.html_content_en = body_en if body_en.strip() else None
    post.body_format = BlogPost.FORMAT_ARTICLE
    post.category = category
    post.is_published = True
    post.image_credit = image_credit
    if published_at:
        post.published_at = published_at
    elif not post.pk:
        post.published_at = timezone.now()

    result = PublishResult(action=action, post=post, dry_run=dry_run)

    if not image_url:
        if not dry_run:
            _drop_stored_image(post)
        else:
            post.featured_image = None
        post.featured_image_url = ""
        post.featured_image_source_url = ""
    elif image_url == post.featured_image_source_url and post.featured_image:
        result.notes.append("image unchanged; kept the stored copy")
    elif dry_run:
        post.featured_image = None
        post.featured_image_url = image_url
        result.notes.append("image would be downloaded on a real run")
    else:
        _drop_stored_image(post)
        try:
            ext, content = download_image(image_url)
            post.featured_image.save(f"{slug}{ext}", ContentFile(content), save=False)
            post.featured_image_url = ""
            result.notes.append("image downloaded and stored")
        except Exception as exc:  # network, type, size, storage — all fall back
            logger.warning("Blog publish: image download failed for %s: %s", image_url, exc)
            post.featured_image_url = image_url
            result.notes.append(f"image download failed ({exc}); linked the remote URL")
        post.featured_image_source_url = image_url

    if not dry_run:
        post.save()
    return result
