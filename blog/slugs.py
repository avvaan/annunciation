"""Latin slugs from Russian titles.

Django's ``slugify`` drops every Cyrillic letter, so «Рождественское
послание» would become an empty slug (St Nina fell back to
``campaign-<pk>`` for that reason). Transliterate first, then slugify.
"""
from django.utils.text import slugify

_CYRILLIC = {
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "yo",
    "ж": "zh", "з": "z", "и": "i", "й": "y", "к": "k", "л": "l", "м": "m",
    "н": "n", "о": "o", "п": "p", "р": "r", "с": "s", "т": "t", "у": "u",
    "ф": "f", "х": "kh", "ц": "ts", "ч": "ch", "ш": "sh", "щ": "shch",
    "ъ": "", "ы": "y", "ь": "", "э": "e", "ю": "yu", "я": "ya",
    "і": "i", "ї": "yi", "є": "ye", "ґ": "g",
}


def slugify_title(text, max_length=180):
    """«Неделя о мытаре и фарисее» → ``nedelya-o-mytare-i-farisee``."""
    latin = "".join(_CYRILLIC.get(ch, ch) for ch in (text or "").lower())
    return slugify(latin)[:max_length].strip("-")


def unique_slug(base, taken):
    """``base``, or ``base-2``, ``base-3``… — the first for which
    ``taken(slug)`` is False."""
    slug, counter = base, 2
    while taken(slug):
        slug = f"{base}-{counter}"
        counter += 1
    return slug
