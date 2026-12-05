import time

from django import forms
from django.core import signing
from django.utils.translation import gettext_lazy as _

# Bot screening, ported from St Nina's AntiBotMixin: a honeypot field plus a
# signed timestamp of when the form was shown. No CAPTCHA — the audience is
# older parishioners on phones. The time threshold is deliberately low: it
# stops scripts, not a person who types slowly.
_TS_SALT = "newsletter.subscribe.timing"
MIN_FILL_SECONDS = 3                 # faster than this → almost certainly a bot
MAX_FORM_AGE_SECONDS = 12 * 60 * 60  # token older than this → reload the page


def fresh_timestamp():
    return signing.dumps(int(time.time()), salt=_TS_SALT)


class AntiBotMixin(forms.Form):
    """Honeypot + signed-timestamp screening for a public form.

    The template renders ``website`` inside ``.honeypot-wrap`` (off-canvas,
    out of the tab order) and the timestamp as
    ``<input type="hidden" name="ts" value="{{ form.fresh_ts }}">`` — a new
    one on every render, so a page re-shown with an error starts the clock
    again instead of carrying a stale token.
    """

    website = forms.CharField(
        required=False, label=_("Оставьте это поле пустым"),
        widget=forms.TextInput(attrs={"autocomplete": "off", "tabindex": "-1", "class": "honeypot"}),
    )
    ts = forms.CharField(required=False, widget=forms.HiddenInput)

    @property
    def fresh_ts(self):
        return fresh_timestamp()

    def clean_website(self):
        if (self.cleaned_data.get("website") or "").strip():
            raise forms.ValidationError(_("Не удалось принять заявку."))
        return ""

    def clean_ts(self):
        token = self.cleaned_data.get("ts") or ""
        try:
            started = signing.loads(token, salt=_TS_SALT, max_age=MAX_FORM_AGE_SECONDS)
        except signing.SignatureExpired:
            raise forms.ValidationError(
                _("Страница была открыта слишком долго. Пожалуйста, отправьте форму ещё раз.")
            )
        except signing.BadSignature:
            raise forms.ValidationError(
                _("Не удалось проверить форму. Пожалуйста, отправьте её ещё раз.")
            )
        if int(time.time()) - int(started) < MIN_FILL_SECONDS:
            raise forms.ValidationError(
                _("Форма отправлена слишком быстро. Подождите немного и отправьте её ещё раз.")
            )
        return token


class SubscribeForm(AntiBotMixin, forms.Form):
    # A plain Form, not a ModelForm: a ModelForm's unique check would answer
    # "this address already exists" — telling anyone who types an address
    # whether it is subscribed. The view decides what to do with it instead.
    email = forms.EmailField(label=_("E-mail"), max_length=254)
    name = forms.CharField(label=_("Имя"), max_length=200, required=False)

    field_order = ["email", "name", "website", "ts"]

    def clean_email(self):
        return self.cleaned_data["email"].strip().lower()

    def clean_name(self):
        return " ".join((self.cleaned_data.get("name") or "").split())


class TestEmailForm(forms.Form):
    """The admin's test send: one address."""

    to = forms.EmailField(label="Кому", help_text="Письмо придёт только на этот адрес, с пометкой [ТЕСТ] в теме.")
