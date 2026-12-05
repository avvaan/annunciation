"""A donor can stop their own recurring gift, from a link in their e-mail.

A recurring donation is a Square subscription, and without this module the
only way to end one is for somebody in the office to find it in the Square
dashboard — so a donor who wants to stop has to write and ask, which is a
worse thing to make a person do than any amount of code.

**The link is the whole of the authentication.** There is no account behind a
donation, so the donor is identified by holding a signed token that names both
the ``DonationRecord`` and its Square subscription id. It cannot be guessed or
edited into somebody else's gift, and it does not expire — a donor may come
back to the e-mail a year later, and that is exactly when they will want it.

**Opening the link changes nothing.** Mail scanners and link previewers fetch
every URL in a message; a GET that cancelled would end gifts nobody meant to
end. The page asks, and only the button (a POST) cancels.
"""
import logging
from datetime import date

import requests
from django.conf import settings
from django.core import signing
from django.urls import reverse
from django.utils import timezone, translation
from django.utils.translation import gettext as _

from . import square
from .mail import absolute_url, notify_office, send_mail_logged, site_settings
from .models import KIND_RECURRING, DonationRecord

logger = logging.getLogger(__name__)

SALT = "payments.donation-cancel"

FREQUENCY_RU = {"weekly": "каждую неделю", "monthly": "каждый месяц", "annual": "каждый год"}
FREQUENCY_EN = {"weekly": "every week", "monthly": "every month", "annual": "every year"}


# ── The token ───────────────────────────────────────────────────────────────
def make_token(record):
    return signing.dumps({"r": record.pk, "s": record.square_subscription_id}, salt=SALT)


def record_for_token(token):
    """The recurring ``DonationRecord`` a token names, or None.

    The subscription id travels inside the signature and must still match the
    row, so a token cannot be pointed at another gift by editing the pk.
    """
    try:
        data = signing.loads(token, salt=SALT)
    except signing.BadSignature:
        return None
    if not isinstance(data, dict):
        return None
    return DonationRecord.objects.filter(
        pk=data.get("r"),
        kind=KIND_RECURRING,
        square_subscription_id=data.get("s") or "#",
    ).first()


def cancel_url(record, request=None):
    """The absolute link. Always the unprefixed (Russian) path: the page
    carries the language switch, and the e-mail is written in both languages."""
    with translation.override("ru"):
        path = reverse("payments:donation_cancel", args=[make_token(record)])
    return absolute_url(path, request)


# ── Square ──────────────────────────────────────────────────────────────────
def _already_cancelled_in_square(subscription_id):
    """True when Square says this subscription is already over — somebody
    cancelled it in the dashboard, or the card failed until Square gave up."""
    try:
        resp = square.get_subscription(subscription_id)
    except requests.RequestException:
        return False, None
    if resp.status_code != 200:
        return False, None
    sub = resp.json().get("subscription") or {}
    over = sub.get("status") in ("CANCELED", "DEACTIVATED") or bool(sub.get("canceled_date"))
    return over, sub.get("canceled_date")


def cancel_subscription(record):
    """Ends the gift in Square and records it. Returns ``(ok, error)``.

    Square stops at the end of the period already paid for, so the date it
    answers with is kept and shown: "the last gift was on the 1st" is what a
    donor needs to know, not merely "cancelled".
    """
    if record.cancelled_at:
        return True, ""
    if not settings.SQUARE_ACCESS_TOKEN:
        return False, _("Онлайн-пожертвования не настроены.")

    sub_id = record.square_subscription_id
    try:
        resp = square.cancel_subscription(sub_id)
    except requests.RequestException:
        return False, _("Не удалось связаться с платёжной системой.")

    if resp.status_code in (200, 201):
        sub = resp.json().get("subscription") or {}
        _mark_cancelled(record, sub.get("canceled_date"))
        return True, ""

    # Cancelling one that is already cancelled is an error to Square and a
    # success to the donor — look before reporting a failure.
    over, canceled_date = _already_cancelled_in_square(sub_id)
    if over:
        _mark_cancelled(record, canceled_date)
        return True, ""

    detail = square.error_detail(resp, "")
    logger.warning("Square refused to cancel subscription %s: %s", sub_id, detail)
    return False, detail or _("Платёжная система отказала в отмене.")


def _mark_cancelled(record, canceled_date):
    record.cancelled_at = timezone.now()
    if canceled_date:
        try:
            record.cancel_effective = date.fromisoformat(canceled_date)
        except ValueError:
            pass
    record.save(update_fields=["cancelled_at", "cancel_effective"])


# ── The two e-mails ─────────────────────────────────────────────────────────
def send_cancel_link(record, request=None):
    """The donor's confirmation, with the link to stop the gift. Written in
    both languages, Russian first: the donation page does not know which the
    donor reads."""
    if not record.email:
        return False
    url = cancel_url(record, request)
    amount = f"${record.amount:,.2f}"
    with translation.override("ru"):
        name_ru = site_settings().parish_name
    with translation.override("en"):
        name_en = site_settings().parish_name
    site = (getattr(settings, "SITE_URL", "") or "").split("://")[-1]
    message = (
        f"Благодарим вас за регулярное пожертвование — {name_ru}.\n\n"
        f"Сумма: {amount}, {FREQUENCY_RU.get(record.frequency, record.frequency)}.\n"
        "Square списывает её с карты автоматически и каждый раз присылает квитанцию.\n\n"
        "Чтобы в любой момент прекратить пожертвование, откройте ссылку и подтвердите:\n"
        f"{url}\n\n"
        "Сохраните это письмо — ссылка предназначена только вам.\n\n"
        "— — —\n\n"
        f"Thank you for your recurring gift — {name_en}.\n\n"
        f"Amount: {amount}, {FREQUENCY_EN.get(record.frequency, record.frequency)}.\n"
        "Square charges your card automatically and e-mails a receipt each time.\n\n"
        "To stop this donation at any time, open this link and confirm:\n"
        f"{url}\n\n"
        "Please keep this e-mail — the link is yours alone.\n\n"
        f"{name_ru}" + (f" · {site}" if site else "") + "\n"
    )
    return send_mail_logged(
        subject="Ваше регулярное пожертвование · Your recurring gift — как его остановить / how to stop it",
        message=message,
        recipient_list=[record.email],
    )


def notify_office_cancelled(record, by_donor=True):
    who = "Жертвователь сам остановил" if by_donor else "Офис остановил"
    until = (
        f"Последний платёж покрывает период до {record.cancel_effective:%d.%m.%Y}.\n"
        if record.cancel_effective else ""
    )
    return notify_office(
        subject=f"Регулярное пожертвование остановлено: ${record.amount:,.2f} "
                f"{FREQUENCY_RU.get(record.frequency, record.frequency)}",
        message=(
            f"{who} регулярное пожертвование.\n\n"
            f"E-mail: {record.email or '—'}\n"
            f"Сумма: ${record.amount:,.2f} ({FREQUENCY_RU.get(record.frequency, record.frequency)})\n"
            f"Начато: {timezone.localtime(record.created_at):%d.%m.%Y}\n"
            f"Подписка в Square: {record.square_subscription_id}\n"
            f"{until}"
        ),
    )
