from django import forms
from django.conf import settings
from django.contrib import admin, messages
from django.shortcuts import redirect, render
from django.urls import path
from django.utils import timezone

from .email_utils import notify_user_approved, notify_user_declined, site_url
from .models import (
    GROUP_PARISHIONER,
    ActionItem,
    AudioRecording,
    CouncilProject,
    GroupMailing,
    GroupMailingAttachment,
    Meeting,
    MeetingDocument,
    MembershipRequest,
    ParishProfile,
    Protocol,
    Report,
)


@admin.register(MembershipRequest)
class MembershipRequestAdmin(admin.ModelAdmin):
    list_display = ["user", "status", "is_council_member", "phone", "created_at"]
    list_editable = ["status", "is_council_member"]
    list_filter = ["status", "is_council_member"]
    search_fields = ["user__username", "user__first_name", "user__last_name", "phone", "note"]
    autocomplete_fields = ["user"]
    readonly_fields = ["created_at", "approved_at", "approved_by"]
    fieldsets = (
        ("Что прислал человек", {"fields": ("user", "phone", "parish_connection", "note")}),
        ("Решение прихода", {"fields": ("status", "is_council_member", "approved_by", "approved_at")}),
        (None, {"fields": ("created_at",)}),
    )
    actions = ["approve_as_parishioner", "approve_as_council", "reject"]

    def save_model(self, request, obj, form, change):
        if obj.status == MembershipRequest.Status.APPROVED and not obj.approved_at:
            obj.approved_at = timezone.now()
            obj.approved_by = request.user
        super().save_model(request, obj, form, change)

    def _approve(self, request, queryset, council):
        updated = 0
        for req in queryset:
            req.status = MembershipRequest.Status.APPROVED
            req.is_council_member = council
            req.approved_at = timezone.now()
            req.approved_by = request.user
            req.save()  # the post_save signal syncs the groups
            notify_user_approved(req, base=site_url(request))
            updated += 1
        self.message_user(request, f"Одобрено: {updated}.", level=messages.SUCCESS)

    @admin.action(description="Одобрить как прихожанина")
    def approve_as_parishioner(self, request, queryset):
        self._approve(request, queryset, council=False)

    @admin.action(description="Одобрить как члена совета")
    def approve_as_council(self, request, queryset):
        self._approve(request, queryset, council=True)

    @admin.action(description="Отклонить")
    def reject(self, request, queryset):
        count = 0
        for req in queryset:
            was_pending = req.status == MembershipRequest.Status.PENDING
            req.status = MembershipRequest.Status.REJECTED
            req.save()
            if was_pending:
                notify_user_declined(req, base=site_url(request))
            count += 1
        self.message_user(request, f"Отклонено: {count}.", level=messages.SUCCESS)


class MeetingDocumentInline(admin.TabularInline):
    model = MeetingDocument
    extra = 0
    fields = ["title", "category", "file", "council_only", "is_published"]


class ProtocolInline(admin.TabularInline):
    model = Protocol
    extra = 0
    fields = ["title", "council_only", "is_published"]
    show_change_link = True


class ActionItemInline(admin.TabularInline):
    model = ActionItem
    extra = 0
    fk_name = "meeting"
    fields = ["title", "assignee", "due_date", "status"]
    autocomplete_fields = ["assignee"]


@admin.register(Meeting)
class MeetingAdmin(admin.ModelAdmin):
    list_display = ["title", "date", "time", "status", "protocol_count", "document_count"]
    list_editable = ["status"]
    list_filter = ["status"]
    search_fields = ["title", "agenda", "location"]
    date_hierarchy = "date"
    inlines = [ProtocolInline, MeetingDocumentInline, ActionItemInline]

    @admin.display(description="Протоколов")
    def protocol_count(self, obj):
        return obj.protocols.count()

    @admin.display(description="Файлов")
    def document_count(self, obj):
        return obj.documents.count()


@admin.register(Protocol)
class ProtocolAdmin(admin.ModelAdmin):
    list_display = ["title", "meeting", "council_only", "is_published", "created_at"]
    list_editable = ["council_only", "is_published"]
    list_filter = ["council_only", "is_published"]
    search_fields = ["title", "body", "decisions"]
    date_hierarchy = "created_at"

    def save_model(self, request, obj, form, change):
        if not change and not obj.created_by_id:
            obj.created_by = request.user
        super().save_model(request, obj, form, change)


@admin.register(Report)
class ReportAdmin(admin.ModelAdmin):
    list_display = ["title", "category", "period", "council_only", "is_published", "created_at"]
    list_editable = ["council_only", "is_published"]
    list_filter = ["category", "council_only", "is_published"]
    search_fields = ["title", "body", "period"]

    def save_model(self, request, obj, form, change):
        if not change and not obj.created_by_id:
            obj.created_by = request.user
        super().save_model(request, obj, form, change)


@admin.register(MeetingDocument)
class MeetingDocumentAdmin(admin.ModelAdmin):
    list_display = ["title", "meeting", "category", "council_only", "is_published"]
    list_editable = ["council_only", "is_published"]
    list_filter = ["category", "council_only", "is_published"]
    search_fields = ["title", "description"]

    def save_model(self, request, obj, form, change):
        if not change and not obj.uploaded_by_id:
            obj.uploaded_by = request.user
        super().save_model(request, obj, form, change)


@admin.register(ActionItem)
class ActionItemAdmin(admin.ModelAdmin):
    list_display = ["title", "assignee", "due_date", "status", "meeting", "ministry", "overdue"]
    list_editable = ["status"]
    list_filter = ["status", "ministry"]
    search_fields = ["title", "description"]
    autocomplete_fields = ["assignee"]
    actions = ["mark_done"]

    @admin.display(description="Просрочено", boolean=True)
    def overdue(self, obj):
        return obj.is_overdue

    @admin.action(description="Отметить выполненными")
    def mark_done(self, request, queryset):
        updated = queryset.update(status=ActionItem.Status.DONE)
        self.message_user(request, f"Выполнено: {updated}.", level=messages.SUCCESS)


@admin.register(CouncilProject)
class CouncilProjectAdmin(admin.ModelAdmin):
    list_display = ["title", "status", "owner", "due_date"]
    list_editable = ["status"]
    list_filter = ["status"]
    search_fields = ["title", "description"]
    autocomplete_fields = ["owner"]


class GroupMailingAttachmentInline(admin.TabularInline):
    model = GroupMailingAttachment
    extra = 0


@admin.register(GroupMailing)
class GroupMailingAdmin(admin.ModelAdmin):
    list_display = ["subject", "audience_label", "recipient_count", "sent_by", "created_at"]
    list_filter = ["audience"]
    search_fields = ["subject", "body"]
    date_hierarchy = "created_at"
    inlines = [GroupMailingAttachmentInline]
    readonly_fields = ["sent_by", "recipient_count", "created_at"]

    def has_add_permission(self, request):
        # Mailings are sent from the portal, which knows the real recipient
        # list; an admin-created row would be an audit entry for an email
        # nobody ever received.
        return False



# ── recordings ────────────────────────────────────────────────────────────────

@admin.action(description="Расшифровать и составить черновик протокола")
def process_recordings(modeladmin, request, queryset):
    from .ai_minutes import process_recording

    ok = 0
    for rec in queryset:
        try:
            process_recording(rec)
            ok += 1
        except Exception as exc:  # noqa: BLE001
            messages.error(request, f"Запись {rec.pk}: {exc}")
    if ok:
        messages.success(request, f"Обработано записей: {ok}; черновики протоколов созданы.")


@admin.register(AudioRecording)
class AudioRecordingAdmin(admin.ModelAdmin):
    list_display = ["__str__", "meeting", "source", "status", "duration_display",
                    "created_at", "processed_at"]
    list_filter = ["status", "source"]
    search_fields = ["meeting__title", "transcript", "external_id"]
    readonly_fields = ["transcript", "summary", "speakers", "external_id", "started_at",
                       "duration_seconds", "error", "protocol", "uploaded_by",
                       "created_at", "processed_at"]
    actions = [process_recordings]

    @admin.display(description="Длительность")
    def duration_display(self, obj):
        return obj.duration_display or "—"

    def save_model(self, request, obj, form, change):
        if not obj.pk and not obj.uploaded_by:
            obj.uploaded_by = request.user
        super().save_model(request, obj, form, change)


# ── parish profiles (ChMeetings) ──────────────────────────────────────────────

class PeopleImportForm(forms.Form):
    people_file = forms.FileField(
        label="Файл Excel (People)",
        help_text="Выгрузка «People» из ChMeetings в формате .xlsx.",
    )


class PasswordForNewAccountsForm(forms.Form):
    password = forms.CharField(
        label="Пароль для новых учётных записей", required=False,
        widget=forms.PasswordInput(render_value=False),
        help_text="Необязательно. Без пароля человек входит после сброса пароля.",
    )


@admin.register(ParishProfile)
class ParishProfileAdmin(admin.ModelAdmin):
    change_list_template = "admin/council/parishprofile/change_list.html"
    list_display = ["user", "mobile_phone", "birthdate", "city", "family_role", "join_date"]
    search_fields = [
        "user__first_name", "user__last_name", "user__email",
        "mobile_phone", "home_phone", "person_id", "city",
    ]
    list_filter = ["gender", "marital_status", "city", "state"]
    readonly_fields = ["person_id", "created_at"]
    autocomplete_fields = ["user"]

    def get_urls(self):
        custom = [
            path("import-people/", self.admin_site.admin_view(self.import_people_view),
                 name="council_parishprofile_import_people"),
            path("sync-chmeetings/", self.admin_site.admin_view(self.sync_chmeetings_view),
                 name="council_parishprofile_sync_chmeetings"),
        ]
        return custom + super().get_urls()

    def _context(self, request, title):
        return {**self.admin_site.each_context(request), "opts": self.model._meta, "title": title}

    def import_people_view(self, request):
        from .people_import import (
            PeopleImportError, create_people_from_candidates, preview_people_import,
        )

        if not self.has_add_permission(request):
            messages.error(request, "Нет прав на добавление профилей.")
            return redirect("admin:council_parishprofile_changelist")
        template = "admin/council/parishprofile/import_people.html"
        context = self._context(request, "Импорт прихожан из Excel")

        # Step 2: create the reviewed people stashed in the session.
        if request.method == "POST" and request.POST.get("confirm") == "1":
            candidates = request.session.get("people_import_candidates", [])
            if not candidates:
                messages.warning(request, "Нечего импортировать — загрузите файл ещё раз.")
                return redirect("admin:council_parishprofile_import_people")
            password_form = PasswordForNewAccountsForm(request.POST)
            password = password_form.cleaned_data["password"] if password_form.is_valid() else ""
            result = create_people_from_candidates(candidates, password=password or None)
            request.session.pop("people_import_candidates", None)
            messages.success(request, (
                f"Создано прихожан: {result['created']}. Пропущено: уже импортированы — "
                f"{result['already_imported']}, адрес уже занят — {result['email_exists']}, "
                f"пустые строки — {result['blank']}."
            ))
            return redirect("admin:council_parishprofile_changelist")

        # Step 1: read the file and show what would be created.
        if request.method == "POST":
            form = PeopleImportForm(request.POST, request.FILES)
            if form.is_valid():
                upload = form.cleaned_data["people_file"]
                if not upload.name.lower().endswith(".xlsx"):
                    form.add_error("people_file", "Нужен файл .xlsx.")
                else:
                    try:
                        preview = preview_people_import(upload)
                    except PeopleImportError as exc:
                        form.add_error("people_file", str(exc))
                    else:
                        request.session["people_import_candidates"] = preview["new_people"]
                        request.session.modified = True
                        context.update({
                            "form": form, "preview": preview,
                            "password_form": PasswordForNewAccountsForm(),
                        })
                        return render(request, template, context)
        else:
            form = PeopleImportForm()
        context["form"] = form
        return render(request, template, context)

    def sync_chmeetings_view(self, request):
        from .chmeetings import ChMeetingsClient, ChMeetingsError
        from .people_import import apply_people_sync, candidate_from_record, preview_people_sync

        if not self.has_change_permission(request):
            messages.error(request, "Нет прав на изменение профилей.")
            return redirect("admin:council_parishprofile_changelist")
        template = "admin/council/parishprofile/sync_chmeetings.html"
        context = self._context(request, "Синхронизация с ChMeetings")
        context["configured"] = bool(getattr(settings, "CHMEETINGS_API_KEY", ""))

        # Step 2: apply the reviewed preview stashed in the session.
        if request.method == "POST" and request.POST.get("confirm") == "1":
            new_people = request.session.get("chm_sync_new", [])
            changed = request.session.get("chm_sync_changed", [])
            update_changed = request.POST.get("update_changed") == "1"
            if not new_people and not changed:
                messages.warning(request, "Нечего синхронизировать — загрузите данные из ChMeetings ещё раз.")
                return redirect("admin:council_parishprofile_sync_chmeetings")
            password_form = PasswordForNewAccountsForm(request.POST)
            password = password_form.cleaned_data["password"] if password_form.is_valid() else ""
            result = apply_people_sync(
                new_people, changed if update_changed else [],
                password=password or None, add_group=GROUP_PARISHIONER,
            )
            request.session.pop("chm_sync_new", None)
            request.session.pop("chm_sync_changed", None)
            messages.success(request, (
                f"Создано новых: {result['created']} (с доступом прихожанина). "
                f"Обновлено: {result['updated']} (полей: {result['fields_changed']}). "
                f"Пропущено из-за занятого адреса: {result['email_exists']}."
            ))
            return redirect("admin:council_parishprofile_changelist")

        # Step 1: fetch from the API and build a New/Changed preview.
        if request.method == "POST" and request.POST.get("fetch") == "1":
            client = ChMeetingsClient()
            if not client.configured:
                messages.error(request, "ChMeetings не настроен: задайте CHMEETINGS_API_KEY.")
                return render(request, template, context)
            try:
                records = list(client.fetch_people())
            except ChMeetingsError as exc:
                messages.error(request, str(exc))
                return render(request, template, context)
            preview = preview_people_sync([candidate_from_record(r) for r in records])
            request.session["chm_sync_new"] = preview["new_people"]
            request.session["chm_sync_changed"] = preview["changed"]
            request.session.modified = True
            context.update({
                "preview": preview, "fetched": len(records),
                "password_form": PasswordForNewAccountsForm(),
            })
        return render(request, template, context)


# ── for whoever owns the User admin ───────────────────────────────────────────
# The council does not re-register the User admin (another area may). These
# are ready to plug in: ``inlines = [ParishProfileInline]`` and
# ``actions = [grant_council, grant_parishioner, revoke_access]``.

class ParishProfileInline(admin.StackedInline):
    model = ParishProfile
    extra = 0
    can_delete = False
    verbose_name = "Профиль прихожанина"
    verbose_name_plural = "Профиль прихожанина"


def _set_portal_access(request, queryset, status, council=False):
    """Grant or revoke portal access through the membership request, which
    keeps the groups in step (see models.sync_portal_groups)."""
    for user in queryset:
        req, _created = MembershipRequest.objects.get_or_create(user=user)
        req.status = status
        req.is_council_member = council
        if status == MembershipRequest.Status.APPROVED:
            req.approved_by = request.user
            req.approved_at = timezone.now()
        req.save()
    messages.success(request, f"Изменён доступ: {queryset.count()} чел.")


@admin.action(description="Дать доступ члена совета")
def grant_council(modeladmin, request, queryset):
    _set_portal_access(request, queryset, MembershipRequest.Status.APPROVED, council=True)


@admin.action(description="Дать доступ прихожанина")
def grant_parishioner(modeladmin, request, queryset):
    _set_portal_access(request, queryset, MembershipRequest.Status.APPROVED)


@admin.action(description="Закрыть доступ к порталу")
def revoke_access(modeladmin, request, queryset):
    _set_portal_access(request, queryset, MembershipRequest.Status.REJECTED)
