"""Latin slugs for Russian titles, shared by the content apps (news, gallery).

St Nina is English-first, so `slugify(title)` gave it a readable address.
Here the source language is Russian, and `slugify("Пасха 2026")` without
`allow_unicode` is "2026" — or an empty string for a title with no digits.
A Cyrillic slug would work, but it is percent-encoded the moment someone
copies the link into a message, and an older parishioner forwarding
"/news/%D0%9F%D0%B0..." cannot tell what it points to.

The admin's own prepopulated slug (django/contrib/admin/static/admin/js/
urlify.js) transliterates Russian with exactly this table, so a slug typed
in the admin and one built here for a row saved from code look the same.
"""

from django.utils.text import slugify

RUSSIAN_MAP = {
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "yo",
    "ж": "zh", "з": "z", "и": "i", "й": "j", "к": "k", "л": "l", "м": "m",
    "н": "n", "о": "o", "п": "p", "р": "r", "с": "s", "т": "t", "у": "u",
    "ф": "f", "х": "h", "ц": "c", "ч": "ch", "ш": "sh", "щ": "sh", "ъ": "",
    "ы": "y", "ь": "", "э": "e", "ю": "yu", "я": "ya",
}


def transliterate(text):
    out = []
    for ch in text or "":
        low = ch.lower()
        if low in RUSSIAN_MAP:
            latin = RUSSIAN_MAP[low]
            out.append(latin.capitalize() if ch != low else latin)
        else:
            out.append(ch)
    return "".join(out)


def slugify_ru(text, max_length=200):
    """ "Пасха 2026" → "pasha-2026"; Latin text is slugified as usual."""
    return slugify(transliterate(text))[:max_length].strip("-")


def unique_slug(instance, source, *, field="slug", max_length=200,
                reserved=(), fallback="item"):
    """A slug for `instance` built from `source`, unique within its model.

    `reserved` holds paths that sit beside the slug pattern in the URL conf
    (`/videos/talks/`, `/gallery/upload/`): a row may not take one of them,
    or its page would be unreachable.
    """
    model = type(instance)
    base = slugify_ru(source, max_length=max_length - 4) or fallback
    slug, n = base, 2
    while slug in reserved or (
        model._default_manager.filter(**{field: slug}).exclude(pk=instance.pk).exists()
    ):
        slug = f"{base}-{n}"
        n += 1
    return slug
