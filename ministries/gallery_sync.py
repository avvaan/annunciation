"""Ministry photos, mirrored into the parish's public photo gallery.

A ministry keeps its photographs in the portal. This module makes the portal
the one place a photo is added and the public gallery a window onto it: every
ministry that publishes gets **one album named after it**, and each of its
open photos gets a ``gallery.Photo`` row that points at *the same stored file*
(both models use ``gallery.storage.gallery_storage``, so mirroring copies the
file's **name**, never its bytes: nothing is uploaded or stored twice).

Three switches decide whether a photo is published; any one of them off keeps
it in the portal:

* ``Ministry.is_private``     — a Closed ministry never publishes. Its content
  is members-only, and that must not be quietly undone here.
* ``Ministry.publish_photos`` — the leader's switch for the whole ministry.
* ``MinistryPhoto.is_public`` — the switch for one photograph.

The copy is created **approved**: a ministry photo comes from a signed-in,
approved member, not from the public upload form the moderation queue exists
for. The office's undo is the one it already knows — untick *Одобрена* on the
gallery's photo page — and this module leaves that decision alone afterwards.

The links live on the gallery side (``Album.ministry`` and
``Photo.ministry_photo``, both owned by the content area), so this module reads
them as ``ministry.gallery_album`` and ``photo.gallery_photo``.

Kept in step by the signals at the foot of this file (connected in
``MinistriesConfig.ready``), so the admin, the portal and the shell behave the
same. ``sync_all()`` — the ``sync_ministry_gallery`` command — rebuilds
everything and is safe to run as often as you like.
"""

from django.core.exceptions import ObjectDoesNotExist
from django.db.models.signals import post_delete, post_save, pre_delete
from django.utils import translation

from gallery.models import Album, Photo

from .models import Ministry, MinistryPhoto

# Album titles and photo captions are modeltranslation fields; the parish
# writes Russian first and everything falls back to it.
SOURCE_LANGUAGE = "ru"


# ── what may be published ────────────────────────────────────────────────

def ministry_publishes(ministry):
    """True when this ministry's photos belong in the public gallery."""
    if ministry is None:
        return False
    return bool(ministry.is_active and ministry.publish_photos and not ministry.is_private)


def photo_publishes(photo):
    """True when this one photograph belongs in the public gallery."""
    try:
        ministry = photo.ministry
    except ObjectDoesNotExist:  # the ministry is being deleted
        return False
    return bool(photo.is_public and photo.image and ministry_publishes(ministry))


def _album_of(ministry):
    try:
        return ministry.gallery_album
    except ObjectDoesNotExist:
        return None


def _mirror_of(photo):
    try:
        mirror = photo.gallery_photo
    except ObjectDoesNotExist:
        return None
    # A copy deleted earlier in this request stays cached on the photo with
    # no primary key; it is gone, not something to update.
    return mirror if mirror.pk else None


# ── the album ────────────────────────────────────────────────────────────

def _album_titles(ministry):
    name_ru = getattr(ministry, "name_ru", None) or ministry.name
    name_en = getattr(ministry, "name_en", None) or ""
    return name_ru, name_en


def album_for(ministry, create=False):
    """The public album that carries this ministry's photos.

    Created hidden; ``refresh_album`` shows it as soon as it holds a photo,
    so an empty album never appears in the gallery.
    """
    album = _album_of(ministry)
    if album is None and create:
        name_ru, name_en = _album_titles(ministry)
        with translation.override(SOURCE_LANGUAGE):
            album = Album(ministry=ministry, is_active=False)
            album.title_ru = name_ru
            album.title_en = name_en
            album.save()
        ministry.gallery_album = album
    return album


def refresh_album(ministry, album=None):
    """Keep the album's name in step with the ministry's and hide it when it
    is empty. The name is the ministry's: renaming the ministry renames the
    album, and renaming the album in the admin does not stick."""
    album = album if album is not None else _album_of(ministry)
    if album is None:
        return None
    live = album.photos.exists()
    name_ru, name_en = _album_titles(ministry)
    changed = []
    with translation.override(SOURCE_LANGUAGE):
        if album.title_ru != name_ru:
            album.title_ru = name_ru
            changed.append("title_ru")
        if (album.title_en or "") != name_en:
            album.title_en = name_en
            changed.append("title_en")
        if album.is_active != live:
            album.is_active = live
            changed.append("is_active")
        if changed:
            album.save(update_fields=changed)
    return album


# ── one photo ────────────────────────────────────────────────────────────

def sync_photo(photo):
    """Create, update or withdraw the public copy of one ministry photo.

    Returns the ``gallery.Photo`` copy, or None when the photo is not
    published. Writes only when something actually changed.
    """
    mirror = _mirror_of(photo)
    if not photo_publishes(photo):
        if mirror is not None:
            mirror.delete()
        return None

    album = album_for(photo.ministry, create=True)
    with translation.override(SOURCE_LANGUAGE):
        if mirror is None:
            # Approved on arrival (see the module docstring). Set only here,
            # so an office un-approval is never undone by a later sync.
            mirror = Photo(is_approved=True, ministry_photo=photo)
            dirty = True
        else:
            dirty = (
                mirror.album_id != album.pk
                or mirror.image.name != photo.image.name
                or (mirror.caption_ru or "") != photo.caption
                or mirror.uploaded_by_id != photo.uploaded_by_id
            )
        if dirty:
            mirror.album = album
            # The *name*, not the file: both fields share gallery_storage.
            mirror.image = photo.image.name
            mirror.caption_ru = photo.caption
            # uploaded_by is the record for the office. uploader_name is
            # printed publicly under the album, and a member who added a photo
            # to their ministry did not ask to be named on the public site.
            mirror.uploaded_by_id = photo.uploaded_by_id
            mirror.save()
    return mirror


# ── whole ministries ─────────────────────────────────────────────────────

def sync_ministry(ministry):
    """Bring every one of a ministry's photos, and its album, into step."""
    published = 0
    for photo in ministry.photos.select_related("gallery_photo"):
        photo.ministry = ministry  # reuse the flags already loaded
        if sync_photo(photo) is not None:
            published += 1
    refresh_album(ministry)
    return published


def sync_all():
    """Rebuild the mirror for every ministry. Idempotent."""
    totals = {"ministries": 0, "albums": 0, "photos": 0}
    for ministry in Ministry.objects.all():
        totals["ministries"] += 1
        published = sync_ministry(ministry)
        totals["photos"] += published
        if published:
            totals["albums"] += 1
    return totals


# ── signals ──────────────────────────────────────────────────────────────

def _mirror_on_photo_save(sender, instance, raw=False, **kwargs):
    if raw:  # loaddata
        return
    sync_photo(instance)
    try:
        refresh_album(instance.ministry)
    except ObjectDoesNotExist:
        pass


def _withdraw_on_photo_delete(sender, instance, **kwargs):
    # The copy itself goes with the photo (Photo.ministry_photo cascades);
    # what is left is hiding an album that is now empty.
    try:
        refresh_album(instance.ministry)
    except ObjectDoesNotExist:  # the whole ministry is going
        pass


def _mirror_on_ministry_save(sender, instance, raw=False, **kwargs):
    """A rename, a Closed tick or the publishing switch all land here."""
    if raw:
        return
    sync_ministry(instance)


def _hide_album_on_ministry_delete(sender, instance, **kwargs):
    # pre_delete: after the delete the album's link is already cleared
    # (Album.ministry is SET_NULL) and it could no longer be found.
    album = _album_of(instance)
    if album is not None and album.is_active:
        album.is_active = False
        album.save(update_fields=["is_active"])


def connect():
    post_save.connect(_mirror_on_photo_save, sender=MinistryPhoto,
                      dispatch_uid="ministries.gallery_sync.photo_save")
    post_delete.connect(_withdraw_on_photo_delete, sender=MinistryPhoto,
                        dispatch_uid="ministries.gallery_sync.photo_delete")
    post_save.connect(_mirror_on_ministry_save, sender=Ministry,
                      dispatch_uid="ministries.gallery_sync.ministry_save")
    pre_delete.connect(_hide_album_on_ministry_delete, sender=Ministry,
                       dispatch_uid="ministries.gallery_sync.ministry_delete")
