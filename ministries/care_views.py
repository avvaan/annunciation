"""Pastoral tools: weekend attendance, catechumens and inquirers, sponsors."""

import csv
from collections import Counter
from datetime import date

from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.db.models import Q
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.translation import gettext as _

from . import coffee_hour as coffee
from .forms import (
    CatechumenForm,
    CatechumenUpdateForm,
    SponsorContactForm,
    SponsorForm,
    SponsorImportForm,
)
from .models import (
    Catechumen,
    Inquirer,
    MinistryMembership,
    ServiceAttendance,
    ServiceWeekend,
    Sponsor,
    SponsorContact,
    catechesis_ministry,
)
from .notify import notify_catechumen_mentor_assigned
from .sponsor_import import (
    SponsorImportError,
    apply_sponsor_import,
    parse_sponsor_csv,
    preview_sponsor_import,
)
from .views_common import detail_url, form_error_text, get_ministry


def _name(user):
    return (user.get_full_name() or user.username).strip()


# ── Weekend attendance (the follow-up ministry) ─────────────────────────────

def attendance_roster():
    """Everybody to show on a weekend check-in, one person per row.

    Active accounts that belong to the parish: council or parishioner groups,
    or an active member of any ministry. (St Nina's roster also took everyone
    with an imported parish profile; that import belongs to the council area.)
    """
    from council.models import GROUP_COUNCIL, GROUP_PARISHIONER

    return (get_user_model().objects.filter(is_active=True)
            .filter(Q(groups__name__in=[GROUP_COUNCIL, GROUP_PARISHIONER])
                    | Q(ministry_memberships__status=MinistryMembership.Status.ACTIVE))
            .distinct().order_by("last_name", "first_name", "username"))


@login_required
def attendance_new(request, slug):
    """Open a weekend to mark (leaders), then go to its check-in."""
    ministry = get_ministry(slug)
    if not ministry.is_followup or not ministry.is_leader(request.user) or request.method != "POST":
        return redirect("ministries:ministry_detail", slug=slug)
    raw = (request.POST.get("date") or "").strip()
    try:
        sunday = date.fromisoformat(raw) if raw else coffee.next_sunday()
    except ValueError:
        messages.error(request, _("Выберите правильную дату."))
        return redirect(detail_url(ministry, "#attendance"))
    if sunday.weekday() != coffee.SUNDAY_WEEKDAY:  # a Saturday pick lands on its Sunday
        sunday = coffee.next_sunday(sunday)
    weekend, created = ServiceWeekend.objects.get_or_create(
        ministry=ministry, date=sunday, defaults={"note": (request.POST.get("note") or "").strip()})
    if created:
        messages.success(request, _("Выходные %(day)s открыты — отметьте, кто был.") % {
            "day": coffee.ru_short_date(sunday)})
    else:
        messages.info(request, _("Выходные %(day)s уже есть — открываем.") % {
            "day": coffee.ru_short_date(sunday)})
    return redirect("ministries:attendance", pk=weekend.pk)


@login_required
def attendance(request, pk):
    """Check-in for one weekend: tick who came on Saturday and on Sunday."""
    weekend = get_object_or_404(ServiceWeekend.objects.select_related("ministry"), pk=pk)
    ministry = weekend.ministry
    if not ministry.is_member(request.user):
        messages.error(request, _("Отмечать посещаемость могут участники служения."))
        return redirect("ministries:ministry_detail", slug=ministry.slug)
    roster = list(attendance_roster())
    if request.method == "POST":
        roster_ids = {u.id for u in roster}
        sat_ids = {int(i) for i in request.POST.getlist("saturday") if i.isdigit()}
        sun_ids = {int(i) for i in request.POST.getlist("sunday") if i.isdigit()}
        marked = (sat_ids | sun_ids) & roster_ids
        weekend.attendance.exclude(user_id__in=marked).delete()
        for user_id in marked:
            ServiceAttendance.objects.update_or_create(
                weekend=weekend, user_id=user_id,
                defaults={"saturday": user_id in sat_ids, "sunday": user_id in sun_ids})
        messages.success(request, _("Сохранено: на этих выходных было %(n)d.") % {"n": len(marked)})
        return redirect("ministries:attendance", pk=weekend.pk)
    existing = {a.user_id: a for a in weekend.attendance.all()}
    rows, present = [], 0
    for user in roster:
        mark = existing.get(user.id)
        if mark and mark.present:
            present += 1
        rows.append({"user": user, "name": _name(user),
                     "saturday": bool(mark and mark.saturday), "sunday": bool(mark and mark.sunday)})
    return render(request, "ministries/service_attendance.html", {
        "ministry": ministry, "weekend": weekend, "roster": rows, "present_count": present,
        "is_leader": ministry.is_leader(request.user), "is_member": True,
    })


@login_required
def attendance_delete(request, pk):
    weekend = get_object_or_404(ServiceWeekend.objects.select_related("ministry"), pk=pk)
    ministry = weekend.ministry
    if request.method == "POST" and ministry.is_leader(request.user):
        when = weekend.date
        weekend.delete()
        messages.success(request, _("Выходные %(day)s удалены.") % {"day": coffee.ru_short_date(when)})
    return redirect(detail_url(ministry, "#attendance"))


# ── Catechumens and inquirers (the catechism ministry only) ─────────────────

@login_required
def catechumen_add(request, slug):
    ministry = get_ministry(slug)
    if not (ministry.shows_catechumens and ministry.is_member(request.user)):
        return redirect("ministries:ministry_detail", slug=slug)
    if request.method == "POST":
        form = CatechumenForm(request.POST)
        if form.is_valid():
            catechumen = form.save(commit=False)
            catechumen.ministry = ministry
            catechumen.save()
            messages.success(request, _("%(name)s — в списке оглашаемых.") % {"name": catechumen.name})
        else:
            messages.error(request, form_error_text(form))
    return redirect(detail_url(ministry, "#catechumens"))


@login_required
def catechumen_update(request, pk):
    """The full record; a newly assigned mentor (and the catechumen) are told."""
    catechumen = get_object_or_404(Catechumen.objects.select_related("ministry", "mentor"), pk=pk)
    ministry = catechumen.ministry
    if not ministry.is_leader(request.user):
        return redirect("ministries:ministry_detail", slug=ministry.slug)
    if request.method == "POST":
        previous_mentor = catechumen.mentor_id
        form = CatechumenUpdateForm(request.POST, instance=catechumen, ministry=ministry,
                                    prefix=f"cat{catechumen.pk}")
        if form.is_valid():
            form.save()
            if catechumen.mentor_id and catechumen.mentor_id != previous_mentor:
                notify_catechumen_mentor_assigned(catechumen, request=request)
            messages.success(request, _("%(name)s — сохранено.") % {"name": catechumen.name})
        else:
            messages.error(request, form_error_text(form))
    return redirect(detail_url(ministry, "#catechumens"))


@login_required
def catechumen_delete(request, pk):
    catechumen = get_object_or_404(Catechumen.objects.select_related("ministry"), pk=pk)
    ministry = catechumen.ministry
    if request.method == "POST" and ministry.is_leader(request.user):
        catechumen.delete()
        messages.success(request, _("Запись удалена."))
    return redirect(detail_url(ministry, "#catechumens"))


def _inquirer_ministry(inquirer):
    return inquirer.ministry or catechesis_ministry()


@login_required
def inquirer_receive(request, pk):
    """Receive an inquirer as a catechumen, once the prayer has been read.

    The enquiry stays, linked, so the phone and address remain on file.
    """
    inquirer = get_object_or_404(Inquirer.objects.select_related("ministry"), pk=pk)
    ministry = _inquirer_ministry(inquirer)
    if ministry is None:
        return redirect("ministries:ministry_list")
    if request.method == "POST" and ministry.is_leader(request.user):
        if inquirer.is_catechumen:
            messages.info(request, _("%(name)s уже в списке оглашаемых.") % {"name": inquirer.name})
        else:
            inquirer.make_catechumen(ministry=ministry)
            messages.success(request, _("%(name)s принят(а) в оглашаемые.") % {"name": inquirer.name})
    return redirect(detail_url(ministry, "#catechumens"))


@login_required
def inquirer_contacted(request, pk):
    inquirer = get_object_or_404(Inquirer.objects.select_related("ministry"), pk=pk)
    ministry = _inquirer_ministry(inquirer)
    if ministry is None:
        return redirect("ministries:ministry_list")
    if request.method == "POST" and ministry.is_leader(request.user):
        if inquirer.status == Inquirer.STATUS_NEW:
            inquirer.status = Inquirer.STATUS_CONTACTED
            if not inquirer.ministry_id:
                inquirer.ministry = ministry
            inquirer.save(update_fields=["status", "ministry"])
    return redirect(detail_url(ministry, "#catechumens"))


@login_required
def inquirer_archive(request, pk):
    """Archive an enquiry that went nowhere; the record is kept."""
    inquirer = get_object_or_404(Inquirer.objects.select_related("ministry"), pk=pk)
    ministry = _inquirer_ministry(inquirer)
    if ministry is None:
        return redirect("ministries:ministry_list")
    if request.method == "POST" and ministry.is_leader(request.user):
        inquirer.status = Inquirer.STATUS_ARCHIVED
        if not inquirer.ministry_id:
            inquirer.ministry = ministry
        inquirer.save(update_fields=["status", "ministry"])
    return redirect(detail_url(ministry, "#catechumens"))


# ── Sponsors (festivals) ────────────────────────────────────────────────────

SPONSOR_STATUS_TAGS = {
    Sponsor.STATUS_TO_CONTACT: "",
    Sponsor.STATUS_CONTACTED: "soon",
    Sponsor.STATUS_IN_TALKS: "soon",
    Sponsor.STATUS_COMMITTED: "soon",
    Sponsor.STATUS_RECEIVED: "done",
    Sponsor.STATUS_DECLINED: "closed",
    Sponsor.STATUS_NO_RESPONSE: "closed",
    Sponsor.STATUS_ARCHIVED: "draft",
}

SPONSOR_IMPORT_SESSION_KEY = "ministries_sponsor_import"

# What the importer reads, in the words a parish spreadsheet uses. Kept beside
# the view so the page and ``sponsor_import.COLUMNS`` are read together.
SPONSOR_IMPORT_COLUMNS = [
    ("Название / Sponsor", "обязательно — компания, организация или человек"),
    ("Адрес / Address", ""),
    ("Телефон / Phone", ""),
    ("Email", ""),
    ("Сайт / Website", ""),
    ("Примечание / Notes", ""),
    ("№ / Группа / List", "название раздела сохраняется как список спонсора; номер строки пропускается"),
    ("Контакт / Contact", "с кем говорить"),
    ("Вид, Уровень, Сколько просим", "читаются, если есть; иначе вид угадывается по названию"),
]


def sponsor_form_prefix(sponsor):
    """Per-row prefix: the list draws a log form for every sponsor."""
    return f"c{sponsor.pk}"


def _sponsor_ministry(slug, user):
    """The ministry and whether ``user`` may see its sponsor list (members:
    the list carries phone numbers and money)."""
    ministry = get_ministry(slug)
    if not ministry.keeps_sponsor_list:
        raise Http404
    return ministry, ministry.is_member(user)


def _sponsor_or_404(pk):
    return get_object_or_404(Sponsor.objects.select_related("ministry", "assigned_to"), pk=pk)


def _can_edit_sponsor(sponsor, user):
    """Leaders edit anything; whoever added a sponsor can correct their own."""
    return sponsor.ministry.is_leader(user) or (sponsor.added_by_id and sponsor.added_by_id == user.id)


def sponsor_totals(sponsors):
    """Asked, promised and received across everything not archived."""
    def total(field):
        return sum((getattr(s, field) or 0) for s in sponsors if s.status != Sponsor.STATUS_ARCHIVED)

    return {"requested": total("amount_requested"), "committed": total("amount_committed"),
            "received": total("amount_received")}


@login_required
def sponsors(request, slug):
    """The list, the money, and who spoke to each sponsor with what result."""
    ministry, may_see = _sponsor_ministry(slug, request.user)
    if not may_see:
        messages.error(request, _("Список спонсоров видят участники служения."))
        return redirect("ministries:ministry_detail", slug=slug)
    if request.method == "POST":
        form = SponsorForm(request.POST, ministry=ministry)
        if form.is_valid():
            sponsor = form.save(commit=False)
            sponsor.ministry = ministry
            sponsor.added_by = request.user
            sponsor.save()
            messages.success(request, _("%(name)s — в списке.") % {"name": sponsor.name})
            return redirect("ministries:sponsors", slug=slug)
        messages.error(request, form_error_text(form))
    else:
        form = SponsorForm(ministry=ministry)

    all_sponsors = list(ministry.sponsors.select_related("assigned_to", "added_by")
                        .prefetch_related("contacts__contacted_by"))
    status = request.GET.get("status", "")
    query = (request.GET.get("q") or "").strip()
    group = (request.GET.get("group") or "").strip()
    shown = all_sponsors
    if group:
        shown = [s for s in shown if s.group == group]
    if status == "follow_up":
        shown = [s for s in shown if s.needs_follow_up]
    elif status == "open":
        shown = [s for s in shown if not s.is_closed]
    elif status:
        shown = [s for s in shown if s.status == status]
    if query:
        needle = query.lower()
        shown = [s for s in shown if needle in s.name.lower()
                 or needle in (s.contact_name or "").lower()
                 or needle in (s.notes or "").lower()
                 or needle in (s.group or "").lower()]
    for sponsor in shown:
        sponsor.contact_form = SponsorContactForm(ministry=ministry, sponsor=sponsor, user=request.user,
                                                  prefix=sponsor_form_prefix(sponsor))
        sponsor.status_tag = SPONSOR_STATUS_TAGS.get(sponsor.status, "")
        sponsor.can_edit = _can_edit_sponsor(sponsor, request.user)

    counts = Counter(s.status for s in all_sponsors)
    status_filters = [
        {"value": "", "label": _("Все"), "count": len(all_sponsors)},
        {"value": "open", "label": _("В работе"), "count": sum(1 for s in all_sponsors if not s.is_closed)},
        {"value": "follow_up", "label": _("Пора напомнить"),
         "count": sum(1 for s in all_sponsors if s.needs_follow_up)},
    ] + [{"value": value, "label": label, "count": counts[value]}
         for value, label in Sponsor.STATUS_CHOICES if counts.get(value)]
    group_counts = Counter(s.group for s in all_sponsors if s.group)
    return render(request, "ministries/sponsors.html", {
        "ministry": ministry,
        "sponsors": shown,
        "sponsor_count": len(all_sponsors),
        "form": form,
        "status": status,
        "query": query,
        "group": group,
        "status_filters": status_filters,
        "group_filters": [{"value": n, "count": c} for n, c in sorted(group_counts.items())],
        "totals": sponsor_totals(all_sponsors),
        "follow_up_count": sum(1 for s in all_sponsors if s.needs_follow_up),
        "uncontacted_count": sum(1 for s in all_sponsors if not s.is_closed and not s.contacts.all()),
        "today": timezone.localdate(),
        "is_member": True,
        "is_leader": ministry.is_leader(request.user),
    })


@login_required
def sponsors_import(request, slug):
    """Upload a CSV, look at what was read, then confirm — nothing is written
    before a leader has seen the table."""
    ministry, may_see = _sponsor_ministry(slug, request.user)
    if not (may_see and ministry.is_leader(request.user)):
        messages.error(request, _("Импортировать спонсоров может руководитель служения."))
        return redirect("ministries:sponsors", slug=slug)
    stash = request.session.get(SPONSOR_IMPORT_SESSION_KEY) or {}
    form = SponsorImportForm()
    preview = None
    if request.method == "POST" and request.POST.get("confirm") == "1":
        if stash.get("slug") != ministry.slug or not (stash.get("new") or stash.get("already")):
            messages.warning(request, _("Импортировать нечего — загрузите файл ещё раз."))
            return redirect("ministries:sponsors_import", slug=slug)
        fill_blanks = request.POST.get("fill_blanks") == "1"
        rows = list(stash.get("new") or [])
        if fill_blanks:
            rows += list(stash.get("already") or [])
        result = apply_sponsor_import(ministry, rows, user=request.user, fill_blanks=fill_blanks)
        request.session.pop(SPONSOR_IMPORT_SESSION_KEY, None)
        text = _("Добавлено спонсоров: %(n)d.") % {"n": result["created"]}
        if fill_blanks:
            text += " " + _("Дополнено уже бывших в списке: %(n)d.") % {"n": result["updated"]}
        messages.success(request, text)
        return redirect("ministries:sponsors", slug=slug)
    if request.method == "POST":
        form = SponsorImportForm(request.POST, request.FILES)
        if form.is_valid():
            try:
                parsed = parse_sponsor_csv(form.cleaned_data["csv_file"])
            except SponsorImportError as exc:
                form.add_error("csv_file", str(exc))
            else:
                preview = preview_sponsor_import(ministry, parsed["rows"])
                preview["skipped"] = parsed["skipped"]
                preview["columns"] = parsed["columns"]
                request.session[SPONSOR_IMPORT_SESSION_KEY] = {
                    "slug": ministry.slug, "new": preview["new"], "already": preview["already"]}
                request.session.modified = True
    return render(request, "ministries/sponsors_import.html", {
        "ministry": ministry, "form": form, "preview": preview,
        "known_columns": SPONSOR_IMPORT_COLUMNS, "is_member": True, "is_leader": True,
    })


@login_required
def sponsor_edit(request, pk):
    sponsor = _sponsor_or_404(pk)
    ministry = sponsor.ministry
    if not ministry.is_member(request.user):
        return redirect("ministries:ministry_detail", slug=ministry.slug)
    if not _can_edit_sponsor(sponsor, request.user):
        messages.error(request, _("Изменить запись может руководитель служения."))
        return redirect("ministries:sponsors", slug=ministry.slug)
    if request.method == "POST":
        form = SponsorForm(request.POST, instance=sponsor, ministry=ministry)
        if form.is_valid():
            form.save()
            messages.success(request, _("%(name)s — сохранено.") % {"name": sponsor.name})
            return redirect("ministries:sponsors", slug=ministry.slug)
        messages.error(request, form_error_text(form))
    else:
        form = SponsorForm(instance=sponsor, ministry=ministry)
    return render(request, "ministries/sponsor_form.html", {
        "ministry": ministry, "sponsor": sponsor, "form": form,
        "contacts": sponsor.contacts.select_related("contacted_by", "logged_by"),
        "is_member": True, "is_leader": ministry.is_leader(request.user),
    })


@login_required
def sponsor_delete(request, pk):
    sponsor = _sponsor_or_404(pk)
    ministry = sponsor.ministry
    if request.method == "POST" and _can_edit_sponsor(sponsor, request.user):
        name = sponsor.name
        sponsor.delete()
        messages.success(request, _("%(name)s удалён(а) из списка.") % {"name": name})
    return redirect("ministries:sponsors", slug=ministry.slug)


@login_required
def sponsor_contact_add(request, pk):
    """Log one approach. Any member may: whoever made the call knows what was said."""
    sponsor = _sponsor_or_404(pk)
    ministry = sponsor.ministry
    if not ministry.is_member(request.user):
        return redirect("ministries:ministry_detail", slug=ministry.slug)
    if request.method == "POST":
        form = SponsorContactForm(request.POST, ministry=ministry, sponsor=sponsor, user=request.user,
                                  prefix=sponsor_form_prefix(sponsor))
        if form.is_valid():
            contact = form.save(commit=False)
            contact.sponsor = sponsor
            contact.logged_by = request.user
            contact.save()
            changed = []
            new_status = form.cleaned_data.get("new_status")
            if new_status and new_status != sponsor.status:
                sponsor.status = new_status
                changed.append("status")
            follow_up = form.cleaned_data.get("new_follow_up_on")
            if follow_up != sponsor.follow_up_on:
                sponsor.follow_up_on = follow_up
                changed.append("follow_up_on")
            if changed:
                sponsor.save(update_fields=changed)
            messages.success(request, _("Разговор с «%(name)s» записан.") % {"name": sponsor.name})
        else:
            messages.error(request, _("Запись не сохранена: %(why)s") % {"why": form_error_text(form)})
    return redirect("ministries:sponsors", slug=ministry.slug)


@login_required
def sponsor_contact_delete(request, pk):
    contact = get_object_or_404(SponsorContact.objects.select_related("sponsor__ministry"), pk=pk)
    ministry = contact.sponsor.ministry
    if request.method == "POST" and (ministry.is_leader(request.user) or contact.logged_by_id == request.user.id):
        contact.delete()
    return redirect("ministries:sponsors", slug=ministry.slug)


@login_required
def sponsors_csv(request, slug):
    """The list as a spreadsheet — for the budget, and so the work outlives the portal."""
    ministry, may_see = _sponsor_ministry(slug, request.user)
    if not (may_see and ministry.is_leader(request.user)):
        return redirect("ministries:sponsors", slug=slug)
    response = HttpResponse(content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = f'attachment; filename="{ministry.pk}-sponsors.csv"'
    response.write("﻿")  # so Excel reads the Cyrillic as UTF-8
    writer = csv.writer(response)
    writer.writerow([
        "Спонсор", "Список", "Вид", "Контакт", "Должность", "Телефон", "E-mail", "Сайт",
        "Адрес", "Уровень", "Сколько просим", "Обещано", "Получено", "Когда получено",
        "Натурой", "Что даём", "Состояние", "Кто ведёт", "Напомнить", "Помогал раньше",
        "Последний разговор — кто", "Последний разговор — когда", "Последний разговор — как",
        "Последний разговор — итог", "Следующий шаг", "Заметки",
    ])
    for s in ministry.sponsors.select_related("assigned_to").prefetch_related("contacts__contacted_by"):
        last = s.last_contact
        writer.writerow([
            s.name, s.group, s.get_category_display(), s.contact_name, s.contact_role,
            s.phone, s.email, s.website, s.address, s.get_level_display(),
            s.amount_requested or "", s.amount_committed or "", s.amount_received or "",
            s.received_on or "", s.in_kind, s.benefits, s.get_status_display(),
            _name(s.assigned_to) if s.assigned_to else "", s.follow_up_on or "",
            "да" if s.sponsored_before else "",
            last.who if last else "", last.contacted_on if last else "",
            last.get_method_display() if last else "", last.outcome if last else "",
            last.next_step if last else "", s.notes,
        ])
    return response
