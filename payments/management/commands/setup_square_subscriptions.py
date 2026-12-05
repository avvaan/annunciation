"""Create the Square subscription plan used for recurring donations.

Run once after filling in the Square keys in deploy/.env.prod:

    python manage.py setup_square_subscriptions

It creates one subscription plan with three variations (weekly / monthly /
yearly) and prints the three plan-variation IDs. Put those into the
environment as SQUARE_PLAN_VARIATION_WEEKLY / _MONTHLY / _ANNUAL.

Each variation carries a $1 placeholder price; the real amount the donor
chooses is sent as a per-subscription ``price_override_money`` when the
subscription is created (payments/square.py). On THIS catalog object a phase
does take ``pricing`` — unlike a CreateSubscription request's phases, which
reject it. Keep the two apart.
"""
import uuid

import requests
from django.core.management.base import BaseCommand, CommandError

from payments import square
from payments.mail import site_settings


class Command(BaseCommand):
    help = "Create the Square subscription plan for recurring donations and print its variation IDs."

    def handle(self, *args, **options):
        from django.conf import settings

        if not square.is_configured():
            raise CommandError(
                "SQUARE_ACCESS_TOKEN and SQUARE_LOCATION_ID must be set in the environment first."
            )

        placeholder = {"type": "STATIC", "price_money": {"amount": 100, "currency": "USD"}}

        def variation(client_id, name, cadence):
            return {
                "type": "SUBSCRIPTION_PLAN_VARIATION",
                "id": client_id,
                "subscription_plan_variation_data": {
                    "name": name,
                    "phases": [{"cadence": cadence, "ordinal": 0, "pricing": placeholder}],
                },
            }

        parish = site_settings().parish_name_short or site_settings().parish_name
        body = {
            "idempotency_key": str(uuid.uuid4()),
            "object": {
                "type": "SUBSCRIPTION_PLAN",
                "id": "#plan",
                "subscription_plan_data": {
                    "name": f"{parish} — пожертвование",
                    "subscription_plan_variations": [
                        variation("#weekly", "Еженедельное пожертвование", "WEEKLY"),
                        variation("#monthly", "Ежемесячное пожертвование", "MONTHLY"),
                        variation("#annual", "Ежегодное пожертвование", "ANNUAL"),
                    ],
                },
            },
        }

        self.stdout.write(f"Creating subscription plan in Square ({settings.SQUARE_ENVIRONMENT})…")
        try:
            resp = requests.post(
                f"{square.base_url()}/v2/catalog/object",
                headers=square.headers(), json=body, timeout=30,
            )
        except requests.RequestException as exc:
            raise CommandError(f"Could not reach Square: {exc}")

        if resp.status_code not in (200, 201):
            raise CommandError(f"Square rejected the request: {square.error_detail(resp, resp.text)}")

        data = resp.json()
        mappings = {m["client_object_id"]: m["object_id"] for m in data.get("id_mappings", [])}
        weekly = mappings.get("#weekly", "")
        monthly = mappings.get("#monthly", "")
        annual = mappings.get("#annual", "")

        if not (weekly and monthly and annual):
            raise CommandError(
                "Plan was created but variation IDs could not be read from the response:\n"
                f"{data}"
            )

        self.stdout.write(self.style.SUCCESS("\nSubscription plan created. Add these to deploy/.env.prod:\n"))
        self.stdout.write(f"SQUARE_PLAN_VARIATION_WEEKLY={weekly}")
        self.stdout.write(f"SQUARE_PLAN_VARIATION_MONTHLY={monthly}")
        self.stdout.write(f"SQUARE_PLAN_VARIATION_ANNUAL={annual}")
        self.stdout.write("\nThen restart the site. Recurring donation options will appear automatically.")
