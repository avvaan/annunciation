"""The ministry list, the ministry page and the actions every member uses.

Leader tools live in ``manage_views`` (members, content, tasks, gallery),
``schedule_views`` (the rota and Coffee Hour) and ``care_views`` (attendance,
catechesis, sponsors); accounts in ``account_views``.
"""

from itertools import chain

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db.models import Count, Q
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext as _

from events.models import Event

from .access import visible_document_qs
from .forms import (
    CatechumenForm,
    CatechumenUpdateForm,
    MinistryCommentForm,
    MinistryJoinForm,
    MinistryPhotoForm,
    MinistryScheduleEntryForm,
    MinistrySupplyRequestForm,
    MinistryTopicForm,
)
from .models import (
    Inquirer,
    Ministry,
    MinistryDocument,
    MinistryMembership,
    MinistryReport,
    MinistrySupplyRequest,
    MinistryTopic,
)
from .notify import (
    notify_join_approved,
    notify_join_request,
    notify_new_comment,
    notify_new_member,
    notify_new_topic,
    notify_supply_request,
)
from .views_common import get_ministry, public_album, save_attachments, serve_file

# Re-exported so ``ministries.urls`` keeps importing sign-up from here.
from .account_views import signup  # noqa: F401,E402


def ministry_list(request):
    ministries = Ministry.objects.filter(is_active=True).prefetch_related("leaders")
    my_ids = set()
    if request.user.is_authenticated:
        my_ids = set(
            MinistryMembership.objects.filter(
                user=request.user, status=MinistryMembership.Status.ACTIVE
            ).values_list("ministry_id", flat=True)
        )
        my_ids |= set(request.user.led_ministries.values_list("id", flat=True))
    return render(request, "ministries/ministry_list.html", {
        "my_ministries": [m for m in ministries if m.id in my_ids],
        "other_ministries": [m for m in ministries if m.id not in my_ids],
    })


def _handle_detail_post(request, ministry, is_member, is_leader):
    """The forms posted to the ministry page itself (kept from the first
    version of the portal, so old bookmarks and forms keep working)."""
    if "submit_topic" in request.POST and is_member:
        form = MinistryTopicForm(request.POST, request.FILES)
        if form.is_valid():
            topic = form.save(commit=False)
            topic.ministry = ministry
            topic.author = request.user
            topic.save()
            save_attachments(request, topic=topic)
            notify_new_topic(topic, request=request)
            return redirect("ministries:topic_detail", pk=topic.pk), None
        return None, ("topic_form", form)
    if "submit_photo" in request.POST and is_member:
        form = MinistryPhotoForm(request.POST, request.FILES)
        if form.is_valid():
            photo = form.save(commit=False)
            photo.ministry = ministry
            photo.uploaded_by = request.user
            photo.save()
            return redirect("ministries:ministry_detail", slug=ministry.slug), None
        return None, ("photo_form", form)
    if "submit_supply" in request.POST and is_member:
        form = MinistrySupplyRequestForm(request.POST)
        if form.is_valid():
            supply = form.save(commit=False)
            supply.ministry = ministry
            supply.requested_by = request.user
            supply.save()
            notify_supply_request(supply, request=request)
            return redirect("ministries:ministry_detail", slug=ministry.slug), None
        return None, ("supply_form", form)
    if "submit_schedule" in request.POST and is_leader:
        form = MinistryScheduleEntryForm(request.POST, ministry=ministry)
        if form.is_valid():
            entry = form.save(commit=False)
            entry.ministry = ministry
            entry.save()
            return redirect("ministries:ministry_detail", slug=ministry.slug), None
        return None, ("schedule_form", form)
    return None, None


def ministry_detail(request, slug):
    ministry = get_ministry(slug)
    user = request.user
    is_member = ministry.is_member(user)
    is_leader = ministry.is_leader(user)
    membership = ministry.membership_for(user)

    if ministry.is_private and not is_member:
        return render(request, "ministries/ministry_locked.html", {
            "ministry": ministry, "membership": membership})

    bound = {}
    if request.method == "POST" and user.is_authenticated:
        response, failed = _handle_detail_post(request, ministry, is_member, is_leader)
        if response is not None:
            return response
        if failed:
            bound[failed[0]] = failed[1]

    today = timezone.localdate()
    context = {
        "ministry": ministry,
        "is_member": is_member,
        "is_leader": is_leader,
        "membership": membership,
        "documents": visible_document_qs(ministry.documents.all(), ministry, user),
        "reports": visible_document_qs(ministry.reports.all(), ministry, user),
        "schedule_entries": ministry.schedule_entries.filter(date__gte=today)
        .select_related("person", "second_person")[:10],
    }

    # Гостю — витрина: рассказ, ближайший график, открытые фотографии.
    if not is_member:
        context["photos"] = ministry.photos.filter(is_public=True)[:12]
        context["events"] = Event.objects.upcoming(today).filter(ministry=ministry)[:6]
        context["gallery_album"] = public_album(ministry)
        return render(request, "ministries/ministry_public.html", context)

    # Участнику — рабочая страница.
    context.update(_work_context(request, ministry, is_leader, today))
    context.update({
        "topic_form": bound.get("topic_form") or MinistryTopicForm(),
        "photo_form": bound.get("photo_form") or MinistryPhotoForm(),
        "supply_form": bound.get("supply_form") or MinistrySupplyRequestForm(),
        "schedule_form": bound.get("schedule_form") or MinistryScheduleEntryForm(ministry=ministry),
    })
    return render(request, "ministries/ministry_work.html", context)


def _work_context(request, ministry, is_leader, today):
    """Everything the members' page shows besides the basic lists."""
    from council.models import ActionItem

    from .followup import FOLLOWUP_MISS_THRESHOLD, attendance_stats

    user = request.user
    schedule = list(ministry.schedule_entries.filter(date__gte=today)
                    .select_related("person", "second_person").order_by("date"))
    past_schedule = list(ministry.schedule_entries.filter(date__lt=today)
                         .select_related("person", "second_person").order_by("-date")[:30])

    show_catechumens = ministry.shows_catechumens
    catechumens = baptized = inquirers = None
    update_forms = {}
    if show_catechumens:
        catechumens = ministry.catechumens.filter(baptized_on__isnull=True).select_related("mentor")
        baptized = (ministry.catechumens.filter(baptized_on__isnull=False)
                    .select_related("mentor").order_by("-baptized_on", "name"))
        # Enquiries that arrived before any ministry kept the list have no
        # ministry of their own; show them here rather than only in the admin.
        inquirers = (Inquirer.objects.filter(Q(ministry=ministry) | Q(ministry__isnull=True))
                     .exclude(status=Inquirer.STATUS_ARCHIVED).select_related("catechumen"))
        if is_leader:
            update_forms = {c.pk: CatechumenUpdateForm(instance=c, ministry=ministry,
                                                       prefix=f"cat{c.pk}")
                            for c in chain(catechumens, baptized)}

    tasks = (ministry.action_items.filter(status=ActionItem.Status.OPEN)
             .select_related("assignee", "ministry_project"))
    if not is_leader:
        tasks = tasks.filter(assignee=user)

    show_sponsors = ministry.keeps_sponsor_list
    sponsor_list = list(ministry.sponsors.all()) if show_sponsors else []

    is_followup = ministry.is_followup
    followup_stats = attendance_stats(ministry) if is_followup else None

    context = {
        "projects": ministry.projects.select_related("owner"),
        "topics": ministry.topics.select_related("author").annotate(n_comments=Count("comments")),
        "photos": ministry.photos.all()[:8],
        "photo_count": ministry.photos.count(),
        "gallery_album": public_album(ministry),
        # The ministry's own events, shown or not on the public site: members
        # see them all. Not for the catechists and the follow-up ministry,
        # whose dates are the schedule itself (as in St Nina).
        "events": ministry.events.filter(date__gte=today).order_by("date", "time"),
        "can_add_events": is_leader and not ministry.is_catechists and not is_followup,
        "schedule": schedule,
        "past_schedule": past_schedule,
        "supply_requests": ministry.supply_requests.filter(
            status=MinistrySupplyRequest.Status.OPEN).select_related("requested_by"),
        "pending_members": ministry.memberships.filter(
            status=MinistryMembership.Status.PENDING).select_related("user") if is_leader else [],
        "member_count": ministry.memberships.filter(status=MinistryMembership.Status.ACTIVE).count(),
        "is_coffee_hour": ministry.is_coffee_hour,
        "is_catechists": ministry.is_catechists,
        "is_followup": is_followup,
        "show_catechumens": show_catechumens,
        "catechumens": catechumens,
        "baptized_catechumens": baptized,
        "inquirers": inquirers,
        "catechumen_form": CatechumenForm() if show_catechumens else None,
        "catechumen_update_forms": update_forms,
        "tasks": tasks,
        "show_sponsors": show_sponsors,
        "sponsor_count": len(sponsor_list),
        "sponsor_open_count": sum(1 for s in sponsor_list if not s.is_closed),
        "sponsor_follow_ups": [s for s in sponsor_list if s.needs_follow_up],
        "service_weekends": ministry.service_weekends.all()[:20] if is_followup else None,
        "followup_stats": followup_stats,
        "followup_needed": [s for s in followup_stats if s["needs_followup"]] if followup_stats else [],
        "followup_threshold": FOLLOWUP_MISS_THRESHOLD,
    }
    if ministry.is_coffee_hour:
        from .schedule_views import coffee_rota_context

        context.update(coffee_rota_context(
            request, ministry, next_url=reverse("ministries:ministry_detail", args=[ministry.slug])))
    return context


# ── Membership: join, leave, approve ────────────────────────────────────────

@login_required
def ministry_join(request, slug):
    ministry = get_ministry(slug)
    if request.method != "POST":
        return redirect("ministries:ministry_detail", slug=slug)
    if ministry.is_member(request.user):
        messages.info(request, _("Вы уже участвуете в этом служении."))
        return redirect("ministries:ministry_detail", slug=slug)
    form = MinistryJoinForm(request.POST)
    message = form.data.get("message", "").strip()
    membership, created = MinistryMembership.objects.get_or_create(
        ministry=ministry, user=request.user, defaults={"message": message})
    if created:
        notify_join_request(membership, request=request)
        messages.success(request, _("Заявка отправлена, лидер служения её рассмотрит."))
    else:
        messages.info(request, _("Заявка уже отправлена и ждёт решения."))
    return redirect("ministries:ministry_detail", slug=slug)


@login_required
def ministry_leave(request, slug):
    ministry = get_object_or_404(Ministry, slug=slug)
    if request.method == "POST":
        MinistryMembership.objects.filter(ministry=ministry, user=request.user).delete()
        ministry.leaders.remove(request.user)
        messages.info(request, _("Вы вышли из служения."))
    return redirect("ministries:ministry_detail", slug=slug)


@login_required
def membership_approve(request, pk):
    membership = get_object_or_404(MinistryMembership.objects.select_related("ministry", "user"), pk=pk)
    ministry = membership.ministry
    if request.method == "POST" and ministry.is_leader(request.user):
        membership.status = MinistryMembership.Status.ACTIVE
        membership.approved_by = request.user
        membership.approved_at = timezone.now()
        membership.save()
        notify_join_approved(membership, request=request)
        notify_new_member(membership, request=request)
        messages.success(request, _("%(name)s принят(а) в служение.") % {
            "name": membership.user.get_full_name() or membership.user.username})
    if request.POST.get("next") == "members":
        return redirect("ministries:ministry_members", slug=ministry.slug)
    return redirect("ministries:ministry_detail", slug=ministry.slug)


# ── Discussion ──────────────────────────────────────────────────────────────

@login_required
def topic_detail(request, pk):
    topic = get_object_or_404(MinistryTopic.objects.select_related("ministry", "author"), pk=pk)
    ministry = topic.ministry
    if not ministry.is_member(request.user):
        return render(request, "ministries/ministry_locked.html", {
            "ministry": ministry, "membership": ministry.membership_for(request.user)})

    if request.method == "POST":
        form = MinistryCommentForm(request.POST, request.FILES)
        has_files = bool(request.FILES.getlist("attachments"))
        if form.is_valid() and ((form.cleaned_data.get("body") or "").strip() or has_files):
            comment = form.save(commit=False)
            comment.topic = topic
            comment.author = request.user
            comment.save()
            save_attachments(request, comment=comment)
            notify_new_comment(comment, request=request)
            return redirect(reverse("ministries:topic_detail", args=[pk]) + "#bottom")
        if form.is_valid():
            form.add_error("body", _("Напишите ответ или приложите файл."))
    else:
        form = MinistryCommentForm()

    return render(request, "ministries/topic_detail.html", {
        "topic": topic,
        "ministry": ministry,
        "comments": topic.comments.select_related("author").prefetch_related("attachments"),
        "form": form,
        "is_leader": ministry.is_leader(request.user),
    })


# ── Supplies ────────────────────────────────────────────────────────────────

@login_required
def supply_toggle(request, pk):
    supply = get_object_or_404(MinistrySupplyRequest.objects.select_related("ministry"), pk=pk)
    if request.method == "POST" and supply.ministry.is_leader(request.user):
        supply.status = MinistrySupplyRequest.Status.DONE
        supply.save(update_fields=["status"])
        messages.success(request, _("«%(item)s» — куплено.") % {"item": supply.item})
    return redirect(reverse("ministries:ministry_detail", args=[supply.ministry.slug]) + "#work")


# ── Private files ───────────────────────────────────────────────────────────

@login_required
def document_download(request, pk):
    doc = get_object_or_404(MinistryDocument.objects.select_related("ministry"), pk=pk)
    if not visible_document_qs(MinistryDocument.objects.filter(pk=pk), doc.ministry, request.user).exists():
        raise Http404
    return serve_file(doc.file)


@login_required
def report_download(request, pk):
    report = get_object_or_404(MinistryReport.objects.select_related("ministry"), pk=pk)
    if not visible_document_qs(MinistryReport.objects.filter(pk=pk), report.ministry, request.user).exists():
        raise Http404
    return serve_file(report.file)
