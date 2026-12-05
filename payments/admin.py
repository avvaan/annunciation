from django import forms
from django.contrib import admin, messages
from django.db.models import Count, Q, Sum
from django.shortcuts import redirect
from django.urls import NoReverseMatch, reverse
from django.utils.html import format_html

from . import cancel
from .models import (
    KIND_RECURRING,
    DonationRecord,
    PaymentAttempt,
    PaymentSettings,
    PledgeSubmission,
)


@admin.register(PaymentSettings)
class PaymentSettingsAdmin(admin.ModelAdmin):
    fieldsets = (
        ("Страница пожертвования", {"fields": ("preset_amounts",)}),
        ("Пожертвования за поминовение", {
            "fields": ("prosphora_price", "prosphora_max_count",
                       "sorocoust_price", "sorocoust_max_names"),
            "description": "Цены пожертвований с фиксированной суммой. Пустая цена — "
                           "это пожертвование нельзя сделать онлайн.",
        }),
        ("Обещания на год", {"fields": ("pledges_open", "pledge_year")}),
    )

    def has_add_permission(self, request):
        return not PaymentSettings.objects.exists()

    def has_delete_permission(self, request, obj=None):
        return False

    def changelist_view(self, request, extra_context=None):
        obj = PaymentSettings.get_solo()
        return redirect("admin:payments_paymentsettings_change", obj.pk)


@admin.register(DonationRecord)
class DonationRecordAdmin(admin.ModelAdmin):
    """Online gifts through Square. Square is the source of truth; this is
    the parish's log, and the place to stop a recurring gift or send the
    donor their link to stop it themselves."""

    list_display = [
        "created_at", "kind", "purpose", "amount", "frequency", "email",
        "cancelled_at", "linked_display",
    ]
    list_filter = ["kind", "purpose", "frequency", "created_at", "cancelled_at"]
    search_fields = ["email", "square_payment_id", "square_subscription_id", "square_customer_id"]
    readonly_fields = [
        "kind", "purpose", "amount", "frequency", "email", "linked_display",
        "square_payment_id", "square_subscription_id", "square_customer_id",
        "cancelled_at", "cancel_effective", "created_at",
    ]
    fields = readonly_fields
    ordering = ["-created_at"]
    date_hierarchy = "created_at"
    actions = ["email_cancel_link", "cancel_in_square"]

    def has_add_permission(self, request):
        return False

    @admin.display(description="Связанная запись")
    def linked_display(self, obj):
        linked = obj.linked_object
        if linked is None:
            return "—"
        meta = linked._meta
        try:
            url = reverse(f"admin:{meta.app_label}_{meta.model_name}_change", args=[linked.pk])
        except NoReverseMatch:
            return str(linked)
        return format_html('<a href="{}">{}</a>', url, linked)

    @staticmethod
    def _live_recurring(queryset):
        return (queryset.filter(kind=KIND_RECURRING, cancelled_at__isnull=True)
                .exclude(square_subscription_id=""))

    @admin.action(description="Отправить жертвователю ссылку для остановки пожертвования")
    def email_cancel_link(self, request, queryset):
        # Donors whose gift was set up before the link existed (or whose
        # e-mail was lost) never received one; this is how the office sends it.
        sent = sum(
            1 for record in self._live_recurring(queryset).exclude(email="")
            if cancel.send_cancel_link(record, request)
        )
        self.message_user(request, f"Отправлено писем: {sent}.")

    @admin.action(description="Остановить выбранные регулярные пожертвования в Square")
    def cancel_in_square(self, request, queryset):
        done, failed = 0, []
        for record in self._live_recurring(queryset):
            ok, error = cancel.cancel_subscription(record)
            if ok:
                done += 1
                cancel.notify_office_cancelled(record, by_donor=False)
            else:
                failed.append(f"{record.email or record.pk}: {error}")
        if done:
            self.message_user(request, f"Остановлено пожертвований: {done}.")
        for line in failed:
            self.message_user(request, line, level=messages.ERROR)


@admin.register(PaymentAttempt)
class PaymentAttemptAdmin(admin.ModelAdmin):
    """Every card handed to Square, accepted or declined.

    Read-only: it is a log, and the counter behind the attempt limit. A run of
    declined rows from one address is what card testing looks like. "Учтено
    как" is what the limit keys on (an IPv6 visitor's /64, or "unknown").
    """

    list_display = ["created_at", "ip", "client_key", "succeeded", "amount", "kind",
                    "purpose", "frequency", "error"]
    list_filter = ["succeeded", "kind", "purpose", "created_at"]
    search_fields = ["ip", "client_key", "error"]
    readonly_fields = ["created_at", "ip", "client_key", "succeeded", "amount", "kind",
                       "purpose", "frequency", "error"]
    ordering = ["-created_at"]
    date_hierarchy = "created_at"

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False


class PledgeSubmissionAdminForm(forms.ModelForm):
    """The paper card's "I would like to help with" boxes as checkboxes,
    stored as a list of keys in ``help_with``."""

    help_with = forms.MultipleChoiceField(
        choices=PledgeSubmission.HELP_CHOICES, required=False,
        widget=forms.CheckboxSelectMultiple, label="Хочу помогать")

    class Meta:
        model = PledgeSubmission
        fields = "__all__"


class PledgeYearFilter(admin.SimpleListFilter):
    """Pledge year, newest first — the filter the statistics hang on."""

    title = "год обещания"
    parameter_name = "year"

    def lookups(self, request, model_admin):
        years = (PledgeSubmission.objects.order_by("-year")
                 .values_list("year", flat=True).distinct())
        return [(str(year), str(year)) for year in years]

    def queryset(self, request, queryset):
        if self.value():
            return queryset.filter(year=self.value())
        return queryset


def pledge_totals(queryset):
    """Per year (newest first): pledges, their annual total, and how many
    of them came on paper — plus the same over everything in ``queryset``."""
    rows = list(queryset.order_by().values("year").annotate(
        count=Count("id"),
        total=Sum("annual_total"),
        paper=Count("id", filter=Q(source=PledgeSubmission.SOURCE_PAPER)),
    ).order_by("-year"))
    overall = queryset.order_by().aggregate(count=Count("id"), total=Sum("annual_total"))
    return {"years": rows, "count": overall["count"] or 0, "total": overall["total"]}


@admin.register(PledgeSubmission)
class PledgeSubmissionAdmin(admin.ModelAdmin):
    """Pledges, online and from the paper card, one row per household per year.

    Filter by year to see that year's pledges; the table above the list adds
    up whatever is filtered — the count and the annual total for each year.
    Amounts live here only: nothing on a public page shows them.
    """

    form = PledgeSubmissionAdminForm
    list_display = ["last_name", "first_name", "year_display", "amount", "frequency",
                    "annual_total", "method", "source", "signed_on", "submitted_at"]
    list_display_links = ["last_name", "first_name"]
    list_filter = [PledgeYearFilter, "source", "frequency", "method"]
    search_fields = ["first_name", "last_name", "co_signers", "email", "phone",
                     "address", "notes"]
    readonly_fields = ["submitted_at"]
    ordering = ["-year", "last_name", "first_name"]
    date_hierarchy = "submitted_at"
    fieldsets = [
        (None, {
            "fields": ["year", "source", ("first_name", "last_name"), "co_signers",
                       ("email", "phone"), "address"],
        }),
        ("Обещание", {
            "fields": [("amount", "frequency"), "annual_total", "method", "start_date"],
        }),
        ("Бумажная карточка", {
            "fields": ["signed_on", "help_with", "help_other"],
            "description": "Что спрашивает бумажная карточка, кроме суммы.",
        }),
        (None, {"fields": ["notes", "submitted_at"]}),
    ]

    @admin.display(description="Год обещания", ordering="year")
    def year_display(self, obj):
        # A year, not a number: no thousands separator ("2 027").
        return str(obj.year)

    def changelist_view(self, request, extra_context=None):
        """Add the count and annual total per year of the FILTERED rows."""
        response = super().changelist_view(request, extra_context=extra_context)
        try:
            queryset = response.context_data["cl"].queryset
        except (AttributeError, KeyError):
            # A redirect (e.g. after an action) or an error page has no list.
            return response
        response.context_data["pledge_totals"] = pledge_totals(queryset)
        return response
