"""The form a ministry leader uses to add an event from the portal.

St Nina keeps it in council/forms.py beside the ministry views; here it lives
with the model so the ministries area can import it as it is:

    from events.forms import MinistryEventForm
    form = MinistryEventForm(request.POST)
    if form.is_valid():
        event = form.save(commit=False)
        event.ministry = ministry
        event.save()
"""
from django import forms
from django.conf import settings
from django.utils import translation
from django.utils.html import linebreaks
from django.utils.translation import gettext_lazy as _

from .models import Event


class MinistryEventForm(forms.ModelForm):
    """A leader schedules an event for the ministry."""

    class Meta:
        model = Event
        fields = ["title", "date", "time", "end_time", "location", "description"]
        labels = {
            "title": _("Название"),
            "date": _("Дата"),
            "time": _("Начало"),
            "end_time": _("Окончание"),
            "location": _("Место"),
            "description": _("Описание"),
        }
        widgets = {
            "date": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
            "time": forms.TimeInput(attrs={"type": "time"}, format="%H:%M"),
            "end_time": forms.TimeInput(attrs={"type": "time"}, format="%H:%M"),
            # The portal has no rich-text editor: a plain box, turned into
            # escaped paragraphs in clean_description.
            "description": forms.Textarea(attrs={"rows": 3}),
        }

    # The title, place and description are modeltranslation fields, and the
    # portal is served under /en/ too. Written while English is active they
    # would fill *_en and leave *_ru — the source every page falls back to —
    # empty, and the Russian site would show a nameless event (St Nina's
    # "nameless album" bug, the other way round). So the form reads and
    # writes under the source language whatever the page's language is.
    def __init__(self, *args, **kwargs):
        with translation.override(settings.MODELTRANSLATION_DEFAULT_LANGUAGE):
            super().__init__(*args, **kwargs)

    def _post_clean(self):
        with translation.override(settings.MODELTRANSLATION_DEFAULT_LANGUAGE):
            super()._post_clean()

    def clean_description(self):
        # The public page prints the description as HTML (the admin's editor
        # stores HTML), so plain text from the portal is escaped here and its
        # line breaks become paragraphs: a leader cannot inject markup.
        text = (self.cleaned_data.get("description") or "").strip()
        return linebreaks(text, autoescape=True) if text else ""

    def clean(self):
        cleaned = super().clean()
        start, end = cleaned.get("time"), cleaned.get("end_time")
        if start and end and end <= start:
            self.add_error("end_time", _("Окончание должно быть позже начала."))
        return cleaned
