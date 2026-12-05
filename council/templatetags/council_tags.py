"""Template helpers for the council portal."""

import re

from django import template
from django.utils.html import linebreaks
from django.utils.safestring import mark_safe

register = template.Library()

# What the AI drafter writes (see ai_minutes.system_prompt) plus the few tags a
# person might type. Everything else is stripped, attributes included.
ALLOWED_TAGS = [
    "div", "h3", "h4", "p", "ul", "ol", "li", "strong", "em", "b", "i", "br", "a",
]
ALLOWED_ATTRIBUTES = {"div": ["class"], "a": ["href", "title"]}
_HTML_TAG = re.compile(r"</?(div|h3|h4|p|ul|ol|li|strong|em|b|i|br)\b[^>]*>", re.I)


@register.filter
def is_council(user):
    from council.access import is_council_member

    return is_council_member(user)


@register.filter
def protocol_html(text):
    """Protocol text as safe HTML.

    A protocol is typed as plain text (shown with its line breaks) or drafted
    by the AI as simple HTML (kept, sanitized against an allowlist)."""
    if not text:
        return ""
    if not _HTML_TAG.search(text):
        return linebreaks(text, autoescape=True)
    import bleach

    cleaned = bleach.clean(
        text, tags=ALLOWED_TAGS, attributes=ALLOWED_ATTRIBUTES,
        protocols=["http", "https", "mailto"], strip=True,
    )
    return mark_safe(cleaned)  # noqa: S308 — sanitized by bleach above


@register.filter
def tel_href(phone):
    """A phone number as a tel: link target (digits and a leading +)."""
    phone = (phone or "").strip()
    digits = re.sub(r"[^\d+]", "", phone)
    return f"tel:{digits}" if digits else ""
