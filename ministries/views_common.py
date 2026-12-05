"""Small helpers shared by the ministries views."""

from django.contrib import messages
from django.core.exceptions import ObjectDoesNotExist
from django.http import FileResponse, Http404
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils.translation import gettext as _

from .forms import MAX_ATTACH_BYTES
from .models import Ministry, MinistryAttachment


def get_ministry(slug):
    return get_object_or_404(Ministry, slug=slug, is_active=True)


def detail_url(ministry, fragment=""):
    return reverse("ministries:ministry_detail", args=[ministry.slug]) + fragment


def back(request, ministry, fragment=""):
    """Return to the page the action was taken on.

    Several pages post to the same endpoints (the rota is rendered on the
    ministry page and on the public schedule), so forms carry a ``next``;
    anything that is not a URL on this site is ignored and the ministry page
    is used.
    """
    target = request.POST.get("next") or request.GET.get("next") or ""
    if not url_has_allowed_host_and_scheme(
        target, allowed_hosts={request.get_host()}, require_https=request.is_secure(),
    ):
        target = detail_url(ministry)
    if fragment.startswith("?") and "?" in target:
        fragment = "&" + fragment[1:]
    return redirect(f"{target}{fragment}")


def form_error_text(form):
    problems = [str(e) for errors in form.errors.values() for e in errors]
    return " ".join(problems) or _("Не удалось сохранить — проверьте форму.")


def serve_file(filefield, as_attachment=True):
    """Stream a stored file; 404 (not 500) when it is missing from storage."""
    if not filefield:
        raise Http404
    try:
        missing = not filefield.storage.exists(filefield.name)
    except Exception:  # noqa: BLE001 — treat storage errors as missing
        missing = True
    if missing:
        raise Http404
    return FileResponse(filefield.storage.open(filefield.name, "rb"), as_attachment=as_attachment,
                        filename=filefield.name.rsplit("/", 1)[-1])


def save_attachments(request, **owner):
    """Save files posted as ``attachments`` against a topic or a comment."""
    saved = []
    for upload in request.FILES.getlist("attachments"):
        if upload.size > MAX_ATTACH_BYTES:
            messages.warning(request, _("«%(name)s» не загружен — больше 25 МБ.") % {"name": upload.name})
            continue
        saved.append(MinistryAttachment.objects.create(
            file=upload, uploaded_by=request.user, **owner))
    return saved


def public_album(ministry):
    """The ministry's album in the public gallery, when it is on show."""
    try:
        album = ministry.gallery_album
    except ObjectDoesNotExist:
        return None
    return album if album.is_active else None
