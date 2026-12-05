"""Pledges as a small JSON API, for entering paper pledge cards.

A script (the parish assistant, a spreadsheet import) types the cards in —
this year's and past years', kept for the statistics — with no login session:

* ``GET  /payments/api/pledges/?year=2027`` — the pledges (all years when
  ``year`` is left out), newest year first, with each year's count and annual
  total
* ``POST /payments/api/pledges/`` — add one pledge (JSON or form fields)

Mounted outside ``i18n_patterns``. Auth: ``Authorization: Bearer <token>``,
checked against ``settings.PLEDGES_API_TOKEN_SHA256`` — its own token,
because these are names, addresses and amounts. Blank switches the API off.

POST fields: ``first_name``, ``last_name``, ``amount``, ``frequency``
(weekly/monthly/annually) are required. Optional: ``year`` (default: the
current campaign year), ``co_signers``, ``email``, ``phone``, ``address``,
``annual_total`` (default amount × 52/12/1; a written total that differs from
that is kept, with a warning), ``method`` (check/card/zelle/paypal/cash/
online/bank_autopay), ``start_date`` and ``signed_on`` (YYYY-MM-DD),
``help_with`` (a list — or comma-separated — of festival, sunday_school,
coffee_hour, choir, cleaning, building), ``help_other``, ``source``
(paper/online, default **paper**), ``notes``, ``dry_run``,
``allow_duplicate``.

The same first and last name already pledged for the same year is a 409, so
a re-run never enters a card twice (``allow_duplicate=true`` overrides, for
two households of one name). ``dry_run`` checks everything and answers what
would be saved, writing nothing. Nothing here sends an e-mail — the online
form's notice to the office is for pledges the office has not seen yet.
"""
import json
from decimal import Decimal

from django import forms
from django.conf import settings
from django.db.models import Count, Sum
from django.http import JsonResponse
from django.urls import reverse
from django.views.decorators.csrf import csrf_exempt

from .bearer import bearer_matches
from .models import PledgeSubmission, campaign_year

MAX_LISTED = 2000
MIN_YEAR, MAX_YEAR = 2000, 2100


class ApiError(Exception):
    """A request problem the caller can fix — answered with ``status``."""

    def __init__(self, message, status=400, **extra):
        super().__init__(message)
        self.status = status
        self.extra = extra


def token_is_valid(auth_header):
    return bearer_matches(auth_header, getattr(settings, "PLEDGES_API_TOKEN_SHA256", ""))


def _error(message, status, **extra):
    return JsonResponse({"ok": False, "error": message, **extra}, status=status)


def _fields(request):
    """The request's fields — a JSON object, or the form fields."""
    if (request.content_type or "").startswith("application/json"):
        try:
            data = json.loads(request.body.decode("utf-8") or "{}")
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise ApiError("body must be JSON")
        if not isinstance(data, dict):
            raise ApiError("body must be a JSON object")
        return data
    return {key: request.POST.get(key) for key in request.POST}


def _flag(raw, field, default=False):
    """A yes/no field: a JSON bool, or a form's true/false/1/0/yes/no."""
    if raw is None or raw == "":
        return default
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, str):
        text = raw.strip().lower()
        if text in ("1", "true", "yes", "on"):
            return True
        if text in ("0", "false", "no", "off"):
            return False
    raise ApiError(f"{field} must be true or false")


class PledgeApiForm(forms.ModelForm):
    help_with = forms.MultipleChoiceField(choices=PledgeSubmission.HELP_CHOICES, required=False)
    year = forms.IntegerField(min_value=MIN_YEAR, max_value=MAX_YEAR, required=False)
    amount = forms.DecimalField(min_value=Decimal("0.01"), max_digits=10, decimal_places=2)
    annual_total = forms.DecimalField(min_value=Decimal("0"), max_digits=12,
                                      decimal_places=2, required=False)

    class Meta:
        model = PledgeSubmission
        fields = [
            "year", "first_name", "last_name", "co_signers", "email", "phone",
            "address", "amount", "frequency", "annual_total", "method",
            "start_date", "signed_on", "help_with", "help_other", "source", "notes",
        ]

    def clean_year(self):
        return self.cleaned_data.get("year") or campaign_year()


def _money(value):
    return None if value is None else f"{Decimal(value):.2f}"


def _pledge_json(request, pledge):
    return {
        "id": pledge.pk,
        "year": pledge.year,
        "first_name": pledge.first_name,
        "last_name": pledge.last_name,
        "co_signers": pledge.co_signers,
        "email": pledge.email,
        "phone": pledge.phone,
        "address": pledge.address,
        "amount": _money(pledge.amount),
        "frequency": pledge.frequency,
        "annual_total": _money(pledge.annual_total),
        "method": pledge.method,
        "start_date": pledge.start_date.isoformat() if pledge.start_date else None,
        "signed_on": pledge.signed_on.isoformat() if pledge.signed_on else None,
        "help_with": list(pledge.help_with or []),
        "help_other": pledge.help_other,
        "source": pledge.source,
        "notes": pledge.notes,
        "submitted_at": pledge.submitted_at.isoformat() if pledge.submitted_at else None,
        "admin_url": request.build_absolute_uri(
            reverse("admin:payments_pledgesubmission_change", args=[pledge.pk]))
        if pledge.pk else None,
    }


def _year_totals(queryset):
    rows = queryset.order_by().values("year").annotate(
        count=Count("id"), annual_total=Sum("annual_total")).order_by("-year")
    return [{"year": row["year"], "count": row["count"],
             "annual_total": _money(row["annual_total"] or 0)} for row in rows]


def _normalise(data):
    """JSON lists and form strings into what the form expects."""
    data = dict(data)
    help_with = data.get("help_with")
    if isinstance(help_with, str):
        help_with = [item.strip() for item in help_with.split(",") if item.strip()]
    if help_with is None:
        help_with = []
    if not isinstance(help_with, list):
        raise ApiError("help_with must be a list")
    data["help_with"] = help_with
    for key in ("amount", "annual_total", "year"):
        if isinstance(data.get(key), (int, float)) and not isinstance(data.get(key), bool):
            data[key] = str(data[key])
    data.setdefault("source", PledgeSubmission.SOURCE_PAPER)
    data.setdefault("method", "check")
    data.setdefault("frequency", "")
    return data


def _list(request):
    queryset = PledgeSubmission.objects.all()
    raw_year = request.GET.get("year", "").strip()
    if raw_year:
        if not raw_year.isdigit():
            raise ApiError("year must be a number")
        queryset = queryset.filter(year=int(raw_year))
    pledges = queryset.order_by("-year", "last_name", "first_name", "pk")[:MAX_LISTED]
    return JsonResponse({
        "ok": True,
        "year": int(raw_year) if raw_year else None,
        "campaign_year": campaign_year(),
        "totals": _year_totals(queryset),
        "count": queryset.count(),
        "pledges": [_pledge_json(request, pledge) for pledge in pledges],
        "choices": {
            "frequency": [key for key, _label in PledgeSubmission.FREQUENCY_CHOICES],
            "method": [key for key, _label in PledgeSubmission.METHOD_CHOICES],
            "source": [key for key, _label in PledgeSubmission.SOURCE_CHOICES],
            "help_with": [key for key, _label in PledgeSubmission.HELP_CHOICES],
        },
    })


def _create(request):
    data = _fields(request)
    dry_run = _flag(data.pop("dry_run", None), "dry_run")
    allow_duplicate = _flag(data.pop("allow_duplicate", None), "allow_duplicate")
    unknown = sorted(set(data) - set(PledgeApiForm.Meta.fields))
    if unknown:
        raise ApiError(f'unknown fields: {", ".join(unknown)}',
                       allowed=list(PledgeApiForm.Meta.fields))
    form = PledgeApiForm(_normalise(data))
    if not form.is_valid():
        errors = {field: [str(e) for e in errs] for field, errs in form.errors.items()}
        raise ApiError("invalid pledge", errors=errors)
    pledge = form.save(commit=False)

    warnings = []
    computed = PledgeSubmission.compute_annual_total(pledge.amount, pledge.frequency)
    if pledge.annual_total is None:
        pledge.annual_total = computed
    elif computed is not None and pledge.annual_total != computed:
        warnings.append(f"annual_total {pledge.annual_total} differs from "
                        f"amount x frequency ({computed}); kept as given")

    # Compared in Python: SQLite's iexact folds ASCII only, and these names
    # are mostly Cyrillic.
    same_name = (pledge.first_name.strip().casefold(), pledge.last_name.strip().casefold())
    duplicate = next((
        other for other in PledgeSubmission.objects.filter(year=pledge.year).only(
            "pk", "first_name", "last_name")
        if (other.first_name.strip().casefold(), other.last_name.strip().casefold()) == same_name
    ), None)
    if duplicate and not allow_duplicate:
        raise ApiError(
            f"{pledge.first_name} {pledge.last_name} already has a pledge for "
            f"{pledge.year} (id {duplicate.pk}); send allow_duplicate=true if "
            "this is a different household", status=409, existing_id=duplicate.pk)

    if not dry_run:
        pledge.save()
    year_qs = PledgeSubmission.objects.filter(year=pledge.year)
    return JsonResponse({
        "ok": True,
        "dry_run": dry_run,
        "created": not dry_run,
        "pledge": _pledge_json(request, pledge),
        "warnings": warnings,
        "year_totals": _year_totals(year_qs),
    }, status=200 if dry_run else 201)


@csrf_exempt
def pledges(request):
    """GET lists, POST adds one. Method first, then the token."""
    if request.method not in ("GET", "POST"):
        response = _error("method not allowed", 405)
        response["Allow"] = "GET, POST"
        return response
    if not token_is_valid(request.headers.get("Authorization", "")):
        return _error("unauthorized", 401)
    try:
        return _list(request) if request.method == "GET" else _create(request)
    except ApiError as exc:
        return _error(str(exc), exc.status, **exc.extra)
