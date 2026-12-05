"""Защита публичных форм от ботов без капчи.

Перенесено с донора (council.forms.AntiBotMixin): поле-ловушка, которое
заполняет только автомат, и подписанная метка времени показа формы.
Слишком быстрая отправка — бот; слишком давно открытая страница —
просим обновить. Капча здесь не годится: форму заполняют пожилые люди
с телефона.

Записка о поминовении защищена своим, более ранним способом (простая
метка времени в CommemorationForm) — его не трогаем.
"""

import time

from django import forms
from django.core import signing
from django.utils.translation import gettext_lazy as _

TS_SALT = "commemorations.forms.timing"
MIN_FILL_SECONDS = 4             # быстрее — почти наверняка бот
MAX_FORM_AGE_SECONDS = 6 * 60 * 60  # старше — пусть обновит страницу


def signed_timestamp(when=None):
    return signing.dumps(int(when if when is not None else time.time()), salt=TS_SALT)


class AntiBotMixin(forms.Form):
    website = forms.CharField(
        required=False,
        label=_("Оставьте это поле пустым"),
        widget=forms.TextInput(attrs={
            "autocomplete": "off", "tabindex": "-1", "class": "honeypot",
        }),
    )
    ts = forms.CharField(required=False, widget=forms.HiddenInput)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if not self.is_bound:
            self.fields["ts"].initial = signed_timestamp()

    def clean_website(self):
        if (self.cleaned_data.get("website") or "").strip():
            raise forms.ValidationError(_("Не удалось принять форму."))
        return ""

    def clean_ts(self):
        token = self.cleaned_data.get("ts") or ""
        try:
            started = signing.loads(token, salt=TS_SALT, max_age=MAX_FORM_AGE_SECONDS)
        except signing.SignatureExpired:
            raise forms.ValidationError(
                _("Страница была открыта слишком долго. Обновите её и отправьте форму ещё раз.")
            )
        except signing.BadSignature:
            raise forms.ValidationError(
                _("Не удалось проверить форму. Обновите страницу и попробуйте ещё раз.")
            )
        if int(time.time()) - int(started) < MIN_FILL_SECONDS:
            raise forms.ValidationError(
                _("Форма отправлена слишком быстро. Подождите несколько секунд и попробуйте ещё раз.")
            )
        return token
