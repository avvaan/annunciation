"""Accounts: sign-up with approval, profile, notifications, the portal dashboard.

Sign-in, sign-out and sign-up live in the ministries app because the
ministries portal is the door every parishioner comes through; the council
portal uses the same accounts.
"""

from datetime import date, timedelta

from django.apps import apps
from django.contrib import messages
from django.contrib.auth import views as auth_views
from django.contrib.auth.decorators import login_required
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse, reverse_lazy
from django.utils import timezone
from django.utils.translation import gettext as _

from .access import account_approver_required, can_approve_accounts, visible_document_qs
from .forms import NotificationSettingForm, PortalLoginForm, ProfileForm, SignupForm
from .models import (
    AccountSignup,
    Ministry,
    MinistryMembership,
    NotificationSetting,
    PortalProfile,
)
from .notify import notify_account_activated, notify_account_approvers

# How far ahead the dashboard looks for birthdays: the coming Sunday's week.
BIRTHDAY_WINDOW_DAYS = 7


# ── Sign-in, sign-up ────────────────────────────────────────────────────────

class LoginView(auth_views.LoginView):
    template_name = "ministries/login.html"
    authentication_form = PortalLoginForm
    redirect_authenticated_user = True


def signup(request):
    """Self-registration. The account is created inactive and can sign in only
    after an admin, a council member or a ministry leader approves it."""
    if request.user.is_authenticated:
        return redirect("ministries:dashboard")
    if request.method == "POST":
        form = SignupForm(request.POST)
        if form.is_valid():
            user = form.save(commit=False)
            user.email = form.cleaned_data["email"]
            user.first_name = form.cleaned_data["first_name"]
            user.last_name = form.cleaned_data["last_name"]
            user.is_active = False  # cannot sign in until approved
            user.save()
            signup_row = AccountSignup.objects.create(user=user)
            notify_account_approvers(signup_row, request=request)
            return redirect("ministries:account_pending")
    else:
        form = SignupForm()
    return render(request, "ministries/signup.html", {"form": form})


def account_pending(request):
    return render(request, "ministries/account_pending.html")


@account_approver_required
def account_approvals(request):
    return render(request, "ministries/account_approvals.html", {
        "pending_signups": AccountSignup.objects.filter(approved=False).select_related("user"),
        "recent_signups": AccountSignup.objects.filter(approved=True)
        .select_related("user", "approved_by").order_by("-approved_at")[:10],
    })


@account_approver_required
def account_approve(request, pk):
    signup_row = get_object_or_404(AccountSignup.objects.select_related("user"), pk=pk)
    if request.method == "POST" and not signup_row.approved:
        user = signup_row.user
        user.is_active = True
        user.save(update_fields=["is_active"])
        signup_row.approved = True
        signup_row.approved_by = request.user
        signup_row.approved_at = timezone.now()
        signup_row.save()
        notify_account_activated(user, request=request)
        messages.success(request, _("%(name)s теперь может войти.") % {
            "name": user.get_full_name() or user.username})
    return redirect("ministries:account_approvals")


@account_approver_required
def account_decline(request, pk):
    signup_row = get_object_or_404(AccountSignup.objects.select_related("user"), pk=pk)
    if request.method == "POST" and not signup_row.approved:
        # The account never signed in, so nothing hangs off it: remove it.
        signup_row.user.delete()
        messages.success(request, _("Заявка отклонена, учётная запись удалена."))
    return redirect("ministries:account_approvals")


# ── Profile and notifications ───────────────────────────────────────────────

@login_required
def profile(request):
    portal_profile, _created = PortalProfile.objects.get_or_create(user=request.user)
    if request.method == "POST":
        form = ProfileForm(request.POST, instance=request.user)
        if form.is_valid():
            form.save()
            portal_profile.phone = form.cleaned_data["phone"]
            portal_profile.parish_connection = form.cleaned_data["parish_connection"]
            portal_profile.save()
            messages.success(request, _("Профиль сохранён."))
            return redirect("ministries:profile")
    else:
        form = ProfileForm(instance=request.user, initial={
            "phone": portal_profile.phone, "parish_connection": portal_profile.parish_connection})
    return render(request, "ministries/profile.html", {"form": form})


@login_required
def notification_settings(request):
    setting, _created = NotificationSetting.objects.get_or_create(user=request.user)
    if request.method == "POST":
        form = NotificationSettingForm(request.POST, instance=setting)
        if form.is_valid():
            form.save()
            messages.success(request, _("Настройки уведомлений сохранены."))
            return redirect("ministries:notification_settings")
    else:
        form = NotificationSettingForm(instance=setting)
    return render(request, "ministries/notification_settings.html", {"form": form})


class PasswordChangeView(auth_views.PasswordChangeView):
    template_name = "ministries/password_change.html"
    success_url = reverse_lazy("ministries:password_change_done")


class PasswordChangeDoneView(auth_views.PasswordChangeDoneView):
    template_name = "ministries/password_change_done.html"


class PasswordResetView(auth_views.PasswordResetView):
    template_name = "ministries/password_reset.html"
    email_template_name = "ministries/email/password_reset.txt"
    subject_template_name = "ministries/email/password_reset_subject.txt"
    success_url = reverse_lazy("ministries:password_reset_done")

    def get_extra_email_context(self):
        from .notify import _parish_name

        return {"parish_name": _parish_name()}

    def form_valid(self, form):
        # The link in the letter must point at the public address, not at
        # whatever host the request came in on behind the proxy.
        from django.conf import settings

        base = (getattr(settings, "SITE_URL", "") or "").rstrip("/")
        if base:
            self.extra_email_context = {**(self.get_extra_email_context() or {}), "site_url": base}
            scheme, _sep, host = base.partition("://")
            self.domain_override = host
            self.use_https = scheme == "https"
        else:
            self.extra_email_context = self.get_extra_email_context()
        return super().form_valid(form)


class PasswordResetDoneView(auth_views.PasswordResetDoneView):
    template_name = "ministries/password_reset_done.html"


class PasswordResetConfirmView(auth_views.PasswordResetConfirmView):
    template_name = "ministries/password_reset_confirm.html"
    success_url = reverse_lazy("ministries:password_reset_complete")


class PasswordResetCompleteView(auth_views.PasswordResetCompleteView):
    template_name = "ministries/password_reset_complete.html"


# ── Dashboard ───────────────────────────────────────────────────────────────

def _birthday_on(birthdate, year):
    try:
        return birthdate.replace(year=year)
    except ValueError:
        return date(year, 2, 28)  # keep leap-day birthdays visible


def week_birthdays(start, days=BIRTHDAY_WINDOW_DAYS):
    """Birthdays from ``start`` for ``days`` days, if the site keeps them.

    Birthdays live on the council area's ``ParishProfile`` (``birthdate``,
    optional ``nickname``). Until that model exists this quietly returns
    nothing, so the dashboard works either way.
    """
    try:
        ParishProfile = apps.get_model("council", "ParishProfile")
    except LookupError:
        return []
    field_names = {f.name for f in ParishProfile._meta.get_fields()}
    if "birthdate" not in field_names or "user" not in field_names:
        return []
    end = start + timedelta(days=days - 1)
    result = []
    try:
        profiles = list(ParishProfile.objects.select_related("user")
                        .filter(birthdate__isnull=False, user__is_active=True))
    except Exception:  # noqa: BLE001 — a half-migrated table must not break the page
        return []
    for profile in profiles:
        when = _birthday_on(profile.birthdate, start.year)
        if when < start:
            when = _birthday_on(profile.birthdate, start.year + 1)
        if when > end:
            continue
        user = profile.user
        name = user.get_full_name() or user.username
        nickname = getattr(profile, "nickname", "") or ""
        if nickname and nickname.lower() not in name.lower():
            name = f"{name} ({nickname})"
        result.append({"name": name, "date": when, "is_today": when == start, "user": user})
    result.sort(key=lambda r: (r["date"], r["name"].lower()))
    return result


def _the_day(today):
    """Today's (or the next) service day and today's fasting rule."""
    from services import fasting as calendar
    from services.models import ServiceDay

    service_day = (ServiceDay.objects.filter(date__gte=today, is_published=True)
                   .prefetch_related("items__service_type").order_by("date").first())
    from .fasting import localized

    return {
        "today": today,
        "service_day": service_day,
        "fasting": localized(calendar.fasting_for_date(today)),
    }


def recent_activity(user, limit=10):
    """Recent topics, reports and documents the user may see, newest first."""
    items = []
    for ministry in Ministry.objects.filter(is_active=True).prefetch_related("leaders"):
        if ministry.is_private and not ministry.is_member(user):
            continue
        if ministry.is_member(user):
            for topic in ministry.topics.select_related("author")[:limit]:
                items.append({
                    "when": topic.created_at, "kind": "topic", "title": topic.title,
                    "ministry": ministry,
                    "url": reverse("ministries:topic_detail", args=[topic.pk]),
                })
        for report in visible_document_qs(ministry.reports.all(), ministry, user)[:limit]:
            items.append({
                "when": report.created_at, "kind": "report", "title": report.title,
                "ministry": ministry,
                "url": reverse("ministries:report_detail", args=[report.pk]),
            })
        for doc in visible_document_qs(ministry.documents.all(), ministry, user)[:limit]:
            items.append({
                "when": doc.uploaded_at, "kind": "document", "title": doc.title,
                "ministry": ministry,
                "url": reverse("ministries:ministry_detail", args=[ministry.slug]) + "#library",
            })
    items.sort(key=lambda x: x["when"], reverse=True)
    return items[:limit]


@login_required
def dashboard(request):
    """The portal's first page: the day, my tasks, my turns, birthdays."""
    from council.models import ActionItem

    from . import coffee_hour as coffee
    from .models import CoffeeHourAssignment

    user = request.user
    today = timezone.localdate()
    my_tasks = (ActionItem.objects.filter(assignee=user, status=ActionItem.Status.OPEN)
                .select_related("ministry", "meeting").order_by("due_date", "-created_at"))
    my_turns = (CoffeeHourAssignment.objects
                .filter(participant__user=user, entry__date__gte=today)
                .select_related("entry__ministry").order_by("entry__date")[:4])
    memberships = (MinistryMembership.objects.filter(user=user)
                   .select_related("ministry").order_by("ministry__order", "ministry__name"))
    my_ministries = []
    seen = set()
    for m in memberships:
        if not m.ministry.is_active:
            continue
        seen.add(m.ministry_id)
        pending = 0
        if m.status == MinistryMembership.Status.ACTIVE and m.ministry.is_leader(user):
            pending = m.ministry.memberships.filter(status=MinistryMembership.Status.PENDING).count()
        my_ministries.append({"ministry": m.ministry, "membership": m, "pending": pending})
    for ministry in user.led_ministries.filter(is_active=True).exclude(pk__in=seen):
        my_ministries.append({
            "ministry": ministry, "membership": None,
            "pending": ministry.memberships.filter(status=MinistryMembership.Status.PENDING).count(),
        })

    from .models import _is_council_member

    is_council = _is_council_member(user)
    service_date = coffee.next_sunday(today)
    return render(request, "ministries/dashboard.html", {
        **_the_day(today),
        "my_tasks": my_tasks,
        "my_turns": my_turns,
        "my_ministries": my_ministries,
        "is_council": is_council,
        "council_open_tasks": ActionItem.objects.filter(
            status=ActionItem.Status.OPEN, ministry__isnull=True).count() if is_council else 0,
        "can_approve": can_approve_accounts(user),
        "pending_signups": AccountSignup.objects.filter(approved=False).count()
        if can_approve_accounts(user) else 0,
        "birthday_start": service_date,
        "birthdays": week_birthdays(service_date),
        "activity": recent_activity(user),
    })
