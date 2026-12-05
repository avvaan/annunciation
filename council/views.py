import datetime
import hmac
import json
import logging

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.core.files.base import ContentFile
from django.db.models import F, Q
from django.http import FileResponse, Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from ministries.models import Ministry, MinistryMembership

from .access import (
    account_approver_required,
    approved_parishioner_required,
    can_approve_accounts,
    can_send_mailings,
    council_member_required,
    is_council_member,
    mailing_sender_required,
    portal_member_required,
    targetable_ministries,
    visible_queryset,
)
from .email_utils import (
    notify_office_new_request,
    notify_task_assigned,
    notify_user_approved,
    notify_user_declined,
    send_group_email,
    site_url,
)
from .forms import (
    ActionItemForm,
    AudioUploadForm,
    CouncilProjectForm,
    DashboardTaskForm,
    MailingForm,
    MeetingDocumentForm,
    MeetingForm,
    MembershipRequestForm,
    ProtocolForm,
    ReportForm,
)
from .models import (
    GROUP_COUNCIL,
    GROUP_PARISHIONER,
    ActionItem,
    AudioRecording,
    CouncilProject,
    GroupMailing,
    GroupMailingAttachment,
    Meeting,
    MeetingDocument,
    MembershipRequest,
    Protocol,
    Report,
)

logger = logging.getLogger(__name__)

# Largest single attachment a group mailing takes.
MAX_ATTACH_BYTES = 25 * 1024 * 1024


# ---------------------------------------------------------------- access flow

@login_required
def pending(request):
    """Shown to a signed-in user whose request has not been approved yet."""
    req = MembershipRequest.objects.filter(user=request.user).first()
    return render(request, "council/pending.html", {"membership_request": req})


@login_required
def request_access(request):
    """Ask the council for portal access."""
    existing = MembershipRequest.objects.filter(user=request.user).first()
    if existing:
        return redirect("council:pending")

    if request.method == "POST":
        form = MembershipRequestForm(request.POST)
        if form.is_valid():
            req = form.save(commit=False)
            req.user = request.user
            req.save()
            notify_office_new_request(req, base=site_url(request))
            messages.success(request, "Заявка отправлена. Совет её рассмотрит.")
            return redirect("council:pending")
    else:
        form = MembershipRequestForm()
    return render(request, "council/request_access.html", {"form": form})


@account_approver_required
def approvals(request):
    """Queue of registrations waiting for a decision."""
    pending_requests = MembershipRequest.objects.filter(
        status=MembershipRequest.Status.PENDING
    ).select_related("user")

    if request.method == "POST":
        req = get_object_or_404(MembershipRequest, pk=request.POST.get("request_id"))
        action = request.POST.get("action")
        if action in ("parishioner", "council"):
            _approve_request(request, req, as_council=action == "council")
        elif action == "reject":
            _decline_request(request, req)
        return redirect("council:approvals")

    return render(request, "council/approvals.html", {"requests": pending_requests})


def _approve_request(request, req, as_council=False):
    """Approve a membership request and tell the person.

    Only a council member (or superuser) may grant the council tier; anyone
    else who may approve accounts grants parishioner access."""
    if as_council and not is_council_member(request.user):
        messages.error(request, "Принять в совет может только член совета.")
        return False
    req.status = MembershipRequest.Status.APPROVED
    req.is_council_member = as_council
    req.approved_by = request.user
    req.approved_at = timezone.now()
    req.save()
    notify_user_approved(req, base=site_url(request))
    messages.success(request, f"{req.user} принят(а).")
    return True


def _decline_request(request, req):
    req.status = MembershipRequest.Status.REJECTED
    req.save()
    notify_user_declined(req, base=site_url(request))
    messages.info(request, f"Заявка {req.user} отклонена.")


@require_POST
@account_approver_required
def approval_approve(request, pk):
    req = get_object_or_404(MembershipRequest.objects.select_related("user"), pk=pk)
    if req.status != MembershipRequest.Status.APPROVED:
        _approve_request(request, req, as_council=request.POST.get("tier") == "council")
    return redirect("council:approvals")


@require_POST
@account_approver_required
def approval_decline(request, pk):
    req = get_object_or_404(MembershipRequest.objects.select_related("user"), pk=pk)
    if req.status == MembershipRequest.Status.PENDING:
        _decline_request(request, req)
    return redirect("council:approvals")


# ------------------------------------------------------------------ dashboard

@portal_member_required
def dashboard(request):
    today = timezone.now().date()
    user = request.user
    is_council = is_council_member(user)

    upcoming = Meeting.objects.filter(
        status=Meeting.Status.PLANNED, date__gte=today
    ).order_by("date")[:3]

    my_tasks = ActionItem.objects.filter(
        assignee=user, status=ActionItem.Status.OPEN
    ).select_related("meeting", "ministry")[:8]

    context = {
        "upcoming_meetings": upcoming,
        "recent_protocols": visible_queryset(Protocol.objects.all(), user)[:5],
        "recent_reports": visible_queryset(Report.objects.all(), user)[:5],
        "my_tasks": my_tasks,
        "overdue_count": sum(1 for t in my_tasks if t.is_overdue),
        "is_council": is_council,
        "can_approve": can_approve_accounts(user),
        "can_mail": can_send_mailings(user),
        "pending_count": MembershipRequest.objects.filter(
            status=MembershipRequest.Status.PENDING
        ).count() if can_approve_accounts(user) else 0,
    }
    if is_council:
        # "This Sunday" (services, readings, sermon ideas), the week's
        # birthdays and a pointer to the council's own page.
        from . import sunday

        service_date = sunday.next_sunday(today)
        context.update({
            "sunday_brief": sunday.sunday_brief(service_date),
            "birthday_service_date": service_date,
            "birthday_week_end": service_date + datetime.timedelta(
                days=sunday.BIRTHDAY_WINDOW_DAYS - 1),
            "birthday_reminders": sunday.week_birthdays(service_date),
            "council_open_tasks": ActionItem.objects.filter(
                status=ActionItem.Status.OPEN, ministry__isnull=True).count(),
            "active_projects": CouncilProject.objects.exclude(
                status=CouncilProject.Status.DONE).count(),
            "sermon_enabled": bool(getattr(settings, "ANTHROPIC_API_KEY", "")),
        })
    return render(request, "council/dashboard.html", context)


@require_POST
@council_member_required
def sermon_ideas(request):
    """AI help preparing the coming Sunday's homily (JSON for the dashboard)."""
    from . import ai_sermon, sunday

    service_date = sunday.next_sunday(timezone.localdate())
    calendar = sunday.liturgical_calendar(service_date)
    if request.POST.get("reading", "gospel") == "epistle":
        reading_text = sunday.reading_plain_text(calendar.get("epistle_readings"))
        reading_reference = calendar.get("epistle", "")
        reading_label = "Апостол"
    else:
        reading_text = sunday.reading_plain_text(calendar.get("gospel_readings"))
        reading_reference = calendar.get("gospel", "")
        reading_label = "Евангелие"
    action = request.POST.get("action") or "ideas"
    question = (request.POST.get("question") or "").strip()
    summary = (request.POST.get("summary") or "").strip()
    try:
        parsed_history = json.loads(request.POST.get("history") or "[]")
    except json.JSONDecodeError:
        parsed_history = []
    history = []
    if isinstance(parsed_history, list):
        for item in parsed_history[-8:]:
            if not isinstance(item, dict):
                continue
            role = item.get("role")
            content = (item.get("content") or "").strip()
            if role in {"user", "assistant"} and content:
                history.append({"role": role, "content": content[:2500]})
    kwargs = {
        "reading_reference": reading_reference,
        "reading_label": reading_label,
        "feast": calendar.get("title", ""),
        "epistle": calendar.get("epistle", ""),
        "gospel": calendar.get("gospel", ""),
    }
    try:
        if action == "summary":
            text = ai_sermon.sermon_summary(reading_text, history=history, **kwargs)
        elif action == "blog":
            text = ai_sermon.sermon_blog_from_summary(reading_text, summary, **kwargs)
        elif question:
            text = ai_sermon.sermon_followup(reading_text, question, history=history, **kwargs)
        else:
            text = ai_sermon.sermon_ideas(reading_text, **kwargs)
    except ai_sermon.SermonAIError as exc:
        return JsonResponse({"ok": False, "error": str(exc)})
    except Exception:  # noqa: BLE001
        logger.exception("AI sermon ideas failed")
        return JsonResponse({"ok": False, "error": "Сервис ИИ не ответил. Попробуйте ещё раз."})
    return JsonResponse({"ok": True, "text": text})


# --------------------------------------------------------------- council page

def _assign_council_task(request, task_form, back):
    """Save the "assign a task" form; a redirect on success, None to redraw."""
    if task_form.is_valid():
        task = task_form.save()
        notify_task_assigned(task, assigned_by=request.user, base=site_url(request))
        messages.success(request, f"Поручение «{task.title}» назначено.")
        return redirect(back)
    messages.error(request, "Исправьте форму поручения и попробуйте ещё раз.")
    return None


def _user_phone(user):
    mr = getattr(user, "membership_request", None)
    if mr is not None and mr.phone:
        return mr.phone
    profile = getattr(user, "parish_profile", None)
    if profile is not None:
        return profile.mobile_phone or profile.home_phone
    return ""


def _council_roster():
    """The Council group, each with the phone the office has for them."""
    members = list(
        get_user_model().objects.filter(groups__name=GROUP_COUNCIL, is_active=True)
        .select_related("membership_request", "parish_profile")
        .order_by("first_name", "last_name", "username")
        .distinct()
    )
    for m in members:
        m.council_phone = _user_phone(m)
    return members


@council_member_required
def council_home(request):
    """The parish council's own page: who sits on it, when it meets, what it
    decided, what it owes and what it is planning."""
    task_form = DashboardTaskForm(request.POST or None)
    if request.method == "POST":
        done = _assign_council_task(request, task_form, "council:council_home")
        if done:
            return done

    today = timezone.now().date()
    upcoming = list(Meeting.objects.filter(
        status=Meeting.Status.PLANNED, date__gte=today
    ).order_by("date", "time")[:5])
    past_meetings = Meeting.objects.filter(
        Q(date__lt=today) | ~Q(status=Meeting.Status.PLANNED)
    ).exclude(status=Meeting.Status.CANCELLED).order_by("-date")[:4]
    # Council tasks only: a ministry's tasks belong on the ministry's page.
    open_tasks = list(ActionItem.objects.filter(
        status=ActionItem.Status.OPEN, ministry__isnull=True,
    ).select_related("assignee", "meeting").order_by(
        F("due_date").asc(nulls_last=True), "created_at"))
    projects = list(CouncilProject.objects.select_related("owner"))

    return render(request, "council/council_home.html", {
        "next_meeting": upcoming[0] if upcoming else None,
        "upcoming": upcoming,
        "past_meetings": past_meetings,
        "open_tasks": open_tasks,
        "overdue_count": sum(1 for t in open_tasks if t.is_overdue),
        "council_task_form": task_form,
        "recent_protocols": visible_queryset(
            Protocol.objects.select_related("meeting"), request.user)[:5],
        "recent_reports": visible_queryset(Report.objects.all(), request.user)[:5],
        "council_projects": projects,
        "active_project_count": sum(
            1 for p in projects if p.status != CouncilProject.Status.DONE),
        "council_members": _council_roster(),
        "is_council": True,
    })


@council_member_required
def council_project_add(request):
    if request.method == "POST":
        form = CouncilProjectForm(request.POST)
        if form.is_valid():
            form.save()
            messages.success(request, f"Проект «{form.cleaned_data['title']}» добавлен.")
            return redirect("council:council_home")
    else:
        form = CouncilProjectForm()
    return render(request, "council/council_project_form.html", {"form": form})


@council_member_required
def council_project_delete(request, pk):
    project = get_object_or_404(CouncilProject, pk=pk)
    if request.method == "POST":
        project.delete()
        messages.success(request, "Проект удалён.")
    return redirect("council:council_home")


# ------------------------------------------------------------------- meetings

@portal_member_required
def meeting_list(request):
    today = timezone.now().date()
    meetings = Meeting.objects.all()
    return render(request, "council/meeting_list.html", {
        "upcoming": meetings.filter(status=Meeting.Status.PLANNED, date__gte=today).order_by("date"),
        "past": meetings.exclude(status=Meeting.Status.PLANNED, date__gte=today),
        "is_council": is_council_member(request.user),
    })


@portal_member_required
def meeting_detail(request, pk):
    meeting = get_object_or_404(Meeting, pk=pk)
    user = request.user
    is_council = is_council_member(user)
    documents = visible_queryset(meeting.documents.all(), user)
    previous_meeting = (
        Meeting.objects.filter(date__lt=meeting.date).order_by("-date", "-time").first()
    )
    return render(request, "council/meeting_detail.html", {
        "meeting": meeting,
        "protocols": visible_queryset(meeting.protocols.all(), user),
        "documents": documents,
        "financial_docs": documents.filter(category=MeetingDocument.Category.FINANCIAL),
        "previous_meeting": previous_meeting,
        "tasks": meeting.action_items.all(),
        "is_council": is_council,
        "recordings": meeting.recordings.select_related("protocol") if is_council else None,
        "audio_form": AudioUploadForm() if is_council else None,
    })


@council_member_required
def meeting_record(request, meeting_pk):
    """Receive an in-browser recording, save it, then transcribe and draft inline.

    The recording is saved before processing, so it is never lost even if
    transcription fails or times out: ``process_audio --retry-failed`` (or
    the admin action) picks it up again."""
    meeting = get_object_or_404(Meeting, pk=meeting_pk)
    blob = request.FILES.get("audio")
    if request.method != "POST" or not blob:
        return JsonResponse({"ok": False, "error": "Запись не получена."}, status=400)
    from .ai_minutes import MAX_UPLOAD_BYTES, process_recording

    if blob.size > MAX_UPLOAD_BYTES:
        limit_mb = MAX_UPLOAD_BYTES // (1024 * 1024)
        return JsonResponse({
            "ok": False,
            "error": f"Запись больше {limit_mb} МБ. Записывайте заседание частями.",
        }, status=400)

    rec = AudioRecording.objects.create(meeting=meeting, file=blob, uploaded_by=request.user)
    try:
        protocol = process_recording(rec)
    except Exception as exc:  # noqa: BLE001 — the recording is saved; report for retry
        return JsonResponse({"ok": False, "queued": True, "error": str(exc)})
    return JsonResponse({
        "ok": True,
        "protocol_url": reverse("council:protocol_detail", args=[protocol.pk]),
        "title": protocol.title,
    })


@council_member_required
def meeting_audio_add(request, meeting_pk):
    """Upload an audio file; it is queued for ``process_audio`` (cron)."""
    meeting = get_object_or_404(Meeting, pk=meeting_pk)
    if request.method == "POST":
        form = AudioUploadForm(request.POST, request.FILES)
        if form.is_valid():
            AudioRecording.objects.create(
                meeting=meeting, file=form.cleaned_data["file"], uploaded_by=request.user,
            )
            messages.success(
                request,
                "Запись загружена и поставлена в очередь. Черновик протокола появится "
                "через несколько минут — обновите страницу.",
            )
        else:
            messages.error(request, form.errors.get("file", ["Не удалось загрузить файл."])[0])
    return redirect("council:meeting_detail", pk=meeting.pk)


@council_member_required
def meeting_document_add(request, meeting_pk):
    meeting = get_object_or_404(Meeting, pk=meeting_pk)
    if request.method == "POST":
        form = MeetingDocumentForm(request.POST, request.FILES)
        if form.is_valid():
            doc = form.save(commit=False)
            doc.meeting = meeting
            doc.uploaded_by = request.user
            doc.save()
            messages.success(request, f"«{doc.title}» загружен.")
            return redirect("council:meeting_detail", pk=meeting.pk)
    else:
        form = MeetingDocumentForm()
    return render(request, "council/document_form.html", {"form": form, "meeting": meeting})


@council_member_required
def meeting_document_delete(request, pk):
    doc = get_object_or_404(MeetingDocument, pk=pk)
    meeting_pk = doc.meeting_id
    if request.method == "POST":
        title = doc.title
        doc.file.delete(save=False)
        doc.delete()
        messages.success(request, f"«{title}» удалён.")
    return redirect("council:meeting_detail", pk=meeting_pk)


@council_member_required
def meeting_form(request, pk=None):
    meeting = get_object_or_404(Meeting, pk=pk) if pk else None
    if request.method == "POST":
        form = MeetingForm(request.POST, instance=meeting)
        if form.is_valid():
            meeting = form.save()
            messages.success(request, "Заседание сохранено.")
            return redirect("council:meeting_detail", pk=meeting.pk)
    else:
        form = MeetingForm(instance=meeting)
    return render(request, "council/meeting_form.html", {"form": form, "meeting": meeting})


# ------------------------------------------------------- protocols & reports

@portal_member_required
def protocol_list(request):
    return render(request, "council/protocol_list.html", {
        "protocols": visible_queryset(Protocol.objects.all(), request.user).select_related("meeting"),
        "is_council": is_council_member(request.user),
    })


@portal_member_required
def protocol_detail(request, pk):
    protocol = get_object_or_404(visible_queryset(Protocol.objects.all(), request.user), pk=pk)
    return render(request, "council/protocol_detail.html", {
        "protocol": protocol, "tasks": protocol.action_items.all(),
        "is_council": is_council_member(request.user),
        "recording": protocol.source_recording.first(),
    })


@council_member_required
def protocol_form(request, pk=None):
    protocol = get_object_or_404(Protocol, pk=pk) if pk else None
    if request.method == "POST":
        form = ProtocolForm(request.POST, request.FILES, instance=protocol)
        if form.is_valid():
            obj = form.save(commit=False)
            if not obj.created_by_id:
                obj.created_by = request.user
            obj.save()
            messages.success(request, "Протокол сохранён.")
            return redirect("council:protocol_detail", pk=obj.pk)
    else:
        form = ProtocolForm(instance=protocol)
    return render(request, "council/protocol_form.html", {"form": form, "protocol": protocol})


@portal_member_required
def report_list(request):
    reports = visible_queryset(Report.objects.all(), request.user)
    category = request.GET.get("category", "")
    if category in Report.Category.values:
        reports = reports.filter(category=category)
    else:
        category = ""
    return render(request, "council/report_list.html", {
        "reports": reports,
        "category": category,
        "categories": Report.Category.choices,
        "is_council": is_council_member(request.user),
    })


@council_member_required
def report_form(request, pk=None):
    report = get_object_or_404(Report, pk=pk) if pk else None
    if request.method == "POST":
        form = ReportForm(request.POST, request.FILES, instance=report)
        if form.is_valid():
            obj = form.save(commit=False)
            if not obj.created_by_id:
                obj.created_by = request.user
            obj.save()
            messages.success(request, "Отчёт сохранён.")
            return redirect("council:report_list")
    else:
        form = ReportForm(instance=report)
    return render(request, "council/report_form.html", {"form": form, "report": report})


# ---------------------------------------------------------------------- tasks

@portal_member_required
def task_list(request):
    tasks = ActionItem.objects.select_related("assignee", "meeting", "ministry")
    scope = request.GET.get("scope", "mine")
    if scope == "mine":
        tasks = tasks.filter(assignee=request.user)
    # Счёт открытых берётся до фильтра «показать выполненные»: заголовок
    # отвечает на вопрос «сколько за мной висит», а не «сколько строк на экране».
    open_count = tasks.filter(status=ActionItem.Status.OPEN).count()
    if request.GET.get("show") != "all":
        tasks = tasks.filter(status=ActionItem.Status.OPEN)
    return render(request, "council/task_list.html", {
        "tasks": tasks,
        "scope": scope,
        "show": request.GET.get("show", "open"),
        "open_count": open_count,
        "is_council": is_council_member(request.user),
    })


@council_member_required
def task_form(request, pk=None):
    task = get_object_or_404(ActionItem, pk=pk) if pk else None
    if request.method == "POST":
        form = ActionItemForm(request.POST, instance=task)
        if form.is_valid():
            form.save()
            messages.success(request, "Поручение сохранено.")
            return redirect("council:task_list")
    else:
        form = ActionItemForm(instance=task)
    return render(request, "council/task_form.html", {"form": form, "task": task})


@portal_member_required
def task_toggle(request, pk):
    task = get_object_or_404(ActionItem, pk=pk)
    if request.method == "POST" and (
        is_council_member(request.user) or task.assignee_id == request.user.id
    ):
        task.status = (
            ActionItem.Status.OPEN
            if task.status == ActionItem.Status.DONE
            else ActionItem.Status.DONE
        )
        task.save(update_fields=["status"])
    return redirect(request.META.get("HTTP_REFERER") or "council:task_list")


# ------------------------------------------------------------------- projects

@portal_member_required
def project_list(request):
    return render(request, "council/project_list.html", {
        "projects": CouncilProject.objects.select_related("owner"),
        "is_council": is_council_member(request.user),
    })


# -------------------------------------------------------------------- mailing

@mailing_sender_required
def mailing(request):
    user = request.user
    ministries = targetable_ministries(user)
    if request.method == "POST":
        form = MailingForm(request.POST, request.FILES, user=user)
        if form.is_valid():
            sent = _send_mailing(request, form)
            if sent is not None:
                messages.success(request, f"Отправлено получателям: {sent}.")
                return redirect("council:mailing")
    else:
        form = MailingForm(user=user)
    can_council = is_council_member(user)
    return render(request, "council/mailing.html", {
        "form": form,
        "ministries": ministries,
        "history": GroupMailing.objects.select_related("ministry", "sent_by")[:20],
        "can_council": can_council,
        "upcoming_meetings": Meeting.objects.filter(
            status=Meeting.Status.PLANNED, date__gte=timezone.localdate(),
        ).order_by("date")[:10] if can_council else [],
        "ai_enabled": bool(getattr(settings, "ANTHROPIC_API_KEY", "")),
    })


def _recipients_for(audience, ministry):
    """E-mail addresses for an audience, de-duplicated, active accounts only.

    "All approved parishioners" includes the council: a council member is a
    parishioner too, but sits in the council group instead."""
    User = get_user_model()
    if audience == GroupMailing.Audience.MINISTRY and ministry:
        users = User.objects.filter(
            Q(ministry_memberships__ministry=ministry,
              ministry_memberships__status=MinistryMembership.Status.ACTIVE)
            | Q(led_ministries=ministry)
        )
    elif audience == GroupMailing.Audience.COUNCIL:
        users = User.objects.filter(groups__name=GROUP_COUNCIL)
    elif audience == GroupMailing.Audience.PARISHIONERS:
        users = User.objects.filter(groups__name__in=[GROUP_COUNCIL, GROUP_PARISHIONER])
    else:
        return []
    emails = users.filter(is_active=True).values_list("email", flat=True)
    return sorted({e for e in emails if e})


def _send_mailing(request, form):
    """Send the mailing (BCC) and log it. Returns the count, or None on failure."""
    audience = form.cleaned_data["audience"]
    ministry = form.cleaned_data.get("ministry")
    subject = form.cleaned_data["subject"]
    body = form.cleaned_data["body"]
    recipients = _recipients_for(audience, ministry)
    if not recipients:
        messages.error(request, "Ни у кого в этой группе пока нет адреса e-mail.")
        return None

    attachments, saved = [], []
    for f in request.FILES.getlist("attachments"):
        if f.size > MAX_ATTACH_BYTES:
            messages.warning(request, f"«{f.name}» пропущен — больше 25 МБ.")
            continue
        data = f.read()
        attachments.append((f.name, data, f.content_type or "application/octet-stream"))
        saved.append((f.name, data))
    # Documents of the previous meeting, offered by the reminder builder.
    doc_ids = [i for i in request.POST.getlist("doc_ids") if str(i).isdigit()]
    if doc_ids and is_council_member(request.user):
        for doc in MeetingDocument.objects.filter(pk__in=doc_ids):
            try:
                with doc.file.open("rb") as fh:
                    attachments.append((
                        doc.file.name.rsplit("/", 1)[-1], fh.read(), "application/octet-stream",
                    ))
            except Exception:  # noqa: BLE001
                messages.warning(request, f"Не удалось приложить «{doc.title}».")

    user = request.user
    try:
        count = send_group_email(
            subject, body, recipients,
            reply_to=[user.email] if user.email else None,
            attachments=attachments,
        )
    except Exception:  # noqa: BLE001
        logger.exception("Group mailing failed")
        messages.error(request, "Отправить не удалось — попробуйте ещё раз.")
        return None

    mailing_obj = GroupMailing.objects.create(
        audience=audience, ministry=ministry, subject=subject, body=body,
        sent_by=user, recipient_count=count,
    )
    for name, data in saved:
        GroupMailingAttachment.objects.create(
            mailing=mailing_obj, file=ContentFile(data, name=name), original_name=name,
        )
    return count


def _resolve_audience(request):
    """(audience, ministry, error) from POST, checked against the user's rights."""
    user = request.user
    audience = request.POST.get("audience", "")
    ministry = None
    if audience == GroupMailing.Audience.MINISTRY:
        ministry = targetable_ministries(user).filter(pk=request.POST.get("ministry") or 0).first()
        ok = ministry is not None
    elif audience in (GroupMailing.Audience.COUNCIL, GroupMailing.Audience.PARISHIONERS):
        ok = user.is_superuser or is_council_member(user)
    else:
        ok = False
    return audience, ministry, None if ok else "Этой группе вы писать не можете."


def _audience_label(audience, ministry):
    if audience == GroupMailing.Audience.MINISTRY and ministry:
        return f"служение «{ministry.name}»"
    return dict(GroupMailing.Audience.choices).get(audience, "приход")


def _sender_name(user):
    return user.get_full_name() or user.get_username()


@require_POST
@mailing_sender_required
def mailing_audience_count(request):
    audience, ministry, err = _resolve_audience(request)
    if err:
        return JsonResponse({"ok": False, "count": 0})
    return JsonResponse({"ok": True, "count": len(_recipients_for(audience, ministry))})


@require_POST
@mailing_sender_required
def mailing_ai_write(request):
    from . import ai_email

    prompt = (request.POST.get("prompt") or "").strip()
    if not prompt:
        return JsonResponse({"ok": False, "error": "Сначала опишите, о чём письмо."})
    audience, ministry, _err = _resolve_audience(request)
    try:
        text = ai_email.write_email(
            prompt, audience_label=_audience_label(audience, ministry),
            sender_name=_sender_name(request.user),
        )
    except ai_email.EmailAIError as exc:
        return JsonResponse({"ok": False, "error": str(exc)})
    except Exception:  # noqa: BLE001
        logger.exception("AI e-mail write failed")
        return JsonResponse({"ok": False, "error": "Сервис ИИ не ответил. Попробуйте ещё раз."})
    return JsonResponse({"ok": True, "text": text})


@require_POST
@mailing_sender_required
def mailing_ai_improve(request):
    from . import ai_email

    draft = (request.POST.get("body") or "").strip()
    if not draft:
        return JsonResponse({"ok": False, "error": "Сначала напишите черновик."})
    audience, ministry, _err = _resolve_audience(request)
    try:
        text = ai_email.improve_email(
            draft, audience_label=_audience_label(audience, ministry),
            sender_name=_sender_name(request.user),
        )
    except ai_email.EmailAIError as exc:
        return JsonResponse({"ok": False, "error": str(exc)})
    except Exception:  # noqa: BLE001
        logger.exception("AI e-mail improve failed")
        return JsonResponse({"ok": False, "error": "Сервис ИИ не ответил. Попробуйте ещё раз."})
    return JsonResponse({"ok": True, "text": text})


@require_POST
@mailing_sender_required
def mailing_reminder(request):
    """Draft a council meeting reminder: the meeting's details, an AI recap of
    the previous meeting, and that meeting's documents to attach."""
    if not is_council_member(request.user):
        return JsonResponse({"ok": False, "error": "Напоминание совету собирает только член совета."})
    from . import ai_email
    from .email_utils import _day

    meeting = get_object_or_404(Meeting, pk=request.POST.get("meeting") or 0)
    prev = (
        Meeting.objects.filter(date__lt=meeting.date).exclude(pk=meeting.pk)
        .order_by("-date").first()
    )
    summary, docs = "", []
    if prev:
        protocol = (
            prev.protocols.filter(is_published=True).order_by("-created_at").first()
            or prev.protocols.order_by("-created_at").first()
        )
        if protocol:
            try:
                summary = ai_email.summarize_protocol(protocol)
            except Exception:  # noqa: BLE001 — a reminder without a recap is fine
                logger.exception("Protocol summary failed")
        docs = list(prev.documents.all())

    when = _day(meeting.date)
    if meeting.time:
        when += f" в {meeting.time:%H:%M}"
    lines = [
        "Дорогие члены приходского совета!", "",
        "Напоминаем о ближайшем заседании совета.", "",
        f"Когда: {when}",
        f"Где:   {meeting.location or '—'}", "",
    ]
    agenda = ai_email._html_to_text(meeting.agenda)
    if agenda:
        lines += ["Повестка:", agenda, ""]
    if summary:
        lines += [f"Кратко о прошлом заседании ({prev.date:%d.%m.%Y}):", summary, ""]
    if docs:
        lines += ["Во вложении — документы прошлого заседания:"]
        lines += [f"  • {d.title}" for d in docs]
        lines += [""]
    lines += ["Во Христе,", _sender_name(request.user)]
    return JsonResponse({
        "ok": True,
        "subject": f"Напоминание: {meeting.title} — {meeting.date:%d.%m}",
        "body": "\n".join(lines),
        "documents": [{"id": d.id, "title": d.title} for d in docs],
    })


# --------------------------------------------------------------- file serving

def _serve(filefield):
    if not filefield:
        raise Http404
    storage = filefield.storage
    if not storage.exists(filefield.name):
        raise Http404
    return FileResponse(
        storage.open(filefield.name, "rb"),
        as_attachment=True,
        filename=filefield.name.rsplit("/", 1)[-1],
    )


@portal_member_required
def protocol_download(request, pk):
    obj = get_object_or_404(visible_queryset(Protocol.objects.all(), request.user), pk=pk)
    return _serve(obj.file)


@portal_member_required
def report_download(request, pk):
    obj = get_object_or_404(visible_queryset(Report.objects.all(), request.user), pk=pk)
    return _serve(obj.file)


@portal_member_required
def document_download(request, pk):
    obj = get_object_or_404(visible_queryset(MeetingDocument.objects.all(), request.user), pk=pk)
    return _serve(obj.file)



def _text_attachment(text, filename):
    """``text`` as a UTF-8 .txt download."""
    resp = HttpResponse(text, content_type="text/plain; charset=utf-8")
    resp["Content-Disposition"] = f'attachment; filename="{filename}"'
    return resp


@approved_parishioner_required
def protocol_text_download(request, pk):
    """The protocol as a plain-text file."""
    from .exports import protocol_to_text

    protocol = get_object_or_404(visible_queryset(Protocol.objects.all(), request.user), pk=pk)
    stamp = protocol.meeting.date if protocol.meeting else protocol.created_at.date()
    return _text_attachment(protocol_to_text(protocol), f"protocol-{stamp}.txt")


@council_member_required
def recording_transcript_download(request, pk):
    rec = get_object_or_404(AudioRecording, pk=pk)
    if not rec.transcript:
        raise Http404("Расшифровки пока нет.")
    return _text_attachment(rec.transcript, f"transcript-{rec.meeting.date}.txt")


@council_member_required
def recording_summary_download(request, pk):
    """amanu's own summary of a meeting."""
    rec = get_object_or_404(AudioRecording, pk=pk)
    if not rec.summary:
        raise Http404("Сводки для этой записи нет.")
    return _text_attachment(rec.summary, f"summary-{rec.meeting.date}.md")


# Meeting files that are not paperwork: a recording or a photo stays on its
# meeting, not in the documents library.
LIBRARY_EXCLUDED_DOC_CATEGORIES = (MeetingDocument.Category.AUDIO, MeetingDocument.Category.PHOTO)


@approved_parishioner_required
def council_documents(request):
    """One library of the council's paperwork — minutes, reports and the
    files attached to meetings — newest first in each group.

    Council members see everything, drafts and council-only papers included;
    an approved parishioner sees what ``visible_queryset`` allows. The
    downloads it links to apply the same rule."""
    user = request.user
    protocols = visible_queryset(
        Protocol.objects.select_related("meeting"), user,
    ).order_by(F("meeting__date").desc(nulls_last=True), "-created_at")
    reports = visible_queryset(Report.objects.all(), user).order_by("-created_at")
    files = visible_queryset(
        MeetingDocument.objects.select_related("meeting")
        .exclude(category__in=LIBRARY_EXCLUDED_DOC_CATEGORIES),
        user,
    ).order_by("-meeting__date", "-created_at")
    return render(request, "council/council_documents.html", {
        "is_council": is_council_member(user),
        "protocols": protocols,
        "reports": reports,
        "meeting_files": files,
    })


# ------------------------------------------------------------ amanu (machine)

@csrf_exempt
@require_POST
def amanu_ingest(request):
    """Receive one finished amanu session from the Mac that recorded it.

    Not a portal page: the caller is a shell hook with no session and no
    browser, so the token in ``X-Amanu-Token`` is the whole authentication.
    It is compared in constant time; with no token configured the endpoint
    is off (503) rather than open. A second post of the same session answers
    ``created: false`` with the row it already made.
    """
    from . import amanu
    from .ai_minutes import MAX_UPLOAD_BYTES

    expected = getattr(settings, "AMANU_INGEST_TOKEN", "") or ""
    if not expected:
        return JsonResponse({
            "ok": False,
            "error": "The amanu endpoint is switched off (AMANU_INGEST_TOKEN is not set).",
        }, status=503)
    offered = request.headers.get("X-Amanu-Token", "")
    if not hmac.compare_digest(offered.encode(), expected.encode()):
        logger.warning("amanu ingest refused a request with a bad token.")
        return JsonResponse({"ok": False, "error": "Bad token."}, status=403)

    parts = {}
    for field in amanu.PART_FIELDS:
        blob = request.FILES.get(field)
        if blob is None:
            continue
        if blob.size > amanu.MAX_PART_BYTES:
            return JsonResponse({
                "ok": False,
                "error": f"{field} is larger than a transcript of a meeting could sensibly be.",
            }, status=400)
        parts[field] = blob.read()
    if not parts:
        return JsonResponse({"ok": False, "error": "No session files were posted."}, status=400)

    audio = request.FILES.get("audio")
    if audio is not None and audio.size > MAX_UPLOAD_BYTES:
        limit_mb = MAX_UPLOAD_BYTES // (1024 * 1024)
        return JsonResponse({
            "ok": False, "error": f"The audio is over {limit_mb} MB — leave it on the Mac.",
        }, status=400)

    try:
        session = amanu.parse_session(parts)
        recording, created = amanu.import_session(session, audio=audio)
    except amanu.AmanuError as exc:
        return JsonResponse({"ok": False, "error": str(exc)}, status=400)
    except Exception as exc:  # noqa: BLE001 — the hook deserves a reason
        logger.exception("Importing an amanu session failed.")
        return JsonResponse({"ok": False, "error": str(exc)}, status=500)

    protocol_url = (
        site_url(request) + reverse("council:protocol_detail", args=[recording.protocol.pk])
        if recording.protocol else ""
    )
    logger.info(
        "amanu session %s %s as recording %s.", recording.external_id,
        "imported" if created else "already known", recording.pk,
    )
    return JsonResponse({
        "ok": True,
        "created": created,
        "recording": recording.pk,
        "meeting": recording.meeting.title,
        "meeting_date": str(recording.meeting.date),
        "status": recording.status,
        "protocol_url": protocol_url,
    })
