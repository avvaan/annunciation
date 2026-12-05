"""Email campaigns as a small JSON API, for the parish newsletter.

The parish assistant on the priest's or the office's computer drafts an
announcement, checks it in an inbox and sends it to the subscribers, with no
login session:

* ``GET   /newsletter/api/campaigns/?limit=20`` — recent campaigns, newest
  first, and how many subscribers a send would reach
* ``POST  /newsletter/api/campaigns/``           — create a **draft**
* ``GET   /newsletter/api/campaigns/<id>/``      — one campaign, with its HTML
  and the progress of a send
* ``PATCH /newsletter/api/campaigns/<id>/``      — edit a draft (409 otherwise)
* ``POST  /newsletter/api/campaigns/<id>/test/`` — ``{"to": "a@b.org"}``: send
  it to that one address only, subject ``[ТЕСТ] …``
* ``POST  /newsletter/api/campaigns/<id>/send/`` — ``{"confirm": true}``: send
  it to every subscriber

Auth: ``Authorization: Bearer <token>``, checked against
``settings.NEWSLETTER_API_TOKEN_SHA256`` — its own token, because this one can
email every subscriber. Blank switches the API off.

Create/edit fields (JSON, or multipart when there is an image file):
``title`` (default: the subject), ``subject`` (required on create),
``preheader``, ``publish_to_blog`` (default true), and the body as **either**
``html`` (kept as given) **or** ``text`` (plain text: escaped, a blank line
starts a paragraph, a line break stays one, links made clickable — the bare
fragment the send wraps in the parish's branded card, as it does a campaign
typed in the admin). Optional image: a multipart file ``image``
(jpg/png/gif/webp) or ``image_url`` (http/s; downloaded — unless it is
already on the site — and stored in the site's media), with ``image_alt`` and
``image_position`` ``top``|``bottom`` (default bottom). ``dry_run`` checks
everything and answers the HTML that would be saved, writing nothing and
storing nothing. On PATCH a new ``html``/``text`` replaces the whole body
(send the image again with it); an image alone is added to the body as it
stands. Stored HTML is laid out one block per line
(``html_format.format_html``), as the admin shows and saves it.

``test`` sends one message and records nothing — no ``CampaignSend`` row, no
change to the status or the totals; it works on any campaign. ``send`` is the
admin's Send button: ``email_utils.deliver_campaign`` → ``send_campaign``,
**in the request**, as the admin does — the answer comes when the last email
is out, and ``GET <id>/`` shows the progress meanwhile. Without
``confirm: true`` it is a 400 that says how many would receive it; a campaign
that is sending or sent is a 409, so nothing goes out twice (the draft is
claimed with one conditional UPDATE); a draft with no HTML is a 400.
"""
import json
import logging
import os
import re
from html import escape
from urllib.parse import urlparse

import requests
from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.core.validators import validate_email
from django.http import JsonResponse
from django.urls import reverse
from django.utils.html import urlize
from django.utils.text import slugify
from django.views.decorators.csrf import csrf_exempt

from . import email_utils
from .bearer import bearer_matches
from .html_format import format_html
from .models import EmailCampaign

logger = logging.getLogger(__name__)

DEFAULT_LIMIT, MAX_LIMIT = 20, 100
EDIT_FIELDS = ("title", "subject", "preheader", "html", "text", "publish_to_blog",
               "image_url", "image_alt", "image_position")
POSITIONS = ("top", "bottom")
# First bytes of each accepted picture, so a renamed file is not taken for one.
IMAGE_TYPES = {
    "jpg": (b"\xff\xd8\xff",),
    "jpeg": (b"\xff\xd8\xff",),
    "png": (b"\x89PNG\r\n\x1a\n",),
    "gif": (b"GIF87a", b"GIF89a"),
    "webp": (b"RIFF",),
}
CONTENT_TYPE_EXT = {"image/jpeg": "jpg", "image/jpg": "jpg", "image/png": "png",
                    "image/gif": "gif", "image/webp": "webp"}
USER_AGENT = "ParishNewsletterAPI/1.0"


class ApiError(Exception):
    """A request problem the caller can fix — answered with ``status``."""

    def __init__(self, message, status=400, **extra):
        super().__init__(message)
        self.status = status
        self.extra = extra


def _error(message, status, **extra):
    return JsonResponse({"ok": False, "error": message, **extra}, status=status)


def token_is_valid(auth_header):
    return bearer_matches(auth_header, getattr(settings, "NEWSLETTER_API_TOKEN_SHA256", ""))


def max_image_bytes():
    return getattr(settings, "NEWSLETTER_API_MAX_IMAGE_BYTES", 8 * 1024 * 1024)


def _api(*methods):
    """CSRF-exempt, the listed methods, bearer token, JSON for every failure.
    The method is checked before the token."""
    def decorator(view):
        @csrf_exempt
        def wrapped(request, *args, **kwargs):
            if request.method not in methods:
                response = _error("method not allowed", 405)
                response["Allow"] = ", ".join(methods)
                return response
            if not token_is_valid(request.headers.get("Authorization", "")):
                return _error("unauthorized", 401)
            try:
                return view(request, *args, **kwargs)
            except ApiError as exc:
                return _error(str(exc), exc.status, **exc.extra)
        wrapped.__name__ = view.__name__
        wrapped.__doc__ = view.__doc__
        return wrapped
    return decorator


# ── Reading the request ───────────────────────────────────────────────────────

def _fields(request):
    """The request's fields — a JSON object, or the form/multipart fields."""
    if (request.content_type or "").startswith("application/json"):
        try:
            data = json.loads(request.body.decode("utf-8") or "{}")
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise ApiError("body must be JSON")
        if not isinstance(data, dict):
            raise ApiError("body must be a JSON object")
        return data
    return {key: request.POST.get(key) for key in request.POST}


def _flag(raw, field, default=False):
    """A yes/no field: a JSON bool, or a form's true/false/1/0/yes/no."""
    if raw is None or raw == "":
        return default
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, str):
        text = raw.strip().lower()
        if text in ("1", "true", "yes", "on"):
            return True
        if text in ("0", "false", "no", "off"):
            return False
    raise ApiError(f"{field} must be true or false")


def _text(data, field, model, required=False):
    """A text field, stripped, checked against the model column's length."""
    raw = data.get(field)
    if raw is None:
        raw = ""
    if not isinstance(raw, str):
        raise ApiError(f"{field} must be text")
    value = raw.strip()
    if required and not value:
        raise ApiError(f"{field} is required")
    limit = model._meta.get_field(field).max_length
    if limit and len(value) > limit:
        raise ApiError(f"{field} must be at most {limit} characters")
    return value


# ── The body ──────────────────────────────────────────────────────────────────

def text_to_html(text):
    """Plain text as campaign HTML: escaped, a blank line between paragraphs,
    a single line break kept, links clickable."""
    text = text.replace("\r\n", "\n").replace("\r", "\n").strip()
    paragraphs = [p for p in re.split(r"\n\s*\n", text) if p.strip()]
    out = []
    for paragraph in paragraphs:
        lines = [urlize(line.strip(), autoescape=True)
                 for line in paragraph.split("\n") if line.strip()]
        out.append("<p>" + "<br>\n".join(lines) + "</p>")
    return "\n".join(out)


def image_html(url, alt):
    # No "600" anywhere: render_campaign_html takes a 600px width for a
    # campaign's own layout and would then leave out the branded card.
    return (
        '<p style="text-align:center;margin:24px 0;">'
        f'<img src="{escape(url)}" alt="{escape(alt)}" width="544" '
        'style="display:block;width:100%;max-width:544px;height:auto;'
        'margin:0 auto;border:0;"></p>'
    )


def place_image(html, block, position):
    """Put the image block at the top or the bottom of the body — inside
    ``<body>`` when the HTML is a whole document."""
    if position == "top":
        match = re.search(r"<body\b[^>]*>", html, flags=re.IGNORECASE)
        if match:
            return html[:match.end()] + block + html[match.end():]
        return block + "\n" + html
    match = None
    for match in re.finditer(r"</body\s*>", html, flags=re.IGNORECASE):
        pass
    if match:
        return html[:match.start()] + block + html[match.start():]
    return html + "\n" + block


# ── The image ─────────────────────────────────────────────────────────────────

def _image_upload(request):
    """The uploaded ``image`` (checked), or None."""
    files = request.FILES.getlist("image")
    others = [key for key in request.FILES if key != "image"]
    if others:
        raise ApiError(f'unexpected file field(s): {", ".join(others)}; send the picture as "image"')
    if not files:
        return None
    if len(files) > 1:
        raise ApiError("send one image")
    upload = files[0]
    name = (upload.name or "").rsplit("/", 1)[-1].rsplit("\\", 1)[-1]
    ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
    if ext not in IMAGE_TYPES:
        raise ApiError(f'image type ".{ext}" is not accepted' if ext
                       else "the image file name has no extension",
                       allowed_extensions=sorted(IMAGE_TYPES))
    if upload.size > max_image_bytes():
        raise ApiError(f"image is too large ({upload.size} bytes; at most "
                       f"{max_image_bytes()})", status=413)
    if not upload.size:
        raise ApiError("image is empty")
    upload.seek(0)
    data = upload.read()
    if not any(data.startswith(magic) for magic in IMAGE_TYPES[ext]):
        raise ApiError(f"image does not look like a .{ext} file")
    return name, ext, data


def _already_ours(url, base_url):
    """An image already stored on this site (or its image CDN, if one is
    configured) is used as is, not downloaded again."""
    prefixes = []
    if base_url:
        prefixes.append(base_url.rstrip("/") + "/" + settings.MEDIA_URL.strip("/") + "/")
    endpoint = (getattr(settings, "IMAGEKIT_URL_ENDPOINT", "") or "").rstrip("/")
    if endpoint:
        prefixes.append(endpoint + "/")
    return any(url.startswith(prefix) for prefix in prefixes)


def _download(url):
    """Fetch an image_url: an image, not too large. Returns (ext, bytes)."""
    limit = max_image_bytes()
    try:
        with requests.get(url, stream=True, timeout=25,
                          headers={"User-Agent": USER_AGENT}) as resp:
            resp.raise_for_status()
            ctype = resp.headers.get("Content-Type", "").split(";")[0].strip().lower()
            ext = CONTENT_TYPE_EXT.get(ctype)
            if not ext:
                raise ValueError(f'not a jpg/png/gif/webp image (Content-Type {ctype or "missing"})')
            chunks, total = [], 0
            for chunk in resp.iter_content(64 * 1024):
                total += len(chunk)
                if total > limit:
                    raise ValueError(f"image larger than {limit} bytes")
                chunks.append(chunk)
    except (requests.RequestException, ValueError) as exc:
        raise ApiError(f"image_url could not be used: {exc}")
    if not total:
        raise ApiError("image_url could not be used: empty image")
    return ext, b"".join(chunks)


def _store(stem, ext, data, base_url):
    """Store the picture with the site's public media storage and return its
    public URL (absolute when the site's address is known)."""
    stem = slugify(stem)[:60] or "image"
    name = default_storage.save(f"newsletter/images/{stem}.{ext}", ContentFile(data))
    url = default_storage.url(name)
    if url.startswith("/") and base_url:
        url = base_url.rstrip("/") + url
    return url


def _resolve_image(request, data, dry_run, notes):
    """The picture's public URL (stored now unless dry_run), or ''."""
    base_url = email_utils.site_base_url(request)
    upload = _image_upload(request)
    raw_url = data.get("image_url")
    if raw_url is not None and not isinstance(raw_url, str):
        raise ApiError("image_url must be text")
    image_url = (raw_url or "").strip()
    if upload and image_url:
        raise ApiError("send either an image file or image_url, not both")
    if upload:
        name, ext, content = upload
        if dry_run:
            notes.append(f"the image {name} would be uploaded on a real run")
            return f"upload:{name}"
        url = _store(os.path.splitext(name)[0], ext, content, base_url)
        notes.append("image uploaded and stored")
        return url
    if not image_url:
        return ""
    parsed = urlparse(image_url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc or len(image_url) > 500:
        raise ApiError("image_url must be an http(s) URL of at most 500 characters")
    if _already_ours(image_url, base_url):
        notes.append("image_url is already on the site; used as is")
        return image_url
    if dry_run:
        notes.append("image_url would be downloaded and stored on a real run")
        return image_url
    ext, content = _download(image_url)
    stem = os.path.splitext(os.path.basename(parsed.path))[0]
    url = _store(stem, ext, content, base_url)
    notes.append("image downloaded and stored")
    return url


# ── Reading a create / edit ───────────────────────────────────────────────────

def _edit_fields(request):
    """The request's fields; PATCH multipart is parsed as POST would be."""
    if request.method == "PATCH" and (request.content_type or "").startswith("multipart/"):
        request.method = "POST"
        try:
            request._load_post_and_files()
        finally:
            request.method = "PATCH"
    data = _fields(request)
    dry_run = _flag(data.pop("dry_run", None), "dry_run")
    unknown = sorted(set(data) - set(EDIT_FIELDS))
    if unknown:
        raise ApiError(f'unknown fields: {", ".join(unknown)}',
                       allowed=list(EDIT_FIELDS) + ["dry_run", "image (file)"])
    return data, dry_run


def _body(data):
    """The new body from ``html`` or ``text``, or None when neither is sent."""
    html, text = data.get("html"), data.get("text")
    for field, value in (("html", html), ("text", text)):
        if value is not None and not isinstance(value, str):
            raise ApiError(f"{field} must be text")
    html = (html or "").strip()
    text = (text or "").strip()
    if html and text:
        raise ApiError("send the body as html or as text, not both")
    if html:
        return html
    if text:
        return text_to_html(text)
    return None


def _apply(request, campaign, data, dry_run, creating):
    notes = []
    for field in ("title", "subject", "preheader"):
        if field in data or creating:
            setattr(campaign, field, _text(data, field, EmailCampaign,
                                           required=(creating and field == "subject")))
    if not campaign.title:
        campaign.title = campaign.subject
    if not campaign.subject:
        raise ApiError("subject is required")
    if "publish_to_blog" in data:
        campaign.publish_to_blog = _flag(data["publish_to_blog"], "publish_to_blog", default=True)

    position = (data.get("image_position") or "bottom")
    if not isinstance(position, str) or position.strip().lower() not in POSITIONS:
        raise ApiError("image_position must be top or bottom", allowed=list(POSITIONS))
    position = position.strip().lower()
    alt = data.get("image_alt") or ""
    if not isinstance(alt, str):
        raise ApiError("image_alt must be text")

    body = _body(data)
    if body is None and creating:
        raise ApiError("the body is required: send html or text")
    html = body if body is not None else campaign.html_content

    if (data.get("image_url") or request.FILES) and not html.strip():
        raise ApiError("the campaign has no body to put the image in")
    image_url = _resolve_image(request, data, dry_run, notes)
    if image_url:
        html = place_image(html, image_html(image_url, alt.strip()), position)
    elif data.get("image_alt") or data.get("image_position"):
        notes.append("image_alt / image_position ignored: no image was sent")

    if body is not None or image_url:
        campaign.html_content = format_html(html)
    return image_url, notes


# ── Writing the answer ────────────────────────────────────────────────────────

def _iso(value):
    return value.isoformat() if value else None


def _campaign_json(request, campaign, full=False):
    out = {
        "id": campaign.pk,
        "title": campaign.title,
        "subject": campaign.subject,
        "preheader": campaign.preheader,
        "status": campaign.status,
        "publish_to_blog": campaign.publish_to_blog,
        "created_at": _iso(campaign.created_at),
        "sent_at": _iso(campaign.sent_at),
        "total_sent": campaign.total_sent,
        "total_failed": campaign.total_failed,
    }
    if campaign.pk:
        out["admin_url"] = request.build_absolute_uri(
            reverse("admin:newsletter_emailcampaign_change", args=[campaign.pk]))
    if full:
        out["updated_at"] = _iso(campaign.updated_at)
        out["html_content"] = campaign.html_content
        if campaign.pk:
            out["preview_url"] = request.build_absolute_uri(
                reverse("admin:newsletter_emailcampaign_preview", args=[campaign.pk]))
            sends = campaign.sends.all()
            out["progress"] = {
                "recipients": email_utils.campaign_recipients().count(),
                "processed": sends.count(),
                "delivered": sends.filter(success=True).count(),
                "failed": sends.filter(success=False).count(),
            }
    return out


def _get_campaign(pk):
    campaign = EmailCampaign.objects.filter(pk=pk).first()
    if campaign is None:
        raise ApiError("no such campaign", status=404)
    return campaign


# ── The views ─────────────────────────────────────────────────────────────────

@_api("GET", "POST")
def campaigns(request):
    """GET lists recent campaigns; POST creates a draft."""
    if request.method == "GET":
        raw = (request.GET.get("limit") or str(DEFAULT_LIMIT)).strip()
        if not raw.isdigit() or not 1 <= int(raw) <= MAX_LIMIT:
            raise ApiError(f"limit must be a number from 1 to {MAX_LIMIT}")
        rows = EmailCampaign.objects.order_by("-created_at", "-pk")[:int(raw)]
        return JsonResponse({
            "ok": True,
            "recipient_count": email_utils.campaign_recipients().count(),
            "campaigns": [_campaign_json(request, c) for c in rows],
        })

    data, dry_run = _edit_fields(request)
    campaign = EmailCampaign(status=EmailCampaign.STATUS_DRAFT)
    image_url, notes = _apply(request, campaign, data, dry_run, creating=True)
    if not dry_run:
        campaign.save()
    return JsonResponse({
        "ok": True,
        "dry_run": dry_run,
        "created": not dry_run,
        "campaign": _campaign_json(request, campaign, full=True),
        "image_url": image_url or None,
        "notes": notes,
        "recipient_count": email_utils.campaign_recipients().count(),
    }, status=200 if dry_run else 201)


@_api("GET", "PATCH")
def campaign_detail(request, pk):
    """GET one campaign; PATCH edits a draft."""
    campaign = _get_campaign(pk)
    if request.method == "GET":
        return JsonResponse({"ok": True, "campaign": _campaign_json(request, campaign, full=True)})

    if campaign.status != EmailCampaign.STATUS_DRAFT:
        raise ApiError(f"only a draft can be edited; this campaign is {campaign.status}",
                       status=409, status_now=campaign.status)
    data, dry_run = _edit_fields(request)
    image_url, notes = _apply(request, campaign, data, dry_run, creating=False)
    if not dry_run:
        campaign.save()
    return JsonResponse({
        "ok": True,
        "dry_run": dry_run,
        "updated": not dry_run,
        "campaign": _campaign_json(request, campaign, full=True),
        "image_url": image_url or None,
        "notes": notes,
    })


@_api("POST")
def campaign_test(request, pk):
    """Send the campaign to one address, marked [ТЕСТ]; records nothing."""
    campaign = _get_campaign(pk)
    data = _fields(request)
    to = data.get("to")
    if not isinstance(to, str) or not to.strip():
        raise ApiError("to is required: one email address")
    to = to.strip()
    try:
        validate_email(to)
    except ValidationError:
        raise ApiError("to must be one valid email address")
    if not campaign.html_content.strip():
        raise ApiError("the campaign has no content")
    try:
        email_utils.send_test_email(campaign, to, base_url=email_utils.site_base_url(request))
    except Exception as exc:
        logger.warning("Newsletter API: test send of campaign %s failed: %s", campaign.pk, exc)
        return _error(f"the test email could not be sent: {exc}", 502)
    return JsonResponse({"ok": True, "sent_to": to, "subject": email_utils.test_subject(campaign),
                         "status": campaign.status})


@_api("POST")
def campaign_send(request, pk):
    """Send to every subscriber — the admin's Send button, once."""
    campaign = _get_campaign(pk)
    data = _fields(request)
    recipients = email_utils.campaign_recipients().count()
    if campaign.status != EmailCampaign.STATUS_DRAFT:
        raise ApiError(f"this campaign is already {campaign.status}; it is not sent twice",
                       status=409, status_now=campaign.status)
    if not campaign.html_content.strip():
        raise ApiError("the campaign has no content")
    if _flag(data.get("confirm"), "confirm") is not True:
        raise ApiError('send {"confirm": true} to email every subscriber',
                       recipient_count=recipients)
    try:
        # Claims the draft in one conditional UPDATE, so two calls at once
        # cannot both send.
        sent, failed = email_utils.deliver_campaign(campaign, base_url=email_utils.site_base_url(request))
    except email_utils.CampaignNotDraft:
        raise ApiError("this campaign is already being sent", status=409)
    except Exception as exc:
        logger.exception("Newsletter API: send of campaign %s failed", campaign.pk)
        campaign.refresh_from_db()
        return _error(f"send error: {exc}", 500,
                      campaign=_campaign_json(request, campaign, full=True))
    campaign.refresh_from_db()
    return JsonResponse({
        "ok": True,
        "sent": sent,
        "failed": failed,
        "campaign": _campaign_json(request, campaign, full=True),
    })
