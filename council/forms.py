from django import forms

from .access import targetable_ministries
from .models import (
    ActionItem, CouncilProject, GroupMailing, Meeting, MeetingDocument, MembershipRequest,
    Protocol, Report,
)


class MembershipRequestForm(forms.ModelForm):
    class Meta:
        model = MembershipRequest
        fields = ["phone", "parish_connection", "note"]
        widgets = {"note": forms.Textarea(attrs={"rows": 4})}


class MeetingForm(forms.ModelForm):
    class Meta:
        model = Meeting
        fields = ["title", "date", "time", "location", "agenda", "status"]
        widgets = {
            "date": forms.DateInput(attrs={"type": "date"}),
            "time": forms.TimeInput(attrs={"type": "time"}),
            "agenda": forms.Textarea(attrs={"rows": 6}),
        }


class ProtocolForm(forms.ModelForm):
    class Meta:
        model = Protocol
        fields = ["meeting", "title", "body", "decisions", "file", "council_only", "is_published"]
        widgets = {
            "body": forms.Textarea(attrs={"rows": 10}),
            "decisions": forms.Textarea(attrs={"rows": 5}),
        }


class ReportForm(forms.ModelForm):
    class Meta:
        model = Report
        fields = ["title", "category", "period", "body", "file", "council_only", "is_published"]
        widgets = {"body": forms.Textarea(attrs={"rows": 6})}


class ActionItemForm(forms.ModelForm):
    class Meta:
        model = ActionItem
        fields = ["title", "description", "assignee", "due_date", "meeting", "ministry", "status"]
        widgets = {
            "description": forms.Textarea(attrs={"rows": 4}),
            "due_date": forms.DateInput(attrs={"type": "date"}),
        }


class MultipleFileInput(forms.ClearableFileInput):
    """Django refuses `multiple` on the stock widget; this is the documented
    way to accept several files in one field."""

    allow_multiple_selected = True


class MultipleFileField(forms.FileField):
    def __init__(self, *args, **kwargs):
        kwargs.setdefault("widget", MultipleFileInput())
        super().__init__(*args, **kwargs)

    def clean(self, data, initial=None):
        single = super().clean
        if isinstance(data, (list, tuple)):
            return [single(d, initial) for d in data]
        return single(data, initial)


class MailingForm(forms.Form):
    audience = forms.ChoiceField(label="Кому", choices=GroupMailing.Audience.choices)
    ministry = forms.ModelChoiceField(
        label="Служение", queryset=None, required=False,
        help_text="Только если выбрано «Одно служение».",
    )
    subject = forms.CharField(label="Тема", max_length=300)
    body = forms.CharField(label="Текст", widget=forms.Textarea(attrs={"rows": 10}))
    attachments = MultipleFileField(label="Вложения", required=False)

    def __init__(self, *args, user=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.user = user
        self.fields["ministry"].queryset = targetable_ministries(user)
        # A ministry leader who is not on the council may only write to their
        # own ministry — so the wider audiences are not offered at all.
        from .access import is_council_member

        if user and not (user.is_superuser or is_council_member(user)):
            self.fields["audience"].choices = [
                (GroupMailing.Audience.MINISTRY, GroupMailing.Audience.MINISTRY.label)
            ]
            self.fields["ministry"].required = True

    def clean(self):
        cleaned = super().clean()
        if cleaned.get("audience") == GroupMailing.Audience.MINISTRY and not cleaned.get("ministry"):
            raise forms.ValidationError("Выберите служение, которому пишете.")
        return cleaned


# ── council page, meeting files, projects ─────────────────────────────────────

class MeetingDocumentForm(forms.ModelForm):
    """A council member uploads a document, report or photo to a meeting."""

    MAX_SIZE = 100 * 1024 * 1024  # 100 MB

    class Meta:
        model = MeetingDocument
        fields = ["title", "category", "file", "description", "council_only"]
        widgets = {"description": forms.Textarea(attrs={"rows": 2})}
        labels = {"category": "Тип", "council_only": "Только для совета"}

    def clean_file(self):
        f = self.cleaned_data.get("file")
        if f and f.size > self.MAX_SIZE:
            raise forms.ValidationError("Файл слишком большой (не больше 100 МБ).")
        return f


class AudioUploadForm(forms.Form):
    """A council member uploads a meeting recording to be transcribed."""

    file = forms.FileField(
        label="Аудиозапись",
        help_text="Аудиофайл (m4a, mp3, webm…). Большие записи сжимаются перед расшифровкой.",
        widget=forms.ClearableFileInput(attrs={"accept": "audio/*,video/webm"}),
    )

    def clean_file(self):
        from .ai_minutes import MAX_UPLOAD_BYTES

        f = self.cleaned_data["file"]
        if f.size > MAX_UPLOAD_BYTES:
            limit_mb = MAX_UPLOAD_BYTES // (1024 * 1024)
            raise forms.ValidationError(
                f"Файл занимает {f.size // (1024 * 1024)} МБ, а предел — {limit_mb} МБ. "
                "Запишите заседание несколькими частями."
            )
        return f


class CouncilProjectForm(forms.ModelForm):
    """A council member adds a council-wide project or plan."""

    class Meta:
        model = CouncilProject
        fields = ["title", "description", "status", "owner", "due_date"]
        widgets = {
            "description": forms.Textarea(attrs={"rows": 3}),
            "due_date": forms.DateInput(attrs={"type": "date"}),
        }
        labels = {"status": "Статус", "owner": "Ответственный"}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["owner"] = UserChoiceField(
            queryset=active_users(), required=False, label="Ответственный",
        )


def active_users():
    from django.contrib.auth import get_user_model

    return get_user_model().objects.filter(is_active=True).order_by(
        "last_name", "first_name", "username",
    )


class UserChoiceField(forms.ModelChoiceField):
    """User dropdown that shows the full name and e-mail, not the username."""

    def label_from_instance(self, obj):
        name = obj.get_full_name() or obj.get_username()
        return f"{name} <{obj.email}>" if obj.email else name


class DashboardTaskForm(forms.ModelForm):
    """A council member assigns a council task (no ministry) from the council page."""

    assignee = UserChoiceField(queryset=ActionItem.objects.none(), label="Кому")

    class Meta:
        model = ActionItem
        fields = ["title", "assignee", "due_date", "description"]
        widgets = {
            "title": forms.TextInput(attrs={"placeholder": "Что нужно сделать"}),
            "due_date": forms.DateInput(attrs={"type": "date"}),
            "description": forms.Textarea(attrs={
                "rows": 2, "placeholder": "Подробности (необязательно)",
            }),
        }
        labels = {"title": "Задача", "due_date": "Срок", "description": "Описание"}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Only people a reminder can reach.
        self.fields["assignee"].queryset = active_users().exclude(email="")
