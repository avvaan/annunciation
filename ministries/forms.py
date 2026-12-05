import time
from datetime import date as date_cls
from datetime import timedelta

from django import forms
from django.conf import settings
from django.contrib.auth import authenticate
from django.contrib.auth.forms import AuthenticationForm, UserCreationForm
from django.contrib.auth.models import User
from django.core import signing
from django.utils import timezone, translation
from django.utils.translation import gettext_lazy as _

from council.models import ActionItem

from .models import (
    Catechumen,
    CoffeeHourParticipant,
    FastingWeekNote,
    Ministry,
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
    Sponsor,
    SponsorContact,
)

# ── Anti-bot screening ───────────────────────────────────────────────────────
# Robots fire the sign-up form constantly. Two zero-friction screens stop most
# of them without showing a parishioner a CAPTCHA:
#   1. a honeypot field invisible to people but tempting to bots, and
#   2. a signed timestamp — nobody fills a name, an e-mail, a login and two
#      passwords in under a few seconds.
_TS_SALT = "ministries.signup.timing"
_MIN_FILL_SECONDS = 4
_MAX_FORM_AGE_SECONDS = 6 * 60 * 60

MAX_ATTACH_BYTES = 25 * 1024 * 1024
MAX_DOCUMENT_BYTES = 50 * 1024 * 1024


class AntiBotMixin(forms.Form):
    """Honeypot + signed timestamp, shared by the public account forms."""

    website = forms.CharField(
        required=False, label=_("Оставьте это поле пустым"),
        widget=forms.TextInput(attrs={"autocomplete": "off", "tabindex": "-1"}),
    )
    ts = forms.CharField(required=False, widget=forms.HiddenInput)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if not self.is_bound:
            self.fields["ts"].initial = signing.dumps(int(time.time()), salt=_TS_SALT)

    def clean_website(self):
        if (self.cleaned_data.get("website") or "").strip():
            raise forms.ValidationError(_("Не удалось обработать запрос."))
        return ""

    def clean_ts(self):
        token = self.cleaned_data.get("ts") or ""
        try:
            started = signing.loads(token, salt=_TS_SALT, max_age=_MAX_FORM_AGE_SECONDS)
        except signing.SignatureExpired:
            raise forms.ValidationError(
                _("Страница была открыта слишком долго. Обновите её и попробуйте снова."))
        except signing.BadSignature:
            raise forms.ValidationError(
                _("Не удалось проверить форму. Обновите страницу и попробуйте снова."))
        if int(time.time()) - int(started) < _MIN_FILL_SECONDS:
            raise forms.ValidationError(
                _("Форма отправлена слишком быстро. Подождите немного и попробуйте снова."))
        return token


class SignupForm(AntiBotMixin, UserCreationForm):
    """Self-registration. The account is created inactive and waits for approval."""

    email = forms.EmailField(label=_("E-mail"), required=True)
    first_name = forms.CharField(label=_("Имя"), max_length=150, required=True)
    last_name = forms.CharField(label=_("Фамилия"), max_length=150, required=True)

    class Meta:
        model = User
        fields = ["first_name", "last_name", "email", "username", "password1", "password2"]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["username"].label = _("Логин")
        self.fields["password1"].label = _("Пароль")
        self.fields["password2"].label = _("Повторите пароль")

    def clean_email(self):
        email = self.cleaned_data["email"].strip().lower()
        if User.objects.filter(email__iexact=email).exists():
            raise forms.ValidationError(
                _("Учётная запись с таким e-mail уже есть. Попробуйте войти."))
        return email


class PortalLoginForm(AuthenticationForm):
    """Sign-in that tells a not-yet-approved person why they cannot get in.

    Django refuses inactive accounts with the same message as a wrong
    password. For an account still waiting on its AccountSignup that reads as
    a forgotten password, so — once the password is proven right — the form
    says what is really going on. Nothing is revealed without the password.
    """

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["username"].label = _("Логин")
        self.fields["password"].label = _("Пароль")

    def clean(self):
        try:
            return super().clean()
        except forms.ValidationError:
            username = self.cleaned_data.get("username")
            password = self.cleaned_data.get("password")
            user = User.objects.filter(username=username, is_active=False).first() if username else None
            if (user is not None and password and user.check_password(password)
                    and hasattr(user, "account_signup") and not user.account_signup.approved):
                raise forms.ValidationError(
                    _("Ваша учётная запись ещё ждёт одобрения. Мы напишем вам, как только "
                      "её одобрят."), code="pending")
            raise


class ProfileForm(forms.ModelForm):
    """A user edits their own contact details."""

    phone = forms.CharField(label=_("Телефон"), max_length=40, required=False)
    parish_connection = forms.CharField(
        label=_("Связь с приходом"), max_length=200, required=False,
        help_text=_("Например: прихожанин с 2015 года, пою в хоре."),
    )

    class Meta:
        model = User
        fields = ["first_name", "last_name", "email"]
        labels = {"first_name": _("Имя"), "last_name": _("Фамилия"), "email": _("E-mail")}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for name in ("first_name", "last_name", "email"):
            self.fields[name].required = True

    def clean_email(self):
        email = self.cleaned_data["email"].strip().lower()
        if User.objects.filter(email__iexact=email).exclude(pk=self.instance.pk).exists():
            raise forms.ValidationError(_("Этот e-mail уже указан в другой учётной записи."))
        return email


class NotificationSettingForm(forms.ModelForm):
    class Meta:
        model = NotificationSetting
        fields = ["ministry_level"]
        widgets = {"ministry_level": forms.RadioSelect}
        labels = {"ministry_level": _("Письма служений")}


# ── Shared widgets ───────────────────────────────────────────────────────────

class MultipleFileInput(forms.ClearableFileInput):
    allow_multiple_selected = True


class MultipleFileField(forms.FileField):
    """Several files from one input; ``clean`` returns a list."""

    def __init__(self, *args, **kwargs):
        kwargs.setdefault("widget", MultipleFileInput())
        super().__init__(*args, **kwargs)

    def clean(self, data, initial=None):
        single = super().clean
        if isinstance(data, (list, tuple)):
            return [single(d, initial) for d in data if d]
        return [single(data, initial)] if data else []


class MultipleImageField(MultipleFileField):
    def clean(self, data, initial=None):
        files = super().clean(data, initial)
        image = forms.ImageField()
        return [image.clean(f) for f in files]


class TaggedSelect(forms.Select):
    """A select whose some options are disabled, with a suffix saying why."""

    def __init__(self, *args, disabled_values=(), disabled_suffix="", **kwargs):
        super().__init__(*args, **kwargs)
        self.disabled_values = {str(v) for v in disabled_values}
        self.disabled_suffix = disabled_suffix

    def create_option(self, name, value, label, selected, index, subindex=None, attrs=None):
        option = super().create_option(name, value, label, selected, index, subindex, attrs)
        if str(value) in self.disabled_values:
            option["attrs"]["disabled"] = True
            option["label"] = f"{label} {self.disabled_suffix}".strip()
        return option


class UserChoiceField(forms.ModelChoiceField):
    """User dropdown showing the full name (and e-mail) rather than a login."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.widget.attrs.update({"data-user-search": "true"})

    def label_from_instance(self, obj):
        name = obj.get_full_name() or obj.username
        return f"{name} <{obj.email}>" if obj.email else name


def ministry_member_queryset(ministry):
    """Active members and leaders of a ministry, as a User queryset."""
    if ministry is None:
        return User.objects.none()
    ids = set(ministry.memberships.filter(status=MinistryMembership.Status.ACTIVE)
              .values_list("user_id", flat=True))
    ids |= set(ministry.leaders.values_list("id", flat=True))
    return User.objects.filter(id__in=ids, is_active=True).order_by("last_name", "first_name", "username")


def _full_name(user):
    return user.get_full_name() or user.username


class MinistryJoinForm(forms.ModelForm):
    class Meta:
        model = MinistryMembership
        fields = ["message"]
        widgets = {"message": forms.Textarea(attrs={"rows": 3, "placeholder": _("Коротко о себе (необязательно)")})}
        labels = {"message": _("Сообщение лидеру")}


class MinistryTopicForm(forms.ModelForm):
    attachments = MultipleFileField(
        label=_("Вложения"), required=False,
        help_text=_("Можно несколько файлов, до 25 МБ каждый."),
    )

    class Meta:
        model = MinistryTopic
        fields = ["title", "body"]
        labels = {"title": _("Заголовок темы"), "body": _("Текст")}


class MinistryCommentForm(forms.ModelForm):
    attachments = MultipleFileField(label=_("Вложения"), required=False)

    class Meta:
        model = MinistryComment
        fields = ["body"]
        widgets = {"body": forms.Textarea(attrs={"rows": 3})}
        labels = {"body": _("Ваш ответ")}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # A reply may be only a photo; the view checks that one of the two came.
        self.fields["body"].required = False


class MinistryPhotoForm(forms.ModelForm):
    class Meta:
        model = MinistryPhoto
        fields = ["image", "caption"]
        labels = {"image": _("Фотография"), "caption": _("Подпись")}


class MinistrySupplyRequestForm(forms.ModelForm):
    class Meta:
        model = MinistrySupplyRequest
        fields = ["item", "note"]
        labels = {"item": _("Что нужно купить"), "note": _("Комментарий")}


class MinistryScheduleEntryForm(forms.ModelForm):
    """A dated slot on a ministry's schedule: who serves, by account or by name."""

    class Meta:
        model = MinistryScheduleEntry
        fields = ["date", "person", "person_name", "second_person", "second_person_name", "note"]
        widgets = {"date": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d")}
        labels = {
            "date": _("Дата"), "person": _("Ответственный"),
            "person_name": _("…или имя текстом"),
            "second_person": _("Второй ответственный"),
            "second_person_name": _("…или имя текстом"), "note": _("Комментарий"),
        }

    def __init__(self, *args, ministry=None, **kwargs):
        super().__init__(*args, **kwargs)
        people = ministry_member_queryset(ministry) if ministry is not None else User.objects.filter(
            is_active=True).order_by("last_name", "first_name")
        for name in ("person", "second_person"):
            self.fields[name].queryset = people
            self.fields[name].label_from_instance = _full_name
            self.fields[name].required = False
        if ministry is not None and ministry.is_coffee_hour:
            self.fields["person_name"].label = _("Дежурные 1–2")
            self.fields["second_person_name"].label = _("Дежурные 3–4")


class CatechismScheduleForm(forms.ModelForm):
    """The catechism rota: each Saturday a teacher takes one topic.

    The date is chosen from upcoming Saturdays only; Saturdays already booked
    are shown but cannot be picked.
    """

    SATURDAY_WEEKS_AHEAD = 60

    date = forms.ChoiceField(label=_("Дата (суббота)"))

    class Meta:
        model = MinistryScheduleEntry
        fields = ["date", "person", "note"]
        labels = {"person": _("Катехизатор"), "note": _("Тема занятия")}

    def __init__(self, *args, ministry=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["person"].queryset = ministry_member_queryset(ministry)
        self.fields["person"].label_from_instance = _full_name
        self.fields["person"].required = True
        self.fields["person"].empty_label = _("Выберите катехизатора")
        self.fields["note"].required = True

        editing = self.instance.date if self.instance.pk else None
        taken = set(ministry.schedule_entries.values_list("date", flat=True)) if ministry else set()
        taken.discard(editing)
        self._taken = taken
        today = timezone.localdate()
        first = today + timedelta(days=(5 - today.weekday()) % 7)
        saturdays = [first + timedelta(weeks=i) for i in range(self.SATURDAY_WEEKS_AHEAD)]
        if editing and editing not in saturdays:
            saturdays.insert(0, editing)
        choices = [("", _("Выберите субботу"))] + [
            (d.isoformat(), d.strftime("%d.%m.%Y")) for d in saturdays]
        self.fields["date"].choices = choices
        self.fields["date"].widget = TaggedSelect(
            choices=choices, disabled_values=[d.isoformat() for d in taken],
            disabled_suffix=str(_("— занято")))
        if editing:
            self.initial["date"] = editing.isoformat()

    def clean_date(self):
        try:
            day = date_cls.fromisoformat(self.cleaned_data["date"])
        except (TypeError, ValueError):
            raise forms.ValidationError(_("Выберите субботу из списка."))
        if day.weekday() != 5:
            raise forms.ValidationError(_("Занятия проходят по субботам."))
        if day in self._taken:
            raise forms.ValidationError(_("Эта суббота уже занята — выберите другую."))
        return day


class MinistryEditForm(forms.ModelForm):
    """A leader edits the ministry's description, picture, notice and privacy."""

    class Meta:
        model = Ministry
        fields = ["description", "image", "announcement", "is_private", "publish_photos"]
        labels = {
            "description": _("Описание"), "image": _("Фотография"),
            "announcement": _("Объявление"), "is_private": _("Закрытое служение"),
            "publish_photos": _("Делиться фотографиями в галерее сайта"),
        }
        help_texts = {
            "publish_photos": _("Открытые фотографии служения попадают в его альбом "
                                "в фотогалерее сайта. Закрытое служение не публикует ничего."),
        }
        widgets = {
            "description": forms.Textarea(attrs={"rows": 6}),
            "announcement": forms.Textarea(attrs={
                "rows": 2, "placeholder": _("Короткое объявление вверху страницы (необязательно)")}),
        }

    # The description and the notice are modeltranslation fields and the
    # portal is served under /en/ too: edited there they would fill *_en and
    # leave the Russian text — what every page falls back to — unchanged. So
    # the form reads and writes the source language whatever the page's is.
    def __init__(self, *args, **kwargs):
        with translation.override(settings.MODELTRANSLATION_DEFAULT_LANGUAGE):
            super().__init__(*args, **kwargs)

    def _post_clean(self):
        with translation.override(settings.MODELTRANSLATION_DEFAULT_LANGUAGE):
            super()._post_clean()


class MinistryProjectForm(forms.ModelForm):
    class Meta:
        model = MinistryProject
        fields = ["title", "description", "status", "owner", "due_date"]
        labels = {"title": _("Название"), "description": _("Описание"), "status": _("Состояние"),
                  "owner": _("Ответственный"), "due_date": _("Срок")}
        widgets = {"description": forms.Textarea(attrs={"rows": 3}),
                   "due_date": forms.DateInput(attrs={"type": "date"})}

    def __init__(self, *args, ministry=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["owner"].queryset = ministry_member_queryset(ministry)
        self.fields["owner"].label_from_instance = _full_name


class _SizeLimitedFileMixin:
    def clean_file(self):
        f = self.cleaned_data.get("file")
        if f and getattr(f, "size", 0) > MAX_DOCUMENT_BYTES:
            raise forms.ValidationError(_("Файл слишком большой (не больше 50 МБ)."))
        return f


class MinistryDocumentForm(_SizeLimitedFileMixin, forms.ModelForm):
    class Meta:
        model = MinistryDocument
        fields = ["title", "category", "file", "description", "visibility"]
        labels = {"title": _("Название"), "category": _("Раздел"), "file": _("Файл"),
                  "description": _("Описание"), "visibility": _("Кому видно")}
        widgets = {"description": forms.TextInput(attrs={"placeholder": _("Коротко (необязательно)")})}


class MinistryReportForm(_SizeLimitedFileMixin, forms.ModelForm):
    class Meta:
        model = MinistryReport
        fields = ["title", "period", "body", "file", "visibility"]
        labels = {"title": _("Название"), "period": _("Период"), "body": _("Текст"),
                  "file": _("Файл"), "visibility": _("Кому видно")}
        widgets = {"body": forms.Textarea(attrs={"rows": 8})}


class MinistryAddMemberForm(forms.Form):
    """A leader adds an existing account directly, as member or leader."""

    user = UserChoiceField(queryset=User.objects.none(), label=_("Человек"))
    role = forms.ChoiceField(choices=MinistryMembership.Role.choices,
                             initial=MinistryMembership.Role.MEMBER, label=_("Роль"))

    def __init__(self, *args, ministry=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["user"].queryset = User.objects.filter(is_active=True).order_by(
            "first_name", "last_name", "username")


class MinistryTaskForm(forms.ModelForm):
    """A leader gives a ministry member a task (a council ActionItem).

    Reusing ActionItem means the council's deadline reminders and the
    dashboard's "my tasks" cover ministry tasks too.
    """

    assignee = UserChoiceField(queryset=User.objects.none(), label=_("Кому"))

    class Meta:
        model = ActionItem
        fields = ["title", "description", "assignee", "due_date", "ministry_project"]
        labels = {"title": _("Дело"), "description": _("Подробности"), "due_date": _("Срок"),
                  "ministry_project": _("Проект (необязательно)")}
        widgets = {"description": forms.Textarea(attrs={"rows": 2}),
                   "due_date": forms.DateInput(attrs={"type": "date"})}

    def __init__(self, *args, ministry=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["assignee"].queryset = ministry_member_queryset(ministry)
        self.fields["assignee"].required = True
        self.fields["ministry_project"].queryset = (
            ministry.projects.all() if ministry is not None else MinistryProject.objects.none())
        self.fields["ministry_project"].required = False


class CoffeeHourVolunteerForm(forms.ModelForm):
    """Add or edit one person on the Coffee Hour list; an account is optional."""

    class Meta:
        model = CoffeeHourParticipant
        fields = ["full_name", "phone", "email", "user", "pairing_note", "is_active", "order"]
        labels = {"full_name": _("Имя"), "phone": _("Телефон"), "email": _("E-mail"),
                  "user": _("Учётная запись (необязательно)"), "pairing_note": _("С кем / пожелания"),
                  "is_active": _("В очереди"), "order": _("Порядок в очереди")}
        widgets = {
            "full_name": forms.TextInput(attrs={"placeholder": _("Имя и фамилия")}),
            "phone": forms.TextInput(attrs={"placeholder": _("Телефон")}),
            "email": forms.EmailInput(attrs={"placeholder": _("E-mail (необязательно)")}),
            "pairing_note": forms.TextInput(attrs={"placeholder": _("Вместе с… / предпочитает… (необязательно)")}),
        }

    def __init__(self, *args, ministry=None, include_user_field=True, **kwargs):
        super().__init__(*args, **kwargs)
        self.ministry = ministry
        self.fields["full_name"].required = False
        if not include_user_field:
            self.fields.pop("user")
            return
        self.fields["user"].queryset = User.objects.filter(is_active=True).order_by(
            "last_name", "first_name", "username")
        self.fields["user"].label_from_instance = _full_name
        self.fields["user"].required = False

    def clean(self):
        cleaned = super().clean()
        name = (cleaned.get("full_name") or "").strip()
        user = cleaned.get("user")
        if not name and not user and "user" in self.fields:
            raise forms.ValidationError(_("Укажите имя или выберите учётную запись добровольца."))
        if not name and not user and not (self.instance.pk and self.instance.user_id):
            raise forms.ValidationError(_("Укажите имя."))
        cleaned["full_name"] = name or (_full_name(user).strip() if user else "")
        if user and self.ministry:
            clash = CoffeeHourParticipant.objects.filter(ministry=self.ministry, user=user).exclude(
                pk=self.instance.pk)
            if clash.exists():
                raise forms.ValidationError(
                    _("%(name)s уже есть в списке добровольцев.") % {"name": cleaned["full_name"]})
        return cleaned


class FastingWeekNoteForm(forms.ModelForm):
    """A leader writes the fasting note for one Sunday by hand."""

    class Meta:
        model = FastingWeekNote
        fields = ["is_fast", "label_ru", "note_ru", "label_en", "note_en"]
        labels = {"is_fast": _("Постная седмица"), "label_ru": _("Заголовок"),
                  "note_ru": _("Что можно принести"), "label_en": _("Заголовок (англ.)"),
                  "note_en": _("Что можно принести (англ.)")}
        widgets = {"note_ru": forms.Textarea(attrs={"rows": 2}),
                   "note_en": forms.Textarea(attrs={"rows": 2})}


class CatechumenForm(forms.ModelForm):
    class Meta:
        model = Catechumen
        fields = ["name", "since", "email", "note"]
        labels = {"name": _("Имя"), "since": _("Оглашаемый с"), "email": _("E-mail"), "note": _("Заметки")}
        widgets = {"name": forms.TextInput(attrs={"placeholder": _("Имя и фамилия")}),
                   "since": forms.DateInput(attrs={"type": "date"}),
                   "email": forms.EmailInput(attrs={"placeholder": _("E-mail (необязательно)")})}


class CatechumenUpdateForm(forms.ModelForm):
    """The full record; the mentor comes from the ministry's own members."""

    mentor = forms.ModelChoiceField(queryset=User.objects.none(), label=_("Наставник"),
                                    required=False, empty_label=_("Не назначен"))
    is_baptized = forms.BooleanField(label=_("Крещён(а)"), required=False)

    class Meta:
        model = Catechumen
        fields = ["name", "since", "email", "note", "mentor", "baptized_on"]
        labels = {"name": _("Имя"), "since": _("Оглашаемый с"), "email": _("E-mail"),
                  "note": _("Заметки"), "baptized_on": _("Дата Крещения")}
        widgets = {"since": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
                   "baptized_on": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d")}

    def __init__(self, *args, ministry=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["mentor"].queryset = ministry_member_queryset(ministry)
        self.fields["mentor"].label_from_instance = _full_name
        self.fields["baptized_on"].required = False
        if self.instance.pk:
            self.fields["is_baptized"].initial = bool(self.instance.baptized_on)

    def clean(self):
        cleaned = super().clean()
        if cleaned.get("is_baptized"):
            cleaned["baptized_on"] = cleaned.get("baptized_on") or timezone.localdate()
        else:
            cleaned["baptized_on"] = None
        return cleaned


class MinistryPhotoUploadForm(forms.Form):
    """A member adds photographs — one or forty."""

    images = MultipleImageField(
        label=_("Фотографии"),
        help_text=_("Можно выбрать сразу несколько. JPEG, PNG, GIF или WebP, до 25 МБ каждая."),
    )
    caption = forms.CharField(label=_("Подпись"), max_length=200, required=False,
                              help_text=_("Одна на все фотографии, загружаемые сейчас."))
    is_public = forms.BooleanField(label=_("Показывать гостям на странице служения"),
                                   required=False, initial=True)

    def __init__(self, *args, ministry=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.ministry = ministry
        # A closed ministry shows guests nothing, so the question would be a lie.
        if ministry is not None and ministry.is_private:
            del self.fields["is_public"]

    def clean_images(self):
        images = self.cleaned_data["images"]
        for image in images:
            if getattr(image, "size", 0) > MAX_ATTACH_BYTES:
                raise forms.ValidationError(
                    _("«%(name)s» больше 25 МБ.") % {"name": image.name})
        return images

    def save(self, ministry, user):
        return [
            MinistryPhoto.objects.create(
                ministry=ministry, image=image, caption=self.cleaned_data["caption"],
                uploaded_by=user if getattr(user, "is_authenticated", False) else None,
                is_public=self.cleaned_data.get("is_public", True),
            )
            for image in self.cleaned_data["images"]
        ]


class SponsorForm(forms.ModelForm):
    """Add or edit a sponsor; "who leads" comes from the ministry's members."""

    assigned_to = forms.ModelChoiceField(queryset=User.objects.none(), required=False,
                                         label=_("Кто ведёт"), empty_label=_("Пока никто"))

    class Meta:
        model = Sponsor
        fields = [
            "name", "category", "group", "contact_name", "contact_role", "phone", "email",
            "website", "address", "level", "amount_requested", "amount_committed",
            "amount_received", "received_on", "in_kind", "benefits", "status",
            "assigned_to", "follow_up_on", "sponsored_before", "notes",
        ]
        widgets = {
            "received_on": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
            "follow_up_on": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
            "amount_requested": forms.NumberInput(attrs={"step": "0.01", "min": "0"}),
            "amount_committed": forms.NumberInput(attrs={"step": "0.01", "min": "0"}),
            "amount_received": forms.NumberInput(attrs={"step": "0.01", "min": "0"}),
            "notes": forms.Textarea(attrs={"rows": 3}),
        }

    def __init__(self, *args, ministry=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["assigned_to"].queryset = ministry_member_queryset(ministry)
        self.fields["assigned_to"].label_from_instance = _full_name

    def clean_name(self):
        return (self.cleaned_data.get("name") or "").strip()

    def clean(self):
        cleaned = super().clean()
        # Money received without a date is a record nobody can reconcile.
        if cleaned.get("amount_received") and not cleaned.get("received_on"):
            cleaned["received_on"] = timezone.localdate()
        return cleaned


class SponsorContactForm(forms.ModelForm):
    """One approach logged against a sponsor, plus where it leaves them."""

    contacted_by = forms.ModelChoiceField(queryset=User.objects.none(), required=False,
                                          label=_("Кто связывался"), empty_label=_("— другой человек —"))
    new_status = forms.ChoiceField(choices=Sponsor.STATUS_CHOICES, required=False,
                                   label=_("Что теперь"))
    new_follow_up_on = forms.DateField(required=False, label=_("Вернуться к разговору"),
                                       widget=forms.DateInput(attrs={"type": "date"}))

    class Meta:
        model = SponsorContact
        fields = ["contacted_by", "contacted_by_name", "contacted_on", "method", "outcome", "next_step"]
        widgets = {"contacted_on": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
                   "outcome": forms.Textarea(attrs={"rows": 3})}

    def __init__(self, *args, ministry=None, sponsor=None, user=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["contacted_by"].queryset = ministry_member_queryset(ministry)
        self.fields["contacted_by"].label_from_instance = _full_name
        if user is not None and getattr(user, "is_authenticated", False):
            self.fields["contacted_by"].initial = user.pk
        self.fields["contacted_on"].initial = timezone.localdate()
        if sponsor is not None:
            self.fields["new_status"].initial = sponsor.status
            self.fields["new_follow_up_on"].initial = sponsor.follow_up_on

    def clean_outcome(self):
        outcome = (self.cleaned_data.get("outcome") or "").strip()
        if not outcome:
            raise forms.ValidationError(_("Напишите, чем закончился разговор, — в этом смысл записи."))
        return outcome

    def clean(self):
        cleaned = super().clean()
        if not cleaned.get("contacted_by") and not (cleaned.get("contacted_by_name") or "").strip():
            raise forms.ValidationError(
                _("Укажите, кто связывался: выберите из списка или впишите имя."))
        return cleaned


class SponsorImportForm(forms.Form):
    csv_file = forms.FileField(label=_("Файл CSV"),
                               widget=forms.ClearableFileInput(attrs={"accept": ".csv,text/csv"}))

    def clean_csv_file(self):
        upload = self.cleaned_data["csv_file"]
        if upload.size > 5 * 1024 * 1024:
            raise forms.ValidationError(
                _("Файл больше 5 МБ — вряд ли это список спонсоров. Сохраните в CSV только нужный лист."))
        if not (upload.name or "").lower().endswith(".csv"):
            raise forms.ValidationError(
                _("Сначала сохраните таблицу как CSV: в Excel или Numbers — «Сохранить как» → CSV. "
                  "Файл .xlsx здесь не читается."))
        return upload
