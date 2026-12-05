"""The ministry schedule (rota) and the Coffee Hour feature.

The Coffee Hour rota is one partial, ``ministries/_coffee_rota.html``,
rendered on the ministry page and on the public schedule page; the visitor's
role, not the URL, decides how much of it shows (``coffee_rota_context``).
Every control posts a ``next`` so an action leaves you on the page you used.
"""

from datetime import date, timedelta

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.auth.models import AnonymousUser
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import get_language
from django.utils.translation import gettext as _
from django.views.decorators.http import require_POST

from . import coffee_hour as coffee
from .forms import CatechismScheduleForm, CoffeeHourVolunteerForm, FastingWeekNoteForm, MinistryScheduleEntryForm
from .models import CoffeeHourParticipant, FastingWeekNote, MinistryScheduleEntry, user_phone
from .notify import coffee_entry_recipients, send_coffee_hour_reminder
from .views_common import back, detail_url, form_error_text, get_ministry


def _day_label(day):
    return coffee.ru_short_date(day) if (get_language() or "ru").startswith("ru") else coffee.en_short_date(day)


# ── The rota, for either page ───────────────────────────────────────────────

def coffee_rota_context(request, ministry, next_url):
    """Everything ``ministries/_coffee_rota.html`` needs.

    Anyone sees the duties, the weeks and the names; members also see phone
    numbers and the handout; leaders manage the volunteer list, move people
    between Sundays, the cycles and the fasting notes.
    """
    user = getattr(request, "user", None) or AnonymousUser()
    can_manage = ministry.is_leader(user)
    can_see_contacts = ministry.is_member(user)
    today = timezone.localdate()
    schedule = list(ministry.schedule_entries.filter(date__gte=coffee.week_start(coffee.next_sunday(today)))
                    .prefetch_related("coffee_assignments__participant__user")
                    .select_related("person", "second_person").order_by("date"))
    volunteers = list(coffee.volunteers(ministry))
    one_turn = bool(ministry.one_turn_per_cycle)
    cycle = coffee.cycle_progress(ministry, [v for v in volunteers if v.is_active]) if one_turn else None
    for volunteer in volunteers:
        volunteer.served_this_cycle = bool(cycle) and volunteer.pk in cycle["served"]
    coffee.flag_duplicates(volunteers)

    # One row of the roster is edited at a time (``?edit=<pk>``): building a
    # form for every volunteer is most of the page's weight on a long list.
    editing = None
    if can_manage:
        try:
            wanted = int(request.GET.get("edit") or 0)
        except (TypeError, ValueError):
            wanted = 0
        editing = next((v for v in volunteers if v.pk == wanted), None)

    weeks = coffee.build_weeks(ministry, entries=schedule)
    # Someone already down for a coming Sunday of the current cycle is not
    # offered again; Sundays planned before a new cycle opened don't count.
    cycle_from = ministry.cycle_started_on if one_turn else None
    scheduled_on = {}
    for week in weeks:
        if cycle_from and week["sunday"] < cycle_from:
            continue
        for participant_id in week["assigned_ids"]:
            scheduled_on.setdefault(participant_id, week["sunday"])
    for volunteer in volunteers:
        volunteer.scheduled_on = scheduled_on.get(volunteer.pk)
    pool_available = [v for v in volunteers
                      if v.is_active and not v.scheduled_on and not v.served_this_cycle]
    pool_unavailable = [v for v in volunteers if v not in pool_available]

    mine = set()
    if getattr(user, "is_authenticated", False):
        mine = {v.pk for v in volunteers if v.user_id == user.pk}
    for week in weeks:
        week["mine"] = bool(mine.intersection(week["assigned_ids"]))
        week["is_planned"] = bool(week["assigned_ids"] or (week["entry"] and week["entry"].team_label))
        # Phone numbers belong to the team: members see them, guests do not.
        week["people"] = [{"participant": a.participant, "name": a.participant.display_name,
                           "phone": a.participant.contact_phone if can_see_contacts else "",
                           "mine": a.participant_id in mine}
                          for a in week["assignments"]]
    my_turns = [week for week in weeks if week["mine"]]
    empty_weeks = sum(1 for week in weeks if not week["is_planned"])
    roster_open = bool(editing) or request.GET.get("roster") == "open"
    return {
        "ministry": ministry,
        "weeks": weeks,
        "past_weeks": (ministry.schedule_entries.filter(date__lt=today)
                       .select_related("person", "second_person").order_by("-date")[:12]),
        "duties": coffee.duties(),
        "todo_items": coffee.todo_items(),
        "volunteers": volunteers,
        "active_count": sum(1 for v in volunteers if v.is_active),
        "volunteer_form": CoffeeHourVolunteerForm(ministry=ministry) if can_manage else None,
        "editing_volunteer": editing,
        "volunteer_edit_form": (CoffeeHourVolunteerForm(instance=editing, ministry=ministry,
                                                        include_user_field=False)
                                if editing is not None else None),
        "roster_open": roster_open,
        "people_per_sunday": coffee.team_size(ministry),
        "weeks_ahead": coffee.DEFAULT_WEEKS_AHEAD,
        "one_turn_per_cycle": one_turn,
        "cycle_served": len(cycle["served"]) if cycle else 0,
        "cycle_size": cycle["size"] if cycle else 0,
        "cycle_remaining": len(cycle["remaining"]) if cycle else 0,
        "cycle_complete": bool(cycle and cycle["complete"]),
        "pool_available": pool_available,
        "pool_unavailable": pool_unavailable,
        "my_turns": my_turns,
        "empty_weeks": empty_weeks,
        "alert_shown": bool(can_manage and one_turn and cycle and cycle["complete"] and empty_weeks),
        "cycle_started_on": ministry.cycle_started_on,
        "next_url": next_url,
        "can_see_contacts": can_see_contacts,
        "can_manage": can_manage,
    }


def _coffee_back(request, ministry, fragment=""):
    return back(request, ministry, fragment)


def _roster_back(request, ministry, volunteer_pk=None):
    """Back to the roster, still open, at the row that was acted on."""
    anchor = f"#volunteer-{volunteer_pk}" if volunteer_pk else "#volunteers"
    return back(request, ministry, f"?roster=open{anchor}")


def _sunday(raw):
    try:
        return date.fromisoformat((raw or "").strip())
    except ValueError:
        raise Http404("Bad date.")


def _coffee_leader(request, slug):
    """The ministry, if it is a Coffee Hour one and the user leads it."""
    ministry = get_ministry(slug)
    if not ministry.is_coffee_hour or not ministry.is_leader(request.user):
        return ministry, False
    return ministry, True


def _volunteer(ministry, pk):
    try:
        pk = int(pk)
    except (TypeError, ValueError):
        raise Http404
    return get_object_or_404(CoffeeHourParticipant.objects.select_related("user"), pk=pk, ministry=ministry)


# ── The plain schedule ──────────────────────────────────────────────────────

def _schedule_form_class(ministry):
    return CatechismScheduleForm if ministry.is_catechists else MinistryScheduleEntryForm


def _catechism_initial(ministry):
    """The next free Saturday, so a leader only picks the catechist and topic."""
    today = timezone.localdate()
    taken = set(ministry.schedule_entries.values_list("date", flat=True))
    saturday = today + timedelta(days=(5 - today.weekday()) % 7)
    while saturday in taken:
        saturday += timedelta(days=7)
    return {"date": saturday.isoformat()}


@login_required
def schedule_add(request, slug):
    ministry = get_ministry(slug)
    if not ministry.is_leader(request.user):
        return redirect("ministries:ministry_detail", slug=slug)
    FormClass = _schedule_form_class(ministry)
    if request.method == "POST":
        form = FormClass(request.POST, ministry=ministry)
        if form.is_valid():
            entry = form.save(commit=False)
            entry.ministry = ministry
            entry.save()
            messages.success(request, _("Запись добавлена в график."))
            return redirect(detail_url(ministry, "#schedule"))
    else:
        initial = _catechism_initial(ministry) if ministry.is_catechists else None
        form = FormClass(ministry=ministry, initial=initial)
    return render(request, "ministries/schedule_form.html", {
        "ministry": ministry, "form": form, "is_edit": False,
        "past_topics": _past_topics(ministry) if ministry.is_catechists else None,
    })


def _past_topics(ministry):
    """"Previously covered": what the catechism class has already been through."""
    return (ministry.schedule_entries.filter(date__lt=timezone.localdate())
            .select_related("person").order_by("-date")[:40])


@login_required
def schedule_edit(request, pk):
    entry = get_object_or_404(MinistryScheduleEntry.objects.select_related("ministry"), pk=pk)
    ministry = entry.ministry
    if not ministry.is_leader(request.user):
        return redirect("ministries:ministry_detail", slug=ministry.slug)
    FormClass = _schedule_form_class(ministry)
    if request.method == "POST":
        form = FormClass(request.POST, instance=entry, ministry=ministry)
        if form.is_valid():
            form.save()
            messages.success(request, _("Запись в графике изменена."))
            return redirect(detail_url(ministry, "#schedule"))
    else:
        form = FormClass(instance=entry, ministry=ministry)
    return render(request, "ministries/schedule_form.html", {
        "ministry": ministry, "form": form, "entry": entry, "is_edit": True,
        "past_topics": _past_topics(ministry) if ministry.is_catechists else None,
    })


@login_required
def schedule_delete(request, pk):
    entry = get_object_or_404(MinistryScheduleEntry.objects.select_related("ministry"), pk=pk)
    ministry = entry.ministry
    if request.method == "POST" and ministry.is_leader(request.user):
        entry.delete()
        messages.success(request, _("Запись удалена из графика."))
    return back(request, ministry, "#schedule")


@login_required
def schedule_generate(request, slug):
    ministry, allowed = _coffee_leader(request, slug)
    if not allowed:
        if ministry.is_leader(request.user):
            messages.error(request, _("Автоматическое заполнение есть только у трапезы."))
        return redirect("ministries:ministry_detail", slug=slug)
    if request.method == "POST":
        try:
            weeks = int(request.POST.get("weeks") or coffee.DEFAULT_WEEKS_AHEAD)
        except ValueError:
            weeks = coffee.DEFAULT_WEEKS_AHEAD
        weeks = max(1, min(weeks, 52))
        entries = coffee.generate_schedule(ministry, weeks=weeks)
        spent = ministry.one_turn_per_cycle and coffee.cycle_progress(ministry)["complete"]
        if entries and spent:
            messages.success(request, _(
                "Заполнено воскресений: %(n)d. На этом круг закончился — все уже дежурили. "
                "Чтобы заполнять дальше, начните новый круг.") % {"n": len(entries)})
        elif entries:
            messages.success(request, _(
                "Заполнено воскресений: %(n)d. Уже расписанные воскресенья не тронуты.") % {"n": len(entries)})
        elif not coffee.volunteers(ministry, active_only=True).exists():
            messages.error(request, _("Сначала добавьте добровольцев — в очереди никого нет."))
        elif spent:
            messages.info(request, _(
                "В этом круге все уже дежурили, назначать некого. "
                "Нажмите «Начать новый круг и заполнить»."))
        else:
            messages.info(request, _("Все воскресенья в этом промежутке уже расписаны."))
    return back(request, ministry, "#schedule")


@login_required
def schedule_clear(request, slug):
    ministry, allowed = _coffee_leader(request, slug)
    if not allowed:
        return redirect("ministries:ministry_detail", slug=slug)
    if request.method == "POST":
        deleted = ministry.schedule_entries.filter(date__gte=timezone.localdate()).count()
        ministry.schedule_entries.filter(date__gte=timezone.localdate()).delete()
        messages.success(request, _("Предстоящих записей удалено: %(n)d.") % {"n": deleted})
    return back(request, ministry, "#schedule")


@login_required
@require_POST
def schedule_remind(request, pk):
    entry = get_object_or_404(MinistryScheduleEntry.objects.select_related("ministry"), pk=pk)
    ministry = entry.ministry
    if not ministry.is_leader(request.user) or not ministry.is_coffee_hour:
        return redirect("ministries:ministry_detail", slug=ministry.slug)
    recipients = coffee_entry_recipients(entry)
    if not recipients:
        messages.warning(request, _("Ни у кого из дежурных этого воскресенья нет e-mail."))
    else:
        sent = send_coffee_hour_reminder(entry, recipients, request=request)
        messages.success(request, _(
            "Напоминание ушло одним письмом (адресатов: %(n)d) — дежурные могут ответить друг другу.")
            % {"n": sent})
    return back(request, ministry, f"#week-{coffee.week_start(entry.date).isoformat()}")


def schedule_pdf(request, slug):
    ministry = get_ministry(slug)
    if ministry.is_private and not ministry.is_member(request.user):
        return redirect("ministries:ministry_detail", slug=slug)
    if not ministry.is_coffee_hour:
        raise Http404
    from .pdf import coffee_schedule_pdf_response

    return coffee_schedule_pdf_response(ministry, coffee.build_weeks(ministry))


# ── Coffee Hour: the volunteer list ─────────────────────────────────────────

@login_required
@require_POST
def coffee_volunteer_add(request, slug):
    ministry, allowed = _coffee_leader(request, slug)
    if not allowed:
        return redirect("ministries:ministry_detail", slug=slug)
    form = CoffeeHourVolunteerForm(request.POST, ministry=ministry)
    if form.is_valid():
        volunteer = form.save(commit=False)
        volunteer.ministry = ministry
        volunteer.full_name = form.cleaned_data["full_name"]
        if not volunteer.order:
            last = coffee.volunteers(ministry).order_by("-order").first()
            volunteer.order = (last.order + 1) if last else 0
        volunteer.save()
        messages.success(request, _("%(name)s в списке добровольцев.") % {"name": volunteer.display_name})
        return _roster_back(request, ministry, volunteer.pk)
    messages.error(request, form_error_text(form))
    return _roster_back(request, ministry)


@login_required
@require_POST
def coffee_volunteer_edit(request, slug, pk):
    ministry, allowed = _coffee_leader(request, slug)
    if not allowed:
        return redirect("ministries:ministry_detail", slug=slug)
    volunteer = _volunteer(ministry, pk)
    form = CoffeeHourVolunteerForm(request.POST, instance=volunteer, ministry=ministry,
                                   include_user_field=False)
    if form.is_valid():
        volunteer = form.save(commit=False)
        volunteer.full_name = form.cleaned_data["full_name"]
        volunteer.save()
        # The rota text mirrors the name: push a rename out to their Sundays.
        for assignment in volunteer.assignments.select_related("entry"):
            coffee.sync_entry_names(assignment.entry)
        messages.success(request, _("%(name)s — сохранено.") % {"name": volunteer.display_name})
        return _roster_back(request, ministry, volunteer.pk)
    messages.error(request, form_error_text(form))
    return back(request, ministry, f"?edit={volunteer.pk}#volunteer-{volunteer.pk}")


@login_required
@require_POST
def coffee_volunteer_delete(request, slug, pk):
    ministry, allowed = _coffee_leader(request, slug)
    if not allowed:
        return redirect("ministries:ministry_detail", slug=slug)
    volunteer = _volunteer(ministry, pk)
    name = volunteer.display_name
    entries = [a.entry for a in volunteer.assignments.select_related("entry")]
    volunteer.delete()
    for entry in entries:
        if entry.coffee_assignments.exists():
            coffee.sync_entry_names(entry)
        else:
            entry.delete()
    messages.success(request, _("%(name)s больше нет в списке добровольцев.") % {"name": name})
    return _roster_back(request, ministry)


@login_required
@require_POST
def coffee_volunteer_served(request, slug, pk):
    """Count a volunteer in (or out of) this cycle by hand — for a Sunday that
    was covered without being written down."""
    ministry, allowed = _coffee_leader(request, slug)
    if not allowed:
        return redirect("ministries:ministry_detail", slug=slug)
    volunteer = _volunteer(ministry, pk)
    if request.POST.get("served") == "no":
        coffee.clear_served_mark(volunteer)
        messages.success(request, _("%(name)s снова ждёт своей очереди в этом круге.")
                         % {"name": volunteer.display_name})
    else:
        coffee.mark_served(volunteer)
        messages.success(request, _("%(name)s отмечен(а): в этом круге уже дежурил(а).")
                         % {"name": volunteer.display_name})
    return _roster_back(request, ministry, volunteer.pk)


# ── Coffee Hour: who serves which Sunday ────────────────────────────────────

def _assignment_response(request, ministry, day, message):
    """Drag-and-drop posts with fetch and wants JSON; the plain forms (which
    work with JavaScript off) want the page back."""
    if request.headers.get("X-Requested-With") == "XMLHttpRequest":
        entry = coffee.entry_for_date(ministry, day)
        return JsonResponse({
            "ok": True, "message": message,
            "names": [a.participant.display_name for a in entry.coffee_assignments.all()] if entry else [],
        })
    messages.success(request, message)
    return back(request, ministry, f"#week-{coffee.week_start(day).isoformat()}")


@login_required
@require_POST
def coffee_assign(request, slug):
    ministry, allowed = _coffee_leader(request, slug)
    if not allowed:
        return redirect("ministries:ministry_detail", slug=slug)
    day = _sunday(request.POST.get("date"))
    if not (request.POST.get("participant") or "").strip():
        return back(request, ministry, f"#week-{coffee.week_start(day).isoformat()}")
    volunteer = _volunteer(ministry, request.POST.get("participant"))
    coffee.assign(ministry, day, volunteer)
    return _assignment_response(request, ministry, day, _("%(name)s дежурит %(day)s.") % {
        "name": volunteer.display_name, "day": _day_label(day)})


@login_required
@require_POST
def coffee_unassign(request, slug):
    ministry, allowed = _coffee_leader(request, slug)
    if not allowed:
        return redirect("ministries:ministry_detail", slug=slug)
    day = _sunday(request.POST.get("date"))
    volunteer = _volunteer(ministry, request.POST.get("participant"))
    coffee.unassign_from_date(ministry, day, volunteer)
    return _assignment_response(request, ministry, day, _("%(name)s снят(а) с дежурства %(day)s.") % {
        "name": volunteer.display_name, "day": _day_label(day)})


def _matches_computed(data, day):
    """True when a submitted note says exactly what the site would say anyway."""
    from .fasting import computed_guidance

    computed = computed_guidance(day)

    def same(field, key):
        return (data.get(field) or "").strip() == (computed[key] or "").strip()

    return (bool(data.get("is_fast")) == bool(computed["is_fast"])
            and same("label_ru", "label_ru") and same("label_en", "label_en")
            and same("note_ru", "note_ru") and same("note_en", "note_en"))


@login_required
@require_POST
def coffee_fasting_note(request, slug):
    """Write (or clear) the fasting note shown on one Sunday."""
    ministry, allowed = _coffee_leader(request, slug)
    if not allowed:
        return redirect("ministries:ministry_detail", slug=slug)
    day = _sunday(request.POST.get("date"))
    note = FastingWeekNote.objects.filter(date=day).first()
    if request.POST.get("reset"):
        if note is not None:
            note.delete()
        messages.success(request, _("%(day)s — снова по церковному календарю.") % {"day": _day_label(day)})
    elif _matches_computed(request.POST, day):
        # The editor opens with the calendar's own words; saving them as they
        # are is not a hand-made note and must not freeze the text.
        if note is not None:
            note.delete()
        messages.info(request, _("%(day)s — без изменений, по календарю.") % {"day": _day_label(day)})
    else:
        form = FastingWeekNoteForm(request.POST, instance=note)
        if form.is_valid():
            note = form.save(commit=False)
            note.date = day
            note.save()
            messages.success(request, _("Пометка о посте на %(day)s сохранена.") % {"day": _day_label(day)})
        else:
            messages.error(request, form_error_text(form))
    return back(request, ministry, f"#week-{coffee.week_start(day).isoformat()}")


@login_required
@require_POST
def coffee_settings(request, slug):
    """"Everyone serves once per cycle", the team size and the cycle's start."""
    ministry, allowed = _coffee_leader(request, slug)
    if not allowed:
        return redirect("ministries:ministry_detail", slug=slug)
    ministry.one_turn_per_cycle = bool(request.POST.get("one_turn_per_cycle"))
    try:
        size = int(request.POST.get("team_size") or ministry.coffee_team_size)
    except ValueError:
        size = ministry.coffee_team_size
    ministry.coffee_team_size = max(1, min(size, 12))
    fields = ["one_turn_per_cycle", "coffee_team_size"]
    # Switching cycles on opens one; without a start the whole history of the
    # rota would count and everybody would be set aside at once.
    if ministry.one_turn_per_cycle and ministry.cycle_started_on is None:
        ministry.cycle_started_on = coffee.last_sunday()
        fields.append("cycle_started_on")
    typed = (request.POST.get("cycle_started_on") or "").strip()
    bad_date = False
    if typed:
        try:
            ministry.cycle_started_on = date.fromisoformat(typed)
        except ValueError:
            bad_date = True
        else:
            if "cycle_started_on" not in fields:
                fields.append("cycle_started_on")
    ministry.save(update_fields=fields)
    if "cycle_started_on" in fields:
        coffee.set_cycle_start(ministry, ministry.cycle_started_on)
    if bad_date:
        messages.error(request, _("Дату начала круга прочитать не удалось — она не изменена."))
    messages.success(request, _(
        "Теперь каждый дежурит один раз за круг: отдежуривший ждёт следующего круга.")
        if ministry.one_turn_per_cycle else _("Очередь снова идёт по кругу без перерывов."))
    return _roster_back(request, ministry)


@login_required
@require_POST
def coffee_new_cycle(request, slug):
    """Open the next cycle; with ``fill`` also fill the empty Sundays."""
    ministry, allowed = _coffee_leader(request, slug)
    if not allowed:
        return redirect("ministries:ministry_detail", slug=slug)
    coffee.start_new_cycle(ministry)
    fill = (request.POST.get("fill") or "").strip()
    if fill:
        try:
            weeks = max(1, min(int(fill), 52))
        except ValueError:
            weeks = coffee.DEFAULT_WEEKS_AHEAD
        entries = coffee.generate_schedule(ministry, weeks=weeks)
        messages.success(request, (_(
            "Начат новый круг, заполнено пустых воскресений: %(n)d. Расписанные воскресенья не тронуты.")
            % {"n": len(entries)}) if entries else _(
            "Начат новый круг — все добровольцы снова свободны. Пустых воскресений не осталось."))
        return back(request, ministry, "#schedule")
    messages.success(request, _(
        "Начат новый круг — все добровольцы снова свободны. Расписанные воскресенья не изменились."))
    return _roster_back(request, ministry)


@login_required
def coffee_handout(request, slug):
    """The printable bilingual handout, one sheet per Sunday.

    ``?date=YYYY-MM-DD`` prints one Sunday, otherwise the next few. It carries
    the team's phone numbers, so it is for members only.
    """
    ministry = get_ministry(slug)
    if not ministry.is_coffee_hour or not ministry.is_member(request.user):
        return redirect("ministries:ministry_detail", slug=slug)
    raw = request.GET.get("date")
    if raw:
        start, count = _sunday(raw), 1
    else:
        start = coffee.next_sunday()
        try:
            count = int(request.GET.get("weeks") or 4)
        except ValueError:
            count = 4
        count = max(1, min(count, 13))
    weeks = coffee.build_weeks(ministry, start=start, weeks=count)[:count]
    return render(request, "ministries/coffee_handout.html", {
        "ministry": ministry,
        "weeks": weeks,
        "duties": coffee.duty_pairs(),
        "todo_items": coffee.todo_pairs(),
        "intro_ru": (getattr(ministry, "handout_intro_ru", "") or ministry.handout_intro or "").strip(),
        "intro_en": (getattr(ministry, "handout_intro_en", "") or "").strip(),
        "leaders": coffee.leader_contacts(ministry),
        "is_leader": ministry.is_leader(request.user),
    })


@login_required
def coffee_person(request, slug, user_id):
    """A volunteer's contact card — only for people on this ministry's list,
    so it cannot be used to look up any account."""
    ministry = get_ministry(slug)
    if not ministry.is_coffee_hour or not ministry.is_member(request.user):
        return redirect("ministries:ministry_detail", slug=slug)
    participant = get_object_or_404(
        CoffeeHourParticipant.objects.select_related("user"),
        ministry=ministry, user_id=user_id, user__is_active=True)
    person = participant.user
    phones = []
    for number in (participant.phone, user_phone(person)):
        number = (number or "").strip()
        if number and number not in phones:
            phones.append(number)
    return render(request, "ministries/coffee_person.html", {
        "ministry": ministry, "participant": participant, "person": person,
        "phones": phones, "email": participant.contact_email,
    })


# ── The public Coffee Hour pages ────────────────────────────────────────────

def coffee_hour_schedule(request):
    """The parish's Coffee Hour page — one address for everyone.

    Visitors see the duties, the Sundays and the names; members and leaders,
    signed in, get contacts and the controls on the same page.
    """
    ministry = coffee.coffee_ministry()
    context = {"ministry": ministry, "generated_on": timezone.localdate(), "rota_public": True}
    if ministry is not None and not (ministry.is_private and not ministry.is_member(request.user)):
        context.update(coffee_rota_context(request, ministry, next_url=request.path))
    elif ministry is not None:
        context["ministry_hidden"] = True
    return render(request, "ministries/coffee_hour.html", context)


def coffee_hour_schedule_pdf(request):
    ministry = coffee.coffee_ministry()
    if ministry is None or (ministry.is_private and not ministry.is_member(request.user)):
        raise Http404
    from .pdf import coffee_schedule_pdf_response

    return coffee_schedule_pdf_response(ministry, coffee.build_weeks(ministry))


def coffee_hour_schedule_print(request):
    """Four to eight Sundays on one printed page, Russian with English.

    Phone numbers are shown to members only, and they can leave them off for
    a copy pinned where visitors read it (``?phones=0``).
    """
    ministry = coffee.coffee_ministry()
    if ministry is None or (ministry.is_private and not ministry.is_member(request.user)):
        return redirect("ministries:coffee_hour_schedule")
    start = None
    raw = (request.GET.get("from") or "").strip()
    if raw:
        try:
            start = date.fromisoformat(raw)
        except ValueError:
            start = None
    sheet = coffee.print_sheet(ministry, start=start,
                               weeks=request.GET.get("weeks") or coffee.SHEET_DEFAULT_WEEKS)
    can_see_phones = ministry.is_member(request.user)
    with_phones = can_see_phones and request.GET.get("phones") != "0"
    first = coffee.next_sunday()
    options = [first + timedelta(weeks=i) for i in range(13)]
    if sheet["start"] not in options:
        options.insert(0, sheet["start"])
    today = timezone.localdate()
    from .notify import absolute

    online = absolute(reverse("ministries:coffee_hour_schedule"), request).split("://", 1)[-1]
    if online.startswith("www."):
        online = online[4:]
    return render(request, "ministries/coffee_hour_sheet.html", {
        "ministry": ministry,
        "sheet": sheet,
        "with_phones": with_phones,
        "can_see_phones": can_see_phones,
        "week_choices": sorted(set(coffee.SHEET_WEEK_CHOICES) | {sheet["weeks"]}),
        "start_choices": [(d.isoformat(), coffee.ru_short_date(d)) for d in options],
        "online_url": online,
        "printed_on_ru": coffee.ru_date(today),
        "printed_on_en": f"{today:%B} {today.day}, {today.year}",
    })
