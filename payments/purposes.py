"""What a gift through /donate/pay/ is for and what it may cost.

Four purposes, with St Nina's keys (the commemorations page sends them):

* ``general`` — a gift to the parish, one-time or recurring; any amount of at
  least ``DONATION_MIN_AMOUNT``;
* ``commemoration`` — an offering with a commemoration note; an amount the
  donor chooses, at least the minimum; one-time;
* ``prosphora`` and ``sorocoust_40`` — fixed prices; one-time.

The three offering purposes belong to the commemorations area. Their prices
are rows of ``commemorations.Offering`` in the admin, and the contract is
``commemorations/offerings.py``. The pay view calls ``check_offering`` before
Square (price and names) and ``record_offering`` after it (the note, the
offering row and the office letter). This module only does what applies to
every purpose: a readable amount, a ceiling, and the minimum for amounts the
donor chooses. The fixed prices skip the minimum, since a prosphora may well
cost less than ``DONATION_MIN_AMOUNT``; ``check_offering`` holds them to
their exact price instead.
"""
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from django.conf import settings
from django.utils import translation
from django.utils.translation import gettext as _

from .models import (
    PURPOSE_CHOICES,
    PURPOSE_COMMEMORATION,
    PURPOSE_GENERAL,
    PURPOSE_PROSPHORA,
    PURPOSE_SOROCOUST,
)

PURPOSES = tuple(key for key, _label in PURPOSE_CHOICES)
OFFERING_PURPOSES = (PURPOSE_COMMEMORATION, PURPOSE_PROSPHORA, PURPOSE_SOROCOUST)
# The same pair as commemorations.offerings.FIXED_PRICE_PURPOSES (a test
# keeps the two in step).
FIXED_PRICE_PURPOSES = (PURPOSE_PROSPHORA, PURPOSE_SOROCOUST)
# Recurring gifts are general gifts only: an offering for names is made once.
ONE_TIME_ONLY = OFFERING_PURPOSES

# Nobody gives this much through a web form; it keeps nonsense out of the
# ten-digit amount column.
MAX_AMOUNT = Decimal("100000")
CENT = Decimal("0.01")


class PurposeError(Exception):
    """A payload problem the donor can fix — answered with HTTP 400."""


def min_amount():
    """The smallest gift in whole dollars; never below $1."""
    return max(int(getattr(settings, "DONATION_MIN_AMOUNT", 5) or 0), 1)


def min_amount_message():
    return _("Пожалуйста, укажите сумму не менее $%(min)s.") % {"min": min_amount()}


def parse_amount(raw):
    """A positive Decimal rounded to cents, or None for anything else
    (``"NaN"``, ``"Infinity"``, negatives, words, booleans)."""
    if raw is None or isinstance(raw, bool):
        return None
    try:
        value = Decimal(str(raw).strip())
    except (InvalidOperation, ValueError):
        return None
    if not value.is_finite() or value <= 0:
        return None
    return value.quantize(CENT, rounding=ROUND_HALF_UP)


def check_amount(purpose, amount):
    """Raise PurposeError unless ``amount`` may go on to the purpose's own
    check (``check_offering``) or, for a general gift, to Square."""
    if amount is None:
        raise PurposeError(min_amount_message())
    if amount > MAX_AMOUNT:
        raise PurposeError(_("Слишком большая сумма для онлайн-пожертвования."))
    if purpose in FIXED_PRICE_PURPOSES:
        return
    if amount < min_amount():
        raise PurposeError(min_amount_message())


def is_offering(purpose):
    return purpose in OFFERING_PURPOSES


def check_offering(request, data, purpose, amount_cents):
    """'' when the offering may be charged, else the message for the donor."""
    from commemorations import offerings

    return offerings.check_offering(request, data, purpose=purpose, amount_cents=amount_cents)


def record_offering(request, data, purpose, amount_cents, payment_id):
    """The commemoration note the paid offering belongs to (saved, with the
    office letter queued after commit)."""
    from commemorations import offerings

    return offerings.record_offering(request, data, purpose=purpose,
                                     amount_cents=amount_cents, payment_id=payment_id)


def label(purpose):
    return dict(PURPOSE_CHOICES).get(purpose, purpose)


def square_note(purpose):
    """The note Square shows the office for a payment — in Russian, the
    office's language, whatever the donor's page was."""
    from .mail import site_settings

    with translation.override("ru"):
        return f"{label(purpose)} — {site_settings().parish_name}"


__all__ = [
    "FIXED_PRICE_PURPOSES", "OFFERING_PURPOSES", "PURPOSES", "PURPOSE_GENERAL", "PurposeError",
    "check_amount", "check_offering", "is_offering", "min_amount", "min_amount_message",
    "parse_amount", "record_offering",
]
