"""The attempt limit on card payments — the guard against card testing.

A card-testing run sends a stream of tiny "donations", each from a different
stolen card, to find out which numbers still work. (St Nina's Square account
took exactly such a burst of $1 gifts.) The minimum gift
(``DONATION_MIN_AMOUNT``) makes each try costlier; this module makes the
stream short: one address may hand a card to Square at most
``PAYMENT_ATTEMPTS_PER_HOUR`` times in any rolling hour, **accepted, declined
or unreachable alike**. The next try inside that hour is refused (HTTP 429)
before Square is called.

The count lives in the database (``payments.PaymentAttempt``), not the cache:
the cache here is per worker process, so a limit kept there would be one per
worker and would reset on every restart.

Whose address is counted is ``payments.client_ip.client_key()`` — see that
module for why ``X-Forwarded-For`` is never trusted and how the Cloudflare
tunnel's ``CF-Connecting-IP`` is.

Usage in a view, right before Square is called::

    attempt = attempts.reserve(request, kind=..., purpose=..., amount=...)
    if attempt is None:
        return attempts.too_many_response()
    ok, err, ... = <call Square>
    attempts.finish(attempt, ok, err)
"""
import logging
from datetime import timedelta
from decimal import Decimal

from django.conf import settings
from django.http import JsonResponse
from django.utils.translation import gettext as _

from .client_ip import client_key
from .models import PaymentAttempt

logger = logging.getLogger(__name__)

WINDOW = timedelta(hours=1)


def limit():
    return settings.PAYMENT_ATTEMPTS_PER_HOUR


def reserve(request, *, kind, purpose="", amount, frequency=""):
    """Claim one attempt for this address, or return None if the hour's
    allowance is used up.

    The row is written *first* and the count taken after, against rows up to
    and including this one. Two requests racing in from the same address
    therefore cannot both slip under the limit by counting before either has
    written; at worst both are refused, which is the safe way to be wrong.
    A refused request removes its own row, so being refused does not extend
    the wait.
    """
    key, ip = client_key(request)
    attempt = PaymentAttempt.objects.create(
        client_key=key,
        ip=ip,
        kind=kind,
        purpose=purpose or "",
        frequency=frequency or "",
        amount=Decimal(amount).quantize(Decimal("0.01")),
    )
    since = attempt.created_at - WINDOW
    used = PaymentAttempt.objects.filter(
        client_key=key, created_at__gt=since, pk__lte=attempt.pk,
    ).count()
    if used > limit():
        attempt.delete()
        logger.warning("card payment: attempt limit reached for %s (%s in the last hour)",
                       key, used - 1)
        return None
    return attempt


def finish(attempt, ok, error=""):
    """Write down how Square answered."""
    if attempt is None:
        return
    attempt.succeeded = bool(ok)
    attempt.error = (error or "")[:300]
    attempt.save(update_fields=["succeeded", "error"])


def too_many_message():
    return _(
        "С этой сети сделано слишком много попыток оплаты. Пожалуйста, "
        "попробуйте снова примерно через час или пожертвуйте лично в храме."
    )


def too_many_response():
    # Same shape as every other refusal, so the page shows it the same way.
    return JsonResponse({"success": False, "error": too_many_message()}, status=429)
