"""Shared set-up for the ministries tests: temporary media folders, people,
ministries and small files. No real names, addresses or telephone numbers."""

import io
import shutil
import tempfile
import time
from datetime import timedelta

from django.contrib.auth.models import Group, User
from django.core import signing
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.utils import timezone

from ministries import forms as ministry_forms
from ministries.models import Ministry, MinistryMembership


class MinistryTestCase(TestCase):
    """A TestCase whose uploads land in throw-away folders.

    The settings are entered as a class context, not enabled and disabled by
    hand: a subclass may carry its own @override_settings, which Django also
    undoes in the class clean-ups, and the two must unwind in reverse order
    or the outer one would leak into the tests that run after.
    """

    @classmethod
    def setUpClass(cls):
        media_dir = tempfile.mkdtemp(prefix="ministries-media-")
        private_dir = tempfile.mkdtemp(prefix="ministries-private-")
        cls.addClassCleanup(shutil.rmtree, media_dir, ignore_errors=True)
        cls.addClassCleanup(shutil.rmtree, private_dir, ignore_errors=True)
        cls.enterClassContext(override_settings(
            MEDIA_ROOT=media_dir, PRIVATE_MEDIA_ROOT=private_dir,
            SITE_URL="https://example.org",
            EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
            IMAGEKIT_PRIVATE_KEY="", IMAGEKIT_URL_ENDPOINT="",
        ))
        super().setUpClass()


def make_user(username, *, active=True, email=None, first_name="", last_name="", **extra):
    user = User.objects.create_user(
        username, email if email is not None else f"{username}@example.org", "pw-Strong-12345",
        first_name=first_name, last_name=last_name, **extra)
    if not active:
        user.is_active = False
        user.save(update_fields=["is_active"])
    return user


def make_council_member(username="council"):
    user = make_user(username)
    from council.models import GROUP_COUNCIL

    group, _ = Group.objects.get_or_create(name=GROUP_COUNCIL)
    user.groups.add(group)
    return user


def make_ministry(name="Хор", **extra):
    return Ministry.objects.create(name=name, **extra)


def add_member(ministry, user, role=MinistryMembership.Role.MEMBER, status=MinistryMembership.Status.ACTIVE):
    return MinistryMembership.objects.create(ministry=ministry, user=user, role=role, status=status)


def add_leader(ministry, user):
    ministry.leaders.add(user)
    return add_member(ministry, user, role=MinistryMembership.Role.LEADER)


def png_bytes(color=(40, 80, 140)):
    from PIL import Image

    buffer = io.BytesIO()
    Image.new("RGB", (8, 6), color).save(buffer, format="PNG")
    return buffer.getvalue()


def image_upload(name="photo.png"):
    return SimpleUploadedFile(name, png_bytes(), content_type="image/png")


def text_upload(name="notes.txt", content=b"plain text"):
    return SimpleUploadedFile(name, content, content_type="text/plain")


def form_timestamp(seconds_ago=30):
    """A valid anti-bot timestamp, as if the form had been open a while."""
    return signing.dumps(int(time.time()) - seconds_ago, salt=ministry_forms._TS_SALT)


def next_sunday(offset_weeks=0):
    today = timezone.localdate()
    days = (6 - today.weekday()) % 7 or 7
    return today + timedelta(days=days + 7 * offset_weeks)
