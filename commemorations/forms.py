import re
import time

from django import forms
from django.utils.translation import gettext_lazy as _

from .antibot import AntiBotMixin
from .models import Commemoration, Newcomer, ServiceRequest

# Форму заполняет живой человек, значит она не может быть отправлена
# мгновенно. Порог намеренно низкий — он отсекает ботов, а не пожилого
# прихожанина, который печатает медленно.
MIN_SUBMIT_SECONDS = 3
MAX_NAMES_PER_LIST = 80
MAX_NAME_LENGTH = 80

# Подсказка в поле показывает ровно ту форму, которую просит help_text:
# родительный падеж и церковное написание имени. В английской версии
# нужны английские образцы, поэтому строка переводимая.
NAMES_PLACEHOLDER = _("Марии\nИоанна\nмл. Анны")


def normalize_name_lines(value):
    """Люди перечисляют имена и через запятую, и через точку с запятой,
    и в столбик. Приводим к одному имени на строку."""
    pieces = re.split(r"[\n,;]+", value or "")
    return "\n".join(piece.strip() for piece in pieces if piece.strip())


class NoteFieldsMixin:
    """Проверка имён и контактов — одна на форму записки и на записку,
    оплаченную онлайн (commemorations.offerings). Иначе одни и те же
    имена принимались бы с формы и отвергались при оплате, или наоборот."""

    # Сколько имён можно вписать в один список: общий предел формы, а у
    # пожертвования с твёрдой ценой может быть свой, меньший (Offering.max_names).
    max_names_per_list = MAX_NAMES_PER_LIST

    def _clean_names(self, field):
        names = normalize_name_lines(self.cleaned_data.get(field, ""))
        name_list = names.splitlines() if names else []
        limit = self.max_names_per_list
        if len(name_list) > limit:
            if limit < MAX_NAMES_PER_LIST:
                raise forms.ValidationError(
                    _("За это пожертвование можно вписать не больше %(limit)s имён в каждый список.")
                    % {"limit": limit}
                )
            raise forms.ValidationError(
                _("Не больше %(limit)d имён в одном списке. Разделите записку на несколько.")
                % {"limit": limit}
            )
        if any(len(name) > MAX_NAME_LENGTH for name in name_list):
            raise forms.ValidationError(
                _("Каждое имя — короче %(limit)d знаков. Похоже, в строку попало что-то лишнее.")
                % {"limit": MAX_NAME_LENGTH}
            )
        return names

    def clean_living_names(self):
        return self._clean_names("living_names")

    def clean_departed_names(self):
        return self._clean_names("departed_names")

    def clean(self):
        cleaned = super().clean()
        if not cleaned.get("living_names") and not cleaned.get("departed_names"):
            raise forms.ValidationError(
                _("Впишите хотя бы одно имя — о здравии или о упокоении.")
            )
        if not cleaned.get("email") and not cleaned.get("phone"):
            raise forms.ValidationError(
                _("Оставьте e-mail или телефон — на случай если нужно будет уточнить имена.")
            )
        return cleaned


class CommemorationForm(NoteFieldsMixin, forms.ModelForm):
    # Ловушка для ботов: поле спрятано и от глаза, и от табуляции, так что
    # заполнить его может только автомат, читающий разметку.
    website = forms.CharField(
        required=False,
        label="",
        widget=forms.TextInput(attrs={
            "autocomplete": "off",
            "tabindex": "-1",
            "aria-hidden": "true",
            "class": "honeypot",
        }),
    )
    form_timestamp = forms.CharField(widget=forms.HiddenInput())

    class Meta:
        model = Commemoration
        fields = [
            "kind", "requester_name", "email", "phone",
            "living_names", "departed_names", "notes",
        ]
        labels = {
            "kind": _("Вид поминовения"),
            "requester_name": _("Ваше имя"),
            "email": _("E-mail"),
            "phone": _("Телефон"),
            "living_names": _("О здравии"),
            "departed_names": _("О упокоении"),
            "notes": _("Примечание для священника"),
        }
        help_texts = {
            "living_names": _("По одному имени в строке, в родительном падеже "
                              "и в церковной форме: Марии, Иоанна, Александра."),
            "departed_names": _("По одному имени в строке. Отмечайте, если нужно: "
                                "мл. — младенца, отр. — отрока, прот. — протоиерея."),
        }
        widgets = {
            "living_names": forms.Textarea(attrs={"rows": 8, "placeholder": NAMES_PLACEHOLDER}),
            "departed_names": forms.Textarea(attrs={"rows": 8, "placeholder": NAMES_PLACEHOLDER}),
            "notes": forms.Textarea(attrs={"rows": 3}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["kind"].choices = Commemoration.Kind.choices
        self.fields["kind"].widget = forms.RadioSelect(
            attrs={"class": "radio-group"}, choices=Commemoration.Kind.choices
        )
        self.fields["kind"].initial = Commemoration.Kind.LITURGY

    def clean_website(self):
        if self.cleaned_data.get("website"):
            raise forms.ValidationError(_("Не удалось принять записку."))
        return ""

    def clean_form_timestamp(self):
        raw = self.cleaned_data.get("form_timestamp", "")
        try:
            elapsed = time.time() - float(raw)
        except (TypeError, ValueError):
            raise forms.ValidationError(_("Не удалось принять записку."))
        if elapsed < MIN_SUBMIT_SECONDS:
            raise forms.ValidationError(_("Не удалось принять записку."))
        return raw



class OfferingNoteForm(NoteFieldsMixin, forms.ModelForm):
    """Записка, которая приходит вместе с оплатой (/donate/pay/).

    Без ловушки и метки времени: от ботов этот путь закрывает сама оплата —
    токен Square и предел попыток на адрес у вьюхи оплаты.
    """

    class Meta:
        model = Commemoration
        fields = [
            "kind", "requester_name", "email", "phone",
            "living_names", "departed_names", "notes",
        ]

    def __init__(self, *args, max_names=None, **kwargs):
        super().__init__(*args, **kwargs)
        if max_names:
            self.max_names_per_list = min(max_names, MAX_NAMES_PER_LIST)
        self.fields["kind"].required = False

    def clean_kind(self):
        return self.cleaned_data.get("kind") or Commemoration.Kind.LITURGY


# ── заявка на требу ─────────────────────────────────────────────────────────

class ServiceRequestForm(AntiBotMixin, forms.ModelForm):
    """Просьба о требе. Какие поля обязательны, зависит от требы: для
    освящения нужен адрес, для молебна и панихиды — имена. Проверка здесь;
    скрипт на странице лишь прячет ненужные поля."""

    class Meta:
        model = ServiceRequest
        fields = [
            "service_type", "requester_name", "email", "phone",
            "address", "names", "preferred_date", "preferred_time_notes", "notes",
        ]
        labels = {
            "service_type": _("О какой требе вы просите?"),
            "requester_name": _("Ваше имя"),
            "email": _("E-mail"),
            "phone": _("Телефон"),
            "address": _("Адрес"),
            "names": _("Имена"),
            "preferred_date": _("Желаемый день"),
            "preferred_time_notes": _("Удобное время"),
            "notes": _("Примечание"),
        }
        help_texts = {
            "address": _("Куда приехать священнику."),
            "names": _("По одному имени в строке, в родительном падеже: о живых — "
                       "для молебна, об усопших — для панихиды."),
            "preferred_date": _("Не обязательно. Окончательно день согласуют с вами по телефону."),
        }
        widgets = {
            "requester_name": forms.TextInput(attrs={"autocomplete": "name"}),
            "email": forms.EmailInput(attrs={"autocomplete": "email"}),
            "phone": forms.TextInput(attrs={"autocomplete": "tel", "type": "tel"}),
            "address": forms.TextInput(attrs={"autocomplete": "street-address"}),
            "names": forms.Textarea(attrs={"rows": 5, "placeholder": NAMES_PLACEHOLDER}),
            "preferred_date": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
            "preferred_time_notes": forms.TextInput(
                attrs={"placeholder": _("Например, в будни после 17:00")}
            ),
            "notes": forms.Textarea(attrs={"rows": 3}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Требы — таблетками, как виды поминовения: их восемь, и в выпадающем
        # списке пожилому человеку на телефоне их просто не найти.
        self.fields["service_type"].choices = ServiceRequest.ServiceType.choices
        self.fields["service_type"].widget = forms.RadioSelect(
            attrs={"class": "radio-group"}, choices=ServiceRequest.ServiceType.choices
        )

    def clean_names(self):
        return normalize_name_lines(self.cleaned_data.get("names", ""))

    def clean(self):
        cleaned = super().clean()
        service_type = cleaned.get("service_type")
        if not cleaned.get("email") and not cleaned.get("phone"):
            raise forms.ValidationError(
                _("Оставьте e-mail или телефон — иначе мы не сможем с вами связаться.")
            )
        if service_type in ServiceRequest.ADDRESS_TYPES and not cleaned.get("address"):
            self.add_error("address", _("Укажите адрес, куда приехать священнику."))
        if service_type in ServiceRequest.NAMES_TYPES and not cleaned.get("names"):
            self.add_error("names", _("Впишите хотя бы одно имя."))
        return cleaned


# ── карточка гостя ──────────────────────────────────────────────────────────

class NewcomerForm(AntiBotMixin, forms.ModelForm):
    """Карточка гостя: имя, почта и телефон обязательны — иначе с человеком
    не связаться; адрес и день рождения — по желанию."""

    class Meta:
        model = Newcomer
        fields = [
            "name", "email", "phone", "address", "birthday",
            "wants_newsletter", "wants_catechesis",
        ]
        labels = {
            "name": _("Ваше имя"),
            "email": _("E-mail"),
            "phone": _("Телефон"),
            "address": _("Адрес"),
            "birthday": _("День рождения"),
            "wants_newsletter": _("Присылать мне новости прихода"),
            "wants_catechesis": _("Я не православный и хотел бы узнать о вере больше, "
                                  "может быть — принять крещение"),
        }
        help_texts = {
            "birthday": _("Чтобы поздравить вас с днём рождения и именинами."),
            "wants_newsletter": _("Придёт письмо со ссылкой — подписка начнётся, когда вы её подтвердите."),
        }
        widgets = {
            "name": forms.TextInput(attrs={"autocomplete": "name"}),
            "email": forms.EmailInput(attrs={"autocomplete": "email"}),
            "phone": forms.TextInput(attrs={"autocomplete": "tel", "type": "tel"}),
            "address": forms.TextInput(attrs={"autocomplete": "street-address"}),
            "birthday": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for name in ("name", "email", "phone"):
            self.fields[name].required = True
        for name in ("address", "birthday"):
            self.fields[name].required = False

    def clean_name(self):
        return (self.cleaned_data.get("name") or "").strip()

    def clean_email(self):
        return (self.cleaned_data.get("email") or "").strip().lower()

    def clean_phone(self):
        phone = (self.cleaned_data.get("phone") or "").strip()
        # Канцелярия набирает номер так, как его написали, поэтому формат
        # оставляем, но цифр должно хватать на настоящий номер.
        if len(re.sub(r"\D", "", phone)) < 7:
            raise forms.ValidationError(_("Напишите номер телефона, по которому можно дозвониться."))
        return phone
