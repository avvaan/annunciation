import time

from django import forms
from django.utils.translation import gettext_lazy as _

from .models import PledgeSubmission

# A person fills the form in, so it cannot arrive instantly. The threshold is
# deliberately low: it stops bots, not an elderly parishioner typing slowly.
MIN_SUBMIT_SECONDS = 3


class PledgeForm(forms.ModelForm):
    """The online pledge. Email is required here (the model lets a paper card
    leave it out), and only the five online methods are offered — the paper
    card's own boxes (online recurring, bank auto-pay) are for the office.

    St Nina's form had no bot screening; this one carries the site's usual
    pair — an off-canvas honeypot and a minimum elapsed time — as every
    public write path here does, rather than a CAPTCHA.
    """

    website = forms.CharField(
        required=False, label="",
        widget=forms.TextInput(attrs={
            "autocomplete": "off", "tabindex": "-1", "aria-hidden": "true",
            "class": "honeypot",
        }),
    )
    form_timestamp = forms.CharField(widget=forms.HiddenInput())
    agree = forms.BooleanField(
        label=_("Я молитвенно принимаю это обещание как духовный труд и добровольный "
                "дар Богу и приходу. Это не юридическое обязательство: если "
                "обстоятельства изменятся, достаточно сообщить в приход."),
        error_messages={"required": _("Отметьте, пожалуйста, что принимаете обещание.")},
    )

    class Meta:
        model = PledgeSubmission
        fields = [
            "first_name", "last_name", "email", "phone",
            "amount", "frequency", "method", "start_date", "notes",
        ]
        labels = {
            "first_name": _("Имя"),
            "last_name": _("Фамилия"),
            "email": _("E-mail"),
            "phone": _("Телефон"),
            "amount": _("Сумма, $"),
            "frequency": _("Как часто"),
            "method": _("Как будете жертвовать"),
            "start_date": _("С какого числа"),
            "notes": _("Примечание или просьба о молитве"),
        }
        help_texts = {
            "start_date": _("Оставьте пустым, если начинаете сразу."),
        }
        widgets = {
            "first_name": forms.TextInput(attrs={"autocomplete": "given-name"}),
            "last_name": forms.TextInput(attrs={"autocomplete": "family-name"}),
            "email": forms.EmailInput(attrs={"autocomplete": "email"}),
            "phone": forms.TextInput(attrs={"autocomplete": "tel", "inputmode": "tel"}),
            "amount": forms.NumberInput(attrs={"min": "1", "step": "0.01", "inputmode": "decimal"}),
            "start_date": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
            "notes": forms.Textarea(attrs={"rows": 3}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["email"].required = True
        self.fields["amount"].min_value = 1
        self.fields["method"].choices = [
            choice for choice in PledgeSubmission.METHOD_CHOICES
            if choice[0] in PledgeSubmission.ONLINE_FORM_METHODS
        ]
        if not self.is_bound:
            self.initial.setdefault("form_timestamp", str(time.time()))

    def clean_amount(self):
        amount = self.cleaned_data.get("amount")
        if amount is not None and amount < 1:
            raise forms.ValidationError(_("Сумма — не меньше $1."))
        return amount

    def clean_website(self):
        if self.cleaned_data.get("website"):
            raise forms.ValidationError(_("Не удалось принять обещание."))
        return ""

    def clean_form_timestamp(self):
        raw = self.cleaned_data.get("form_timestamp", "")
        try:
            elapsed = time.time() - float(raw)
        except (TypeError, ValueError):
            raise forms.ValidationError(_("Не удалось принять обещание."))
        if elapsed < MIN_SUBMIT_SECONDS:
            raise forms.ValidationError(_("Не удалось принять обещание."))
        return raw
