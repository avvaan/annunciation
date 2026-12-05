"""Shared helpers for the shop tests. Adapted from St Nina's shop/tests.py.

Every external call is mocked: Square through ``payments.square.charge_once``,
Claude through ``anthropic.Anthropic``. Uploaded files go to a temporary
MEDIA_ROOT that is removed afterwards.
"""
import shutil
import tempfile
from decimal import Decimal
from io import BytesIO

from django.conf import settings
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from PIL import Image

from shop.models import Product

SQUARE = dict(SQUARE_APPLICATION_ID="app-id", SQUARE_ACCESS_TOKEN="token",
              SQUARE_LOCATION_ID="location", SQUARE_ENVIRONMENT="sandbox")

# Admin pages in tests: the manifest storage would need collectstatic first.
PLAIN_STATIC = {**settings.STORAGES, "staticfiles": {
    "BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"}}

# A public address, so the card-testing guard counts this client on its own
# (the test client's default 127.0.0.1 is a trusted proxy with no visitor).
BUYER_IP = "203.0.113.20"


def make_product(**kwargs):
    defaults = dict(name="Молитвослов", price=Decimal("15.00"), stock=5)
    defaults.update(kwargs)
    return Product.objects.create(**defaults)


def make_real_image(name="real.jpg", width=120, height=60, color=(30, 60, 120), fmt="JPEG"):
    """A genuine image file Pillow can open (uploads are re-encoded)."""
    buf = BytesIO()
    Image.new("RGB", (width, height), color=color).save(buf, format=fmt)
    content_type = {"JPEG": "image/jpeg", "PNG": "image/png"}.get(fmt, "application/octet-stream")
    return SimpleUploadedFile(name, buf.getvalue(), content_type=content_type)


class TempMediaMixin:
    """Uploaded files land in a throwaway MEDIA_ROOT."""

    @classmethod
    def setUpClass(cls):
        cls._media_dir = tempfile.mkdtemp(prefix="shop-tests-")
        cls._media_override = override_settings(MEDIA_ROOT=cls._media_dir)
        cls._media_override.enable()
        super().setUpClass()

    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        cls._media_override.disable()
        shutil.rmtree(cls._media_dir, ignore_errors=True)


class FakeTextBlock:
    type = "text"

    def __init__(self, text):
        self.text = text


class FakeResponse:
    def __init__(self, *texts, stop_reason="end_turn"):
        self.content = [FakeTextBlock(t) for t in texts]
        self.stop_reason = stop_reason
