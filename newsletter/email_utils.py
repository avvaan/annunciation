"""Building and sending newsletter e-mail.

One path for every sender: the admin's Send button, its test e-mail and the
campaign API all go through ``deliver_campaign`` / ``send_test_email`` here,
over ``campaign_recipients()`` — the one recipient query that the admin's
confirmation page, the send and the API count with.
"""
import html as html_lib
import logging
import re

from django.conf import settings
from django.core.mail import EmailMessage
from django.db import transaction
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils import timezone, translation

logger = logging.getLogger(__name__)

# Literal placeholder for the per-recipient unsubscribe link. Hand-written or
# AI-written HTML may put it in its own footer; the branded card has it too.
UNSUBSCRIBE_PLACEHOLDER = "{{unsubscribe_url}}"


class CampaignNotDraft(Exception):
    """The campaign is no longer a draft: being sent, or sent. Nothing is sent."""


def site_base_url(request=None):
    """The absolute base for links in mail: ``SITE_URL``, else the request's
    own host, else '' (links then stay root-relative)."""
    base = (getattr(settings, "SITE_URL", "") or "").rstrip("/")
    if not base and request is not None:
        base = request.build_absolute_uri("/").rstrip("/")
    return base


def _ru_reverse(name, **kwargs):
    """A public URL in the site's default language (Russian, unprefixed)."""
    with translation.override(settings.LANGUAGE_CODE):
        return reverse(name, **kwargs)


def absolutize_email_html(html, base_url=None):
    """Make root-relative URLs absolute so emails render anywhere.

    Email clients have no notion of "the site", so ``src="/media/x.jpg"`` and
    ``href="/schedule/"`` would be broken links in an inbox. Rewrite those to
    absolute URLs on the site's base. Already-absolute (``http(s)://`` or
    protocol-relative ``//``) and in-page anchors (``#``) are left untouched.
    """
    base = (base_url if base_url is not None else site_base_url()).rstrip("/")
    if not html or not base:
        return html
    return re.sub(
        r'(\s(?:src|href)\s*=\s*)(["\'])/(?!/)',
        lambda m: "{}{}{}/".format(m.group(1), m.group(2), base),
        html, flags=re.IGNORECASE,
    )


# Every campaign is rendered inside a centered, mobile-responsive document so
# it shows as a tidy 600px column (never full-width / left-aligned, never
# wider than a phone screen). Three cases:
#   • a bare content fragment (typed in the admin, sent as text through the
#     API, drafted by AI) → wrapped in the parish's branded card
#     (templates/newsletter/emails/campaign.html);
#   • content that brings its own 600px card but lost its <html> wrapper →
#     a bare responsive frame, no second card;
#   • a full HTML document → kept as-is, made responsive.

# Responsive CSS shared by all paths. The <style> rules make media-query-
# capable clients (Apple Mail, iOS) fit a fixed-width layout to the screen;
# clients that drop <style> (Gmail) still get the inline max-widths added by
# _responsive_inline() and _make_card_fluid().
RESPONSIVE_CSS = (
    "img{max-width:100% !important;height:auto !important;}"
    # NB: no always-on ``table{max-width:100%}`` — its !important would beat
    # the inline ``max-width:600px`` on the card and stretch it full-width on
    # desktop. The card keeps its 600px cap; the media query below shrinks it
    # on phones.
    "figure{max-width:100% !important;width:auto !important;margin:0 !important;}"
    "@media only screen and (max-width:620px){"
    "*{max-width:100% !important;}"
    "table{width:100% !important;}"
    "td,th{width:auto !important;}"
    "img{height:auto !important;}"
    "}"
)

PAGE_BG = "#eef4fa"  # the site's --paper

# Responsive frame WITHOUT the branded card — for content that already
# carries its own email layout, so we don't wrap a card inside a card (which
# pushes the email sideways and breaks it on phones).
DOC_HEAD_PLAIN = (
    '<!DOCTYPE html><html><head><meta charset="utf-8">'
    '<meta name="viewport" content="width=device-width, initial-scale=1">'
    f"<style>body{{margin:0;padding:0;background:{PAGE_BG};}}*{{box-sizing:border-box;}}"
    + RESPONSIVE_CSS +
    "</style></head>"
    f'<body style="margin:0;padding:0;background:{PAGE_BG};">'
    # A full-width table whose centered cell keeps the card in the middle even
    # when an editor dropped the email's own centering wrapper.
    '<table role="presentation" width="100%" cellpadding="0" cellspacing="0" '
    f'style="width:100%;border-collapse:collapse;background:{PAGE_BG};">'
    '<tr><td align="center" style="padding:24px 12px;">'
)
DOC_TAIL_PLAIN = "</td></tr></table></body></html>"

VIEWPORT_META = '<meta name="viewport" content="width=device-width, initial-scale=1">'


def _is_full_document(html):
    """A complete HTML document brings its own <head>/layout; a content
    fragment does not."""
    low = html.lower()
    return "<html" in low or "<body" in low


# A ~600px-wide card signature (``width="600"``, ``width:600px``,
# ``max-width:600px``) identifies a ready-made email layout even after an
# editor strips the surrounding <html>/<head>/<body>.
_CARD_WIDTH_RE = re.compile(r'(?:max-)?width\s*[:=]\s*["\']?\s*600', re.IGNORECASE)


def _has_own_layout(html):
    """True when the content already provides its own centered email layout,
    so it must NOT be wrapped in the branded card again: a real document, an
    ``email-wrap`` wrapper, or the 600px card signature. Plain typed content
    (paragraphs, a small table) has none of these and gets the card."""
    low = html.lower()
    if "<html" in low or "<body" in low:
        return True
    if "email-wrap" in low:
        return True
    return bool(_CARD_WIDTH_RE.search(low))


def _ensure_viewport(html):
    """Guarantee a responsive viewport meta so a complete document renders at
    device width on phones instead of zooming out (tiny text)."""
    if re.search(r'name=["\']viewport["\']', html, flags=re.IGNORECASE):
        return html
    if re.search(r"<head[^>]*>", html, flags=re.IGNORECASE):
        return re.sub(r"(<head[^>]*>)", lambda m: m.group(1) + VIEWPORT_META,
                      html, count=1, flags=re.IGNORECASE)
    return VIEWPORT_META + html


def _make_card_fluid(html):
    """Turn a fixed ~600px card width into a fluid ``width:100%;max-width:600px``.

    A fixed ``width="600"`` / ``width:600px`` card cannot shrink on a phone:
    the parent cell grows to fit the 600px child, and Gmail strips the media
    query entirely. Rewriting the width to be fluid makes the card fill a
    narrow screen and still cap at 600px on desktop, in every client."""
    # Inline ``width:600px`` → fluid + centered (the negative look-behind
    # leaves ``max-width:600px`` untouched — it is already fluid-friendly).
    html = re.sub(r"(?<!-)\bwidth\s*:\s*600px",
                  "width:100%;max-width:600px;margin-left:auto;margin-right:auto",
                  html, flags=re.IGNORECASE)

    # Attribute ``width="600"`` → ``width="100%"`` plus a guaranteed
    # ``max-width:600px`` (and auto side margins so the card stays centered).
    def repl(m):
        tag = m.group(0)
        tag = re.sub(r'width\s*=\s*(["\'])\s*600\s*\1', 'width="100%"',
                     tag, flags=re.IGNORECASE)
        if "max-width:600px" not in tag.lower():
            extra = "max-width:600px;margin-left:auto;margin-right:auto;"
            if re.search(r'style\s*=\s*["\']', tag, flags=re.IGNORECASE):
                tag = re.sub(r'(style\s*=\s*["\'])', r"\g<1>" + extra,
                             tag, count=1, flags=re.IGNORECASE)
            else:
                tag = tag[:-1].rstrip() + ' style="' + extra + '">'
        return tag

    return re.sub(r'<[a-zA-Z][^>]*?\bwidth\s*=\s*["\']\s*600\s*["\'][^>]*?>',
                  repl, html, flags=re.IGNORECASE)


def _responsive_inline(html):
    """Add inline ``max-width:100%`` to <img> so images shrink to the column
    on phones even in clients that strip <style> (e.g. Gmail). Tables are left
    alone: a blanket inline max-width would override the card's 600px cap."""
    def repl(m):
        attrs, slash = m.group(1), m.group(2)
        extra = "max-width:100%;height:auto;"
        if re.search(r'style\s*=\s*["\']', attrs, flags=re.IGNORECASE):
            attrs = re.sub(r'(style\s*=\s*["\'])', lambda mm: mm.group(1) + extra,
                           attrs, count=1, flags=re.IGNORECASE)
        else:
            attrs = attrs + ' style="' + extra + '"'
        return "<img" + attrs + slash + ">"
    return re.sub(r"<img\b([^>]*?)(/?)>", repl, html, flags=re.IGNORECASE)


RESPONSIVE_STYLE = "<style>" + RESPONSIVE_CSS + "</style>"


def _inject_responsive_style(html):
    """Add RESPONSIVE_STYLE just before </head> (or lead with it) so a
    fixed-width document shrinks to the screen instead of overflowing."""
    if re.search(r"</head>", html, flags=re.IGNORECASE):
        return re.sub(r"(</head>)", lambda m: RESPONSIVE_STYLE + m.group(1),
                      html, count=1, flags=re.IGNORECASE)
    return RESPONSIVE_STYLE + html


def _card_document(content, base_url):
    """The bare fragment inside the parish's branded card."""
    from core.models import SiteSettings

    with translation.override(settings.LANGUAGE_CODE):
        site = SiteSettings.get_solo()
        return render_to_string("newsletter/emails/campaign.html", {
            "content": content,
            "site": site,
            "site_url": base_url or "",
            "responsive_css": RESPONSIVE_CSS,
            "unsubscribe_placeholder": UNSUBSCRIBE_PLACEHOLDER,
        })


def fill_unsubscribe(html, unsubscribe_url):
    return html.replace(UNSUBSCRIBE_PLACEHOLDER, unsubscribe_url or "#")


def render_campaign_html(html, base_url=None, unsubscribe_url=None):
    """Prepare campaign HTML for preview, the blog and sending.

    A complete HTML document keeps its own layout and styles; we only
    guarantee a viewport and make its images/tables shrink to the screen.
    Content that carries its own card layout but lost its <html> wrapper is
    wrapped in a bare responsive document — NOT a second card. Only bare
    fragments are wrapped in the centered, responsive branded card.

    With ``unsubscribe_url`` the placeholder is filled in (the preview and the
    blog pass a harmless address); without it, it is left for the sender.
    """
    base = base_url if base_url is not None else site_base_url()
    content = absolutize_email_html(html or "", base)
    if not content.strip():
        return content
    # Make any fixed 600px card fluid first so it shrinks on phones in every
    # client (independent of the media query, which Gmail strips).
    content = _make_card_fluid(content)
    if _is_full_document(content):
        content = _ensure_viewport(content)
        content = _responsive_inline(content)
        out = _inject_responsive_style(content)
    elif _has_own_layout(content):
        out = DOC_HEAD_PLAIN + _responsive_inline(content) + DOC_TAIL_PLAIN
    else:
        out = _card_document(_responsive_inline(content), base)
    if unsubscribe_url is not None:
        out = fill_unsubscribe(out, unsubscribe_url)
    return out


# ── Subscribers ───────────────────────────────────────────────────────────────

def campaign_recipients():
    """The subscribers a campaign goes to — confirmed and still subscribed.
    The one query the admin's Send button, its confirmation page and the
    campaign API all count and send with."""
    from .models import Subscriber
    return Subscriber.objects.filter(is_active=True)


def unsubscribe_url_for(subscriber, base_url=None):
    base = base_url if base_url is not None else site_base_url()
    return base + _ru_reverse("newsletter:unsubscribe", args=[subscriber.unsubscribe_token])


def send_confirmation_email(subscriber, request=None):
    """The double opt-in letter: one link that confirms the address."""
    from core.models import SiteSettings

    base = site_base_url(request)
    confirm_url = base + _ru_reverse("newsletter:confirm", args=[subscriber.confirmation_token])
    with translation.override(settings.LANGUAGE_CODE):
        site = SiteSettings.get_solo()
        body = render_to_string("newsletter/emails/confirmation.txt", {
            "subscriber": subscriber, "confirm_url": confirm_url, "site": site,
        })
        subject = render_to_string("newsletter/emails/confirmation_subject.txt", {"site": site})
    EmailMessage(
        subject=" ".join(subject.split()),
        body=body,
        from_email=settings.DEFAULT_FROM_EMAIL,
        to=[subscriber.email],
    ).send()


# ── Campaign e-mail ───────────────────────────────────────────────────────────

def campaign_email_html(campaign, unsubscribe_url, base_url=None):
    """The HTML one recipient receives: the rendered campaign, its unsubscribe
    link and the hidden preheader."""
    html = render_campaign_html(campaign.html_content, base_url=base_url)
    if UNSUBSCRIBE_PLACEHOLDER in html:
        html = fill_unsubscribe(html, unsubscribe_url)
    else:
        with translation.override(settings.LANGUAGE_CODE):
            unsubscribe_html = render_to_string(
                "newsletter/emails/unsubscribe_line.html", {"unsubscribe_url": unsubscribe_url})
        if re.search(r"</body\s*>", html, flags=re.IGNORECASE):
            html = re.sub(r"(</body\s*>)", lambda m: unsubscribe_html + m.group(1),
                          html, count=1, flags=re.IGNORECASE)
        else:
            html += unsubscribe_html

    if (
        campaign.preheader
        and re.search(r"<body\b", html, flags=re.IGNORECASE)
        and 'data-preheader="true"' not in html
    ):
        preheader_tag = (
            '<div data-preheader="true" style="display:none;max-height:0;'
            'overflow:hidden;mso-hide:all;color:transparent;opacity:0;">'
            f"{html_lib.escape(campaign.preheader)}</div>"
        )
        html = re.sub(
            r"(<body\b[^>]*>)",
            lambda m: m.group(1) + preheader_tag,
            html,
            count=1,
            flags=re.IGNORECASE,
        )
    return html


def _message(campaign, to, unsubscribe_url, base_url, subject):
    msg = EmailMessage(
        subject=subject,
        body=campaign_email_html(campaign, unsubscribe_url, base_url),
        from_email=settings.DEFAULT_FROM_EMAIL,
        to=[to],
        # Mail clients show their own "Unsubscribe" button from these, and
        # Gmail/Yahoo expect them from bulk senders. One-click (RFC 8058) is a
        # POST to the same link, which the unsubscribe view accepts.
        headers={
            "List-Unsubscribe": f"<{unsubscribe_url}>",
            "List-Unsubscribe-Post": "List-Unsubscribe=One-Click",
        },
    )
    msg.content_subtype = "html"
    return msg


def send_test_email(campaign, to, base_url=None):
    """Send the campaign to one address, subject marked ``[ТЕСТ]``.

    Nothing is recorded: no ``CampaignSend`` row, no change to the status or
    the totals. The unsubscribe link is the address's own when it is a
    subscriber, else the newsletter page."""
    from .models import Subscriber

    base = base_url if base_url is not None else site_base_url()
    subscriber = Subscriber.objects.filter(email__iexact=to).first()
    if subscriber:
        unsubscribe_url = unsubscribe_url_for(subscriber, base)
    else:
        unsubscribe_url = base + _ru_reverse("newsletter:subscribe")
    _message(campaign, to, unsubscribe_url, base, test_subject(campaign)).send()


def test_subject(campaign):
    return f"[ТЕСТ] {campaign.subject}"


def deliver_campaign(campaign, base_url=None):
    """What the admin's Send button and the API's send do.

    Claims the draft in one conditional UPDATE (draft → sending), so two
    clicks or two API calls at once cannot both send; then sends to every
    recipient in this request (``send_campaign``), and puts the campaign back
    to draft if the send raises. Returns ``(sent, failed)``; re-raises errors.
    Raises ``CampaignNotDraft`` when the campaign was not a draft.
    """
    from .models import EmailCampaign

    claimed = EmailCampaign.objects.filter(
        pk=campaign.pk, status=EmailCampaign.STATUS_DRAFT,
    ).update(status=EmailCampaign.STATUS_SENDING)
    if not claimed:
        raise CampaignNotDraft(campaign.pk)
    campaign.refresh_from_db()
    try:
        return send_campaign(campaign, base_url=base_url)
    except Exception:
        EmailCampaign.objects.filter(pk=campaign.pk).update(status=EmailCampaign.STATUS_DRAFT)
        campaign.status = EmailCampaign.STATUS_DRAFT
        raise


def send_campaign(campaign, base_url=None):
    """Send to every recipient not yet processed for this campaign.

    Synchronous, in the request — there is no background worker. Each
    recipient gets a ``CampaignSend`` row before the message goes out, so a
    retried send (after an error, or after the admin resumed a send that a
    restart interrupted) skips everyone already processed."""
    from .models import CampaignSend, EmailCampaign

    base = base_url if base_url is not None else site_base_url()
    sent = failed = 0

    for subscriber in campaign_recipients():
        email = subscriber.email.lower().strip()
        # get_or_create so retrying a failed send is always safe.
        record, created = CampaignSend.objects.get_or_create(
            campaign=campaign,
            email=email,
            defaults={"subscriber": subscriber, "success": False, "error": ""},
        )
        if not created:
            continue  # already processed in an earlier attempt

        msg = _message(campaign, email, unsubscribe_url_for(subscriber, base), base, campaign.subject)
        try:
            msg.send()
            record.success, record.error = True, ""
            sent += 1
        except Exception as exc:
            record.success, record.error = False, str(exc)
            failed += 1
        record.save(update_fields=["success", "error"])

    sends = campaign.sends.all()
    campaign.status = EmailCampaign.STATUS_SENT
    campaign.sent_at = timezone.now()
    # Totals over every attempt, so a resumed send reports the whole mailing.
    campaign.total_sent = sends.filter(success=True).count()
    campaign.total_failed = sends.filter(success=False).count()
    campaign.save(update_fields=["status", "sent_at", "total_sent", "total_failed", "updated_at"])

    if campaign.publish_to_blog:
        try:
            with transaction.atomic():
                publish_campaign_to_blog(campaign)
        except Exception:  # never break sending because of the blog
            logger.exception("Newsletter: blog post for campaign %s failed", campaign.pk)

    return sent, failed


def publish_campaign_to_blog(campaign):
    """The campaign as a blog post (email format, shown in a frame).

    Returns ``(post, created)``; a campaign is published once."""
    from blog.models import BlogPost
    from blog.slugs import slugify_title, unique_slug

    existing = BlogPost.objects.filter(campaign=campaign).first()
    if existing:
        return existing, False

    base_slug = slugify_title(campaign.subject) or slugify_title(campaign.title) or f"campaign-{campaign.pk}"
    slug = unique_slug(base_slug, lambda s: BlogPost.objects.filter(slug=s).exists())

    # The first picture of the mailing makes the card's image.
    img_match = re.search(r'<img[^>]+src=["\']([^"\']+)["\']', campaign.html_content)
    featured = img_match.group(1) if img_match else ""
    if featured.startswith("/") and not featured.startswith("//"):
        featured = site_base_url() + featured
    if not featured.startswith(("http://", "https://")) or len(featured) > 500:
        featured = ""

    post = BlogPost(
        campaign=campaign,
        slug=slug,
        body_format=BlogPost.FORMAT_EMAIL,
        featured_image_url=featured,
        published_at=campaign.sent_at or timezone.now(),
        is_published=True,
    )
    with translation.override(settings.LANGUAGE_CODE):
        post.title = campaign.subject
        post.excerpt = campaign.preheader or campaign.subject
        post.html_content = campaign.html_content
    post.save()
    return post, True
