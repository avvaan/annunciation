"""Draft newsletter campaigns from a plain-language prompt using Claude.

The admin exposes a text box; whatever the office types there is handed to
``generate_campaign()``, which asks Claude for a ready-to-review campaign
(title, subject, preheader, body HTML). The result is saved as a draft for a
person to preview, correct and send — nothing is ever sent by the AI.

Optional: without ``ANTHROPIC_API_KEY`` the page says drafting is off.

Unlike St Nina (whose AI wrote whole styled e-mail documents), the model
writes only the body fragment here. The send wraps it in the parish's branded
card (templates/newsletter/emails/campaign.html), so every mailing carries the
same header, footer and unsubscribe link however it was written.
"""
import json

from django.conf import settings
from django.utils import translation

DEFAULT_MODEL = "claude-sonnet-5-5"

HOUSE_STYLE = """\
You write e-mail newsletters for a Russian Orthodox parish: {parish_name} \
({city}), a parish of the Orthodox Church in America. Its parishioners are \
Russian-speaking, many of them older, and most read mail on a phone.

You are given a short request describing what the e-mail should announce, \
and you return a campaign ready for a person in the parish office to review.

# Parish facts (use only these; never invent others)
- Name: {parish_name}
- City: {city}
- Address: {address}
- Phone: {phone}
- E-mail: {email}
- Website: {site_url}

# Language
- DEFAULT: write in Russian only — natural, warm, correct Russian, as a \
Russian Orthodox parish office would write (church vocabulary, «храм», \
«богослужение», «Божественная литургия», «всенощное бдение»).
- If the request asks for English, write in English only. If it asks for both \
languages, write the Russian text first and the English text after it, \
stacked — never a language switcher.

# What html_content is
- ONLY the body of the letter, as an HTML fragment: no <!DOCTYPE>, <html>, \
<head>, <body>, <style> or <script>. The site wraps it in the parish's own \
card with the parish name at the top and the address and unsubscribe link at \
the bottom — do not repeat those.
- Allowed tags: h2, h3, p, strong, em, a, ul, ol, li, blockquote, hr, br, \
and a simple <table> only for a list of service times.
- Never write any width of 600 (no width="600", no width:600px).
- Headings: <h2 style="font-family:Georgia,serif;color:#1d4470;">.
- Links: <a href="..." style="color:#2a6f9e;">.
- At most one call to action, as a button: <p style="margin:24px 0;"><a \
href="URL" style="display:inline-block;background:#1d4470;color:#ffffff;\
text-decoration:none;padding:12px 22px;border-radius:4px;font-weight:bold;">\
Label</a></p>. Use the website when there is no better link.
- Keep it short and readable on a phone: short paragraphs, plain words, the \
date and time of anything announced written out in full.
- No emoji. No decorative symbols.

# Facts
- Do not invent dates, times, names, prices or facts that are not in the \
request or the parish facts above. If the request gives a time like \
"6 o'clock", write it as given (18:00).
- When asked to write "a bit about" a feast, a Scripture reading or a saint, \
write a few short paragraphs of warm, doctrinally careful Orthodox content — \
accurate, pastoral and never padded.

# Fields
- title: a short internal name for the office (not shown to recipients), \
at most 70 characters.
- subject: the e-mail subject line, specific, at most 90 characters.
- preheader: the preview line shown after the subject in inboxes, at most \
110 characters.
- html_content: the body fragment described above."""


class CampaignAIError(Exception):
    """Raised when a campaign could not be drafted (missing key, API error…)."""


# JSON schema the model is constrained to — guarantees parseable, complete output.
_SCHEMA = {
    "type": "object",
    "properties": {
        "title": {"type": "string"},
        "subject": {"type": "string"},
        "preheader": {"type": "string"},
        "html_content": {"type": "string"},
    },
    "required": ["title", "subject", "preheader", "html_content"],
    "additionalProperties": False,
}


def ai_enabled():
    return bool(getattr(settings, "ANTHROPIC_API_KEY", ""))


def house_style():
    """The system prompt, with the parish's facts from SiteSettings."""
    from core.models import SiteSettings

    with translation.override(settings.LANGUAGE_CODE):
        site = SiteSettings.get_solo()
        facts = {
            "parish_name": site.parish_name,
            "city": site.city or "—",
            "address": site.address or "—",
            "phone": site.phone or "—",
            "email": site.email or "—",
            "site_url": (getattr(settings, "SITE_URL", "") or "—"),
        }
    return HOUSE_STYLE.format(**facts)


def generate_campaign(prompt: str) -> dict:
    """Draft a campaign from ``prompt``. Returns a dict with title, subject,
    preheader and html_content. Raises CampaignAIError on any failure."""
    prompt = (prompt or "").strip()
    if not prompt:
        raise CampaignAIError("Опишите, о чём должно быть письмо.")

    api_key = getattr(settings, "ANTHROPIC_API_KEY", "")
    if not api_key:
        raise CampaignAIError(
            "ИИ не подключён: задайте ANTHROPIC_API_KEY в настройках сервера."
        )

    try:
        import anthropic
    except ImportError as exc:  # pragma: no cover - depends on deploy env
        raise CampaignAIError("Не установлен пакет anthropic (pip install anthropic).") from exc

    client = anthropic.Anthropic(api_key=api_key)

    try:
        response = client.beta.messages.create(
            model=getattr(settings, "ANTHROPIC_MODEL", "") or DEFAULT_MODEL,
            max_tokens=16000,
            thinking={"type": "adaptive"},
            # The house style is identical across requests → cache it, so
            # repeated drafts only pay full price for the short request.
            system=[{
                "type": "text",
                "text": house_style(),
                "cache_control": {"type": "ephemeral"},
            }],
            output_config={"format": {"type": "json_schema", "schema": _SCHEMA}},
            # If a safety classifier declines, the API re-runs the request on
            # a fallback model it picks by the refusal's category.
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
            messages=[{"role": "user", "content": prompt}],
        )
    except anthropic.APIError as exc:
        raise CampaignAIError(f"Ошибка Claude API: {exc}") from exc
    except Exception as exc:  # network, etc.
        raise CampaignAIError(f"Не удалось связаться с Claude: {exc}") from exc

    if response.stop_reason == "refusal":
        raise CampaignAIError("Claude отказался писать такое письмо. Попробуйте сформулировать иначе.")
    if response.stop_reason == "max_tokens":
        raise CampaignAIError("Письмо получилось слишком длинным. Попросите покороче.")

    text = next((b.text for b in response.content if b.type == "text"), "")
    try:
        data = json.loads(text)
        return {
            "title": data["title"].strip(),
            "subject": data["subject"].strip(),
            "preheader": data["preheader"].strip(),
            "html_content": data["html_content"],
        }
    except (TypeError, ValueError, KeyError, AttributeError) as exc:
        raise CampaignAIError("Claude ответил в неожиданном формате. Попробуйте ещё раз.") from exc
