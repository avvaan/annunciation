"""Claude-written product copy for the store admin (optional).

Used by the "ИИ" buttons on the product page in the admin. Nothing here
saves: the admin view returns the text as JSON, the browser puts it into the
form field, and the person reviews it and presses Save like any other edit.

Switched on by ``SHOP_ANTHROPIC_API_KEY``; the model is ``SHOP_AI_MODEL``
(default ``claude-sonnet-5-5``). Each text field exists in Russian and in
English (modeltranslation), so every helper takes the language to write in.
"""
import json

from django.conf import settings
from django.utils.text import slugify

# Product copy is short; low effort keeps the admin's button quick. max_tokens
# is only a ceiling and must leave room for the model's thinking.
EFFORT = "low"
MAX_TOKENS = 16000
# Models that take Anthropic's server-side refusal fallback. On these a
# declined request is re-run on Anthropic's recommended fallback model inside
# the same call; on any other model (SHOP_AI_MODEL can name one) the request
# goes out plain.
FALLBACK_MODELS = {"claude-fable-5-2", "claude-fable-5-1", "claude-opus-5-5",
                   "claude-opus-5", "claude-sonnet-5-5"}
FALLBACK_BETA = "server-side-fallback-2026-07-01"

LANGUAGES = {"ru": "Russian", "en": "English"}


class ProductAIError(Exception):
    """Raised with a message for the admin when generation fails."""


def is_enabled():
    return bool(getattr(settings, "SHOP_ANTHROPIC_API_KEY", ""))


def _model():
    return getattr(settings, "SHOP_AI_MODEL", "") or "claude-sonnet-5-5"


def _client():
    if not is_enabled():
        raise ProductAIError("SHOP_ANTHROPIC_API_KEY не задан — ИИ-помощник выключен.")
    try:
        import anthropic
    except ImportError as exc:  # pragma: no cover
        raise ProductAIError("Пакет anthropic не установлен.") from exc
    return anthropic.Anthropic(api_key=settings.SHOP_ANTHROPIC_API_KEY)


def _language(language):
    return LANGUAGES.get(language, LANGUAGES["ru"])


def _voice():
    from core.models import SiteSettings

    site = SiteSettings.get_solo()
    parish, city = site.parish_name, site.city
    where = f" in {city}" if city else ""
    return (
        f"You write product copy for the church store of {parish}, a Russian "
        f"Orthodox parish{where}. The store sells icons, books, candles, crosses, "
        "prayer ropes, incense and other devotional items. Shoppers are Orthodox "
        "Christians, many of them older, and visitors. Write warmly, clearly and "
        "respectfully, with a gentle Orthodox tone - never florid or salesy."
    )


def _field(obj, name, language):
    """A translated field in ``language``, else in Russian (the source)."""
    return getattr(obj, f"{name}_{language}", "") or getattr(obj, f"{name}_ru", "") or getattr(obj, name, "")


def _category(product, language):
    return _field(product.category, "name", language) if product.category_id else "devotional item"


def _product_context(product, language):
    lines = [
        f"Product name: {_field(product, 'name', language)}",
        f"Category: {_category(product, language)}",
        f"Price: ${product.price}",
    ]
    author = _field(product, "author", language)
    if author:
        lines.append(f"Author: {author}")
    lines.append(f"Write in: {_language(language)}")
    return "\n".join(lines)


def _ask(system, user, output_format=None):
    """One request; the text of the answer. Errors become ProductAIError."""
    import anthropic

    client = _client()
    model = _model()
    output_config = {"effort": EFFORT}
    if output_format:
        output_config["format"] = output_format
    request = dict(model=model, max_tokens=MAX_TOKENS, system=system,
                   output_config=output_config,
                   messages=[{"role": "user", "content": user}])
    try:
        if model in FALLBACK_MODELS:
            response = client.beta.messages.create(
                betas=[FALLBACK_BETA], fallbacks="default", **request)
        else:
            response = client.messages.create(**request)
    except anthropic.AuthenticationError as exc:
        raise ProductAIError("Ключ SHOP_ANTHROPIC_API_KEY не подошёл.") from exc
    except anthropic.RateLimitError as exc:
        raise ProductAIError("Слишком много запросов к ИИ. Попробуйте через минуту.") from exc
    except anthropic.APIStatusError as exc:
        raise ProductAIError(f"ИИ ответил ошибкой ({exc.status_code}): {exc.message}") from exc
    except anthropic.APIConnectionError as exc:
        raise ProductAIError("Не удалось связаться с ИИ. Попробуйте ещё раз.") from exc

    if response.stop_reason == "refusal":
        raise ProductAIError("ИИ отказался писать этот текст. Напишите его сами.")
    return "".join(b.text for b in response.content if b.type == "text").strip()


def generate_description(product, current_text="", language="ru"):
    """An improved plain-text description: 2-3 short paragraphs with a blank
    line between them (pages render it through ``linebreaks``)."""
    base_text = (current_text or "").strip()
    system = (
        _voice() + "\n\n"
        "You will be given a product and its current description (which may be "
        "rough, short, or empty). Rewrite it into an ideal product description.\n\n"
        "Requirements:\n"
        "- Rework and expand the existing text, keeping any concrete facts it "
        "contains (materials, size, what is included). Do not invent specifics "
        "that are not given (no made-up measurements or claims).\n"
        "- 2-3 short paragraphs, separated by a single blank line.\n"
        "- Plain text only: no HTML tags, no markdown, no bullet characters.\n"
        "- Roughly 60-140 words.\n"
        "- Write in the language named in the request.\n"
        "- Output ONLY the description text, with no preamble and no quotes around it."
    )
    user = (f"{_product_context(product, language)}\n\n"
            f'Current description (rework this; may be empty):\n"""\n{base_text or "(empty)"}\n"""')
    text = _ask(system, user)
    if not text:
        raise ProductAIError("ИИ вернул пустое описание.")
    return text


def generate_title(product, current_title="", language="ru"):
    """An improved short product title (plain text)."""
    base_title = (current_title or _field(product, "name", language) or "").strip()
    category = _category(product, language)
    system = (
        _voice() + "\n\n"
        "Write (or improve) a short, appealing title for this store listing.\n\n"
        "Requirements:\n"
        "- Plain text only: no HTML, no quotes around it, no trailing period.\n"
        "- Roughly 3-8 words.\n"
        "- Keep any concrete facts already present (author, edition, size, "
        "material); do not invent new ones.\n"
        "- Write in the language named in the request.\n"
        "- Output ONLY the title."
    )
    user = (f"Category: {category}\nPrice: ${product.price}\nWrite in: {_language(language)}\n"
            f'Current title (may be rough or a placeholder): "{base_title or "(empty)"}"')
    text = _ask(system, user).strip().strip('"«»“”')
    if not text:
        raise ProductAIError("ИИ вернул пустое название.")
    return text[:200]


def generate_slug(product, title=""):
    """A short, readable Latin URL slug (slugified here, whatever comes back)."""
    base_title = (title or _field(product, "name", "ru") or "").strip()
    category = _category(product, "ru")
    system = (
        "You write short, SEO-friendly URL slugs for a parish store's product pages.\n\n"
        "Requirements:\n"
        "- 2-6 words in English (translate or transliterate Russian), lowercase, "
        'hyphen-separated (e.g. "kazan-icon-mother-of-god").\n'
        "- No stop words unless needed for clarity, no site or parish name.\n"
        "- Output ONLY the slug, with no quotes and no explanation."
    )
    user = f"Product title: {base_title or '(untitled)'}\nCategory: {category}"
    slug = slugify(_ask(system, user))[:220].strip("-")
    if not slug:
        raise ProductAIError("ИИ вернул пустой адрес.")
    return slug


SEO_FIELD_MAXLEN = {"seo_title": 70, "seo_description": 300, "seo_keywords": 300}

SEO_FORMAT = {
    "type": "json_schema",
    "schema": {
        "type": "object",
        "properties": {
            "seo_title": {"type": "string"},
            "seo_description": {"type": "string"},
            "seo_keywords": {"type": "string"},
        },
        "required": ["seo_title", "seo_description", "seo_keywords"],
        "additionalProperties": False,
    },
}


def generate_seo(product, language="ru"):
    """{seo_title, seo_description, seo_keywords}, as structured JSON output.

    (St Nina forced a tool call for this; the current models refuse a forced
    tool_choice, and a JSON schema on the output does the same job.)
    """
    system = (
        _voice() + "\n\n"
        "Given one product, write its on-page SEO metadata as JSON. Field rules:\n"
        "- seo_title: the browser-tab / search-result title, at most 60 characters. "
        "Lead with what the item is. Do not add the parish name - the page adds it.\n"
        "- seo_description: the meta description, 140-160 characters, one or two "
        "sentences, specific and inviting. No quotes, no HTML.\n"
        "- seo_keywords: 5-8 comma-separated search phrases a shopper would actually "
        "type, lowercase, no trailing period.\n"
        "Write every field in the language named in the request. Use only what the "
        "product information supports - do not invent materials or claims."
    )
    description = _field(product, "description", language)
    user = _product_context(product, language) + f"\nDescription: {description or '(none)'}"
    text = _ask(system, user, output_format=SEO_FORMAT)
    try:
        data = json.loads(text)
    except (TypeError, ValueError) as exc:
        raise ProductAIError("ИИ не вернул SEO-поля. Попробуйте ещё раз.") from exc
    if not isinstance(data, dict):
        raise ProductAIError("ИИ не вернул SEO-поля. Попробуйте ещё раз.")
    return {field: str(data.get(field, "")).strip()[:limit]
            for field, limit in SEO_FIELD_MAXLEN.items()}
