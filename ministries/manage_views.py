"""Leader tools: members, the ministry's own page, its content, tasks, photos."""

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext as _

from events.forms import MinistryEventForm
from events.models import Event

from .access import visible_document_qs
from .forms import (
    MinistryAddMemberForm,
    MinistryDocumentForm,
    MinistryEditForm,
    MinistryPhotoUploadForm,
    MinistryProjectForm,
    MinistryReportForm,
    MinistrySupplyRequestForm,
    MinistryTaskForm,
)
from .models import (
    MinistryAttachment,
    MinistryComment,
    MinistryDocument,
    MinistryMembership,
    MinistryPhoto,
    MinistryProject,
    MinistryReport,
    MinistrySupplyRequest,
    MinistryTopic,
)
from .notify import (
    notify_join_approved,
    notify_new_document,
    notify_new_member,
    notify_new_report,
    notify_supply_request,
    notify_task_assigned,
)
from .views_common import detail_url, form_error_text, get_ministry, public_album, serve_file


def _name(user):
    return user.get_full_name() or user.username


def _form_page(request, ministry, form, title, *, lede="", save_label=None, cancel=None,
               multipart=False, extra=None):
    """One generic portal form page for the leader's small forms."""
    return render(request, "ministries/form_page.html", {
        "ministry": ministry, "form": form, "page_title": title, "lede": lede,
        "save_label": save_label or _("Сохранить"),
        "cancel_url": cancel or detail_url(ministry),
        "multipart": multipart, **(extra or {}),
    })



# ── Events ──────────────────────────────────────────────────────────────────
# A ministry's events are rows of the content area's events app
# (Event.ministry): they appear on the public events page unless the ministry
# is Closed, and on the ministry page for its members.

def _ministry_event(pk):
    event = get_object_or_404(Event.objects.select_related("ministry"), pk=pk)
    if event.ministry is None:  # an office event, not the portal's to change
        raise Http404
    return event


@login_required
def ministry_event_add(request, slug):
    ministry = get_ministry(slug)
    if not ministry.is_leader(request.user):
        return redirect("ministries:ministry_detail", slug=slug)
    if request.method == "POST":
        form = MinistryEventForm(request.POST)
        if form.is_valid():
            event = form.save(commit=False)
            event.ministry = ministry
            event.save()
            messages.success(request, _("Событие «%(title)s» добавлено.") % {"title": event.title})
            return redirect(detail_url(ministry, "#events"))
    else:
        form = MinistryEventForm()
    lede = (_("Служение закрытое: событие увидят только участники.") if ministry.is_private
            else _("Событие появится в списке событий на сайте и на странице служения."))
    return _form_page(request, ministry, form, _("Новое событие"), lede=lede, save_label=_("Добавить"),
                      cancel=detail_url(ministry, "#events"))


@login_required
def ministry_event_edit(request, pk):
    event = _ministry_event(pk)
    ministry = event.ministry
    if not ministry.is_leader(request.user):
        return redirect(detail_url(ministry, "#events"))
    if request.method == "POST":
        form = MinistryEventForm(request.POST, instance=event)
        if form.is_valid():
            form.save()
            messages.success(request, _("Событие сохранено."))
            return redirect(detail_url(ministry, "#events"))
    else:
        form = MinistryEventForm(instance=event)
    return _form_page(request, ministry, form, _("Изменить событие"), cancel=detail_url(ministry, "#events"))


@login_required
def ministry_event_delete(request, pk):
    event = _ministry_event(pk)
    ministry = event.ministry
    if request.method == "POST" and ministry.is_leader(request.user):
        event.delete()
        messages.success(request, _("Событие удалено."))
    return redirect(detail_url(ministry, "#events"))


# ── Members ─────────────────────────────────────────────────────────────────

@login_required
def ministry_members(request, slug):
    ministry = get_ministry(slug)
    if ministry.is_private and not ministry.is_member(request.user):
        return redirect("ministries:ministry_detail", slug=slug)
    is_leader = ministry.is_leader(request.user)
    # Leaders set only through the admin's M2M get a membership row, so the
    # roster and the member actions see one consistent list.
    for leader in ministry.leaders.all():
        MinistryMembership.objects.update_or_create(
            ministry=ministry, user=leader,
            defaults={"role": MinistryMembership.Role.LEADER,
                      "status": MinistryMembership.Status.ACTIVE})
    active = (ministry.memberships.filter(status=MinistryMembership.Status.ACTIVE)
              .select_related("user").order_by("-role", "user__last_name", "user__first_name"))
    pending = (ministry.memberships.filter(status=MinistryMembership.Status.PENDING)
               .select_related("user") if is_leader else None)
    return render(request, "ministries/members.html", {
        "ministry": ministry,
        "active_members": active,
        "pending_members": pending,
        "is_leader": is_leader,
        "is_member": ministry.is_member(request.user),
        "add_form": MinistryAddMemberForm(ministry=ministry) if is_leader else None,
    })


@login_required
def ministry_member_add(request, slug):
    """A leader adds an existing account directly, as member or co-leader."""
    ministry = get_ministry(slug)
    if not ministry.is_leader(request.user):
        return redirect("ministries:ministry_detail", slug=slug)
    if request.method == "POST":
        form = MinistryAddMemberForm(request.POST, ministry=ministry)
        if form.is_valid():
            person = form.cleaned_data["user"]
            role = form.cleaned_data["role"]
            membership, created = MinistryMembership.objects.update_or_create(
                ministry=ministry, user=person,
                defaults={"role": role, "status": MinistryMembership.Status.ACTIVE,
                          "approved_by": request.user, "approved_at": timezone.now()})
            if role == MinistryMembership.Role.LEADER:
                ministry.leaders.add(person)
            else:
                ministry.leaders.remove(person)
            if created:
                notify_join_approved(membership, request=request)
                notify_new_member(membership, request=request)
            messages.success(request, (
                _("%(name)s добавлен(а) как со-руководитель.") if role == MinistryMembership.Role.LEADER
                else _("%(name)s добавлен(а) в служение.")) % {"name": _name(person)})
        else:
            messages.error(request, form_error_text(form))
    return redirect("ministries:ministry_members", slug=slug)


def _membership_action(request, pk):
    membership = get_object_or_404(
        MinistryMembership.objects.select_related("ministry", "user"), pk=pk)
    allowed = request.method == "POST" and membership.ministry.is_leader(request.user)
    return membership, allowed


@login_required
def ministry_member_remove(request, pk):
    membership, allowed = _membership_action(request, pk)
    if allowed:
        membership.ministry.leaders.remove(membership.user)
        name = _name(membership.user)
        membership.delete()
        messages.success(request, _("%(name)s больше не в служении.") % {"name": name})
    return redirect("ministries:ministry_members", slug=membership.ministry.slug)


@login_required
def ministry_member_promote(request, pk):
    membership, allowed = _membership_action(request, pk)
    if allowed:
        membership.role = MinistryMembership.Role.LEADER
        membership.status = MinistryMembership.Status.ACTIVE
        membership.save()
        membership.ministry.leaders.add(membership.user)
        messages.success(request, _("%(name)s теперь со-руководитель.") % {"name": _name(membership.user)})
    return redirect("ministries:ministry_members", slug=membership.ministry.slug)


@login_required
def ministry_member_demote(request, pk):
    membership, allowed = _membership_action(request, pk)
    if allowed:
        membership.role = MinistryMembership.Role.MEMBER
        membership.save()
        membership.ministry.leaders.remove(membership.user)
        messages.success(request, _("%(name)s снова участник.") % {"name": _name(membership.user)})
    return redirect("ministries:ministry_members", slug=membership.ministry.slug)


# ── The ministry's own page ─────────────────────────────────────────────────

@login_required
def ministry_edit(request, slug):
    ministry = get_ministry(slug)
    if not ministry.is_leader(request.user):
        return redirect("ministries:ministry_detail", slug=slug)
    if request.method == "POST":
        form = MinistryEditForm(request.POST, request.FILES, instance=ministry)
        if form.is_valid():
            form.save()
            messages.success(request, _("Страница служения обновлена."))
            return redirect("ministries:ministry_detail", slug=slug)
    else:
        form = MinistryEditForm(instance=ministry)
    return _form_page(request, ministry, form, _("Страница служения"),
                      lede=_("Описание и фотографию видят гости; объявление — все, вверху страницы."),
                      multipart=True)


# ── Projects ────────────────────────────────────────────────────────────────

@login_required
def ministry_project_add(request, slug):
    ministry = get_ministry(slug)
    if not ministry.is_leader(request.user):
        return redirect("ministries:ministry_detail", slug=slug)
    if request.method == "POST":
        form = MinistryProjectForm(request.POST, ministry=ministry)
        if form.is_valid():
            project = form.save(commit=False)
            project.ministry = ministry
            project.save()
            messages.success(request, _("Проект «%(title)s» добавлен.") % {"title": project.title})
            return redirect(detail_url(ministry, "#work"))
    else:
        form = MinistryProjectForm(ministry=ministry)
    return _form_page(request, ministry, form, _("Новый проект"),
                      lede=_("Проект — то, что тянется дольше одной службы."), save_label=_("Добавить"))


@login_required
def ministry_project_delete(request, pk):
    project = get_object_or_404(MinistryProject.objects.select_related("ministry"), pk=pk)
    ministry = project.ministry
    if request.method == "POST" and ministry.is_leader(request.user):
        project.delete()
        messages.success(request, _("Проект удалён."))
    return redirect(detail_url(ministry, "#work"))


# ── Documents and reports ───────────────────────────────────────────────────

@login_required
def ministry_document_add(request, slug):
    ministry = get_ministry(slug)
    if not ministry.is_leader(request.user):
        return redirect("ministries:ministry_detail", slug=slug)
    if request.method == "POST":
        form = MinistryDocumentForm(request.POST, request.FILES)
        if form.is_valid():
            doc = form.save(commit=False)
            doc.ministry = ministry
            doc.uploaded_by = request.user
            doc.save()
            notify_new_document(doc, request=request)
            messages.success(request, _("«%(title)s» загружен.") % {"title": doc.title})
            return redirect(detail_url(ministry, "#library"))
    else:
        form = MinistryDocumentForm()
    return _form_page(request, ministry, form, _("Новый документ"),
                      lede=_("Файлы хранятся закрыто и выдаются только тем, кому видны."),
                      save_label=_("Загрузить"), multipart=True)


@login_required
def ministry_document_delete(request, pk):
    doc = get_object_or_404(MinistryDocument.objects.select_related("ministry"), pk=pk)
    ministry = doc.ministry
    if request.method == "POST" and ministry.is_leader(request.user):
        title = doc.title
        doc.file.delete(save=False)
        doc.delete()
        messages.success(request, _("«%(title)s» удалён.") % {"title": title})
    return redirect(detail_url(ministry, "#library"))


@login_required
def ministry_report_add(request, slug):
    ministry = get_ministry(slug)
    if not ministry.is_leader(request.user):
        return redirect("ministries:ministry_detail", slug=slug)
    if request.method == "POST":
        form = MinistryReportForm(request.POST, request.FILES)
        if form.is_valid():
            report = form.save(commit=False)
            report.ministry = ministry
            report.created_by = request.user
            report.save()
            notify_new_report(report, request=request)
            messages.success(request, _("Отчёт «%(title)s» опубликован.") % {"title": report.title})
            return redirect(detail_url(ministry, "#library"))
    else:
        form = MinistryReportForm()
    return _form_page(request, ministry, form, _("Новый отчёт"),
                      save_label=_("Опубликовать"), multipart=True)


@login_required
def ministry_report_detail(request, pk):
    report = get_object_or_404(MinistryReport.objects.select_related("ministry", "created_by"), pk=pk)
    ministry = report.ministry
    if not visible_document_qs(MinistryReport.objects.filter(pk=pk), ministry, request.user).exists():
        raise Http404
    return render(request, "ministries/report_detail.html", {
        "ministry": ministry, "report": report,
        "is_leader": ministry.is_leader(request.user),
        "is_member": ministry.is_member(request.user),
    })


@login_required
def ministry_report_delete(request, pk):
    report = get_object_or_404(MinistryReport.objects.select_related("ministry"), pk=pk)
    ministry = report.ministry
    if request.method == "POST" and ministry.is_leader(request.user):
        title = report.title
        if report.file:
            report.file.delete(save=False)
        report.delete()
        messages.success(request, _("Отчёт «%(title)s» удалён.") % {"title": title})
    return redirect(detail_url(ministry, "#library"))


# ── Discussion: deletes and attachments ─────────────────────────────────────

@login_required
def topic_delete(request, pk):
    topic = get_object_or_404(MinistryTopic.objects.select_related("ministry"), pk=pk)
    ministry = topic.ministry
    if request.method == "POST" and (topic.author_id == request.user.id or ministry.is_leader(request.user)):
        for attachment in MinistryAttachment.objects.filter(topic=topic):
            attachment.file.delete(save=False)
        for attachment in MinistryAttachment.objects.filter(comment__topic=topic):
            attachment.file.delete(save=False)
        topic.delete()
        messages.success(request, _("Тема удалена."))
        return redirect(detail_url(ministry, "#discussion"))
    return redirect("ministries:topic_detail", pk=pk)


@login_required
def comment_delete(request, pk):
    comment = get_object_or_404(MinistryComment.objects.select_related("topic__ministry"), pk=pk)
    topic = comment.topic
    if request.method == "POST" and (
        comment.author_id == request.user.id or topic.ministry.is_leader(request.user)
    ):
        for attachment in comment.attachments.all():
            attachment.file.delete(save=False)
        comment.delete()
        messages.success(request, _("Ответ удалён."))
    return redirect("ministries:topic_detail", pk=topic.pk)


@login_required
def attachment_download(request, pk):
    """A file attached to a discussion — for the ministry's members only."""
    attachment = get_object_or_404(
        MinistryAttachment.objects.select_related("topic__ministry", "comment__topic__ministry"), pk=pk)
    ministry = attachment.ministry
    if ministry is None or not ministry.is_member(request.user):
        raise Http404
    return serve_file(attachment.file, as_attachment=not attachment.is_image)


# ── Supplies ────────────────────────────────────────────────────────────────

@login_required
def ministry_supply_add(request, slug):
    ministry = get_ministry(slug)
    if not ministry.is_member(request.user):
        messages.error(request, _("Вступите в служение, чтобы оставить заявку."))
        return redirect("ministries:ministry_detail", slug=slug)
    if request.method == "POST":
        form = MinistrySupplyRequestForm(request.POST)
        if form.is_valid():
            supply = form.save(commit=False)
            supply.ministry = ministry
            supply.requested_by = request.user
            supply.save()
            notify_supply_request(supply, request=request)
            messages.success(request, _("Заявка передана руководителям служения."))
        else:
            messages.error(request, form_error_text(form))
    return redirect(detail_url(ministry, "#work"))


@login_required
def ministry_supply_delete(request, pk):
    supply = get_object_or_404(MinistrySupplyRequest.objects.select_related("ministry"), pk=pk)
    ministry = supply.ministry
    if request.method == "POST" and (
        ministry.is_leader(request.user) or supply.requested_by_id == request.user.id
    ):
        supply.delete()
        messages.success(request, _("Заявка удалена."))
    return redirect(detail_url(ministry, "#work"))


# ── Tasks (council ActionItems with the ministry set) ───────────────────────

@login_required
def ministry_task_add(request, slug):
    ministry = get_ministry(slug)
    if not ministry.is_leader(request.user):
        return redirect("ministries:ministry_detail", slug=slug)
    if request.method == "POST":
        form = MinistryTaskForm(request.POST, ministry=ministry)
        if form.is_valid():
            task = form.save(commit=False)
            task.ministry = ministry
            task.save()
            notify_task_assigned(task, assigned_by=request.user, request=request)
            messages.success(request, _("Дело «%(title)s» поручено.") % {"title": task.title})
            return redirect(detail_url(ministry, "#tasks"))
    else:
        form = MinistryTaskForm(ministry=ministry)
    return _form_page(request, ministry, form, _("Новое дело"),
                      lede=_("Дело появится у исполнителя в «Моих делах», ему придёт письмо."),
                      save_label=_("Поручить"))


def _ministry_task(pk):
    from council.models import ActionItem

    task = get_object_or_404(ActionItem.objects.select_related("ministry"), pk=pk)
    if task.ministry is None:
        raise Http404  # a council task: the council portal handles it
    return task


@login_required
def ministry_task_toggle(request, pk):
    from council.models import ActionItem

    task = _ministry_task(pk)
    ministry = task.ministry
    if request.method == "POST" and (ministry.is_leader(request.user) or task.assignee_id == request.user.id):
        task.status = (ActionItem.Status.DONE if task.status == ActionItem.Status.OPEN
                       else ActionItem.Status.OPEN)
        task.save(update_fields=["status"])
    if request.POST.get("next") == "dashboard":
        return redirect("ministries:dashboard")
    return redirect(detail_url(ministry, "#tasks"))


@login_required
def ministry_task_delete(request, pk):
    task = _ministry_task(pk)
    ministry = task.ministry
    if request.method == "POST" and ministry.is_leader(request.user):
        task.delete()
        messages.success(request, _("Дело удалено."))
    return redirect(detail_url(ministry, "#tasks"))


# ── Gallery ─────────────────────────────────────────────────────────────────

@login_required
def ministry_gallery(request, slug):
    ministry = get_ministry(slug)
    is_member = ministry.is_member(request.user)
    if ministry.is_private and not is_member:
        return redirect("ministries:ministry_detail", slug=slug)
    if request.method == "POST":
        if not is_member:
            messages.error(request, _("Вступите в служение, чтобы добавлять фотографии."))
            return redirect("ministries:ministry_gallery", slug=slug)
        form = MinistryPhotoUploadForm(request.POST, request.FILES, ministry=ministry)
        if form.is_valid():
            photos = form.save(ministry, request.user)
            messages.success(request, _("Добавлено фотографий: %(n)d.") % {"n": len(photos)})
            return redirect("ministries:ministry_gallery", slug=slug)
    else:
        form = MinistryPhotoUploadForm(ministry=ministry)
    photos = ministry.photos.select_related("uploaded_by")
    if not is_member:
        photos = photos.filter(is_public=True)
    return render(request, "ministries/gallery.html", {
        "ministry": ministry,
        "photos": photos,
        "form": form if is_member else None,
        "gallery_album": public_album(ministry),
        "is_member": is_member,
        "is_leader": ministry.is_leader(request.user),
    })


def ministry_photo(request, pk):
    """A photo through access control: members see all, guests the open ones."""
    photo = get_object_or_404(MinistryPhoto.objects.select_related("ministry"), pk=pk)
    ministry = photo.ministry
    if not ministry.is_member(request.user) and (ministry.is_private or not photo.is_public):
        raise Http404
    if not photo.image:
        raise Http404
    try:
        photo.image.storage.path(photo.image.name)
    except NotImplementedError:
        # The gallery's CDN storage (ImageKit) has no local file to stream;
        # its address is public anyway, like every gallery picture.
        return redirect(photo.image.url)
    return serve_file(photo.image, as_attachment=False)


@login_required
def ministry_photo_visibility(request, pk):
    """Show a photo to guests, or keep it for members only."""
    photo = get_object_or_404(MinistryPhoto.objects.select_related("ministry"), pk=pk)
    ministry = photo.ministry
    if request.method == "POST" and (photo.uploaded_by_id == request.user.id or ministry.is_leader(request.user)):
        photo.is_public = not photo.is_public
        photo.save(update_fields=["is_public"])
        messages.success(request, _("Фотографию теперь видят гости.") if photo.is_public
                         else _("Фотографию теперь видят только участники."))
    return redirect(reverse("ministries:ministry_gallery", args=[ministry.slug]) + f"#photo-{photo.pk}")


@login_required
def ministry_photo_delete(request, pk):
    photo = get_object_or_404(MinistryPhoto.objects.select_related("ministry"), pk=pk)
    ministry = photo.ministry
    if request.method == "POST" and (photo.uploaded_by_id == request.user.id or ministry.is_leader(request.user)):
        # The public gallery's copy (if any) goes with the row and shares
        # this file by name, so the file is removed once, here.
        photo.image.delete(save=False)
        photo.delete()
        messages.success(request, _("Фотография удалена."))
    return redirect("ministries:ministry_gallery", slug=ministry.slug)
