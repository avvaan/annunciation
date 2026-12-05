from django.contrib import admin, messages
from django.utils import timezone
from django.utils.html import format_html
from modeltranslation.admin import TranslationAdmin

from .models import (
    AccountSignup,
    Catechumen,
    CoffeeHourAssignment,
    CoffeeHourDuty,
    CoffeeHourParticipant,
    FastingWeekNote,
    Inquirer,
    Ministry,
    MinistryAttachment,
    MinistryComment,
    MinistryDocument,
    MinistryMembership,
    MinistryPhoto,
    MinistryProject,
    MinistryReport,
    MinistryScheduleEntry,
    MinistrySupplyRequest,
    MinistryTopic,
    NotificationSetting,
    PortalProfile,
    ServiceAttendance,
    ServiceWeekend,
    Sponsor,
    SponsorContact,
)


class MinistryMembershipInline(admin.TabularInline):
    model = MinistryMembership
    extra = 0
    autocomplete_fields = ["user"]
    fields = ["user", "role", "status"]


class MinistryProjectInline(admin.TabularInline):
    model = MinistryProject
    extra = 0
    fields = ["title", "status", "due_date", "owner"]
    show_change_link = True


@admin.register(Ministry)
class MinistryAdmin(TranslationAdmin):
    list_display = ["thumb", "name", "is_active", "is_private", "publish_photos", "order", "member_count", "project_count"]
    list_editable = ["is_active", "is_private", "publish_photos", "order"]
    list_filter = ["is_active", "is_private", "tracks_coffee_hour", "tracks_catechumens",
                   "tracks_attendance", "tracks_sponsors"]
    prepopulated_fields = {"slug": ("name",)}
    fieldsets = [
        (None, {"fields": ["name", "slug", "image", "description", "announcement",
                           "leaders", "is_private", "publish_photos", "is_active", "order"]}),
        ("Рабочие инструменты", {"fields": ["tracks_coffee_hour", "tracks_catechumens",
                                            "tracks_attendance", "tracks_sponsors"]}),
        ("Трапеза после Литургии", {
            "classes": ["collapse"],
            "fields": ["coffee_team_size", "one_turn_per_cycle", "cycle_started_on", "handout_intro"],
        }),
    ]
    filter_horizontal = ["leaders"]
    inlines = [MinistryMembershipInline, MinistryProjectInline]

    @admin.display(description="")
    def thumb(self, obj):
        if obj.image:
            return format_html('<img src="{}" style="height:32px;border-radius:4px">', obj.image.url)
        return "—"

    @admin.display(description="Участников")
    def member_count(self, obj):
        return obj.memberships.filter(status=MinistryMembership.Status.ACTIVE).count()

    @admin.display(description="Проектов")
    def project_count(self, obj):
        return obj.projects.count()


@admin.register(MinistryMembership)
class MinistryMembershipAdmin(admin.ModelAdmin):
    list_display = ["user", "ministry", "role", "status", "created_at"]
    list_filter = ["ministry", "role", "status"]
    list_editable = ["role", "status"]
    autocomplete_fields = ["user"]
    actions = ["approve_memberships"]

    @admin.action(description="Одобрить заявки")
    def approve_memberships(self, request, queryset):
        updated = queryset.filter(status=MinistryMembership.Status.PENDING).update(
            status=MinistryMembership.Status.ACTIVE, approved_by=request.user
        )
        self.message_user(request, f"Одобрено: {updated}.", level=messages.SUCCESS)


@admin.register(MinistryProject)
class MinistryProjectAdmin(admin.ModelAdmin):
    list_display = ["title", "ministry", "status", "due_date", "owner"]
    list_filter = ["ministry", "status"]
    list_editable = ["status"]


@admin.register(MinistryTopic)
class MinistryTopicAdmin(admin.ModelAdmin):
    list_display = ["title", "ministry", "author", "is_pinned", "created_at"]
    list_filter = ["ministry", "is_pinned"]
    list_editable = ["is_pinned"]


@admin.register(MinistryComment)
class MinistryCommentAdmin(admin.ModelAdmin):
    list_display = ["topic", "author", "created_at"]
    list_filter = ["topic__ministry"]


@admin.register(MinistryAttachment)
class MinistryAttachmentAdmin(admin.ModelAdmin):
    list_display = ["file", "topic", "comment", "uploaded_by", "uploaded_at"]


@admin.register(MinistryDocument)
class MinistryDocumentAdmin(admin.ModelAdmin):
    list_display = ["title", "ministry", "category", "visibility", "uploaded_at"]
    list_filter = ["ministry", "category", "visibility"]

    def save_model(self, request, obj, form, change):
        if not obj.pk and not obj.uploaded_by_id:
            obj.uploaded_by = request.user
        super().save_model(request, obj, form, change)


@admin.register(MinistryReport)
class MinistryReportAdmin(admin.ModelAdmin):
    list_display = ["title", "ministry", "period", "visibility", "created_at"]
    list_filter = ["ministry", "visibility"]

    def save_model(self, request, obj, form, change):
        if not obj.pk and not obj.created_by_id:
            obj.created_by = request.user
        super().save_model(request, obj, form, change)


@admin.register(MinistryPhoto)
class MinistryPhotoAdmin(admin.ModelAdmin):
    list_display = ["thumb", "ministry", "caption", "is_public", "uploaded_at"]
    list_filter = ["ministry", "is_public"]
    list_editable = ["is_public"]

    @admin.display(description="")
    def thumb(self, obj):
        if obj.image:
            return format_html('<img src="{}" style="height:32px;border-radius:4px">', obj.image.url)
        return "—"

    def save_model(self, request, obj, form, change):
        if not obj.pk and not obj.uploaded_by_id:
            obj.uploaded_by = request.user
        super().save_model(request, obj, form, change)


@admin.register(MinistryScheduleEntry)
class MinistryScheduleEntryAdmin(admin.ModelAdmin):
    list_display = ["ministry", "date", "team", "note"]
    list_filter = ["ministry"]
    date_hierarchy = "date"
    exclude = ["reminders_sent"]

    @admin.display(description="Кто")
    def team(self, obj):
        return obj.team_label or "—"


@admin.register(MinistrySupplyRequest)
class MinistrySupplyRequestAdmin(admin.ModelAdmin):
    list_display = ["item", "ministry", "status", "requested_by", "created_at"]
    list_filter = ["ministry", "status"]
    list_editable = ["status"]


# ── Accounts ────────────────────────────────────────────────────────────────

@admin.register(AccountSignup)
class AccountSignupAdmin(admin.ModelAdmin):
    list_display = ["user", "email", "approved", "approved_by", "created_at"]
    list_filter = ["approved"]
    search_fields = ["user__username", "user__email", "user__first_name", "user__last_name"]
    readonly_fields = ["created_at", "approved_at", "approved_by"]
    actions = ["approve"]

    @admin.display(description="E-mail")
    def email(self, obj):
        return obj.user.email

    @admin.action(description="Одобрить и разрешить вход")
    def approve(self, request, queryset):
        from .notify import notify_account_activated

        count = 0
        for signup in queryset.filter(approved=False).select_related("user"):
            signup.user.is_active = True
            signup.user.save(update_fields=["is_active"])
            signup.approved = True
            signup.approved_by = request.user
            signup.approved_at = timezone.now()
            signup.save()
            notify_account_activated(signup.user, request=request)
            count += 1
        self.message_user(request, f"Одобрено: {count}.", level=messages.SUCCESS)


@admin.register(PortalProfile)
class PortalProfileAdmin(admin.ModelAdmin):
    list_display = ["user", "phone", "parish_connection"]
    search_fields = ["user__username", "user__first_name", "user__last_name", "phone"]


@admin.register(NotificationSetting)
class NotificationSettingAdmin(admin.ModelAdmin):
    list_display = ["user", "ministry_level"]
    list_filter = ["ministry_level"]


# ── Coffee Hour ─────────────────────────────────────────────────────────────

@admin.register(CoffeeHourDuty)
class CoffeeHourDutyAdmin(TranslationAdmin):
    list_display = ["text", "kind", "order", "is_active"]
    list_filter = ["kind", "is_active"]
    list_editable = ["order", "is_active"]


class CoffeeHourAssignmentInline(admin.TabularInline):
    model = CoffeeHourAssignment
    extra = 0
    fields = ["entry", "order"]
    raw_id_fields = ["entry"]


@admin.register(CoffeeHourParticipant)
class CoffeeHourParticipantAdmin(admin.ModelAdmin):
    list_display = ["display_name", "ministry", "phone", "email", "is_active", "order", "served_marked_on"]
    list_filter = ["ministry", "is_active"]
    list_editable = ["is_active", "order"]
    search_fields = ["full_name", "phone", "email", "user__first_name", "user__last_name"]
    autocomplete_fields = ["user"]
    inlines = [CoffeeHourAssignmentInline]


@admin.register(FastingWeekNote)
class FastingWeekNoteAdmin(TranslationAdmin):
    list_display = ["date", "label", "is_fast"]
    list_filter = ["is_fast"]
    date_hierarchy = "date"


# ── Attendance ──────────────────────────────────────────────────────────────

class ServiceAttendanceInline(admin.TabularInline):
    model = ServiceAttendance
    extra = 0
    autocomplete_fields = ["user"]


@admin.register(ServiceWeekend)
class ServiceWeekendAdmin(admin.ModelAdmin):
    list_display = ["date", "ministry", "note", "present_count"]
    list_filter = ["ministry"]
    date_hierarchy = "date"
    inlines = [ServiceAttendanceInline]

    @admin.display(description="Было")
    def present_count(self, obj):
        return obj.attendance.count()


# ── Catechesis ──────────────────────────────────────────────────────────────

@admin.register(Catechumen)
class CatechumenAdmin(admin.ModelAdmin):
    list_display = ["name", "ministry", "since", "mentor", "baptized_on"]
    list_filter = ["ministry"]
    search_fields = ["name", "email"]
    autocomplete_fields = ["mentor"]


@admin.register(Inquirer)
class InquirerAdmin(admin.ModelAdmin):
    list_display = ["name", "phone", "email", "age", "status", "created_at"]
    list_filter = ["status", "ministry"]
    search_fields = ["name", "phone", "email"]
    readonly_fields = ["catechumen", "created_at"]
    actions = ["mark_contacted", "archive", "receive"]

    @admin.action(description="Отметить: связались")
    def mark_contacted(self, request, queryset):
        queryset.filter(status=Inquirer.STATUS_NEW).update(status=Inquirer.STATUS_CONTACTED)

    @admin.action(description="Убрать в архив")
    def archive(self, request, queryset):
        queryset.update(status=Inquirer.STATUS_ARCHIVED)

    @admin.action(description="Принять в оглашаемые")
    def receive(self, request, queryset):
        done = 0
        for inquirer in queryset:
            try:
                inquirer.make_catechumen()
            except ValueError:
                self.message_user(request, "Нет служения катехизации — создайте его сначала.",
                                  level=messages.ERROR)
                return
            done += 1
        self.message_user(request, f"Принято: {done}.", level=messages.SUCCESS)


# ── Sponsors ────────────────────────────────────────────────────────────────

class SponsorContactInline(admin.TabularInline):
    model = SponsorContact
    extra = 0
    fields = ["contacted_on", "contacted_by", "contacted_by_name", "method", "outcome", "next_step"]
    autocomplete_fields = ["contacted_by"]


@admin.register(Sponsor)
class SponsorAdmin(admin.ModelAdmin):
    list_display = ["name", "ministry", "group", "category", "status", "assigned_to",
                    "amount_committed", "amount_received", "follow_up_on"]
    list_filter = ["ministry", "status", "category", "level"]
    search_fields = ["name", "contact_name", "notes", "group"]
    autocomplete_fields = ["assigned_to"]
    inlines = [SponsorContactInline]
