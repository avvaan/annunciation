"""Russian plural forms for counts shown in the admin.

Russian has three forms where English has two: 1 записка, 3 записки,
5 записок — and 21 is "one" again, 11–14 are "many". The source strings of
this site are Russian and there is no Russian catalogue, so plain `ngettext`
would fall back to the English rule (n == 1 → the first form, everything
else → the second) and print "3 записок" and "21 записок".

`ru_plural` picks the Russian form itself while Russian is active, and for
any other language hands the first and last forms to `ngettext`, so the
English catalogue translates them as an ordinary singular/plural pair:

    msgid "записка ждёт печати"
    msgid_plural "записок ждут печати"
    msgstr[0] "note waiting to be printed"
    msgstr[1] "notes waiting to be printed"

The middle ("few") form never needs a translation.
"""

from django.utils.translation import get_language, ngettext


def russian_form(number):
    """0 for one (1, 21, 101), 1 for few (2–4, 22–24), 2 for many (0, 5–20, 25…)."""
    n = abs(int(number)) % 100
    if 11 <= n <= 14:
        return 2
    if n % 10 == 1:
        return 0
    if 2 <= n % 10 <= 4:
        return 1
    return 2


def ru_plural(number, one, few, many):
    language = (get_language() or "ru").lower()
    if language.startswith("ru"):
        return (one, few, many)[russian_form(number)]
    return ngettext(one, many, number)
