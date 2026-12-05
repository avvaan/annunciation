# -*- coding: utf-8 -*-
"""Shared stand-ins for the chat tests.

The Anthropic call is always patched — the suite must never reach the network
and must never need an API key. The orthocal feed is cut off too.
"""
import base64
from unittest.mock import patch

from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase

# A 1×1 transparent PNG — a real image, so type checks see a real one.
PNG_BYTES = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg=="
)


def png_upload(name="liturgy.png", data=None, content_type="image/png"):
    return SimpleUploadedFile(name, PNG_BYTES if data is None else data, content_type=content_type)


class Block:
    """Stand-in for one content block of an Anthropic response."""

    def __init__(self, type="text", text="", name="", id="", input=None):
        self.type = type
        self.text = text
        self.name = name
        self.id = id
        self.input = input or {}


class Response:
    def __init__(self, content, stop_reason="end_turn"):
        self.content = content
        self.stop_reason = stop_reason


def text_response(text):
    return Response([Block(text=text)])


def create_mock(anthropic_cls):
    """The ``create`` the code calls for the default model (the beta endpoint,
    which carries the server-side refusal fallback)."""
    return anthropic_cls.return_value.beta.messages.create


class OfflineTestCase(TestCase):
    """No network: orthocal is unreachable, and the cache starts empty."""

    def setUp(self):
        super().setUp()
        cache.clear()
        patcher = patch("chat.church_calendar.requests.get", side_effect=OSError("offline in tests"))
        patcher.start()
        self.addCleanup(patcher.stop)
