"""Forms for the gallery — adding many photographs at once, from the office
(the admin's batch upload) and from parishioners (the public upload page).

The admin adds one row at a time: the Photos page takes a single file, and an
album's inline starts with one empty row. A parish comes back from a feast with
forty photographs, so this is the other way in — one file picker, many files,
one album.
"""
import time

from django import forms
from django.conf import settings
from django.core import signing
from django.utils import translation
from django.utils.translation import gettext_lazy as _

from .models import Album, Photo

# Photographs a parish actually produces. A file that is not one of these is
# refused by name here and, whatever it claims to be, by `MultipleImageField`
# opening it.
ALLOWED_IMAGE_TYPES = ("image/jpeg", "image/png", "image/gif", "image/webp")

MAX_IMAGE_SIZE = 25 * 1024 * 1024  # 25 MB per photograph

# The public form takes fewer at once: the request also has to fit through
# Cloudflare's 100 MB body limit, and a bot gets less out of one POST.
PUBLIC_MAX_FILES = 20

# Anti-bot timing for the public form (the house rule the commemorations form
# and St Nina's AntiBotMixin follow): a person cannot pick photographs and
# type a name in under a few seconds, and a page left open for a day is
# reloaded rather than trusted.
MIN_FILL_SECONDS = 3
MAX_FORM_AGE_SECONDS = 12 * 60 * 60
_TS_SALT = "gallery.upload.ts"


def _source_language():
    return settings.MODELTRANSLATION_DEFAULT_LANGUAGE


class MultipleFileInput(forms.ClearableFileInput):
    allow_multiple_selected = True


class MultipleImageField(forms.ImageField):
    """One `<input type="file" multiple>`, cleaned into a list of images.

    Django validates a file field one file at a time; this puts **each** of the
    files the browser sent through the ordinary `ImageField` checks — which
    open the file with Pillow — so a renamed document is refused here rather
    than stored and served as a broken picture. Every rejected file is named in
    the error, because "one of your forty files is wrong" is not a message
    anyone can act on. A batch is all or nothing.
    """

    widget = MultipleFileInput

    def __init__(self, *args, max_size=MAX_IMAGE_SIZE, max_files=None, **kwargs):
        kwargs.setdefault("widget", MultipleFileInput(attrs={"accept": ",".join(ALLOWED_IMAGE_TYPES)}))
        self.max_size = max_size
        self.max_files = max_files
        super().__init__(*args, **kwargs)

    def clean(self, data, initial=None):
        files = data if isinstance(data, (list, tuple)) else [data]
        files = [f for f in files if f not in self.empty_values]

        if not files:
            if self.required:
                raise forms.ValidationError(
                    self.error_messages["required"], code="required")
            return []

        if self.max_files and len(files) > self.max_files:
            raise forms.ValidationError(
                _("Не больше %(n)d фотографий за один раз.") % {"n": self.max_files})

        cleaned, errors = [], []
        limit_mb = self.max_size // (1024 * 1024) if self.max_size else 0
        for f in files:
            name = getattr(f, "name", "file")
            if self.max_size and getattr(f, "size", 0) > self.max_size:
                errors.append(
                    _("%(name)s: слишком большой файл — не больше %(mb)d МБ на снимок.")
                    % {"name": name, "mb": limit_mb})
                continue
            try:
                image = super().clean(f, initial)
            except forms.ValidationError as exc:
                errors.extend(f"{name}: {m}" for m in exc.messages)
                continue
            # ImageField.to_python sets content_type from what Pillow found
            # in the file, not from what the browser claimed.
            if getattr(image, "content_type", None) not in ALLOWED_IMAGE_TYPES:
                errors.append(
                    _("%(name)s: принимаются только JPEG, PNG, GIF и WebP.") % {"name": name})
                continue
            cleaned.append(image)

        if errors:
            raise forms.ValidationError(errors)
        return cleaned


class BulkPhotoUploadForm(forms.Form):
    """Add a batch of photographs to one album, from the admin."""

    album = forms.ModelChoiceField(
        queryset=Album.objects.none(), required=False, label="Альбом",
        help_text="Оставьте пустым и впишите название ниже, чтобы завести новый.",
    )
    new_album = forms.CharField(
        max_length=200, required=False, label="Или новый альбом",
        widget=forms.TextInput(attrs={"placeholder": "например, Пасха 2026"}),
    )
    images = MultipleImageField(
        label="Фотографии",
        help_text="Выберите сколько угодно — с Ctrl (⌘ на Mac) или выделив "
                  "мышью. JPEG, PNG, GIF или WebP, до 25 МБ каждая.",
    )
    caption = forms.CharField(
        max_length=300, required=False, label="Подпись",
        help_text="Необязательно, одна на всю пачку — подпись к отдельному "
                  "снимку можно поправить потом.",
    )
    is_approved = forms.BooleanField(
        required=False, initial=True, label="Сразу опубликовать",
        help_text="Эти снимки загружает приход, а не посетитель с формы на "
                  "сайте, поэтому они сразу видны, если не снять галочку.",
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["album"].queryset = Album.objects.order_by("order", "title")

    def clean(self):
        cleaned = super().clean()
        album, new_album = cleaned.get("album"), (cleaned.get("new_album") or "").strip()
        if album and new_album:
            raise forms.ValidationError(
                "Выберите существующий альбом или назовите новый — не то и другое сразу.")
        if not album and not new_album:
            raise forms.ValidationError(
                "Выберите альбом или назовите новый.")
        cleaned["new_album"] = new_album
        return cleaned

    def save(self, user=None):
        """Create the album if it is a new one, then the photographs.

        The whole of it runs under the source language (Russian).
        `Album.title` and `Photo.caption` are modeltranslation fields, and the
        admin follows whatever language the staff member last used: written
        while English was active they would fill `*_en` and leave `*_ru` —
        the value every page falls back to — empty, which is how an album
        once showed up nameless on St Nina's site (there, the other way round).
        """
        with translation.override(_source_language()):
            album = self.cleaned_data["album"]
            if album is None:
                album = Album.objects.create(title=self.cleaned_data["new_album"])

            photos = [
                Photo.objects.create(
                    album=album,
                    image=image,
                    caption=self.cleaned_data["caption"],
                    uploaded_by=user if user and user.is_authenticated else None,
                    is_approved=self.cleaned_data["is_approved"],
                )
                for image in self.cleaned_data["images"]
            ]
        return album, photos


class PublicPhotoUploadForm(forms.Form):
    """Parishioners share photographs from the public site.

    Nothing sent here is public until the office approves it: every photo is
    saved with `is_approved=False` and waits in the queue on the Photos page,
    and an album named here is created hidden. St Nina's form had the
    moderation but no bot screening; this one carries the house anti-bot
    (an off-screen honeypot and a signed, minimum-age timestamp) and the view
    adds a per-address rate limit.
    """

    uploader_name = forms.CharField(
        max_length=200, label=_("Ваше имя"),
        help_text=_("Будет указано под альбомом: «Фотографии прислали»."),
    )
    uploader_email = forms.EmailField(
        label=_("E-mail"),
        help_text=_("Не публикуется — только чтобы приход мог с вами связаться."),
    )
    album = forms.ModelChoiceField(
        queryset=Album.objects.none(), required=False, label=_("Альбом"),
        empty_label=_("— выберите альбом —"),
    )
    new_album = forms.CharField(
        max_length=200, required=False, label=_("Или новый альбом"),
        help_text=_("Например: «Престольный праздник 2026». Новый альбом "
                    "появится на сайте после проверки."),
    )
    images = MultipleImageField(
        label=_("Фотографии"), max_files=PUBLIC_MAX_FILES,
        help_text=_("До 20 снимков за раз, JPEG, PNG, GIF или WebP, "
                    "не больше 25 МБ каждый."),
    )
    caption = forms.CharField(
        max_length=300, required=False, label=_("Подпись"),
        help_text=_("Необязательно: что и когда снято."),
    )

    # Bot trap: hidden from the eye and from the Tab key, so only a script
    # reading the markup fills it in.
    website = forms.CharField(
        required=False, label="",
        widget=forms.TextInput(attrs={
            "autocomplete": "off", "tabindex": "-1",
            "aria-hidden": "true", "class": "honeypot",
        }),
    )
    ts = forms.CharField(required=False, widget=forms.HiddenInput)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Ministry albums are windows onto the ministry's own portal gallery,
        # filled by the sync; a hidden album has no page to send people to.
        self.fields["album"].queryset = (
            Album.objects.filter(is_active=True, ministry__isnull=True)
            .order_by("order", "title"))
        if not self.is_bound:
            self.fields["ts"].initial = signing.dumps(int(time.time()), salt=_TS_SALT)

    def clean_website(self):
        if (self.cleaned_data.get("website") or "").strip():
            raise forms.ValidationError(_("Не удалось принять фотографии."))
        return ""

    def clean_ts(self):
        token = self.cleaned_data.get("ts") or ""
        try:
            started = signing.loads(token, salt=_TS_SALT, max_age=MAX_FORM_AGE_SECONDS)
        except signing.SignatureExpired:
            raise forms.ValidationError(
                _("Страница была открыта слишком долго. Обновите её и отправьте снова."))
        except signing.BadSignature:
            raise forms.ValidationError(
                _("Не удалось проверить форму. Обновите страницу и попробуйте ещё раз."))
        if int(time.time()) - int(started) < MIN_FILL_SECONDS:
            raise forms.ValidationError(
                _("Форма отправлена слишком быстро. Подождите немного и попробуйте снова."))
        return token

    def clean(self):
        cleaned = super().clean()
        album, new_album = cleaned.get("album"), (cleaned.get("new_album") or "").strip()
        if album and new_album:
            raise forms.ValidationError(
                _("Выберите альбом или назовите новый — не то и другое сразу."))
        if not album and not new_album:
            raise forms.ValidationError(_("Выберите альбом или назовите новый."))
        cleaned["new_album"] = new_album
        return cleaned

    def save(self, user=None):
        """Store the batch, unapproved. Returns (album, photos)."""
        data = self.cleaned_data
        with translation.override(_source_language()):
            album = data["album"]
            if album is None:
                # Hidden until the office has looked: a title typed by a
                # stranger must not appear on the public gallery on its own.
                album = Album.objects.create(title=data["new_album"], is_active=False)
            photos = [
                Photo.objects.create(
                    album=album,
                    image=image,
                    caption=data["caption"],
                    uploader_name=data["uploader_name"].strip(),
                    uploader_email=data["uploader_email"].strip(),
                    uploaded_by=user if user and user.is_authenticated else None,
                    is_approved=False,
                )
                for image in data["images"]
            ]
        return album, photos
