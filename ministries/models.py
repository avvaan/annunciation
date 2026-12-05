import re

from django.conf import settings
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.utils import timezone
from django.utils.text import slugify
from django.utils.translation import gettext_lazy as _

from gallery.storage import gallery_storage

from .storage import private_storage

User = settings.AUTH_USER_MODEL


class Ministry(models.Model):
    """A parish ministry — public card + a member/leader portal workspace."""

    name = models.CharField(max_length=200)
    slug = models.SlugField(max_length=220, unique=True, blank=True, allow_unicode=True)
    image = models.ImageField(upload_to="ministries/", blank=True)
    description = models.TextField(blank=True)
    announcement = models.TextField(blank=True, help_text="Короткая закреплённая новость на странице служения")
    leaders = models.ManyToManyField(User, related_name="led_ministries", blank=True)
    is_private = models.BooleanField(
        default=False, help_text="Закрытое служение: содержимое видно только участникам и лидерам"
    )
    is_active = models.BooleanField(default=True)
    order = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)

    # ── What this ministry keeps track of ────────────────────────────────
    # Each switch turns on one working tool on the ministry page. A ministry
    # whose name says what it is ("Кофе после Литургии", "Катехизация") gets
    # the tool without the switch — see the is_* properties below.
    tracks_coffee_hour = models.BooleanField(
        "График трапезы после Литургии", default=False,
        help_text="Список добровольцев, очередь по воскресеньям, памятка и напоминания.",
    )
    tracks_catechumens = models.BooleanField(
        "Ведёт список оглашаемых", default=False,
        help_text="Оглашаемые и желающие креститься — видят только участники служения.",
    )
    tracks_attendance = models.BooleanField(
        "Отмечает посещаемость", default=False,
        help_text="Кто был на субботней и воскресной службе; кого давно не видно.",
    )
    # Off by default, unlike St Nina's: here MinistryPhoto.is_public already
    # meant "shown to guests on the ministry page", and the parish never
    # agreed to those photos also going into the site-wide gallery. A leader
    # opts in on the ministry's edit page.
    publish_photos = models.BooleanField(
        "Делиться фотографиями в галерее сайта", default=False,
        help_text="Открытые фотографии служения попадают в его альбом в "
                  "фотогалерее сайта. Закрытое служение не публикует ничего.",
    )
    tracks_sponsors = models.BooleanField(
        "Ведёт список спонсоров", default=False,
        help_text="Список возможных спонсоров праздника и журнал разговоров с ними.",
    )
    # ── Coffee Hour settings ─────────────────────────────────────────────
    one_turn_per_cycle = models.BooleanField(
        "Каждый служит раз за круг", default=False,
        help_text="Кто уже послужил, ждёт, пока лидер не начнёт новый круг.",
    )
    cycle_started_on = models.DateField(
        "Текущий круг начат", null=True, blank=True,
        help_text="Очереди до этой даты не считаются. Круг никогда не начинается "
                  "заново сам — это решает лидер.",
    )
    coffee_team_size = models.PositiveSmallIntegerField(
        "Человек в воскресенье", default=4,
        validators=[MinValueValidator(1), MaxValueValidator(12)],
        help_text="Сколько человек служат вместе в одно воскресенье.",
    )
    handout_intro = models.TextField(
        "Вступление к памятке", blank=True,
        help_text="Текст в начале печатной памятки для дежурных. Пусто — стандартный текст.",
    )

    class Meta:
        ordering = ["order", "name"]
        verbose_name = "Служение"
        verbose_name_plural = "Служения"

    def __str__(self):
        return self.name

    def save(self, *args, **kwargs):
        if not self.slug:
            base = slugify(self.name, allow_unicode=True) or "ministry"
            slug = base
            i = 2
            while (
                slug in RESERVED_SLUGS
                or Ministry.objects.filter(slug=slug).exclude(pk=self.pk).exists()
            ):
                slug = f"{base}-{i}"
                i += 1
            self.slug = slug
        super().save(*args, **kwargs)

    def is_leader(self, user):
        if not getattr(user, "is_authenticated", False):
            return False
        if user.is_superuser or user.is_staff:
            return True
        # As on St Nina's portal, the parish council leads every ministry for
        # permission's sake: a council member can step in anywhere.
        if _is_council_member(user):
            return True
        if self.leaders.filter(pk=user.pk).exists():
            return True
        return self.memberships.filter(user=user, role=MinistryMembership.Role.LEADER,
                                        status=MinistryMembership.Status.ACTIVE).exists()

    def is_member(self, user):
        if self.is_leader(user):
            return True
        if not getattr(user, "is_authenticated", False):
            return False
        return self.memberships.filter(user=user, status=MinistryMembership.Status.ACTIVE).exists()

    def membership_for(self, user):
        if not getattr(user, "is_authenticated", False):
            return None
        return self.memberships.filter(user=user).first()

    # ── Which working tools the page shows ───────────────────────────────

    def _haystack(self):
        return f"{self.slug or ''} {self.name or ''}".lower()

    @property
    def is_coffee_hour(self):
        if self.tracks_coffee_hour:
            return True
        hay = self._haystack()
        return "coffee" in hay or "кофе" in hay

    @property
    def is_catechists(self):
        """The catechism ministry: Saturday rota, catechumens, inquirers.

        Coffee Hour is excluded outright: on St Nina's site the catechumen
        switch was once ticked on the fellowship-meal ministry by mistake,
        and a meal rota showing a list of catechumens is simply wrong.
        """
        if self.is_coffee_hour:
            return False
        hay = self._haystack()
        return self.tracks_catechumens or "catech" in hay or "катех" in hay or "оглаш" in hay

    @property
    def is_followup(self):
        """Records weekend attendance and flags people who stopped coming."""
        if self.is_coffee_hour:
            return False
        hay = self._haystack()
        return self.tracks_attendance or "follow" in hay or "посещаем" in hay

    @property
    def keeps_sponsor_list(self):
        if self.tracks_sponsors:
            return True
        hay = self._haystack()
        if "festival" in hay or "фестивал" in hay:
            return True
        # "Fest" on its own counts; "manifest" does not.
        return "fest" in re.split(r"[^a-z]+", hay)

    @property
    def shows_catechumens(self):
        return self.tracks_catechumens and self.is_catechists


# Fixed URL segments under /ministries/ that a ministry slug must never take,
# or its page would be shadowed by (or shadow) a portal page.
RESERVED_SLUGS = frozenset({
    "login", "logout", "signup", "dashboard", "profile", "password", "accounts",
    "membership", "topic", "comment", "attachment", "supply", "document",
    "report", "project", "schedule", "catechumen", "inquirer", "sponsor",
    "sponsor-contact", "task", "photo", "attendance", "coffee-hour", "api",
})


def _is_council_member(user):
    try:
        from council.access import is_council_member
    except ImportError:  # the council app is optional for this check
        return False
    return is_council_member(user)


class MinistryMembership(models.Model):
    class Role(models.TextChoices):
        MEMBER = "member", _("Участник")
        LEADER = "leader", _("Лидер")

    class Status(models.TextChoices):
        PENDING = "pending", _("Заявка на рассмотрении")
        ACTIVE = "active", _("Активен")

    ministry = models.ForeignKey(Ministry, on_delete=models.CASCADE, related_name="memberships")
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="ministry_memberships")
    role = models.CharField(max_length=10, choices=Role.choices, default=Role.MEMBER)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.PENDING)
    message = models.TextField(blank=True)
    approved_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True, related_name="approved_memberships"
    )
    approved_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = ("ministry", "user")
        verbose_name = "Участие в служении"
        verbose_name_plural = "Участие в служениях"

    def __str__(self):
        return f"{self.user} — {self.ministry} ({self.get_role_display()})"


VISIBILITY_CHOICES = [
    ("all", _("Все посетители портала")),
    ("members", _("Только участники служения")),
    ("leaders", _("Только лидеры служения")),
]


class MinistryProject(models.Model):
    class Status(models.TextChoices):
        IDEA = "idea", _("Идея")
        PLANNED = "planned", _("Запланирован")
        IN_PROGRESS = "in_progress", _("В работе")
        DONE = "done", _("Завершён")

    ministry = models.ForeignKey(Ministry, on_delete=models.CASCADE, related_name="projects")
    title = models.CharField(max_length=200)
    description = models.TextField(blank=True)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.IDEA)
    due_date = models.DateField(null=True, blank=True)
    owner = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        verbose_name = "Проект служения"
        verbose_name_plural = "Проекты служений"

    def __str__(self):
        return self.title


class MinistryTopic(models.Model):
    ministry = models.ForeignKey(Ministry, on_delete=models.CASCADE, related_name="topics")
    title = models.CharField(max_length=200)
    body = models.TextField(blank=True)
    author = models.ForeignKey(User, on_delete=models.SET_NULL, null=True)
    is_pinned = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-is_pinned", "-created_at"]
        verbose_name = "Тема обсуждения"
        verbose_name_plural = "Темы обсуждений"

    def __str__(self):
        return self.title


class MinistryComment(models.Model):
    topic = models.ForeignKey(MinistryTopic, on_delete=models.CASCADE, related_name="comments")
    author = models.ForeignKey(User, on_delete=models.SET_NULL, null=True)
    body = models.TextField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at"]
        verbose_name = "Комментарий"
        verbose_name_plural = "Комментарии"

    def __str__(self):
        return f"Комментарий к «{self.topic}»"


def ministry_attachment_path(instance, filename):
    ministry = instance.ministry if (instance.topic_id or instance.comment_id) else None
    return f"ministries/{ministry.pk if ministry else 'x'}/attachments/{filename}"


class MinistryAttachment(models.Model):
    topic = models.ForeignKey(MinistryTopic, on_delete=models.CASCADE, null=True, blank=True, related_name="attachments")
    comment = models.ForeignKey(MinistryComment, on_delete=models.CASCADE, null=True, blank=True, related_name="attachments")
    file = models.FileField(upload_to=ministry_attachment_path, storage=private_storage)
    uploaded_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True,
        related_name="ministry_attachments", verbose_name="Загрузил",
    )
    uploaded_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "Вложение"
        verbose_name_plural = "Вложения"

    def __str__(self):
        return self.file.name

    @property
    def is_image(self):
        return self.file.name.lower().endswith((".jpg", ".jpeg", ".png", ".gif", ".webp"))

    @property
    def filename(self):
        return self.file.name.rsplit("/", 1)[-1]

    @property
    def ministry(self):
        if self.topic_id:
            return self.topic.ministry
        if self.comment_id:
            return self.comment.topic.ministry
        return None


class MinistryDocument(models.Model):
    class Category(models.TextChoices):
        GENERAL = "general", _("Общее")
        FINANCIAL = "financial", _("Финансы")
        PLAN = "plan", _("План/протокол")
        PHOTO = "photo", _("Фото")
        OTHER = "other", _("Другое")

    ministry = models.ForeignKey(Ministry, on_delete=models.CASCADE, related_name="documents")
    title = models.CharField(max_length=200)
    description = models.TextField(blank=True)
    file = models.FileField(upload_to="ministries/%Y/documents/", storage=private_storage)
    category = models.CharField(max_length=20, choices=Category.choices, default=Category.GENERAL)
    visibility = models.CharField(max_length=10, choices=VISIBILITY_CHOICES, default="members")
    uploaded_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True)
    uploaded_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-uploaded_at"]
        verbose_name = "Документ служения"
        verbose_name_plural = "Документы служений"

    def __str__(self):
        return self.title


class MinistryReport(models.Model):
    ministry = models.ForeignKey(Ministry, on_delete=models.CASCADE, related_name="reports")
    title = models.CharField(max_length=200)
    period = models.CharField(max_length=100, blank=True)
    body = models.TextField(blank=True)
    file = models.FileField(upload_to="ministries/%Y/reports/", storage=private_storage, blank=True)
    visibility = models.CharField(max_length=10, choices=VISIBILITY_CHOICES, default="all")
    created_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        verbose_name = "Отчёт служения"
        verbose_name_plural = "Отчёты служений"

    def __str__(self):
        return self.title


class MinistryPhoto(models.Model):
    ministry = models.ForeignKey(Ministry, on_delete=models.CASCADE, related_name="photos")
    # gallery_storage, the gallery's own storage: the public album's copy of
    # this photo (gallery.Photo.ministry_photo) points at the same stored file
    # by name, so publishing never uploads or stores a picture twice.
    image = models.ImageField(upload_to="ministries/%Y/photos/", storage=gallery_storage)
    caption = models.CharField(max_length=200, blank=True)
    uploaded_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True)
    uploaded_at = models.DateTimeField(auto_now_add=True)
    is_public = models.BooleanField(
        "Показывать гостям", default=True,
        help_text="Снято — фото видят только участники служения. Отмечено — его "
                  "видят гости на странице служения и, если служение делится "
                  "фотографиями, в фотогалерее сайта. Закрытое служение не "
                  "показывает гостям ничего.",
    )

    class Meta:
        ordering = ["-uploaded_at"]
        verbose_name = "Фото служения"
        verbose_name_plural = "Фото служений"

    def __str__(self):
        return self.caption or f"Фото #{self.pk}"


class MinistryScheduleEntry(models.Model):
    ministry = models.ForeignKey(Ministry, on_delete=models.CASCADE, related_name="schedule_entries")
    date = models.DateField()
    person = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="ministry_shifts")
    second_person = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True, related_name="ministry_shifts_second"
    )
    note = models.CharField(max_length=200, blank=True)
    # Free-text names, for people who have no account and for the Coffee
    # Hour rota, which mirrors its assignments here (coffee_hour.sync_entry_names)
    # so the PDF, the reminder and the plain schedule list read one place.
    person_name = models.CharField("Кто (текстом)", max_length=300, blank=True)
    second_person_name = models.CharField("Кто ещё (текстом)", max_length=300, blank=True)
    # Days-before offsets already reminded (send_coffee_hour_reminders), so a
    # daily cron never sends the same reminder twice.
    reminders_sent = models.JSONField(default=list, blank=True)

    class Meta:
        ordering = ["date"]
        verbose_name = "Запись в графике"
        verbose_name_plural = "График служений"

    def __str__(self):
        return f"{self.ministry} — {self.date:%d.%m.%Y}"

    @staticmethod
    def _user_label(user):
        return (user.get_full_name() or user.username).strip() if user else ""

    @property
    def person_label(self):
        return self.person_name.strip() or self._user_label(self.person)

    @property
    def second_person_label(self):
        return self.second_person_name.strip() or self._user_label(self.second_person)

    @property
    def team_label(self):
        return ", ".join(p for p in (self.person_label, self.second_person_label) if p)


class MinistrySupplyRequest(models.Model):
    class Status(models.TextChoices):
        OPEN = "open", _("Нужно купить")
        DONE = "done", _("Куплено")

    ministry = models.ForeignKey(Ministry, on_delete=models.CASCADE, related_name="supply_requests")
    item = models.CharField(max_length=200)
    note = models.CharField(max_length=300, blank=True)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.OPEN)
    requested_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["status", "-created_at"]
        verbose_name = "Заявка на закупку"
        verbose_name_plural = "Заявки на закупку"

    def __str__(self):
        return self.item


# ─────────────────────────────────────────────────────────────────────────────
# Accounts
# ─────────────────────────────────────────────────────────────────────────────

class AccountSignup(models.Model):
    """A self-registered account waiting for approval.

    Sign-up creates the user inactive, so it cannot sign in; an admin, a
    council member or any ministry leader approves it on the approvals page.
    Accounts created before this existed have no row and stay as they were.
    """

    user = models.OneToOneField(User, on_delete=models.CASCADE, related_name="account_signup")
    approved = models.BooleanField("Одобрено", default=False)
    approved_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True,
        related_name="approved_signups", verbose_name="Одобрил",
    )
    approved_at = models.DateTimeField("Когда одобрено", null=True, blank=True)
    created_at = models.DateTimeField("Заявка подана", auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        verbose_name = "Регистрация"
        verbose_name_plural = "Регистрации"

    def __str__(self):
        return f"{self.user} ({'одобрено' if self.approved else 'ждёт'})"


class PortalProfile(models.Model):
    """Contact details a portal user keeps themselves.

    The phone lives here rather than on the council's MembershipRequest so
    editing one's profile never creates or touches a council access request.
    """

    user = models.OneToOneField(User, on_delete=models.CASCADE, related_name="portal_profile")
    phone = models.CharField("Телефон", max_length=40, blank=True)
    parish_connection = models.CharField(
        "Связь с приходом", max_length=200, blank=True,
        help_text="Например: прихожанин с 2015 года, пою в хоре.",
    )

    class Meta:
        verbose_name = "Профиль портала"
        verbose_name_plural = "Профили портала"

    def __str__(self):
        return str(self.user)


class NotificationSetting(models.Model):
    """How many ministry e-mails one person wants."""

    LEVEL_ALL = "all"
    LEVEL_MINE = "mine"
    LEVEL_OFF = "off"
    LEVEL_CHOICES = [
        (LEVEL_ALL, _("Все уведомления служений, в которых я состою")),
        (LEVEL_MINE, _("Только обсуждения, в которых я участвую")),
        (LEVEL_OFF, _("Не присылать уведомления служений")),
    ]

    user = models.OneToOneField(
        User, on_delete=models.CASCADE, related_name="ministry_notification_setting",
    )
    ministry_level = models.CharField(
        "Письма служений", max_length=8, choices=LEVEL_CHOICES, default=LEVEL_ALL,
    )

    class Meta:
        verbose_name = "Настройка уведомлений"
        verbose_name_plural = "Настройки уведомлений"

    def __str__(self):
        return f"{self.user}: {self.get_ministry_level_display()}"


# ─────────────────────────────────────────────────────────────────────────────
# Coffee Hour
# ─────────────────────────────────────────────────────────────────────────────

class CoffeeHourDuty(models.Model):
    """One line of what the Coffee Hour team does — kept as data.

    Two kinds: the duties (the full list on the page, the handout and the
    reminder) and the short checklist ticked off on the printed handout.
    Seeded with a neutral list by a migration and edited in the admin.
    """

    KIND_DUTY = "duty"
    KIND_CHECKLIST = "checklist"
    KIND_CHOICES = [
        (KIND_DUTY, _("Обязанность")),
        (KIND_CHECKLIST, _("Пункт памятки")),
    ]

    kind = models.CharField("Вид", max_length=10, choices=KIND_CHOICES, default=KIND_DUTY)
    text = models.CharField("Текст", max_length=300)
    order = models.PositiveIntegerField("Порядок", default=0)
    is_active = models.BooleanField("Показывать", default=True)

    class Meta:
        ordering = ["kind", "order", "pk"]
        verbose_name = "Обязанность дежурных"
        verbose_name_plural = "Обязанности дежурных на трапезе"

    def __str__(self):
        return self.text


class CoffeeHourParticipant(models.Model):
    """One volunteer on the Coffee Hour master list.

    ``user`` is optional on purpose: a leader must be able to add someone who
    has no portal login — the name and a phone number are all the rota needs.
    """

    ministry = models.ForeignKey(Ministry, on_delete=models.CASCADE, related_name="coffee_participants")
    user = models.ForeignKey(
        User, on_delete=models.CASCADE, null=True, blank=True,
        related_name="coffee_hour_participations", verbose_name="Учётная запись",
        help_text="Если у добровольца есть учётная запись на сайте.",
    )
    full_name = models.CharField(
        "Имя", max_length=200, blank=True,
        help_text="Как писать в графике. Обязательно, если учётной записи нет.",
    )
    phone = models.CharField("Телефон", max_length=50, blank=True)
    email = models.EmailField("E-mail", blank=True)
    pairing_note = models.CharField(
        "С кем / пожелания", max_length=200, blank=True,
        help_text="Например: «вместе с семьёй Ивановых», «не в первое воскресенье».",
    )
    is_active = models.BooleanField(
        "В очереди", default=True,
        help_text="Снято — человек остаётся в списке, но очередь его пропускает.",
    )
    order = models.PositiveIntegerField("Порядок в очереди", default=0)
    served_marked_on = models.DateField(
        "Отмечен как послуживший", null=True, blank=True,
        help_text="Лидер отметил, что человек отслужил в воскресенье, которого "
                  "нет в графике. Считается как дежурство в этот день.",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["ministry", "user"], condition=models.Q(user__isnull=False),
                name="ministries_unique_coffee_participant_user",
            ),
        ]
        ordering = ["order", "full_name", "user__last_name", "user__first_name"]
        verbose_name = "Доброволец трапезы"
        verbose_name_plural = "Добровольцы трапезы"

    def __str__(self):
        return self.display_name

    @property
    def display_name(self):
        if self.full_name.strip():
            return self.full_name.strip()
        if self.user_id:
            return (self.user.get_full_name() or self.user.username).strip()
        return str(_("Без имени"))

    @property
    def contact_email(self):
        return (self.email or (self.user.email if self.user_id else "") or "").strip()

    @property
    def contact_phone(self):
        """Typed phone first, then whatever the parish records already know."""
        if self.phone.strip():
            return self.phone.strip()
        return user_phone(self.user) if self.user_id else ""


def user_phone(user):
    """A person's phone from wherever the site keeps one.

    The portal profile first; then, if those apps provide them, the council's
    parish profile and access request. Every lookup is guarded so this works
    whether or not the council area has a ParishProfile model.
    """
    if user is None:
        return ""
    candidates = []
    for relation, fields in (
        ("portal_profile", ("phone",)),
        ("parish_profile", ("mobile_phone", "home_phone", "phone")),
        ("membership_request", ("phone",)),
    ):
        try:
            obj = getattr(user, relation, None)
        except Exception:  # noqa: BLE001 — a missing related row raises
            obj = None
        if obj is None:
            continue
        candidates.extend(getattr(obj, f, "") for f in fields)
    for number in candidates:
        if (number or "").strip():
            return number.strip()
    return ""


class CoffeeHourAssignment(models.Model):
    """One volunteer serving on one Sunday — the real record of who serves."""

    entry = models.ForeignKey(
        MinistryScheduleEntry, on_delete=models.CASCADE, related_name="coffee_assignments",
    )
    participant = models.ForeignKey(
        CoffeeHourParticipant, on_delete=models.CASCADE, related_name="assignments",
    )
    order = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = [("entry", "participant")]
        ordering = ["order", "pk"]
        verbose_name = "Дежурство"
        verbose_name_plural = "Дежурства на трапезе"

    def __str__(self):
        return f"{self.participant} — {self.entry.date:%d.%m.%Y}"


class FastingWeekNote(models.Model):
    """A hand-written fasting note for one Coffee Hour Sunday.

    The calendar (services.fasting) and the service schedule already say what
    the rule is; a row here overrides both for a single Sunday.
    """

    date = models.DateField("Воскресенье", unique=True)
    is_fast = models.BooleanField("Постная седмица", default=True)
    label = models.CharField("Заголовок", max_length=120, blank=True)
    note = models.TextField("Что можно принести", blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-date"]
        verbose_name = "Заметка о посте"
        verbose_name_plural = "Заметки о посте (трапеза)"

    def __str__(self):
        return f"{self.date:%d.%m.%Y} — {self.label or 'заметка о посте'}"

    def as_guidance(self, fallback=None):
        """The same shape as services.fasting guidance."""
        from .fasting import computed_guidance

        base = fallback or computed_guidance(self.date)
        label_ru = (getattr(self, "label_ru", "") or self.label or "").strip()
        label_en = (getattr(self, "label_en", "") or "").strip()
        note_ru = (getattr(self, "note_ru", "") or self.note or "").strip()
        note_en = (getattr(self, "note_en", "") or "").strip()
        return {
            "key": "custom",
            "is_fast": self.is_fast,
            "label_ru": label_ru or base["label_ru"],
            "label_en": label_en or label_ru or base["label_en"],
            "note_ru": note_ru or base["note_ru"],
            "note_en": note_en or note_ru or base["note_en"],
            "is_custom": True,
            "source": "note",
        }


# ─────────────────────────────────────────────────────────────────────────────
# Attendance (the follow-up ministry)
# ─────────────────────────────────────────────────────────────────────────────

class ServiceWeekend(models.Model):
    """One weekend of services: Saturday evening and Sunday morning.

    ``date`` is the Sunday; the Saturday service is the day before.
    """

    ministry = models.ForeignKey(Ministry, on_delete=models.CASCADE, related_name="service_weekends")
    date = models.DateField("Воскресенье")
    note = models.CharField("Пометка", max_length=200, blank=True, help_text="Например, праздник.")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-date"]
        unique_together = [("ministry", "date")]
        verbose_name = "Выходные (посещаемость)"
        verbose_name_plural = "Выходные (посещаемость)"

    def __str__(self):
        return f"{self.ministry} — {self.date:%d.%m.%Y}"

    @property
    def saturday(self):
        from datetime import timedelta

        return self.date - timedelta(days=1)


class ServiceAttendance(models.Model):
    """Someone marked present at least once that weekend; no row = absent."""

    weekend = models.ForeignKey(ServiceWeekend, on_delete=models.CASCADE, related_name="attendance")
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="ministry_attendance")
    saturday = models.BooleanField("Суббота", default=False)
    sunday = models.BooleanField("Воскресенье", default=False)

    class Meta:
        unique_together = [("weekend", "user")]
        verbose_name = "Отметка о посещении"
        verbose_name_plural = "Отметки о посещении"

    def __str__(self):
        return f"{self.user} @ {self.weekend.date:%d.%m.%Y}"

    @property
    def present(self):
        return self.saturday or self.sunday


# ─────────────────────────────────────────────────────────────────────────────
# Catechesis
# ─────────────────────────────────────────────────────────────────────────────

class Catechumen(models.Model):
    """A catechumen: since when, who mentors them, when they were baptised."""

    ministry = models.ForeignKey(Ministry, on_delete=models.CASCADE, related_name="catechumens")
    name = models.CharField("Имя", max_length=200)
    since = models.DateField("Оглашаемый с")
    email = models.EmailField(
        "E-mail", blank=True,
        help_text="Чтобы сообщить оглашаемому, кто назначен наставником (необязательно).",
    )
    note = models.CharField("Заметки", max_length=300, blank=True)
    mentor = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True,
        related_name="mentored_catechumens", verbose_name="Наставник",
        help_text="Участник служения, восприемник и наставник до Крещения.",
    )
    baptized_on = models.DateField("Крещён(а)", null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-since", "name"]
        verbose_name = "Оглашаемый"
        verbose_name_plural = "Оглашаемые"

    def __str__(self):
        return self.name

    @property
    def is_baptized(self):
        return self.baptized_on is not None


def catechesis_ministry():
    """The ministry that keeps the catechumen and inquirer lists, or None."""
    flagged = Ministry.objects.filter(tracks_catechumens=True, is_active=True)
    for ministry in flagged:
        if ministry.is_catechists:
            return ministry
    for ministry in Ministry.objects.filter(is_active=True):
        if ministry.is_catechists:
            return ministry
    return None


class Inquirer(models.Model):
    """Someone who asked to begin catechesis, not yet a catechumen.

    They come from a public enquiry form (see ``ministries.catechesis
    .record_inquiry``); a catechist receives them with ``make_catechumen()``
    once the prayer has been read over them.
    """

    STATUS_NEW = "new"
    STATUS_CONTACTED = "contacted"
    STATUS_CATECHUMEN = "catechumen"
    STATUS_ARCHIVED = "archived"
    STATUS_CHOICES = [
        (STATUS_NEW, _("Новое обращение")),
        (STATUS_CONTACTED, _("Связались")),
        (STATUS_CATECHUMEN, _("Принят(а) в оглашаемые")),
        (STATUS_ARCHIVED, _("В архиве")),
    ]

    ministry = models.ForeignKey(
        Ministry, on_delete=models.SET_NULL, null=True, blank=True, related_name="inquirers",
    )
    name = models.CharField("Имя", max_length=200)
    phone = models.CharField("Телефон", max_length=30, blank=True)
    address = models.CharField("Адрес", max_length=300, blank=True)
    age = models.PositiveIntegerField("Возраст", null=True, blank=True)
    email = models.EmailField("E-mail", blank=True)
    message = models.TextField("Сообщение", blank=True)
    status = models.CharField("Состояние", max_length=12, choices=STATUS_CHOICES, default=STATUS_NEW)
    admin_notes = models.TextField("Заметки катехизатора", blank=True)
    catechumen = models.ForeignKey(
        Catechumen, on_delete=models.SET_NULL, null=True, blank=True,
        related_name="from_inquirer", verbose_name="Запись оглашаемого",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        verbose_name = "Обращение о Крещении"
        verbose_name_plural = "Обращения о Крещении"

    def __str__(self):
        return self.name

    @property
    def is_catechumen(self):
        return self.catechumen_id is not None

    def make_catechumen(self, since=None, ministry=None):
        """Receive this enquiry as a catechumen. Idempotent."""
        if self.catechumen_id:
            return self.catechumen
        target = ministry or self.ministry or catechesis_ministry()
        if target is None:
            raise ValueError("No catechesis ministry exists to hold the catechumen.")
        catechumen = Catechumen.objects.create(
            ministry=target, name=self.name,
            since=since or timezone.localdate(), email=self.email,
        )
        self.catechumen = catechumen
        self.status = self.STATUS_CATECHUMEN
        if not self.ministry_id:
            self.ministry = target
        self.save(update_fields=["catechumen", "status", "ministry"])
        return catechumen


# ─────────────────────────────────────────────────────────────────────────────
# Sponsors (festivals)
# ─────────────────────────────────────────────────────────────────────────────

class Sponsor(models.Model):
    """A potential (or confirmed) sponsor of a parish festival.

    Who might give, what we ask for, who on the team owns the conversation,
    and — the point of the page — who actually spoke to them and what came of
    it, as a log of SponsorContact rows.
    """

    STATUS_TO_CONTACT = "to_contact"
    STATUS_CONTACTED = "contacted"
    STATUS_IN_TALKS = "in_talks"
    STATUS_COMMITTED = "committed"
    STATUS_RECEIVED = "received"
    STATUS_DECLINED = "declined"
    STATUS_NO_RESPONSE = "no_response"
    STATUS_ARCHIVED = "archived"
    STATUS_CHOICES = [
        (STATUS_TO_CONTACT, _("Связаться")),
        (STATUS_CONTACTED, _("Связались — ждём ответа")),
        (STATUS_IN_TALKS, _("Идёт разговор")),
        (STATUS_COMMITTED, _("Обещали")),
        (STATUS_RECEIVED, _("Получено")),
        (STATUS_DECLINED, _("Отказ")),
        (STATUS_NO_RESPONSE, _("Нет ответа")),
        (STATUS_ARCHIVED, _("В архиве")),
    ]
    CLOSED_STATUSES = {STATUS_RECEIVED, STATUS_DECLINED, STATUS_ARCHIVED}

    CATEGORY_BUSINESS = "business"
    CATEGORY_FOOD = "food"
    CATEGORY_PROFESSIONAL = "professional"
    CATEGORY_MEDIA = "media"
    CATEGORY_INDIVIDUAL = "individual"
    CATEGORY_ORGANIZATION = "organization"
    CATEGORY_OTHER = "other"
    CATEGORY_CHOICES = [
        (CATEGORY_BUSINESS, _("Бизнес / магазин")),
        (CATEGORY_FOOD, _("Ресторан / еда")),
        (CATEGORY_PROFESSIONAL, _("Профессиональные услуги")),
        (CATEGORY_MEDIA, _("СМИ / печать")),
        (CATEGORY_INDIVIDUAL, _("Прихожанин / частное лицо")),
        (CATEGORY_ORGANIZATION, _("Церковная или общественная организация")),
        (CATEGORY_OTHER, _("Другое")),
    ]

    LEVEL_UNDECIDED = "undecided"
    LEVEL_TITLE = "title"
    LEVEL_GOLD = "gold"
    LEVEL_SILVER = "silver"
    LEVEL_BRONZE = "bronze"
    LEVEL_IN_KIND = "in_kind"
    LEVEL_ADVERT = "advert"
    LEVEL_CHOICES = [
        (LEVEL_UNDECIDED, _("Пока не решено")),
        (LEVEL_TITLE, _("Генеральный спонсор")),
        (LEVEL_GOLD, _("Золотой")),
        (LEVEL_SILVER, _("Серебряный")),
        (LEVEL_BRONZE, _("Бронзовый")),
        (LEVEL_IN_KIND, _("Натурой (товары или услуги)")),
        (LEVEL_ADVERT, _("Только реклама в программке")),
    ]

    ministry = models.ForeignKey(Ministry, on_delete=models.CASCADE, related_name="sponsors")
    name = models.CharField("Спонсор", max_length=200, help_text="Компания, организация или человек.")
    category = models.CharField("Вид", max_length=16, choices=CATEGORY_CHOICES, default=CATEGORY_BUSINESS)
    contact_name = models.CharField("Контактное лицо", max_length=200, blank=True)
    contact_role = models.CharField("Должность", max_length=120, blank=True)
    phone = models.CharField("Телефон", max_length=40, blank=True)
    email = models.EmailField("E-mail", blank=True)
    website = models.URLField("Сайт", blank=True)
    address = models.CharField("Адрес", max_length=300, blank=True)

    level = models.CharField("Уровень", max_length=12, choices=LEVEL_CHOICES, default=LEVEL_UNDECIDED)
    amount_requested = models.DecimalField("Сколько просим", max_digits=9, decimal_places=2, null=True, blank=True)
    amount_committed = models.DecimalField("Сколько обещали", max_digits=9, decimal_places=2, null=True, blank=True)
    amount_received = models.DecimalField("Сколько получено", max_digits=9, decimal_places=2, null=True, blank=True)
    received_on = models.DateField("Когда получено", null=True, blank=True)
    in_kind = models.CharField(
        "Натурой", max_length=300, blank=True,
        help_text="Что дают вместо денег: еду, печать, помещение.",
    )
    benefits = models.CharField(
        "Что мы предлагаем", max_length=300, blank=True,
        help_text="Логотип на баннере, реклама в программке, место на ярмарке.",
    )

    status = models.CharField("Состояние", max_length=12, choices=STATUS_CHOICES, default=STATUS_TO_CONTACT)
    assigned_to = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True,
        related_name="sponsor_leads", verbose_name="Кто ведёт",
    )
    follow_up_on = models.DateField(
        "Вернуться к разговору", null=True, blank=True,
        help_text="С этого дня спонсор отмечается на странице.",
    )
    group = models.CharField(
        "Список", max_length=80, blank=True,
        help_text="Из какого списка имя: «Местные», «Партнёры», год. Свободный текст.",
    )
    sponsored_before = models.BooleanField("Уже помогал раньше", default=False)
    notes = models.TextField("Заметки", blank=True)

    added_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True,
        related_name="sponsors_added", verbose_name="Добавил",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["name"]
        verbose_name = "Спонсор"
        verbose_name_plural = "Спонсоры"

    def __str__(self):
        return self.name

    @property
    def last_contact(self):
        return self.contacts.first()

    @property
    def is_closed(self):
        return self.status in self.CLOSED_STATUSES

    @property
    def needs_follow_up(self):
        if self.is_closed or not self.follow_up_on:
            return False
        return self.follow_up_on <= timezone.localdate()

    @property
    def outstanding(self):
        if self.amount_committed is None:
            return None
        return self.amount_committed - (self.amount_received or 0)


class SponsorContact(models.Model):
    """One approach to a sponsor: who spoke to them, how, and what came of it."""

    METHOD_PHONE = "phone"
    METHOD_EMAIL = "email"
    METHOD_IN_PERSON = "in_person"
    METHOD_LETTER = "letter"
    METHOD_SOCIAL = "social"
    METHOD_OTHER = "other"
    METHOD_CHOICES = [
        (METHOD_PHONE, _("Звонок")),
        (METHOD_EMAIL, _("E-mail")),
        (METHOD_IN_PERSON, _("Лично")),
        (METHOD_LETTER, _("Письмо")),
        (METHOD_SOCIAL, _("Сообщение / соцсети")),
        (METHOD_OTHER, _("Другое")),
    ]

    sponsor = models.ForeignKey(Sponsor, on_delete=models.CASCADE, related_name="contacts")
    contacted_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True,
        related_name="sponsor_contacts", verbose_name="Кто связывался",
    )
    contacted_by_name = models.CharField(
        "Или имя", max_length=120, blank=True, help_text="Если у человека нет учётной записи.",
    )
    contacted_on = models.DateField("Дата", default=timezone.localdate)
    method = models.CharField("Как", max_length=12, choices=METHOD_CHOICES, default=METHOD_PHONE)
    outcome = models.TextField("Чем закончилось", help_text="Что сказали, о чём договорились, что осталось открытым.")
    next_step = models.CharField("Что дальше", max_length=300, blank=True)
    logged_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True,
        related_name="sponsor_contacts_logged", verbose_name="Записал",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-contacted_on", "-created_at"]
        verbose_name = "Разговор со спонсором"
        verbose_name_plural = "Разговоры со спонсорами"

    def __str__(self):
        return f"{self.sponsor.name} — {self.contacted_on:%d.%m.%Y}"

    @property
    def who(self):
        if self.contacted_by_id:
            return self.contacted_by.get_full_name() or self.contacted_by.username
        return self.contacted_by_name or str(_("Кто-то"))
