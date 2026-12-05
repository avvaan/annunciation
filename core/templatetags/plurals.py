"""``{{ count|ru_plural:"посетитель,посетителя,посетителей" }}`` — see core/plurals.py.

The three Russian forms are given comma-separated: one, few, many. In
English the first and last are looked up in the catalogue as a
singular/plural pair.
"""

from django import template

from core.plurals import ru_plural as _ru_plural

register = template.Library()


@register.filter
def ru_plural(number, forms):
    one, few, many = [form.strip() for form in str(forms).split(",")]
    try:
        number = int(number)
    except (TypeError, ValueError):
        number = 0
    return _ru_plural(number, one, few, many)
