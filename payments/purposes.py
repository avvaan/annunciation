"""What a gift through /donate/pay/ is for, what it may cost, and what record
it brings with it.

Four purposes, with St Nina's keys (the commemorations page sends them):

* ``general`` — a gift to the parish, one-time or recurring; any amount of at
  least ``DONATION_MIN_AMOUNT``;
* ``commemoration`` — an offering with commemoration names; an amount the
  donor chooses, at least the minimum; one-time;
* ``prosphora`` — fixed price: ``PaymentSettings.prosphora_price`` × 1 … ×
  ``prosphora_max_count``; one-time; carries commemoration names;
* ``sorocoust_40`` — fixed price ``PaymentSettings.sorocoust_price``;
  one-time; carries its own short lists of names (``sorocoust_*_names``).

A fixed-price purpose whose price is blank in the admin is simply not
available online (the endpoint refuses it, the page hides it).

**Records from another app.** A commemoration offering arrives with names,
and those names belong to the commemorations app (another area owns it). The
endpoint saves them only after Square has accepted the payment, through a
*purpose hook*::

    from payments.purposes import register_purpose_hook, PurposeError

    def my_hook(request, data):
        # validate the purpose-specific part of the JSON payload; raise
        # PurposeError("message for the donor") to refuse (HTTP 400, Square
        # is not called, no attempt is used up)
        ...
        def create():
            # runs only after Square accepted the payment; return the saved
            # object (it is linked to the DonationRecord) or None
            ...
        return create          # or None when there is nothing to save

    register_purpose_hook("commemoration", my_hook)   # e.g. in AppConfig.ready()

Until the commemorations app registers its own, the built-in hooks below
write St Nina's payload into ``commemorations.Commemoration`` (the model on
``main``): a liturgy note for ``commemoration``/``prosphora``, a Sorocoust
(40 liturgies) for ``sorocoust_40``, and tell the office.
"""
import logging
import re
from datetime import timedelta
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from django.apps import apps
from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.utils import timezone, translation
from django.utils.translation import gettext as _

from .models import (
    PURPOSE_CHOICES,
    PURPOSE_COMMEMORATION,
    PURPOSE_GENERAL,
    PURPOSE_PROSPHORA,
    PURPOSE_SOROCOUST,
    PaymentSettings,
)

logger = logging.getLogger(__name__)

PURPOSES = tuple(key for key, _label in PURPOSE_CHOICES)
FIXED_PRICE_PURPOSES = (PURPOSE_PROSPHORA, PURPOSE_SOROCOUST)
# Recurring gifts are general gifts only: an offering for names is made once.
ONE_TIME_ONLY = (PURPOSE_COMMEMORATION, PURPOSE_PROSPHORA, PURPOSE_SOROCOUST)

# Nobody gives this much through a web form; it keeps nonsense out of the
# ten-digit amount column.
MAX_AMOUNT = Decimal("100000")
CENT = Decimal("0.01")


class PurposeError(Exception):
    """A payload problem the donor can fix — answered with HTTP 400."""


# ── Amounts ──────────────────────────────────────────────────────────────────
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


def fixed_amounts(purpose, config=None):
    """The exact amounts a fixed-price purpose accepts ([] = not available
    online), or None for a purpose whose amount the donor chooses."""
    if purpose not in FIXED_PRICE_PURPOSES:
        return None
    config = config or PaymentSettings.get_solo()
    if purpose == PURPOSE_PROSPHORA:
        return config.prosphora_amounts()
    return config.sorocoust_amounts()


def offering_prices():
    """For a page that offers the fixed-price purposes (the commemorations
    page): ``{"prosphora": [Decimal, ...], "sorocoust_40": [Decimal]}``, with
    an empty list for one that is not priced."""
    config = PaymentSettings.get_solo()
    return {purpose: fixed_amounts(purpose, config) for purpose in FIXED_PRICE_PURPOSES}


def check_amount(purpose, amount):
    """Raise PurposeError unless ``amount`` is right for ``purpose``."""
    if amount is None:
        raise PurposeError(min_amount_message())
    if amount > MAX_AMOUNT:
        raise PurposeError(_("Слишком большая сумма для онлайн-пожертвования."))
    allowed = fixed_amounts(purpose)
    if allowed is None:
        if amount < min_amount():
            raise PurposeError(min_amount_message())
        return
    if not allowed:
        raise PurposeError(_("Это пожертвование сейчас нельзя сделать онлайн."))
    if amount not in allowed:
        prices = ", ".join(f"${price:,.2f}" for price in allowed)
        if purpose == PURPOSE_SOROCOUST:
            raise PurposeError(_("Пожертвование за сорокоуст — %(prices)s.") % {"prices": prices})
        raise PurposeError(_("Пожертвование за просфору — %(prices)s.") % {"prices": prices})


def label(purpose):
    return dict(PURPOSE_CHOICES).get(purpose, purpose)


def square_note(purpose):
    """The note Square shows the office for a payment — in Russian, the
    office's language, whatever the donor's page was."""
    from .mail import site_settings

    with translation.override("ru"):
        return f"{label(purpose)} — {site_settings().parish_name}"


# ── Hooks ────────────────────────────────────────────────────────────────────
_hooks = {}


def register_purpose_hook(purpose, hook):
    """Let another app own the record a purpose brings (see module doc)."""
    if purpose not in PURPOSES:
        raise ValueError(f"unknown purpose {purpose!r}")
    _hooks[purpose] = hook


def unregister_purpose_hook(purpose):
    _hooks.pop(purpose, None)


def prepare(purpose, request, data):
    """Validate the purpose's own part of the payload, before Square.

    Returns a ``create()`` callable to run after the charge succeeds, or None.
    Raises PurposeError for the donor.
    """
    hook = _hooks.get(purpose) or DEFAULT_HOOKS.get(purpose)
    if hook is None:
        return None
    return hook(request, data)


# ── The built-in hooks: St Nina's payload → commemorations.Commemoration ─────
MAX_NAMES_PER_LIST = 80     # the commemorations form's own caps
MAX_NAME_LENGTH = 80


def normalize_name_lines(value):
    """People list names with commas, semicolons or one per line. One per line."""
    pieces = re.split(r"[\n,;]+", str(value or ""))
    return "\n".join(piece.strip() for piece in pieces if piece.strip())


def _names(data, living_key, departed_key, limit=None):
    living = normalize_name_lines(data.get(living_key))
    departed = normalize_name_lines(data.get(departed_key))
    living_list = living.splitlines() if living else []
    departed_list = departed.splitlines() if departed else []
    if not living_list and not departed_list:
        raise PurposeError(_("Впишите хотя бы одно имя, прежде чем делать это пожертвование."))
    cap = limit if limit is not None else MAX_NAMES_PER_LIST
    if len(living_list) > cap or len(departed_list) > cap:
        if limit is not None:
            raise PurposeError(
                _("В каждом списке сорокоуста — не больше %(limit)d имён.") % {"limit": limit})
        raise PurposeError(
            _("Не больше %(limit)d имён в одном списке.") % {"limit": cap})
    if any(len(name) > MAX_NAME_LENGTH for name in living_list + departed_list):
        raise PurposeError(
            _("Каждое имя — короче %(limit)d знаков.") % {"limit": MAX_NAME_LENGTH})
    return living, departed


def _requester(data):
    email = str(data.get("requester_email") or data.get("email") or "").strip()
    if email:
        try:
            validate_email(email)
        except ValidationError:
            raise PurposeError(_("Проверьте адрес электронной почты."))
    return {
        "requester_name": str(data.get("requester_name") or "").strip()[:200],
        "email": email[:254],
        "phone": str(data.get("requester_phone") or "").strip()[:30],
    }


def _commemoration_model():
    try:
        return apps.get_model("commemorations", "Commemoration")
    except LookupError:
        raise PurposeError(_("Это пожертвование сейчас нельзя сделать онлайн."))


def next_sunday(today=None):
    today = today or timezone.localdate()
    return today + timedelta(days=(6 - today.weekday()) % 7)


def _notify_office(note, purpose):
    from .mail import notify_office

    lines = [
        f"Вид: {note.get_kind_display()}",
        f"Пожертвование онлайн: {label(purpose)}",
        f"Подал: {note.requester_name or '—'}",
        f"Связь: {note.email or '—'} {note.phone or ''}".strip(),
        "",
        f"О здравии ({len(note.living_list)}):",
        note.living_names or "—",
        "",
        f"О упокоении ({len(note.departed_list)}):",
        note.departed_names or "—",
    ]
    if note.notes:
        lines += ["", f"Примечание: {note.notes}"]
    with translation.override("ru"):
        notify_office(subject="Новая записка о поминовении (с пожертвованием онлайн)",
                      message="\n".join(lines))


def commemoration_hook(request, data):
    """``commemoration`` and ``prosphora``: link the names just submitted on
    the commemorations page, or save the names sent with the payment.

    ``commemoration_submission_id`` is honoured only for the note this very
    session submitted (``session["last_commemoration"]``, which the
    commemorations app sets) — an id typed into the payload cannot attach a
    donation to somebody else's names.
    """
    model = _commemoration_model()
    purpose = data.get("purpose")
    submission_id = data.get("commemoration_submission_id")
    if submission_id not in (None, ""):
        session = getattr(request, "session", None) or {}
        if str(session.get("last_commemoration", "")) == str(submission_id):
            existing = model.objects.filter(pk=session["last_commemoration"]).first()
            if existing is not None:
                return lambda: existing

    living, departed = _names(data, "living_names", "departed_names")
    fields = {
        **_requester(data),
        "living_names": living,
        "departed_names": departed,
        "notes": str(data.get("notes") or "").strip()[:2000],
    }

    def create():
        note = model.objects.create(kind=model.Kind.LITURGY, **fields)
        _notify_office(note, purpose)
        return note

    return create


def sorocoust_hook(request, data):
    """``sorocoust_40``: the Sorocoust's own lists (at most
    ``PaymentSettings.sorocoust_max_names`` names each), read from the next
    Sunday for 40 liturgies."""
    model = _commemoration_model()
    limit = PaymentSettings.get_solo().sorocoust_max_names or None
    living, departed = _names(data, "sorocoust_living_names", "sorocoust_departed_names",
                              limit=limit)
    fields = {**_requester(data), "living_names": living, "departed_names": departed}

    def create():
        note = model.objects.create(
            kind=model.Kind.SOROKOUST, first_service_date=next_sunday(), **fields)
        _notify_office(note, PURPOSE_SOROCOUST)
        return note

    return create


DEFAULT_HOOKS = {
    PURPOSE_COMMEMORATION: commemoration_hook,
    PURPOSE_PROSPHORA: commemoration_hook,
    PURPOSE_SOROCOUST: sorocoust_hook,
}

__all__ = [
    "FIXED_PRICE_PURPOSES", "PURPOSES", "PURPOSE_GENERAL", "PurposeError",
    "check_amount", "fixed_amounts", "min_amount", "min_amount_message",
    "offering_prices", "parse_amount", "prepare", "register_purpose_hook",
]
