import logging
from functools import wraps

from django.conf import settings
from django.contrib import messages
from django.core.mail import send_mail
from django.db.models import F
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.translation import gettext as _
from django.utils.translation import ngettext

from . import ratelimit
from .forms import PublicPhotoUploadForm
from .models import Album, Video, VideoCategory

logger = logging.getLogger(__name__)


# ── Photographs ────────────────────────────────────────────────────────────

def gallery_list(request):
    albums = Album.objects.public()
    return render(request, "gallery/list.html", {"albums": albums})


def gallery_album(request, slug):
    album = get_object_or_404(Album, slug=slug, is_active=True)
    photos = album.photos.filter(is_approved=True)

    # Unique contributor names for attribution. .order_by() clears the
    # model's default ordering so distinct() works correctly.
    contributors = list(
        photos.exclude(uploader_name="")
        .order_by("uploader_name")
        .values_list("uploader_name", flat=True)
        .distinct()
    )
    return render(request, "gallery/album.html", {
        "album": album,
        "photos": photos,
        "contributors": contributors,
    })


def upload_photos(request):
    if request.method == "POST":
        if ratelimit.is_limited(request):
            messages.error(request, _(
                "С этого адреса уже прислали много фотографий за последний час. "
                "Попробуйте позже или напишите в приход."))
            form = PublicPhotoUploadForm()
            return render(request, "gallery/upload.html", {"form": form}, status=429)

        form = PublicPhotoUploadForm(request.POST, request.FILES)
        if form.is_valid():
            album, photos = form.save(user=request.user)
            ratelimit.record(request)
            _notify_office(request, album, photos, form.cleaned_data)
            messages.success(request, ngettext(
                "Спасибо, %(name)s! Фотография получена и появится в галерее после проверки.",
                "Спасибо, %(name)s! Фотографии получены (%(count)d) и появятся в галерее после проверки.",
                len(photos),
            ) % {"name": form.cleaned_data["uploader_name"], "count": len(photos)})
            return redirect("gallery:upload_thanks")
    else:
        form = PublicPhotoUploadForm(initial={"album": request.GET.get("album") or None})

    return render(request, "gallery/upload.html", {"form": form})


def upload_thanks(request):
    return render(request, "gallery/upload_thanks.html")


def _notify_office(request, album, photos, data):
    """The secretary learns about new photos by mail, not by checking the
    admin (the commemorations form does the same for notes)."""
    from core.models import SiteSettings

    recipient = settings.OFFICE_EMAIL or SiteSettings.get_solo().email
    if not recipient:
        return
    base = settings.SITE_URL or request.build_absolute_uri("/").rstrip("/")
    queue = f"{base}{reverse('admin:gallery_photo_changelist')}?is_approved__exact=0"
    lines = [
        f"Прислано фотографий: {len(photos)}",
        f"Альбом: {album.title}" + ("" if album.is_active else " (новый, пока скрыт)"),
        f"Прислал(а): {data['uploader_name']} <{data['uploader_email']}>",
    ]
    if data.get("caption"):
        lines.append(f"Подпись: {data['caption']}")
    lines += ["", "Проверить и одобрить:", queue]
    try:
        send_mail(
            f"Фотографии на проверку: {len(photos)}",
            "\n".join(lines),
            settings.DEFAULT_FROM_EMAIL,
            [recipient],
        )
    except Exception:                             # the upload itself succeeded
        logger.warning("gallery: could not notify the office", exc_info=True)


# ── Videos ─────────────────────────────────────────────────────────────────

def embeds_players(view):
    """Let YouTube see which site embeds it.

    Django's default Referrer-Policy (`same-origin`) strips the Referer from
    the iframe request, and YouTube then refuses to play ("Error 153"). St Nina
    set `strict-origin-when-cross-origin` site-wide; here only the pages that
    carry a player send it, so the rest of the site keeps the stricter default.
    The bare origin is all it sends to another site.
    """
    @wraps(view)
    def wrapper(request, *args, **kwargs):
        response = view(request, *args, **kwargs)
        response["Referrer-Policy"] = "strict-origin-when-cross-origin"
        return response
    return wrapper


@embeds_players
def video_list(request):
    """The Videos page: a lead video, then a grid, filtered by ?category=slug.

    Categories with nothing published in them are left out of the tab strip —
    an empty shelf is worse than no shelf.
    """
    videos = Video.objects.published().select_related("category")

    categories = [c for c in VideoCategory.objects.filter(is_active=True)
                  if c.live_count]

    slug = (request.GET.get("category") or "").strip()
    selected = next((c for c in categories if c.slug == slug), None)
    if selected:
        videos = videos.filter(category=selected)

    videos = list(videos.order_by("-is_featured", "order", "-recorded_on", "-created_at"))

    # The first one leads the page in a large player; the rest form the grid.
    lead = videos[0] if videos else None
    rest = videos[1:] if videos else []

    return render(request, "gallery/video_list.html", {
        "categories": categories,
        "selected_category": selected,
        "lead_video": lead,
        "videos": rest,
        "total": len(videos),
    })


def _shelf(slug):
    """Published videos on one shelf, newest first. A video whose day is not
    known goes to the end rather than to the top, where Postgres puts NULL."""
    return list(
        Video.objects.published().filter(category__slug=slug, category__is_active=True)
        .order_by(F("recorded_on").desc(nulls_last=True), "order", "pk")
    )


@embeds_players
def video_talks(request):
    """The Talks page: recorded talks and Bible studies as one register,
    newest first, with the lectures under them. Both are ordinary Video rows
    on the `talks` and `lectures` shelves, so a new recording is added in the
    admin and needs no change here."""
    talks = _shelf("talks")
    lectures = _shelf("lectures")
    talks_shelf = VideoCategory.objects.filter(slug="talks").first()

    # One player for the whole series: YouTube plays the first id in the path,
    # then the ones in `playlist`. Built from the page's own rows rather than
    # a YouTube playlist, so a video hidden in the admin is hidden from the
    # player too. Nothing loads until the poster is pressed.
    ids = [v.youtube_id for v in talks if v.youtube_id]
    playlist_embed = ""
    if ids:
        playlist_embed = f"https://www.youtube-nocookie.com/embed/{ids[0]}"
        if len(ids) > 1:
            playlist_embed += "?playlist=" + ",".join(ids[1:])

    return render(request, "gallery/video_talks.html", {
        "talks": talks,
        "lectures": lectures,
        "talks_shelf": talks_shelf,
        "lectures_shelf": VideoCategory.objects.filter(slug="lectures").first(),
        "playlist_embed": playlist_embed,
        "playlist_url": (talks_shelf.playlist_url if talks_shelf else "") or "",
        "playlist_poster": talks[0].thumb_url if talks else "",
    })


@embeds_players
def video_detail(request, slug):
    video = get_object_or_404(Video.objects.select_related("category"),
                              slug=slug, is_published=True)

    related = Video.objects.published().exclude(pk=video.pk)
    if video.category_id:
        related = related.filter(category_id=video.category_id)
    related = list(related.order_by("-recorded_on", "-created_at")[:6])

    return render(request, "gallery/video_detail.html", {
        "video": video,
        "related": related,
    })
