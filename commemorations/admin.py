from django.contrib import admin, messages
from django.db import transaction
from django.urls import reverse
from django.utils import timezone
from django.utils.html import format_html, format_html_join
from modeltranslation.admin import TranslationAdmin

from .models import (
    Commemoration,
    CommemorationBatch,
    Newcomer,
    NoteOffering,
    Offering,
    ServiceRequest,
    money,
)
from .newcomers import make_inquirer
from .pdf import render_batch_pdf
from .service_requests import send_scheduled_confirmation
from .services import collect_batch, mark_batch_printed, release_batch


class NoteInline(admin.TabularInline):
    model = Commemoration.batches.through
    extra = 0
    can_delete = False
    verbose_name = "записка в пачке"
    verbose_name_plural = "записки в пачке"

    def has_add_permission(self, request, obj=None):
        return False

    def has_change_permission(self, request, obj=None):
        return False


class NoteOfferingInline(admin.TabularInline):
    """Пожертвования приходят только из оплаты — руками их не заводят."""

    model = NoteOffering
    extra = 0
    can_delete = False
    fields = ["label", "amount", "payment_id", "created_at"]
    readonly_fields = fields

    @admin.display(description="Что")
    def label(self, obj):
        return obj.label

    def has_add_permission(self, request, obj=None):
        return False


@admin.register(Commemoration)
class CommemorationAdmin(admin.ModelAdmin):
    list_display = [
        "requester_name_or_contact", "kind", "living_count", "departed_count",
        "status", "liturgies_left", "offering_total", "submitted_at",
    ]
    list_filter = ["kind", "status", "submitted_at", "last_service_date"]
    search_fields = ["requester_name", "email", "phone", "living_names", "departed_names",
                     "offerings__payment_id"]
    date_hierarchy = "submitted_at"
    readonly_fields = ["submitted_at", "batched_at", "printed_at", "completed_at", "batches",
                       "language"]
    fieldsets = (
        ("Записка", {"fields": ("kind", "living_names", "departed_names", "notes")}),
        ("Кто подал", {"fields": ("requester_name", "email", "phone", "language")}),
        ("Печать", {"fields": (
            "status", "first_service_date", "last_service_date", "total_liturgies",
            "printed_count", "batches", "batched_at", "printed_at", "completed_at",
        )}),
        (None, {"fields": ("submitted_at",)}),
    )
    inlines = [NoteOfferingInline]
    actions = ["collect_batch", "return_to_queue"]

    def get_queryset(self, request):
        return super().get_queryset(request).prefetch_related("offerings")

    @admin.display(description="Кто подал", ordering="requester_name")
    def requester_name_or_contact(self, obj):
        return obj.requester_name or obj.email or obj.phone or "—"

    @admin.display(description="О здравии")
    def living_count(self, obj):
        return len(obj.living_list) or "—"

    @admin.display(description="О упокоении")
    def departed_count(self, obj):
        return len(obj.departed_list) or "—"

    @admin.display(description="Литургий осталось")
    def liturgies_left(self, obj):
        if obj.total_liturgies <= 1:
            return "—"
        return f"{obj.remaining_liturgies} из {obj.total_liturgies}"

    @admin.display(description="Пожертвование")
    def offering_total(self, obj):
        total = sum(o.amount for o in obj.offerings.all())
        return f"${money(total)}" if total else "—"

    @admin.action(description="Собрать в пачку и напечатать PDF")
    def collect_batch(self, request, queryset):
        """Собрать выбранные записки в один лист на жертвенник.

        Вместе с выбранными в пачку всегда идут все действующие сорокоусты —
        их не нужно выбирать каждую неделю. Пачка сразу считается
        напечатанной (как у донора, где отдельное «отметить напечатанной»
        на деле никто не нажимал, и сорокоусты неделями стояли на «40 из
        40»): счётчики сдвигаются, подавшие получают письмо.
        """
        batch = collect_batch(list(queryset))
        if batch is None:
            self.message_user(
                request,
                "В выборе нет записок, которые ещё нужно печатать, "
                "и нет действующих сорокоустов.",
                level=messages.WARNING,
            )
            return

        count = batch.notes.count()
        try:
            render_batch_pdf(batch)
        except Exception as exc:  # noqa: BLE001 — состояние пачки важнее типа сбоя
            release_batch(batch, exc)
            self.message_user(
                request, f"PDF не получился, записки вернулись в очередь: {exc}",
                level=messages.ERROR,
            )
            return

        mark_batch_printed(batch, printed_at=timezone.now())
        link = reverse("commemorations:batch_pdf", args=[batch.pk])
        self.message_user(
            request,
            format_html(
                'Собрано записок: {} (из них сорокоустов: {}). <a href="{}"><b>Скачать PDF</b></a>. '
                "Пачка отмечена напечатанной: счётчики сорокоустов сдвинуты, "
                "подавшим с e-mail ушло письмо.",
                count, batch.sorokoust_count, link,
            ),
            level=messages.SUCCESS,
        )

    @admin.action(description="Вернуть в очередь (лист потерялся)")
    def return_to_queue(self, request, queryset):
        count = 0
        for note in queryset:
            note.return_to_queue()
            count += 1
        self.message_user(
            request,
            f"Возвращено в очередь: {count}. Их возьмёт следующая пачка.",
            level=messages.SUCCESS,
        )


@admin.register(CommemorationBatch)
class CommemorationBatchAdmin(admin.ModelAdmin):
    list_display = ["__str__", "service_date", "note_count", "sorokoust_count", "status",
                    "pdf_link", "created_at"]
    list_filter = ["status", "service_date"]
    date_hierarchy = "created_at"
    readonly_fields = ["status", "pdf_link", "error_message", "created_at", "printed_at",
                       "printer_name", "print_job_id"]
    fields = ["title", "service_date", "status", "pdf_link", "error_message",
              "created_at", "printed_at", "printer_name", "print_job_id"]
    inlines = [NoteInline]
    actions = ["rebuild_pdf", "mark_printed"]

    def has_add_permission(self, request):
        # Пачку собирают действием на списке записок — оно знает, какие
        # записки в неё входят. Пустая пачка из админки была бы записью
        # о листе, которого никто не печатал.
        return False

    @admin.display(description="Записок")
    def note_count(self, obj):
        return obj.note_count

    @admin.display(description="Сорокоустов")
    def sorokoust_count(self, obj):
        return obj.sorokoust_count

    @admin.display(description="PDF")
    def pdf_link(self, obj):
        if not obj.pdf_file:
            return "—"
        return format_html(
            '<a href="{}">Скачать</a>',
            reverse("commemorations:batch_pdf", args=[obj.pk]),
        )

    @admin.action(description="Пересобрать PDF")
    def rebuild_pdf(self, request, queryset):
        rebuilt = 0
        for batch in queryset:
            if not batch.notes.exists():
                continue
            try:
                render_batch_pdf(batch)
                rebuilt += 1
            except Exception as exc:  # noqa: BLE001
                self.message_user(
                    request, f"{batch}: {exc}", level=messages.ERROR
                )
        if rebuilt:
            self.message_user(request, f"Пересобрано: {rebuilt}.", level=messages.SUCCESS)

    @admin.action(description="Отметить напечатанной")
    def mark_printed(self, request, queryset):
        """Для пачек, собранных командой без --print. Повторное нажатие
        ничего не удваивает — ни счётчик сорокоуста, ни письма."""
        now = timezone.now()
        for batch in queryset:
            mark_batch_printed(batch, printed_at=now)
        self.message_user(
            request,
            f"Отмечено напечатанными: {queryset.count()}. "
            "Сорокоусты с остатком снова в очереди.",
            level=messages.SUCCESS,
        )


@admin.register(Offering)
class OfferingAdmin(TranslationAdmin):
    """Цены пожертвований, которые можно внести онлайн вместе с запиской.
    Пока строк нет, на странице записок можно пожертвовать только сумму
    на выбор (не меньше DONATION_MIN_AMOUNT), а сорокоуст подаётся без оплаты."""

    list_display = ["title", "purpose", "amount", "max_names", "order", "is_active"]
    list_editable = ["amount", "order", "is_active"]
    list_filter = ["purpose", "is_active"]
    fields = ["title", "purpose", "amount", "max_names", "order", "is_active"]


# ── заявки на требы ─────────────────────────────────────────────────────────

@admin.register(ServiceRequest)
class ServiceRequestAdmin(admin.ModelAdmin):
    """Требы, о которых просят с сайта. Онлайн-записи нет: секретарь
    согласует день по телефону и записывает его здесь. Когда состояние
    становится «Назначена», просящему уходит письмо с днём и временем."""

    list_display = ["submitted_at", "requester_name", "service_type", "status",
                    "preferred_date", "scheduled_date", "assigned_clergy"]
    list_filter = ["status", "service_type", "submitted_at", "scheduled_date"]
    search_fields = ["requester_name", "email", "phone", "address", "names", "notes"]
    readonly_fields = ["submitted_at", "updated_at", "language"]
    date_hierarchy = "submitted_at"
    actions = ["mark_contacted", "mark_completed", "mark_cancelled"]
    fieldsets = [
        (None, {"fields": [
            "service_type", "requester_name", "email", "phone",
            "address", "names", "preferred_date", "preferred_time_notes", "notes",
        ]}),
        ("Канцелярия", {
            "fields": ["status", "scheduled_date", "scheduled_time", "assigned_clergy",
                       "admin_notes"],
            "description": "Состояние «Назначена» отправляет просящему письмо с днём и временем.",
        }),
        ("Служебное", {"fields": ["language", "submitted_at", "updated_at"]}),
    ]

    def save_model(self, request, obj, form, change):
        previous = None
        if change:
            previous = ServiceRequest.objects.filter(pk=obj.pk).values_list(
                "status", flat=True).first()
        super().save_model(request, obj, form, change)
        if obj.status == ServiceRequest.Status.SCHEDULED and previous != obj.status:
            transaction.on_commit(lambda: send_scheduled_confirmation(obj))

    def _set_status(self, request, queryset, status, label):
        count = queryset.update(status=status, updated_at=timezone.now())
        self.message_user(request, f"{label}: {count}.", level=messages.SUCCESS)

    @admin.action(description="Отметить: связались")
    def mark_contacted(self, request, queryset):
        self._set_status(request, queryset, ServiceRequest.Status.CONTACTED, "Связались")

    @admin.action(description="Отметить: совершена")
    def mark_completed(self, request, queryset):
        self._set_status(request, queryset, ServiceRequest.Status.COMPLETED, "Совершены")

    @admin.action(description="Отметить: отменена")
    def mark_cancelled(self, request, queryset):
        self._set_status(request, queryset, ServiceRequest.Status.CANCELLED, "Отменены")


# ── карточки гостей ─────────────────────────────────────────────────────────

@admin.register(Newcomer)
class NewcomerAdmin(admin.ModelAdmin):
    """Карточки гостей. Канцелярия идёт по списку «Новый», звонит или
    пишет каждому и отмечает — чтобы никого не встретили дважды и никого
    не забыли."""

    list_display = ["submitted_at", "name", "email", "phone", "birthday",
                    "wants_catechesis", "status"]
    list_filter = ["status", "wants_catechesis", "submitted_at"]
    search_fields = ["name", "email", "phone", "address", "admin_notes"]
    readonly_fields = ["submitted_at", "updated_at", "language", "inquirer_id", "inquiries"]
    date_hierarchy = "submitted_at"
    actions = ["mark_contacted", "mark_welcomed", "mark_archived", "send_to_catechesis"]
    fieldsets = [
        (None, {"fields": ["name", "email", "phone", "address", "birthday"]}),
        ("Пожелания", {"fields": ["wants_newsletter", "wants_catechesis", "inquirer_id"]}),
        ("Канцелярия", {"fields": ["status", "admin_notes", "inquiries"]}),
        ("Служебное", {"fields": ["language", "submitted_at", "updated_at"]}),
    ]

    @admin.display(description="Обращения со страницы «Впервые здесь?»")
    def inquiries(self, obj):
        """Тот же человек мог раньше написать через «Впервые здесь?» —
        покажем, чтобы не начинать знакомство с нуля."""
        from django.db.models import Q

        from core.models import Inquiry

        match = Q()
        if obj.email:
            match |= Q(email__iexact=obj.email)
        if obj.phone:
            match |= Q(phone=obj.phone)
        if not match:
            return "—"
        found = Inquiry.objects.filter(match)[:10]
        if not found:
            return "—"
        return format_html_join(
            format_html("<br>"), '<a href="{}">{} — {}</a>',
            ((reverse("admin:core_inquiry_change", args=[i.pk]), i.name,
              timezone.localtime(i.submitted_at).strftime("%d.%m.%Y"))
             for i in found),
        )

    def _set_status(self, request, queryset, status, label):
        count = queryset.update(status=status, updated_at=timezone.now())
        self.message_user(request, f"{label}: {count}.", level=messages.SUCCESS)

    @admin.action(description="Отметить: связались")
    def mark_contacted(self, request, queryset):
        self._set_status(request, queryset, Newcomer.Status.CONTACTED, "Связались")

    @admin.action(description="Отметить: встретили")
    def mark_welcomed(self, request, queryset):
        self._set_status(request, queryset, Newcomer.Status.WELCOMED, "Встретили")

    @admin.action(description="В архив")
    def mark_archived(self, request, queryset):
        self._set_status(request, queryset, Newcomer.Status.ARCHIVED, "В архиве")

    @admin.action(description="Передать в список оглашения")
    def send_to_catechesis(self, request, queryset):
        from .newcomers import _inquirer_model

        if _inquirer_model() is None:
            self.message_user(
                request,
                "Список оглашения (служение катехизаторов) на сайте ещё не подключён.",
                level=messages.WARNING,
            )
            return
        done, failed = 0, []
        for record in queryset:
            if make_inquirer(record) is not None:
                done += 1
            else:
                failed.append(record.name)
        if done:
            self.message_user(request, f"В списке оглашения: {done}.", level=messages.SUCCESS)
        if failed:
            self.message_user(
                request, "Не удалось передать: " + ", ".join(failed),
                level=messages.ERROR,
            )
