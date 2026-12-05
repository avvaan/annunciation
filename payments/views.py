import json
import logging
import time

import requests
from django.conf import settings
from django.http import Http404, HttpResponse, JsonResponse
from django.shortcuts import redirect, render
from django.utils.translation import gettext as _
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import ensure_csrf_cookie

from . import attempts, cancel, purposes, square
from .forms import PledgeForm
from .mail import notify_office
from .models import (
    FREQUENCY_CHOICES,
    KIND_ONE_TIME,
    KIND_RECURRING,
    PURPOSE_GENERAL,
    DonationRecord,
    PaymentSettings,
    PledgeSubmission,
)

logger = logging.getLogger(__name__)


# ── The online card form ─────────────────────────────────────────────────────
@ensure_csrf_cookie
def donate_online(request):
    """The card form — one-time and recurring gifts, Apple Pay, Google Pay.

    It exists only while Square is configured (the SQUARE_* environment
    variables); otherwise the parish's own donation page is where giving is,
    and this address leads there.
    """
    if not square.card_form_enabled():
        return redirect("core:donation")
    config = PaymentSettings.get_solo()
    minimum = purposes.min_amount()
    recurring = {freq: bool(pid) for freq, pid in square.plan_variations().items()}
    # No preset chip below the minimum — it could only be refused.
    chips = [amount for amount in config.preset_amount_list if amount >= minimum]
    return render(request, "payments/donate_online.html", {
        **square.page_context(),
        "amount_chips": chips,
        "default_amount": chips[len(chips) // 2] if chips else minimum,
        "square_recurring": recurring,
        "square_recurring_enabled": any(recurring.values()),
        "frequencies": [(key, label) for key, label in FREQUENCY_CHOICES if recurring.get(key)],
        "pledges_open": config.pledges_open,
    })


def _refuse(message, status=400):
    return JsonResponse({"success": False, "error": message}, status=status)


def square_payment(request):
    """Process a donation through Square — one-time or recurring.

    The browser (Square Web Payments SDK) sends a single-use payment token
    (``source_id``), a dollar ``amount``, a ``frequency`` (one-time / weekly /
    monthly / annual), a ``purpose`` and, for recurring gifts, an ``email``.
    Card data never touches our server — only the token. The purposes are
    described in ``payments/purposes.py``; the three offerings with a
    commemoration note (``commemoration``, ``prosphora``, ``sorocoust_40``)
    follow the contract in ``commemorations/offerings.py``: checked before
    Square, recorded after it.

    Two guards against card testing sit in front of Square: an amount the
    donor chooses must be at least ``DONATION_MIN_AMOUNT`` (the fixed-price
    offerings keep their prices), and one address may try a card at most
    ``PAYMENT_ATTEMPTS_PER_HOUR`` times an hour, accepted or declined — see
    ``payments/attempts.py``. Requests refused by validation never use up an
    attempt.
    """
    if request.method != "POST":
        return _refuse(_("Метод не поддерживается."), 405)

    if not square.is_configured():
        return _refuse(_("Онлайн-пожертвования картой пока не настроены."), 503)

    try:
        data = json.loads(request.body.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return _refuse(_("Неверный запрос."))
    if not isinstance(data, dict):
        return _refuse(_("Неверный запрос."))

    source_id = str(data.get("source_id") or "").strip()
    frequency = str(data.get("frequency") or KIND_ONE_TIME).strip()
    email = str(data.get("email") or "").strip()
    purpose = str(data.get("purpose") or PURPOSE_GENERAL).strip()
    if purpose not in purposes.PURPOSES:
        purpose = PURPOSE_GENERAL
    data["purpose"] = purpose
    amount = purposes.parse_amount(data.get("amount"))

    if not source_id:
        return _refuse(_("Нет платёжного токена."))
    try:
        purposes.check_amount(purpose, amount)
    except purposes.PurposeError as exc:
        return _refuse(str(exc))
    if frequency != KIND_ONE_TIME and purpose in purposes.ONE_TIME_ONLY:
        return _refuse(_("Пожертвования за поминовение — только разовые."))

    amount_cents = int(amount * 100)

    if frequency == KIND_ONE_TIME:
        if purposes.is_offering(purpose):
            # Price and names, before any money moves (no attempt used up).
            error = purposes.check_offering(request, data, purpose, amount_cents)
            if error:
                return _refuse(error)
        return _one_time(request, source_id, amount, amount_cents, purpose, data)

    plan_variation_id = square.plan_variations().get(frequency)
    if not plan_variation_id:
        return _refuse(_("Такой вариант регулярного пожертвования недоступен."))
    if "@" not in email or len(email) > 254:
        return _refuse(_("Для регулярного пожертвования укажите e-mail."))
    return _recurring(request, source_id, amount, amount_cents, frequency,
                      plan_variation_id, email)


def _one_time(request, source_id, amount, amount_cents, purpose, data):
    attempt = attempts.reserve(request, kind=KIND_ONE_TIME, purpose=purpose, amount=amount)
    if attempt is None:
        return attempts.too_many_response()
    try:
        ok, err, payment_id = square.charge_once(
            source_id, amount_cents, note=purposes.square_note(purpose))
    except requests.RequestException as exc:
        # Still an attempt: the card may well have reached Square.
        attempts.finish(attempt, False, f"Could not reach Square: {type(exc).__name__}")
        return _refuse(_("Не удалось связаться с платёжной системой. Попробуйте ещё раз."), 502)
    attempts.finish(attempt, ok, err)
    if not ok:
        return _refuse(err)

    record = DonationRecord(
        kind=KIND_ONE_TIME, purpose=purpose, amount=amount, square_payment_id=payment_id,
    )
    if purposes.is_offering(purpose):
        # The money is taken: a failure to save the names must not turn the
        # donor's success into an error page (they would pay again). Log it
        # loudly; the office still has the payment and its note in Square.
        try:
            note = purposes.record_offering(request, data, purpose, amount_cents, payment_id)
        except Exception:
            logger.exception("donate/pay: payment %s accepted but its %s note failed to save",
                             payment_id, purpose)
            note = None
        if note is not None and getattr(note, "pk", None):
            record.linked_object = note
    record.save()
    return JsonResponse({"success": True})


def _recurring(request, source_id, amount, amount_cents, frequency, plan_variation_id, email):
    attempt = attempts.reserve(request, kind=KIND_RECURRING, purpose=PURPOSE_GENERAL,
                               amount=amount, frequency=frequency)
    if attempt is None:
        return attempts.too_many_response()
    try:
        ok, err, sub_id, cust_id = square.subscribe(
            source_id, amount_cents, plan_variation_id, email)
    except requests.RequestException as exc:
        attempts.finish(attempt, False, f"Could not reach Square: {type(exc).__name__}")
        return _refuse(_("Не удалось связаться с платёжной системой. Попробуйте ещё раз."), 502)
    attempts.finish(attempt, ok, err)
    if not ok:
        return _refuse(err)
    record = DonationRecord.objects.create(
        kind=KIND_RECURRING, purpose=PURPOSE_GENERAL, amount=amount, frequency=frequency,
        email=email, square_subscription_id=sub_id, square_customer_id=cust_id,
    )
    # The confirmation carries the donor's own link to stop the gift.
    # send_mail_logged never raises, so a mail failure cannot turn a gift
    # Square has already accepted into an error on the page.
    cancel.send_cancel_link(record, request)
    return JsonResponse({"success": True})


# ── Stopping a recurring gift ────────────────────────────────────────────────
@never_cache
def donation_cancel_view(request, token):
    """A donor stops their own recurring gift. The GET only asks — mail
    scanners open every link in a message — and the POST cancels."""
    record = cancel.record_for_token(token)
    if record is None:
        return render(request, "payments/donation_cancel.html", {"invalid": True}, status=404)

    error = ""
    just_cancelled = False
    if request.method == "POST" and not record.cancelled_at:
        ok, error = cancel.cancel_subscription(record)
        if ok:
            just_cancelled = True
            cancel.notify_office_cancelled(record)
    return render(request, "payments/donation_cancel.html", {
        "record": record,
        "error": error,
        "just_cancelled": just_cancelled,
    })


# ── Apple Pay ────────────────────────────────────────────────────────────────
def apple_pay_domain_association(request):
    """Apple's domain-verification file for Apple Pay, served as Square gave
    it. Square tells Apple to fetch it when the domain is registered in the
    Developer Dashboard; until the file exists this is a plain 404 and the
    Apple Pay button simply never appears."""
    try:
        with open(settings.APPLE_PAY_DOMAIN_ASSOCIATION_FILE, "rb") as fh:
            content = fh.read()
    except (OSError, TypeError):
        raise Http404("No Apple Pay domain association file.")
    return HttpResponse(content, content_type="text/plain")


# ── Pledges ──────────────────────────────────────────────────────────────────
PLEDGE_THANKS_KEY = "pledge_thanks"
# Long enough to reload the page or come back to it after a phone call, short
# enough that the next person at a shared computer is not shown somebody
# else's pledge.
PLEDGE_THANKS_SECONDS = 60 * 60


def pledge(request):
    config = PaymentSettings.get_solo()
    year = PledgeSubmission._meta.get_field("year").default()
    if not config.pledges_open:
        return render(request, "payments/pledge.html", {"closed": True, "year": year})

    if request.method == "POST":
        form = PledgeForm(request.POST)
        if form.is_valid():
            submission = form.save()
            _notify_pledge(submission)
            # The thank-you page shows the pledge back to the person who made
            # it. Which pledge is kept in THEIR session, never in the URL — a
            # link with an id in it can be passed on, and the amount is
            # nobody else's business.
            request.session[PLEDGE_THANKS_KEY] = {"id": submission.pk, "at": int(time.time())}
            return redirect("payments:pledge_thanks")
    else:
        form = PledgeForm()
    return render(request, "payments/pledge.html", {"form": form, "year": year})


def _notify_pledge(submission):
    freq = dict(PledgeSubmission.FREQUENCY_CHOICES).get(submission.frequency, submission.frequency)
    method = dict(PledgeSubmission.METHOD_CHOICES).get(submission.method, submission.method)
    from django.utils import translation

    with translation.override("ru"):
        notify_office(
            subject=(f"Новое обещание: {submission.first_name} {submission.last_name} — "
                     f"${submission.amount} ({str(freq).lower()}), {submission.year}"),
            message=(
                f"Имя: {submission.first_name} {submission.last_name}\n"
                f"E-mail: {submission.email}\n"
                f"Телефон: {submission.phone or '—'}\n"
                f"Обещание на {submission.year} год: ${submission.amount}, {str(freq).lower()}\n"
                f"Всего за год: ${submission.annual_total}\n"
                f"Способ: {method}\n"
                f"С какого числа: {submission.start_date or 'не указано'}\n"
                f"Примечание: {submission.notes or '—'}\n"
            ),
        )


@never_cache
def pledge_thanks(request):
    """After a pledge is sent: thanks, what was pledged, and what happens next.

    Reached by the redirect from ``pledge``. Opened any other way — or after
    the hour — it still thanks the visitor, only without the details.
    """
    pledge_obj = None
    kept = request.session.get(PLEDGE_THANKS_KEY)
    if isinstance(kept, dict) and time.time() - kept.get("at", 0) < PLEDGE_THANKS_SECONDS:
        pledge_obj = PledgeSubmission.objects.filter(pk=kept.get("id")).first()
    return render(request, "payments/pledge_thanks.html", {
        "pledge": pledge_obj,
        "square_enabled": square.card_form_enabled(),
    })
