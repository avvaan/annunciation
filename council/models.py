"""Parish council portal.

Two tiers of access, granted by Django group membership and driven by a single
source of truth — the user's MembershipRequest status:

  Совет прихода (GROUP_COUNCIL)   — sees everything, including council-only
                                    protocols and financial reports;
  Прихожанин   (GROUP_PARISHIONER) — sees what the council chose to share.

A signed-in user in neither group has registered but not yet been approved.
"""

from django.conf import settings
from django.db import models
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from .storage import council_storage

User = settings.AUTH_USER_MODEL

GROUP_COUNCIL = "Совет прихода"
GROUP_PARISHIONER = "Прихожанин"


def sync_portal_groups(membership_request):
    """Make the user's portal groups match their request status.

    Status is the single source of truth: an approved request puts the user in
    Council (when is_council_member) or Parishioner; anything else removes both.
    Safe to call repeatedly — the admin, a bulk action and the shell all go
    through here rather than each poking at groups themselves.
    """
    from django.contrib.auth.models import Group

    user = membership_request.user
    council, _created = Group.objects.get_or_create(name=GROUP_COUNCIL)
    parish, _created = Group.objects.get_or_create(name=GROUP_PARISHIONER)

    if membership_request.status == MembershipRequest.Status.APPROVED:
        if membership_request.is_council_member:
            user.groups.add(council)
            user.groups.remove(parish)
        else:
            user.groups.add(parish)
            user.groups.remove(council)
    else:
        user.groups.remove(council, parish)


class MembershipRequest(models.Model):
    """A parishioner's request for access to the portal.

    The account is created at registration; access is granted only once the
    rector or an administrator approves the request.
    """

    class Status(models.TextChoices):
        PENDING = "pending", _("На рассмотрении")
        APPROVED = "approved", _("Одобрено")
        REJECTED = "rejected", _("Отклонено")

    user = models.OneToOneField(User, on_delete=models.CASCADE, related_name="membership_request")
    phone = models.CharField("Телефон", max_length=30, blank=True)
    parish_connection = models.CharField(
        "Связь с приходом", max_length=200, blank=True,
        help_text="Как человек связан с приходом — необязательно.",
    )
    note = models.TextField("Сообщение", blank=True, help_text="Что заявитель хочет сообщить совету.")
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.PENDING)
    is_council_member = models.BooleanField(
        "Член совета", default=False,
        help_text="Отметьте до одобрения, чтобы дать полный доступ — "
                  "протоколы для совета и финансовые отчёты.",
    )
    approved_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True,
        related_name="approved_membership_requests",
    )
    approved_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        verbose_name = "Заявка на доступ"
        verbose_name_plural = "Заявки на доступ"

    def __str__(self):
        return f"{self.user.get_full_name() or self.user.username} — {self.get_status_display()}"


class Meeting(models.Model):
    """A parish council meeting."""

    class Status(models.TextChoices):
        PLANNED = "planned", _("Запланировано")
        HELD = "held", _("Состоялось")
        CANCELLED = "cancelled", _("Отменено")

    title = models.CharField("Название", max_length=300)
    date = models.DateField("Дата")
    time = models.TimeField("Время", null=True, blank=True)
    location = models.CharField("Место", max_length=300, blank=True)
    agenda = models.TextField("Повестка", blank=True)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.PLANNED)
    # Day offsets (e.g. 7, 1) whose reminder e-mail has already gone out.
    reminders_sent = models.JSONField("Отправленные напоминания", default=list, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-date", "-time"]
        verbose_name = "Заседание совета"
        verbose_name_plural = "Заседания совета"

    def __str__(self):
        return f"{self.title} — {self.date:%d.%m.%Y}"

    @property
    def is_upcoming(self):
        return self.status == self.Status.PLANNED and self.date >= timezone.now().date()


class Protocol(models.Model):
    """Minutes of a meeting."""

    meeting = models.ForeignKey(
        Meeting, on_delete=models.CASCADE, related_name="protocols", null=True, blank=True,
    )
    title = models.CharField("Название", max_length=300)
    body = models.TextField("Протокол", blank=True)
    decisions = models.TextField(
        "Решения", blank=True,
        help_text="Что решили, кто отвечает, к какому сроку.",
    )
    file = models.FileField(
        "Файл", upload_to="council/protocols/", blank=True, null=True, storage=council_storage,
        help_text="Необязательно: приложенный документ (PDF / DOCX).",
    )
    council_only = models.BooleanField(
        "Только для совета", default=True,
        help_text="Выключите, чтобы протокол увидели все одобренные прихожане.",
    )
    is_published = models.BooleanField(
        "Опубликован", default=True, help_text="Черновики в портале не видны.",
    )
    created_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True, related_name="created_protocols",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]
        verbose_name = "Протокол"
        verbose_name_plural = "Протоколы"

    def __str__(self):
        return self.title


class Report(models.Model):
    """A financial or activity report shared in the portal."""

    class Category(models.TextChoices):
        FINANCIAL = "financial", _("Финансовый")
        ACTIVITY = "activity", _("О деятельности")
        OTHER = "other", _("Другое")

    title = models.CharField("Название", max_length=300)
    category = models.CharField(max_length=12, choices=Category.choices, default=Category.FINANCIAL)
    period = models.CharField(
        "Период", max_length=100, blank=True, help_text="Например «I квартал 2026» или «2025 год».",
    )
    body = models.TextField("Кратко", blank=True)
    file = models.FileField(
        "Файл", upload_to="council/reports/", blank=True, null=True, storage=council_storage,
        help_text="Приложенный отчёт (PDF / XLSX) — доступен одобренным участникам.",
    )
    council_only = models.BooleanField(
        "Только для совета", default=True,
        help_text="Выключите, чтобы отчёт увидели все одобренные прихожане.",
    )
    is_published = models.BooleanField("Опубликован", default=True)
    created_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True, related_name="created_council_reports",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]
        verbose_name = "Отчёт совета"
        verbose_name_plural = "Отчёты совета"

    def __str__(self):
        return f"{self.title} ({self.get_category_display()})"


class MeetingDocument(models.Model):
    """Any file attached to a meeting: audio, reports, photos, presentations."""

    class Category(models.TextChoices):
        FINANCIAL = "financial", _("Финансовый отчёт")
        COMMITTEE = "committee", _("Отчёт комиссии")
        AUDIO = "audio", _("Аудиозапись")
        PHOTO = "photo", _("Фото")
        PRESENTATION = "presentation", _("Презентация")
        OTHER = "other", _("Другой документ")

    meeting = models.ForeignKey(Meeting, on_delete=models.CASCADE, related_name="documents")
    title = models.CharField("Название", max_length=300)
    category = models.CharField(max_length=12, choices=Category.choices, default=Category.OTHER)
    file = models.FileField("Файл", upload_to="council/meeting_docs/%Y/%m/", storage=council_storage)
    description = models.TextField("Описание", blank=True)
    council_only = models.BooleanField(
        "Только для совета", default=True,
        help_text="Выключите, чтобы файл увидели все одобренные прихожане.",
    )
    is_published = models.BooleanField("Опубликован", default=True)
    uploaded_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True, related_name="uploaded_meeting_docs",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["category", "title"]
        verbose_name = "Документ заседания"
        verbose_name_plural = "Документы заседаний"

    def __str__(self):
        return self.title

    @property
    def is_image(self):
        return (self.file.name or "").lower().endswith((".jpg", ".jpeg", ".png", ".gif", ".webp"))

    @property
    def is_audio(self):
        return (self.file.name or "").lower().endswith((".mp3", ".m4a", ".ogg", ".wav"))


class ActionItem(models.Model):
    """A task or decision with an owner and a due date.

    Deliberately shared between the council and the ministries: a decision taken
    at a meeting is usually carried out inside a ministry, and splitting that
    into two unrelated task lists is how things get lost.
    """

    class Status(models.TextChoices):
        OPEN = "open", _("В работе")
        DONE = "done", _("Выполнено")

    title = models.CharField("Задача", max_length=300)
    description = models.TextField("Описание", blank=True)
    meeting = models.ForeignKey(
        Meeting, on_delete=models.SET_NULL, null=True, blank=True, related_name="action_items",
    )
    protocol = models.ForeignKey(
        Protocol, on_delete=models.SET_NULL, null=True, blank=True, related_name="action_items",
    )
    ministry = models.ForeignKey(
        "ministries.Ministry", on_delete=models.SET_NULL, null=True, blank=True,
        related_name="action_items",
    )
    ministry_project = models.ForeignKey(
        "ministries.MinistryProject", on_delete=models.SET_NULL, null=True, blank=True,
        related_name="action_items",
    )
    assignee = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True, related_name="action_items",
    )
    due_date = models.DateField("Срок", null=True, blank=True)
    status = models.CharField(max_length=8, choices=Status.choices, default=Status.OPEN)
    # Day offsets (e.g. 3, 0) whose deadline reminder has already gone out.
    reminders_sent = models.JSONField("Отправленные напоминания", default=list, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["status", "due_date", "-created_at"]
        verbose_name = "Поручение"
        verbose_name_plural = "Поручения"

    def __str__(self):
        return self.title

    # Порог «скоро»: неделя. Совет собирается раз в месяц, но поручения
    # исполняются между заседаниями, и неделя — это горизонт, на который
    # человек реально планирует ближайшие дела.
    DUE_SOON_DAYS = 7

    @property
    def days_left(self):
        """Дней до срока; отрицательное — просрочено. None, если срока нет."""
        if self.due_date is None:
            return None
        return (self.due_date - timezone.now().date()).days

    @property
    def is_overdue(self):
        left = self.days_left
        return self.status == self.Status.OPEN and left is not None and left < 0

    @property
    def is_due_soon(self):
        left = self.days_left
        return (
            self.status == self.Status.OPEN
            and left is not None
            and 0 <= left <= self.DUE_SOON_DAYS
        )


class CouncilProject(models.Model):
    """A project of the parish council itself, not of a single ministry."""

    class Status(models.TextChoices):
        IDEA = "idea", _("Идея")
        PLANNED = "planned", _("Запланирован")
        IN_PROGRESS = "in_progress", _("В работе")
        DONE = "done", _("Завершён")

    title = models.CharField("Название", max_length=300)
    description = models.TextField("Описание", blank=True)
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.PLANNED)
    owner = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True, related_name="council_projects",
    )
    due_date = models.DateField("Срок", null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["status", "due_date", "-created_at"]
        verbose_name = "Проект совета"
        verbose_name_plural = "Проекты совета"

    def __str__(self):
        return self.title


class GroupMailing(models.Model):
    """An email sent to a parish group — kept as an audit log of what went out,
    to whom, and from whom."""

    class Audience(models.TextChoices):
        COUNCIL = "council", _("Совет прихода")
        PARISHIONERS = "parishioners", _("Все одобренные прихожане")
        MINISTRY = "ministry", _("Одно служение")

    audience = models.CharField("Кому", max_length=14, choices=Audience.choices)
    ministry = models.ForeignKey(
        "ministries.Ministry", on_delete=models.SET_NULL, null=True, blank=True,
        related_name="mailings",
    )
    subject = models.CharField("Тема", max_length=300)
    body = models.TextField("Текст")
    sent_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True, related_name="sent_mailings",
    )
    recipient_count = models.PositiveIntegerField("Получателей", default=0)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        verbose_name = "Рассылка"
        verbose_name_plural = "Рассылки"

    def __str__(self):
        return f"{self.subject} ({self.created_at:%d.%m.%Y})"

    @property
    def audience_label(self):
        if self.audience == self.Audience.MINISTRY and self.ministry:
            return self.ministry.name
        return self.get_audience_display()


class GroupMailingAttachment(models.Model):
    mailing = models.ForeignKey(GroupMailing, on_delete=models.CASCADE, related_name="attachments")
    file = models.FileField(upload_to="council/mailings/%Y/%m/", storage=council_storage)
    original_name = models.CharField(max_length=300, blank=True)

    class Meta:
        verbose_name = "Вложение рассылки"
        verbose_name_plural = "Вложения рассылок"

    def __str__(self):
        return self.original_name or self.file.name


class AudioRecording(models.Model):
    """A meeting recording and the draft protocol made from it.

    Two roads lead here. A recording made in the browser (or an audio file
    uploaded by hand) arrives as bytes and is transcribed by the site. A
    meeting recorded with **amanu** on a Mac arrives already transcribed, with
    the speakers named (see ``council/amanu.py``), and usually carries no audio
    at all. So ``file`` is optional and ``transcript`` may be filled before
    anything is processed.
    """

    class Status(models.TextChoices):
        UPLOADED = "uploaded", _("Загружено — в очереди")
        PROCESSING = "processing", _("Обрабатывается")
        DONE = "done", _("Готово")
        FAILED = "failed", _("Ошибка")

    class Source(models.TextChoices):
        UPLOAD = "upload", _("Записано или загружено на сайте")
        AMANU = "amanu", _("amanu (Mac)")

    meeting = models.ForeignKey(
        Meeting, on_delete=models.CASCADE, related_name="recordings", verbose_name="Заседание",
    )
    file = models.FileField(
        "Аудиофайл", upload_to="council/audio/%Y/%m/", storage=council_storage, blank=True,
        help_text="Необязательно: сессия amanu приходит с готовой расшифровкой, "
                  "а звук обычно остаётся на Mac.",
    )
    source = models.CharField(
        "Источник", max_length=12, choices=Source.choices, default=Source.UPLOAD,
    )
    # amanu's own id for the session (the moment the recording started), so a
    # hook that fires twice cannot give one meeting two draft protocols.
    external_id = models.CharField("Внешний идентификатор", max_length=200, blank=True, db_index=True)
    status = models.CharField(
        "Статус", max_length=12, choices=Status.choices, default=Status.UPLOADED,
    )
    transcript = models.TextField("Расшифровка", blank=True)
    # amanu's own summary, kept beside the drafted minutes as a second reading.
    summary = models.TextField("Краткое содержание", blank=True)
    # {"me": "о. Иоанн", "them A": "Мария"}: which speaker label is whom.
    speakers = models.JSONField("Говорящие", default=dict, blank=True)
    started_at = models.DateTimeField("Начало записи", null=True, blank=True)
    duration_seconds = models.PositiveIntegerField("Длительность, с", null=True, blank=True)
    error = models.TextField("Ошибка", blank=True)
    protocol = models.ForeignKey(
        Protocol, on_delete=models.SET_NULL, null=True, blank=True,
        related_name="source_recording", verbose_name="Черновик протокола",
    )
    uploaded_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True,
        related_name="uploaded_recordings", verbose_name="Загрузил",
    )
    created_at = models.DateTimeField("Загружено", auto_now_add=True)
    processed_at = models.DateTimeField("Обработано", null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]
        verbose_name = "Аудиозапись заседания"
        verbose_name_plural = "Аудиозаписи заседаний"
        constraints = [
            # Only rows that carry one: a browser recording has no external id.
            models.UniqueConstraint(
                fields=["external_id"],
                condition=~models.Q(external_id=""),
                name="unique_recording_external_id",
            ),
        ]

    def __str__(self):
        return f"Запись: {self.meeting}"

    @property
    def filename(self):
        import os
        return os.path.basename(self.file.name) if self.file else ""

    @property
    def duration_display(self):
        """``95`` minutes → ``1 ч 35 мин``. Blank when nobody said how long."""
        if not self.duration_seconds:
            return ""
        minutes = self.duration_seconds // 60
        hours, minutes = divmod(minutes, 60)
        return f"{hours} ч {minutes} мин" if hours else f"{minutes} мин"

    @property
    def speaker_list(self):
        """The people amanu could name, for printing under the recording."""
        return sorted({name for name in (self.speakers or {}).values() if name})


class ParishProfile(models.Model):
    """Extended parishioner details imported from ChMeetings (one per user).

    First/last name and e-mail live on the User; everything else from the
    People export lives here. Other apps (ministries) read phones and
    birthdays through ``user.parish_profile``.
    """

    user = models.OneToOneField(
        User, on_delete=models.CASCADE, related_name="parish_profile",
        verbose_name="Пользователь",
    )
    person_id = models.CharField(
        "ID в ChMeetings", max_length=50, blank=True, db_index=True,
        help_text="«Person Id» из ChMeetings — защищает от повторного импорта.",
    )
    middle_name = models.CharField("Отчество / второе имя", max_length=150, blank=True)
    nickname = models.CharField("Как обращаться", max_length=150, blank=True)
    gender = models.CharField("Пол", max_length=50, blank=True)
    marital_status = models.CharField("Семейное положение", max_length=50, blank=True)
    anniversary = models.DateField("Годовщина свадьбы", null=True, blank=True)
    engagement_date = models.DateField("Дата помолвки", null=True, blank=True)
    birthdate = models.DateField("Дата рождения", null=True, blank=True)
    age = models.PositiveIntegerField("Возраст", null=True, blank=True)
    mobile_phone = models.CharField("Мобильный телефон", max_length=50, blank=True)
    home_phone = models.CharField("Домашний телефон", max_length=50, blank=True)
    facebook = models.CharField("Facebook", max_length=255, blank=True)
    education_level = models.CharField("Образование", max_length=150, blank=True)
    school = models.CharField("Учебное заведение", max_length=255, blank=True)
    qualification = models.CharField("Специальность", max_length=255, blank=True)
    grade = models.CharField("Класс / курс", max_length=50, blank=True)
    employer = models.CharField("Место работы", max_length=255, blank=True)
    job_title = models.CharField("Должность", max_length=255, blank=True)
    talents_and_hobbies = models.TextField("Таланты и увлечения", blank=True)
    address_line = models.CharField("Адрес", max_length=255, blank=True)
    city = models.CharField("Город", max_length=150, blank=True)
    state = models.CharField("Штат", max_length=100, blank=True)
    zip_code = models.CharField("Индекс", max_length=20, blank=True)
    notes = models.TextField("Заметки", blank=True)
    join_date = models.DateField("Дата прихода в общину", null=True, blank=True)
    group_name = models.CharField("Группа", max_length=255, blank=True)
    family_id = models.CharField("ID семьи", max_length=50, blank=True)
    family_role = models.CharField("Роль в семье", max_length=100, blank=True)
    baptism_date = models.DateField("Дата крещения", null=True, blank=True)
    update_date = models.DateTimeField("Обновлено в ChMeetings", null=True, blank=True)
    created_at = models.DateTimeField("Создано", auto_now_add=True)

    class Meta:
        verbose_name = "Профиль прихожанина"
        verbose_name_plural = "Профили прихожан"

    def __str__(self):
        return f"Профиль: {self.user}"

    @property
    def phone(self):
        return self.mobile_phone or self.home_phone
