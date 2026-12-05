"""Square REST helpers — the one place the site talks to Square.

Used by the donations (one-time charges, recurring subscriptions, cancelling
them), the ``setup_square_subscriptions`` command and the shop's checkout.
Card data never touches our server: the browser (Square Web Payments SDK)
turns the card, Apple Pay or Google Pay into a single-use token
(``source_id``), and only the token comes here.

Every call is plain ``requests`` with a timeout; a ``requests.RequestException``
is left to the caller, which knows whether the card may already have reached
Square. Tests patch ``payments.square.requests``.
"""
import uuid

import requests
from django.conf import settings
from django.utils.translation import gettext as _

TIMEOUT = 20


def is_configured():
    """The server side: enough to charge a card."""
    return bool(settings.SQUARE_ACCESS_TOKEN and settings.SQUARE_LOCATION_ID)


def card_form_enabled():
    """The page side: enough to show the card form (needs the app id too)."""
    return bool(settings.SQUARE_APPLICATION_ID and is_configured())


def plan_variations():
    """Map frequency → Square subscription plan-variation id (blank if unset)."""
    return {
        "weekly": settings.SQUARE_PLAN_VARIATION_WEEKLY,
        "monthly": settings.SQUARE_PLAN_VARIATION_MONTHLY,
        "annual": settings.SQUARE_PLAN_VARIATION_ANNUAL,
    }


def sdk_url():
    if settings.SQUARE_ENVIRONMENT == "sandbox":
        return "https://sandbox.web.squarecdn.com/v1/square.js"
    return "https://web.squarecdn.com/v1/square.js"


def page_context():
    """What a page with a Square card form needs. Any page may use it — the
    commemorations page included::

        from payments.square import page_context
        context.update(page_context())
    """
    from .purposes import min_amount, min_amount_message

    return {
        "square_enabled": card_form_enabled(),
        "square_app_id": settings.SQUARE_APPLICATION_ID,
        "square_location_id": settings.SQUARE_LOCATION_ID,
        "square_environment": settings.SQUARE_ENVIRONMENT,
        "square_sdk_url": sdk_url(),
        "donation_min_amount": min_amount(),
        "donation_min_amount_message": min_amount_message(),
    }


def base_url():
    return (
        "https://connect.squareupsandbox.com"
        if settings.SQUARE_ENVIRONMENT == "sandbox"
        else "https://connect.squareup.com"
    )


def headers():
    return {
        "Authorization": f"Bearer {settings.SQUARE_ACCESS_TOKEN}",
        "Content-Type": "application/json",
    }


def error_detail(resp, fallback):
    """Square's own message for a refused call, or ``fallback``."""
    try:
        return resp.json().get("errors", [{}])[0].get("detail", fallback) or fallback
    except (ValueError, IndexError, AttributeError):
        return fallback


def charge_once(source_id, amount_cents, note=""):
    """One-time payment. Returns (ok, error_message, payment_id)."""
    resp = requests.post(
        f"{base_url()}/v2/payments",
        headers=headers(),
        json={
            "source_id": source_id,
            "idempotency_key": str(uuid.uuid4()),
            "amount_money": {"amount": amount_cents, "currency": "USD"},
            "location_id": settings.SQUARE_LOCATION_ID,
            "note": note[:500],
        },
        timeout=TIMEOUT,
    )
    if resp.status_code in (200, 201):
        payment_id = (resp.json().get("payment") or {}).get("id", "")
        return True, "", payment_id
    return False, error_detail(resp, _("Платёж отклонён.")), ""


def subscribe(source_id, amount_cents, plan_variation_id, email):
    """Recurring donation via Square Subscriptions: create a customer, store
    the card on file, then start a subscription whose price overrides the
    plan's. Returns (ok, error_message, subscription_id, customer_id)."""
    # 1. Customer
    resp = requests.post(
        f"{base_url()}/v2/customers",
        headers=headers(),
        json={"idempotency_key": str(uuid.uuid4()), "email_address": email},
        timeout=TIMEOUT,
    )
    if resp.status_code not in (200, 201):
        return False, error_detail(resp, _("Не удалось начать регулярное пожертвование.")), "", ""
    customer_id = (resp.json().get("customer") or {}).get("id", "")

    # 2. Card on file (converts the single-use token into a saved card)
    resp = requests.post(
        f"{base_url()}/v2/cards",
        headers=headers(),
        json={
            "idempotency_key": str(uuid.uuid4()),
            "source_id": source_id,
            "card": {"customer_id": customer_id},
        },
        timeout=TIMEOUT,
    )
    if resp.status_code not in (200, 201):
        return (False, error_detail(resp, _("Не удалось сохранить карту для регулярного пожертвования.")),
                "", customer_id)
    card_id = (resp.json().get("card") or {}).get("id", "")

    # 3. Subscription — override the plan price with the donor's chosen amount
    resp = requests.post(
        f"{base_url()}/v2/subscriptions",
        headers=headers(),
        json={
            "idempotency_key": str(uuid.uuid4()),
            "location_id": settings.SQUARE_LOCATION_ID,
            "plan_variation_id": plan_variation_id,
            "customer_id": customer_id,
            "card_id": card_id,
            # The donor's chosen amount overrides the plan variation's $1
            # placeholder. It must be `price_override_money` on the request
            # itself: a subscription `phases[]` entry carries only uid /
            # ordinal / order_template_id / plan_phase_uid, and `pricing`
            # there is rejected as an unrecognized field. (`pricing` IS the
            # right field on the *catalog* plan phase — see
            # setup_square_subscriptions.py — which is what made the mix-up
            # easy at St Nina, where every recurring gift failed for weeks.)
            # Overriding this way needs the plan's pricing to be STATIC,
            # which it is.
            "price_override_money": {"amount": amount_cents, "currency": "USD"},
        },
        timeout=TIMEOUT,
    )
    if resp.status_code not in (200, 201):
        return (False, error_detail(resp, _("Не удалось оформить регулярное пожертвование.")),
                "", customer_id)
    subscription_id = (resp.json().get("subscription") or {}).get("id", "")
    return True, "", subscription_id, customer_id


def cancel_subscription(subscription_id):
    """POST /v2/subscriptions/{id}/cancel. Returns the response."""
    return requests.post(
        f"{base_url()}/v2/subscriptions/{subscription_id}/cancel",
        headers=headers(), json={}, timeout=TIMEOUT,
    )


def get_subscription(subscription_id):
    """GET /v2/subscriptions/{id}. Returns the response."""
    return requests.get(
        f"{base_url()}/v2/subscriptions/{subscription_id}",
        headers=headers(), timeout=TIMEOUT,
    )
