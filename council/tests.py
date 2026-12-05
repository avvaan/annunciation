"""Tests for the council portal, ported and adapted from St Nina's.

Every outside service (OpenAI, Anthropic, AssemblyAI, Modulate, ChMeetings,
orthocal.info, the mail server) is mocked: nothing here leaves the machine.
Private files go to a temporary PRIVATE_MEDIA_ROOT.
"""

import hashlib
import io
import json
import os
import shutil
import tempfile
from datetime import date, datetime, time, timedelta
from pathlib import Path
from unittest.mock import MagicMock, patch

from django.conf import settings
from django.contrib.auth.models import Group, User
from django.core import mail
from django.core.files.base import ContentFile
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from ministries.models import Ministry, MinistryDocument, MinistryMembership

from .models import (
    GROUP_COUNCIL,
    GROUP_PARISHIONER,
    ActionItem,
    AudioRecording,
    CouncilProject,
    GroupMailing,
    Meeting,
    MeetingDocument,
    MembershipRequest,
    ParishProfile,
    Protocol,
    Report,
)

PDF_BYTES = b"%PDF-1.4\n%test\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF\n"
DOCS_API_TOKEN = "test-documents-token"
DOCS_API_TOKEN_SHA = hashlib.sha256(DOCS_API_TOKEN.encode()).hexdigest()
AMANU_TOKEN = "test-amanu-token"


@override_settings(COUNCIL_READINGS_API="")
class CouncilTestCase(TestCase):
    """No test may reach orthocal.info: the readings card is switched off
    unless a test mocks it."""


class PrivateMediaMixin:
    """Keep every private file a test writes in a throwaway folder."""

    def setUp(self):
        super().setUp()
        self._private_tmp = tempfile.mkdtemp(prefix="council-test-")
        self.addCleanup(shutil.rmtree, self._private_tmp, ignore_errors=True)
        patcher = override_settings(PRIVATE_MEDIA_ROOT=self._private_tmp)
        patcher.enable()
        self.addCleanup(patcher.disable)


def make_user(username, *, council=False, parishioner=False, email=None, **extra):
    user = User.objects.create_user(
        username, email=email if email is not None else f"{username}@example.org",
        password="pw", **extra,
    )
    if council or parishioner:
        MembershipRequest.objects.create(
            user=user, status=MembershipRequest.Status.APPROVED, is_council_member=council,
        )
    return user


# ── models ────────────────────────────────────────────────────────────────────

class ModelTests(CouncilTestCase):
    def test_reminders_sent_defaults_to_an_empty_list(self):
        m = Meeting.objects.create(title="Заседание", date=date.today())
        t = ActionItem.objects.create(title="Задача")
        self.assertEqual(m.reminders_sent, [])
        self.assertEqual(t.reminders_sent, [])

    def test_external_id_is_unique_only_when_present(self):
        from django.db import IntegrityError, transaction

        m = Meeting.objects.create(title="Заседание", date=date.today())
        AudioRecording.objects.create(meeting=m)
        AudioRecording.objects.create(meeting=m)  # many browser recordings are fine
        AudioRecording.objects.create(meeting=m, external_id="amanu:1")
        with self.assertRaises(IntegrityError), transaction.atomic():
            AudioRecording.objects.create(meeting=m, external_id="amanu:1")

    def test_duration_and_speakers_for_display(self):
        m = Meeting.objects.create(title="Заседание", date=date.today())
        rec = AudioRecording(meeting=m, duration_seconds=95 * 60,
                             speakers={"me": "Иван", "them A": "Мария", "them B": None})
        self.assertEqual(rec.duration_display, "1 ч 35 мин")
        self.assertEqual(rec.speaker_list, ["Иван", "Мария"])
        self.assertEqual(AudioRecording(meeting=m).duration_display, "")

    def test_parish_profile_is_one_to_one_on_the_user(self):
        user = make_user("pp")
        ParishProfile.objects.create(user=user, mobile_phone="555-0100")
        self.assertEqual(user.parish_profile.phone, "555-0100")


# ── access ────────────────────────────────────────────────────────────────────

class AccessTests(CouncilTestCase):
    def setUp(self):
        self.council = make_user("council", council=True)
        self.parishioner = make_user("parish", parishioner=True)
        self.newcomer = make_user("newcomer")

    def test_council_page_is_for_the_council_only(self):
        url = reverse("council:council_home")
        self.assertEqual(self.client.get(url).status_code, 302)  # to sign-in
        self.client.force_login(self.parishioner)
        self.assertRedirects(self.client.get(url), reverse("ministries:ministry_list"),
                             fetch_redirect_response=False)
        self.client.force_login(self.council)
        self.assertEqual(self.client.get(url).status_code, 200)

    def test_documents_library_needs_approval(self):
        url = reverse("council:council_documents")
        self.client.force_login(self.newcomer)
        self.assertRedirects(self.client.get(url), reverse("council:pending"),
                             fetch_redirect_response=False)
        self.client.force_login(self.parishioner)
        self.assertEqual(self.client.get(url).status_code, 200)

    def test_existing_urls_still_answer(self):
        self.client.force_login(self.council)
        m = Meeting.objects.create(title="Заседание", date=date.today())
        p = Protocol.objects.create(meeting=m, title="Протокол")
        for name, args in [
            ("council:dashboard", []), ("council:meeting_list", []),
            ("council:meeting_new", []), ("council:meeting_detail", [m.pk]),
            ("council:meeting_edit", [m.pk]), ("council:protocol_list", []),
            ("council:protocol_new", []), ("council:protocol_detail", [p.pk]),
            ("council:protocol_edit", [p.pk]), ("council:report_list", []),
            ("council:report_new", []), ("council:task_list", []),
            ("council:task_new", []), ("council:project_list", []),
            ("council:mailing", []), ("council:approvals", []),
        ]:
            with self.subTest(name=name):
                self.assertEqual(self.client.get(reverse(name, args=args)).status_code, 200)

    def test_sections_show_the_council_tab_to_the_council_only(self):
        self.client.force_login(self.parishioner)
        html = self.client.get(reverse("council:dashboard")).content.decode()
        self.assertNotIn(reverse("council:council_home"), html)
        self.assertIn(reverse("council:council_documents"), html)
        self.client.force_login(self.council)
        html = self.client.get(reverse("council:dashboard")).content.decode()
        self.assertIn(reverse("council:council_home"), html)

    def test_council_pages_load_the_council_stylesheet(self):
        self.client.force_login(self.council)
        html = self.client.get(reverse("council:council_home")).content.decode()
        self.assertIn('href="/static/css/council.css"', html)


# ── council page ──────────────────────────────────────────────────────────────

class CouncilHomeTests(CouncilTestCase):
    def setUp(self):
        self.council = make_user("chair", council=True, first_name="Пётр", last_name="Тестов")
        MembershipRequest.objects.filter(user=self.council).update(phone="555-0101")
        self.client.force_login(self.council)
        self.ministry = Ministry.objects.create(name="Хор", slug="choir")

    def test_shows_next_meeting_open_council_tasks_and_roster(self):
        today = timezone.localdate()
        Meeting.objects.create(title="Ближайшее", date=today + timedelta(days=5),
                               agenda="Отчёт казначея")
        ActionItem.objects.create(title="Задача совета")
        ActionItem.objects.create(title="Задача хора", ministry=self.ministry)
        ActionItem.objects.create(title="Сделанная", status=ActionItem.Status.DONE)
        response = self.client.get(reverse("council:council_home"))
        html = response.content.decode()
        self.assertIn("Ближайшее", html)
        self.assertIn("Задача совета", html)
        self.assertNotIn("Задача хора", html)  # ministry tasks live on the ministry page
        self.assertNotIn("Сделанная", html)
        self.assertIn("555-0101", html)
        self.assertIn("tel:5550101", html)
        self.assertEqual([t.title for t in response.context["open_tasks"]], ["Задача совета"])

    def test_phone_falls_back_to_the_parish_profile(self):
        member = make_user("member", council=True)
        ParishProfile.objects.create(user=member, mobile_phone="555-0199")
        self.assertContains(self.client.get(reverse("council:council_home")), "555-0199")

    def test_assigning_a_task_creates_it_and_writes_to_the_assignee(self):
        assignee = make_user("doer", council=True, first_name="Анна")
        response = self.client.post(reverse("council:council_home"), {
            "title": "Позвонить подрядчику", "assignee": assignee.pk,
            "due_date": (timezone.localdate() + timedelta(days=3)).isoformat(),
            "description": "До пятницы",
        })
        self.assertRedirects(response, reverse("council:council_home"),
                             fetch_redirect_response=False)
        task = ActionItem.objects.get(title="Позвонить подрядчику")
        self.assertIsNone(task.ministry)
        self.assertEqual(task.assignee, assignee)
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ["doer@example.org"])
        self.assertIn("Позвонить подрядчику", mail.outbox[0].subject)

    def test_an_invalid_task_form_is_redrawn(self):
        response = self.client.post(reverse("council:council_home"), {"title": ""})
        self.assertEqual(response.status_code, 200)
        self.assertFalse(ActionItem.objects.exists())

    def test_people_without_e_mail_cannot_be_assigned(self):
        nobody = make_user("noemail", email="")
        form = self.client.get(reverse("council:council_home")).context["council_task_form"]
        self.assertNotIn(nobody, form.fields["assignee"].queryset)

    def test_projects_are_added_and_deleted(self):
        response = self.client.post(reverse("council:council_project_add"), {
            "title": "Ремонт крыши", "status": CouncilProject.Status.PLANNED,
        })
        self.assertRedirects(response, reverse("council:council_home"),
                             fetch_redirect_response=False)
        project = CouncilProject.objects.get(title="Ремонт крыши")
        self.assertContains(self.client.get(reverse("council:council_home")), "Ремонт крыши")
        # GET does not delete.
        self.client.get(reverse("council:council_project_delete", args=[project.pk]))
        self.assertTrue(CouncilProject.objects.filter(pk=project.pk).exists())
        self.client.post(reverse("council:council_project_delete", args=[project.pk]))
        self.assertFalse(CouncilProject.objects.filter(pk=project.pk).exists())

    def test_parishioners_cannot_add_projects(self):
        self.client.force_login(make_user("p", parishioner=True))
        self.client.post(reverse("council:council_project_add"), {"title": "X", "status": "idea"})
        self.assertFalse(CouncilProject.objects.exists())


# ── meetings: files, recordings ───────────────────────────────────────────────

class MeetingPageTests(PrivateMediaMixin, CouncilTestCase):
    def setUp(self):
        super().setUp()
        self.council = make_user("sec", council=True)
        self.parishioner = make_user("parish", parishioner=True)
        self.meeting = Meeting.objects.create(title="Заседание", date=timezone.localdate())

    def test_recordings_are_shown_to_the_council_only(self):
        AudioRecording.objects.create(meeting=self.meeting, transcript="текст",
                                      status=AudioRecording.Status.DONE)
        url = reverse("council:meeting_detail", args=[self.meeting.pk])
        self.client.force_login(self.parishioner)
        response = self.client.get(url)
        self.assertIsNone(response.context["recordings"])
        self.assertNotContains(response, "rec-start")
        self.client.force_login(self.council)
        response = self.client.get(url)
        self.assertContains(response, "rec-start")
        self.assertContains(response, reverse("council:recording_transcript",
                                              args=[self.meeting.recordings.get().pk]))

    def test_a_council_member_uploads_and_deletes_a_file(self):
        self.client.force_login(self.council)
        response = self.client.post(
            reverse("council:meeting_document_add", args=[self.meeting.pk]),
            {"title": "Смета", "category": MeetingDocument.Category.FINANCIAL,
             "file": SimpleUploadedFile("smeta.pdf", PDF_BYTES, "application/pdf"),
             "council_only": "on"},
        )
        self.assertRedirects(response, reverse("council:meeting_detail", args=[self.meeting.pk]),
                             fetch_redirect_response=False)
        doc = MeetingDocument.objects.get(title="Смета")
        self.assertEqual(doc.uploaded_by, self.council)
        path = doc.file.path
        self.assertTrue(path.startswith(self._private_tmp))
        self.assertTrue(os.path.exists(path))
        self.client.post(reverse("council:meeting_document_delete", args=[doc.pk]))
        self.assertFalse(MeetingDocument.objects.exists())
        self.assertFalse(os.path.exists(path))

    def test_parishioners_cannot_upload_or_delete(self):
        doc = MeetingDocument.objects.create(
            meeting=self.meeting, title="Файл", file=ContentFile(b"x", name="x.pdf"))
        self.client.force_login(self.parishioner)
        self.client.post(reverse("council:meeting_document_delete", args=[doc.pk]))
        self.assertTrue(MeetingDocument.objects.filter(pk=doc.pk).exists())
        response = self.client.get(reverse("council:meeting_document_add", args=[self.meeting.pk]))
        self.assertEqual(response.status_code, 302)

    def test_an_uploaded_audio_file_is_queued(self):
        self.client.force_login(self.council)
        self.client.post(reverse("council:meeting_audio_add", args=[self.meeting.pk]), {
            "file": SimpleUploadedFile("m.m4a", b"audio", "audio/mp4"),
        })
        rec = AudioRecording.objects.get()
        self.assertEqual(rec.status, AudioRecording.Status.UPLOADED)
        self.assertEqual(rec.uploaded_by, self.council)

    def test_an_in_browser_recording_is_saved_then_drafted(self):
        self.client.force_login(self.council)

        def fake_process(rec):
            return Protocol.objects.create(meeting=rec.meeting, title="Черновик")

        with patch("council.ai_minutes.process_recording", side_effect=fake_process) as run:
            response = self.client.post(
                reverse("council:meeting_record", args=[self.meeting.pk]),
                {"audio": SimpleUploadedFile("recording.webm", b"webm", "audio/webm")},
            )
        run.assert_called_once()
        data = response.json()
        self.assertTrue(data["ok"])
        self.assertEqual(data["protocol_url"],
                         reverse("council:protocol_detail", args=[Protocol.objects.get().pk]))
        self.assertEqual(AudioRecording.objects.count(), 1)

    def test_a_failed_draft_keeps_the_recording_for_a_retry(self):
        self.client.force_login(self.council)
        with patch("council.ai_minutes.process_recording", side_effect=RuntimeError("down")):
            data = self.client.post(
                reverse("council:meeting_record", args=[self.meeting.pk]),
                {"audio": SimpleUploadedFile("recording.webm", b"webm", "audio/webm")},
            ).json()
        self.assertFalse(data["ok"])
        self.assertTrue(data["queued"])
        self.assertEqual(AudioRecording.objects.count(), 1)

    def test_recording_without_audio_is_refused(self):
        self.client.force_login(self.council)
        response = self.client.post(reverse("council:meeting_record", args=[self.meeting.pk]))
        self.assertEqual(response.status_code, 400)

    def test_transcript_and_summary_downloads_are_council_only(self):
        rec = AudioRecording.objects.create(meeting=self.meeting, transcript="Полный текст",
                                            summary="## Итог")
        url = reverse("council:recording_transcript", args=[rec.pk])
        self.client.force_login(self.parishioner)
        self.assertEqual(self.client.get(url).status_code, 302)
        self.client.force_login(self.council)
        response = self.client.get(url)
        self.assertEqual(response.content.decode(), "Полный текст")
        self.assertIn("attachment", response["Content-Disposition"])
        response = self.client.get(reverse("council:recording_summary", args=[rec.pk]))
        self.assertEqual(response.content.decode(), "## Итог")

    def test_missing_transcript_is_404(self):
        rec = AudioRecording.objects.create(meeting=self.meeting)
        self.client.force_login(self.council)
        self.assertEqual(
            self.client.get(reverse("council:recording_transcript", args=[rec.pk])).status_code, 404)
        self.assertEqual(
            self.client.get(reverse("council:recording_summary", args=[rec.pk])).status_code, 404)


# ── transcription ladder and AI minutes ───────────────────────────────────────

class _Response:
    def __init__(self, payload, status=200):
        self._payload = payload
        self.status_code = status
        self.ok = 200 <= status < 300
        self.text = str(payload)

    def json(self):
        return self._payload


class AssemblyAIClientTests(CouncilTestCase):
    """upload → submit → poll, over a session that answers from a script."""

    def _client(self, script):
        from .assemblyai import AssemblyAIClient

        class Session:
            def __init__(self):
                self.calls = []

            def post(self, url, **kwargs):
                self.calls.append(("POST", url, kwargs))
                return script.pop(0)

            def get(self, url, **kwargs):
                self.calls.append(("GET", url, kwargs))
                return script.pop(0)

        session = Session()
        return AssemblyAIClient(api_key="k", session=session, poll_interval=0), session

    def test_a_meeting_goes_up_is_submitted_and_is_waited_for(self):
        client, session = self._client([
            _Response({"upload_url": "https://cdn/audio"}),
            _Response({"id": "job-1"}),
            _Response({"status": "processing"}),
            _Response({"status": "completed", "utterances": [{"speaker": "A", "text": "Hello."}]}),
        ])
        payload = client.transcribe_bytes(b"audio-bytes", sleep=lambda _s: None)
        self.assertEqual(payload["status"], "completed")
        self.assertEqual(session.calls[0][1], "https://api.assemblyai.com/v2/upload")
        # The key travels in a plain `authorization` header, not as a Bearer.
        self.assertEqual(session.calls[0][2]["headers"]["authorization"], "k")
        self.assertEqual(session.calls[1][2]["json"]["audio_url"], "https://cdn/audio")
        # Languages are expected, never pinned.
        self.assertNotIn("language_code", session.calls[1][2]["json"])

    def test_a_rejected_key_says_which_setting_to_check(self):
        from .assemblyai import AssemblyAIError

        client, _ = self._client([_Response({"error": "nope"}, status=401)])
        with self.assertRaises(AssemblyAIError) as caught:
            client.upload(b"x")
        self.assertIn("ASSEMBLYAI_API_KEY", str(caught.exception))

    def test_an_errored_transcript_is_reported_rather_than_polled_for_ever(self):
        from .assemblyai import AssemblyAIError

        client, _ = self._client([_Response({"status": "error", "error": "no spoken audio"})])
        with self.assertRaises(AssemblyAIError) as caught:
            client.poll("job-1", sleep=lambda _s: None)
        self.assertIn("no spoken audio", str(caught.exception))

    def test_speakers_are_kept_apart_in_the_transcript(self):
        from .assemblyai import format_transcript

        text = format_transcript({"utterances": [
            {"speaker": "A", "text": "Начнём."}, {"speaker": "B", "text": "Хорошо."}]})
        self.assertIn("Начнём.", text)
        self.assertIn("Хорошо.", text)
        self.assertNotEqual(text.splitlines()[0], text.splitlines()[-1])


class TranscriptionLadderTests(CouncilTestCase):
    @override_settings(ASSEMBLYAI_API_KEY="a", MODULATE_API_KEY="m", OPENAI_API_KEY="o")
    def test_assemblyai_is_preferred_when_it_is_configured(self):
        from .ai_minutes import transcribe

        with patch("council.assemblyai.transcribe", return_value="text") as engine:
            self.assertEqual(transcribe(None), "text")
        engine.assert_called_once()

    @override_settings(ASSEMBLYAI_API_KEY="a", MODULATE_API_KEY="m", OPENAI_API_KEY="o")
    def test_a_failure_falls_through_to_the_next_engine(self):
        from . import assemblyai, modulate
        from .ai_minutes import transcribe

        with patch("council.assemblyai.transcribe", side_effect=assemblyai.AssemblyAIError("down")), \
                patch("council.modulate.transcribe", side_effect=modulate.ModulateError("down")), \
                patch("council.ai_minutes._transcribe_openai", return_value="whisper") as last, \
                self.assertLogs("council.ai_minutes", "WARNING"):
            self.assertEqual(transcribe(None), "whisper")
        last.assert_called_once()

    @override_settings(ASSEMBLYAI_API_KEY="a", MODULATE_API_KEY="", OPENAI_API_KEY="")
    def test_the_last_engine_configured_raises_rather_than_going_quiet(self):
        from . import assemblyai
        from .ai_minutes import transcribe

        with patch("council.assemblyai.transcribe", side_effect=assemblyai.AssemblyAIError("down")):
            with self.assertRaises(assemblyai.AssemblyAIError):
                transcribe(None)

    @override_settings(ASSEMBLYAI_API_KEY="", MODULATE_API_KEY="", OPENAI_API_KEY="")
    def test_with_nothing_configured_the_error_names_the_settings(self):
        from .ai_minutes import MinutesError, transcribe

        with self.assertRaises(MinutesError) as caught:
            transcribe(None)
        self.assertIn("ASSEMBLYAI_API_KEY", str(caught.exception))

    def test_small_audio_is_sent_whole_and_huge_audio_without_ffmpeg_is_refused(self):
        from .ai_minutes import MAX_AUDIO_BYTES, MinutesError, _prepare_audio

        self.assertEqual(_prepare_audio(b"abc", "a.webm"), [("a.webm", b"abc")])
        with patch("council.ai_minutes._ffmpeg", return_value=None):
            with self.assertRaises(MinutesError):
                _prepare_audio(b"0" * (MAX_AUDIO_BYTES + 1), "a.webm")


class _FakeOpenAI:
    """Stands in for the OpenAI client: records the call, answers JSON."""

    def __init__(self, answer):
        self.calls = []
        outer = self

        class Completions:
            def create(self, **kwargs):
                outer.calls.append(kwargs)
                message = MagicMock()
                message.content = json.dumps(answer)
                choice = MagicMock()
                choice.message = message
                resp = MagicMock()
                resp.choices = [choice]
                return resp

        self.chat = MagicMock()
        self.chat.completions = Completions()


class MinutesDraftTests(PrivateMediaMixin, CouncilTestCase):
    def setUp(self):
        super().setUp()
        self.meeting = Meeting.objects.create(title="Заседание совета", date=date(2026, 10, 11))

    @override_settings(OPENAI_API_KEY="sk-test", COUNCIL_MINUTES_LANGUAGE="ru")
    def test_minutes_are_drafted_in_russian_by_default(self):
        from . import ai_minutes

        fake = _FakeOpenAI({"minutes": "<h3>Отчёт</h3><ul><li>x</li></ul>", "decisions": "<ul><li>y</li></ul>"})
        with patch("council.ai_minutes._client", return_value=fake):
            drafted = ai_minutes.draft_minutes("транскрипт", self.meeting)
        self.assertIn("<h3>", drafted["body"])
        system = fake.calls[0]["messages"][0]["content"]
        self.assertIn("RUSSIAN", system)
        self.assertEqual(fake.calls[0]["response_format"], {"type": "json_object"})

    @override_settings(OPENAI_API_KEY="sk-test", COUNCIL_MINUTES_LANGUAGE="en")
    def test_the_language_follows_the_setting(self):
        from . import ai_minutes

        fake = _FakeOpenAI({"minutes": "", "decisions": ""})
        with patch("council.ai_minutes._client", return_value=fake):
            ai_minutes.draft_minutes("t", self.meeting)
        self.assertIn("ENGLISH", fake.calls[0]["messages"][0]["content"])

    @override_settings(OPENAI_API_KEY="")
    def test_no_key_is_a_clear_error(self):
        from .ai_minutes import MinutesError, draft_minutes

        with self.assertRaises(MinutesError):
            draft_minutes("t", self.meeting)

    def test_a_recording_becomes_an_unpublished_council_only_draft(self):
        from .ai_minutes import DRAFT_TITLE_PREFIX, process_recording

        user = make_user("sec", council=True)
        rec = AudioRecording.objects.create(meeting=self.meeting, uploaded_by=user,
                                            file=ContentFile(b"aud", name="a.webm"))
        with patch("council.ai_minutes.transcribe", return_value="Текст заседания"), \
                patch("council.ai_minutes.draft_minutes",
                      return_value={"body": "<h3>Тема</h3>", "decisions": "<ul><li>Решили</li></ul>"}):
            protocol = process_recording(rec)
        rec.refresh_from_db()
        self.assertEqual(rec.status, AudioRecording.Status.DONE)
        self.assertEqual(rec.transcript, "Текст заседания")
        self.assertEqual(rec.protocol, protocol)
        self.assertTrue(protocol.title.startswith(DRAFT_TITLE_PREFIX))
        self.assertIn("11.10.2026", protocol.title)
        self.assertTrue(protocol.council_only)
        self.assertFalse(protocol.is_published)
        self.assertEqual(protocol.created_by, user)

    def test_a_saved_transcript_is_not_transcribed_again(self):
        from .ai_minutes import process_recording

        rec = AudioRecording.objects.create(meeting=self.meeting, transcript="Уже есть")
        with patch("council.ai_minutes.transcribe") as transcribe, \
                patch("council.ai_minutes.draft_minutes", return_value={"body": "b", "decisions": ""}):
            process_recording(rec)
        transcribe.assert_not_called()

    def test_a_failure_is_recorded_on_the_row(self):
        from .ai_minutes import process_recording

        rec = AudioRecording.objects.create(meeting=self.meeting, transcript="t")
        with patch("council.ai_minutes.draft_minutes", side_effect=RuntimeError("модель недоступна")):
            with self.assertRaises(RuntimeError):
                process_recording(rec)
        rec.refresh_from_db()
        self.assertEqual(rec.status, AudioRecording.Status.FAILED)
        self.assertIn("модель недоступна", rec.error)


class ProtocolDisplayTests(CouncilTestCase):
    def setUp(self):
        self.council = make_user("c", council=True)
        self.parishioner = make_user("p", parishioner=True)
        self.meeting = Meeting.objects.create(title="Заседание", date=date(2026, 10, 11))

    def test_drafted_html_is_kept_but_sanitized(self):
        from .templatetags.council_tags import protocol_html

        html = protocol_html('<h3 onclick="x()">Тема</h3><script>alert(1)</script><ul><li>п</li></ul>')
        self.assertIn("<h3>Тема</h3>", html)
        self.assertNotIn("<script>", html)
        self.assertNotIn("onclick", html)

    def test_plain_text_keeps_its_line_breaks_and_is_escaped(self):
        from .templatetags.council_tags import protocol_html

        html = protocol_html("Первое\n\nВторое: 2 < 3 & <скрипт>")
        self.assertIn("<p>Первое</p>", html)
        self.assertIn("2 &lt; 3 &amp; &lt;скрипт&gt;", html)

    def test_protocol_text_download_respects_visibility(self):
        shared = Protocol.objects.create(meeting=self.meeting, title="Открытый",
                                         body="<h3>Отчёт</h3><ul><li>Пункт</li></ul>",
                                         decisions="Решили", council_only=False)
        closed = Protocol.objects.create(meeting=self.meeting, title="Закрытый", body="x")
        self.client.force_login(self.parishioner)
        response = self.client.get(reverse("council:protocol_text", args=[shared.pk]))
        text = response.content.decode()
        self.assertIn("Открытый", text)
        self.assertIn("• Пункт", text)
        self.assertIn("РЕШЕНИЯ", text)
        self.assertIn("11.10.2026", text)
        self.assertIn("protocol-2026-10-11.txt", response["Content-Disposition"])
        self.assertEqual(
            self.client.get(reverse("council:protocol_text", args=[closed.pk])).status_code, 404)

    def test_the_export_is_headed_with_the_parish_name_from_settings(self):
        from core.models import SiteSettings

        from .exports import protocol_to_text

        site = SiteSettings.get_solo()
        site.parish_name = "Тестовый приход"
        site.save()
        p = Protocol.objects.create(meeting=self.meeting, title="П", body="Текст")
        self.assertTrue(protocol_to_text(p).startswith("Тестовый приход — Приходской совет"))

    def test_the_protocol_page_links_the_draft_to_its_recording(self):
        p = Protocol.objects.create(meeting=self.meeting, title="Черновик", body="<h3>A</h3>")
        AudioRecording.objects.create(meeting=self.meeting, protocol=p, transcript="t")
        self.client.force_login(self.council)
        response = self.client.get(reverse("council:protocol_detail", args=[p.pk]))
        self.assertContains(response, "cn-minutes")
        self.assertContains(response, reverse("council:protocol_text", args=[p.pk]))
        self.assertContains(response, reverse("council:protocol_edit", args=[p.pk]))
        self.assertContains(response, "Полная расшифровка")


# ── amanu: meetings recorded on a Mac ─────────────────────────────────────────

AMANU_META = """{
  "started": "2026-09-15T23:04:11Z",
  "ended": "2026-09-16T00:41:02Z",
  "duration_seconds": 5811,
  "title": "Council",
  "calendar": {"title": "Council", "attendees": ["Speaker One", "Speaker Two"]}
}"""

AMANU_TRANSCRIPT = """{
  "engine": "assemblyai",
  "segments": [
    {"speaker": "me", "start_ms": 0, "end_ms": 4200, "text": "Начнём с отчёта."},
    {"speaker": "them A", "start_ms": 4200, "end_ms": 9000, "text": "Ремонт крыши обошёлся в четыре тысячи."},
    {"speaker": "them B", "start_ms": 65000, "end_ms": 70000, "text": "Я позвоню подрядчику в понедельник."}
  ]
}"""

AMANU_SPEAKERS = """{
  "speakers": {
    "me": {"name": "Speaker One", "source": "config"},
    "them A": {"name": "Speaker Two", "source": "model"},
    "them B": {"name": null, "source": "model"}
  }
}"""

AMANU_SUMMARY = """## О чём
Совет обсудил ремонт крыши.

## Решения
- **Одобрить** ремонт.
"""


def amanu_parts(**overrides):
    parts = {"meta": AMANU_META, "transcript_json": AMANU_TRANSCRIPT,
             "speakers": AMANU_SPEAKERS, "summary": AMANU_SUMMARY}
    parts.update(overrides)
    return {k: v for k, v in parts.items() if v is not None}


class AmanuParseTests(CouncilTestCase):
    def test_a_session_is_read_into_the_fields_the_site_stores(self):
        from . import amanu

        session = amanu.parse_session(amanu_parts())
        self.assertEqual(session["duration_seconds"], 5811)
        self.assertTrue(timezone.is_aware(session["started"]))
        self.assertIn("Speaker Two: Ремонт крыши", session["transcript"])
        # A label nobody could name keeps printing as itself.
        self.assertIn("them B: Я позвоню", session["transcript"])
        self.assertIn("[1:05]", session["transcript"])

    def test_a_session_with_no_transcript_is_refused(self):
        from . import amanu

        with self.assertRaises(amanu.AmanuError):
            amanu.parse_session(amanu_parts(transcript_json=None))

    def test_broken_json_is_refused(self):
        from . import amanu

        with self.assertRaises(amanu.AmanuError):
            amanu.parse_session(amanu_parts(meta="{not json"))


class AmanuImportTests(CouncilTestCase):
    def _session(self):
        from . import amanu

        return amanu.parse_session(amanu_parts())

    @override_settings(OPENAI_API_KEY="sk-test")
    def test_import_lands_on_the_planned_meeting_of_that_day_and_marks_it_held(self):
        from . import amanu

        session = self._session()
        day = timezone.localtime(session["started"]).date()
        planned = Meeting.objects.create(title="Заседание", date=day)
        with patch("council.ai_minutes.draft_minutes",
                   return_value={"body": "<h3>Крыша</h3>", "decisions": "<ul><li>Да</li></ul>"}):
            recording, created = amanu.import_session(session)
        self.assertTrue(created)
        planned.refresh_from_db()
        self.assertEqual(recording.meeting, planned)
        self.assertEqual(planned.status, Meeting.Status.HELD)
        self.assertEqual(recording.source, AudioRecording.Source.AMANU)
        self.assertEqual(recording.status, AudioRecording.Status.DONE)
        self.assertTrue(recording.protocol.title.startswith("ЧЕРНОВИК протокола — "))
        self.assertFalse(recording.protocol.is_published)
        self.assertTrue(recording.protocol.council_only)
        self.assertEqual(recording.summary, AMANU_SUMMARY.strip())

    @override_settings(OPENAI_API_KEY="sk-test")
    def test_a_second_import_of_the_same_session_changes_nothing(self):
        from . import amanu

        with patch("council.ai_minutes.draft_minutes", return_value={"body": "b", "decisions": ""}):
            first, created = amanu.import_session(self._session())
            second, created_again = amanu.import_session(self._session())
        self.assertTrue(created)
        self.assertFalse(created_again)
        self.assertEqual(first.pk, second.pk)
        self.assertEqual(Protocol.objects.count(), 1)

    def test_a_meeting_is_created_when_none_is_planned(self):
        from . import amanu

        with patch("council.ai_minutes.draft_minutes", return_value={"body": "b", "decisions": ""}):
            recording, _ = amanu.import_session(self._session())
        self.assertEqual(recording.meeting.status, Meeting.Status.HELD)
        self.assertEqual(Meeting.objects.count(), 1)

    @override_settings(OPENAI_API_KEY="")
    def test_without_a_drafting_model_the_summary_stands_in_and_says_so(self):
        from . import amanu

        recording, _ = amanu.import_session(self._session())
        self.assertTrue(recording.protocol.title.startswith("Сводка amanu — "))
        self.assertIn("ремонт крыши", recording.protocol.body)
        self.assertIn("redraft_minutes", recording.error)

    @override_settings(OPENAI_API_KEY="sk-test")
    def test_redraft_minutes_replaces_the_summary_and_its_title(self):
        from . import amanu

        with override_settings(OPENAI_API_KEY=""):
            recording, _ = amanu.import_session(self._session())
        with patch("council.management.commands.redraft_minutes.draft_minutes",
                   return_value={"body": "<h3>Протокол</h3>", "decisions": ""}):
            call_command("redraft_minutes", recording.pk, stdout=io.StringIO())
        recording.refresh_from_db()
        recording.protocol.refresh_from_db()
        self.assertTrue(recording.protocol.title.startswith("ЧЕРНОВИК протокола — "))
        self.assertEqual(recording.protocol.body, "<h3>Протокол</h3>")
        self.assertEqual(recording.error, "")


@override_settings(AMANU_INGEST_TOKEN=AMANU_TOKEN, OPENAI_API_KEY="")
class AmanuIngestEndpointTests(PrivateMediaMixin, CouncilTestCase):
    url = "/council/amanu/ingest/"

    def _post(self, token=AMANU_TOKEN, **overrides):
        files = {
            field: SimpleUploadedFile(f"{field}.txt", value.encode("utf-8"))
            for field, value in amanu_parts(**overrides).items()
        }
        headers = {"HTTP_X_AMANU_TOKEN": token} if token is not None else {}
        return self.client.post(self.url, files, **headers)

    def test_the_url_is_the_one_the_hook_posts_to(self):
        self.assertEqual(reverse("council_api:amanu_ingest"), self.url)

    def test_a_session_is_imported_without_a_login_or_csrf(self):
        self.client = self.client_class(enforce_csrf_checks=True)
        response = self._post()
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertTrue(data["ok"])
        self.assertTrue(data["created"])
        self.assertIn("/council/protocols/", data["protocol_url"])

    def test_posting_twice_is_harmless(self):
        self._post()
        data = self._post().json()
        self.assertFalse(data["created"])
        self.assertEqual(AudioRecording.objects.count(), 1)

    def test_a_bad_or_missing_token_is_refused(self):
        self.assertEqual(self._post(token="wrong").status_code, 403)
        self.assertEqual(self._post(token=None).status_code, 403)
        self.assertFalse(AudioRecording.objects.exists())

    @override_settings(AMANU_INGEST_TOKEN="")
    def test_with_no_token_configured_the_endpoint_is_off(self):
        self.assertEqual(self._post().status_code, 503)

    def test_get_is_not_allowed(self):
        self.assertEqual(self.client.get(self.url).status_code, 405)

    def test_nothing_posted_is_a_400(self):
        response = self.client.post(self.url, {}, HTTP_X_AMANU_TOKEN=AMANU_TOKEN)
        self.assertEqual(response.status_code, 400)

    def test_an_unreadable_session_is_a_400_with_a_reason(self):
        response = self._post(transcript_json=None)
        self.assertEqual(response.status_code, 400)
        self.assertFalse(response.json()["ok"])

    def test_audio_is_kept_on_the_meeting_when_sent(self):
        files = {f: SimpleUploadedFile(f, v.encode()) for f, v in amanu_parts().items()}
        files["audio"] = SimpleUploadedFile("audio.m4a", b"m4a-bytes", "audio/mp4")
        self.client.post(self.url, files, HTTP_X_AMANU_TOKEN=AMANU_TOKEN)
        doc = MeetingDocument.objects.get()
        self.assertEqual(doc.category, MeetingDocument.Category.AUDIO)
        self.assertTrue(doc.council_only)


class ImportAmanuCommandTests(CouncilTestCase):
    def test_a_folder_on_disk_is_imported(self):
        folder = tempfile.mkdtemp(prefix="amanu-session-")
        self.addCleanup(shutil.rmtree, folder, ignore_errors=True)
        for name, text in {"meta.json": AMANU_META, "transcript.json": AMANU_TRANSCRIPT,
                           "speakers.json": AMANU_SPEAKERS, "summary.md": AMANU_SUMMARY}.items():
            Path(folder, name).write_text(text, encoding="utf-8")
        out = io.StringIO()
        call_command("import_amanu", folder, "--dry-run", stdout=out)
        self.assertFalse(AudioRecording.objects.exists())
        with override_settings(OPENAI_API_KEY=""):
            call_command("import_amanu", folder, stdout=out)
        self.assertEqual(AudioRecording.objects.count(), 1)


class AmanuHookScriptTests(CouncilTestCase):
    """The hook that runs on the Mac ships with the site, so the two halves
    cannot drift apart."""

    path = Path(settings.BASE_DIR) / "scripts" / "amanu-upload.sh"

    def test_the_script_is_in_the_repository_and_executable(self):
        self.assertTrue(self.path.is_file())
        self.assertTrue(os.access(self.path, os.X_OK))

    def test_it_posts_to_this_site_and_the_endpoint_it_serves(self):
        body = self.path.read_text()
        self.assertIn("https://annon.citrustack.com", body)
        self.assertIn(reverse("council_api:amanu_ingest"), body)
        self.assertIn("X-Amanu-Token", body)

    def test_it_sends_every_part_the_site_reads(self):
        from . import amanu

        body = self.path.read_text()
        for field in amanu.PART_FIELDS:
            self.assertIn(f"{field}:", body)

    def test_the_audio_stays_on_the_mac_unless_it_is_asked_for(self):
        self.assertIn("AMANU_SEND_AUDIO:-0", self.path.read_text())
