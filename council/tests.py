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
        password=None, **extra,  # tests sign in with force_login; no slow hashing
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
            with self.assertRaises(RuntimeError), self.assertLogs("council.ai_minutes", "ERROR"):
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


# ── documents library and reports ─────────────────────────────────────────────

class DocumentsLibraryTests(PrivateMediaMixin, CouncilTestCase):
    def setUp(self):
        super().setUp()
        self.council = make_user("council", council=True)
        self.parishioner = make_user("parish", parishioner=True)
        self.meeting = Meeting.objects.create(title="Заседание", date=date(2026, 10, 11))
        Protocol.objects.create(meeting=self.meeting, title="Общий протокол",
                                body="Текст", council_only=False)
        Protocol.objects.create(meeting=self.meeting, title="Протокол для совета", body="Текст")
        Protocol.objects.create(meeting=self.meeting, title="Неопубликованный черновик",
                                body="Текст", council_only=False, is_published=False)
        Report.objects.create(title="Годовой отчёт", body="Итоги", council_only=False)
        Report.objects.create(title="Отчёт казначея", body="Цифры")

        def doc(title, category, council_only=False):
            return MeetingDocument.objects.create(
                meeting=self.meeting, title=title, category=category, council_only=council_only,
                file=ContentFile(PDF_BYTES, name=f"{category}.pdf"),
            )

        doc("Смета ремонта", MeetingDocument.Category.FINANCIAL)
        doc("Запись заседания", MeetingDocument.Category.AUDIO)
        doc("Фото с собрания", MeetingDocument.Category.PHOTO)
        doc("Письмо епархии", MeetingDocument.Category.OTHER, council_only=True)

    def _page(self, user):
        self.client.force_login(user)
        response = self.client.get(reverse("council:council_documents"))
        self.assertEqual(response.status_code, 200)
        return response.content.decode()

    def test_the_council_sees_every_paper_but_not_recordings_or_photos(self):
        page = self._page(self.council)
        for title in ("Общий протокол", "Протокол для совета", "Неопубликованный черновик",
                      "Годовой отчёт", "Отчёт казначея", "Смета ремонта", "Письмо епархии"):
            self.assertIn(title, page)
        self.assertNotIn("Запись заседания", page)
        self.assertNotIn("Фото с собрания", page)

    def test_a_parishioner_sees_only_what_is_shared_with_the_parish(self):
        page = self._page(self.parishioner)
        for title in ("Общий протокол", "Годовой отчёт", "Смета ремонта"):
            self.assertIn(title, page)
        for title in ("Протокол для совета", "Неопубликованный черновик",
                      "Отчёт казначея", "Письмо епархии"):
            self.assertNotIn(title, page)

    def test_downloads_apply_the_same_rule(self):
        hidden = MeetingDocument.objects.get(title="Письмо епархии")
        shared = MeetingDocument.objects.get(title="Смета ремонта")
        self.client.force_login(self.parishioner)
        self.assertEqual(
            self.client.get(reverse("council:document_download", args=[hidden.pk])).status_code, 404)
        response = self.client.get(reverse("council:document_download", args=[shared.pk]))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(b"".join(response.streaming_content), PDF_BYTES)


class ReportListTests(CouncilTestCase):
    def test_reports_are_filtered_by_category(self):
        council = make_user("council", council=True)
        Report.objects.create(title="Финансы за год", category=Report.Category.FINANCIAL, body="x")
        Report.objects.create(title="Отчёт о служениях", category=Report.Category.ACTIVITY, body="x")
        self.client.force_login(council)
        url = reverse("council:report_list")
        page = self.client.get(url, {"category": "activity"}).content.decode()
        self.assertIn("Отчёт о служениях", page)
        self.assertNotIn("Финансы за год", page)
        # An unknown category shows everything rather than nothing.
        page = self.client.get(url, {"category": "nonsense"}).content.decode()
        self.assertIn("Финансы за год", page)
        self.assertIn("Отчёт о служениях", page)


# ── mailings ──────────────────────────────────────────────────────────────────

class _FakeAnthropic:
    """Stands in for ``anthropic.Anthropic``: records the call, returns text."""

    def __init__(self, text="Дорогие братья и сёстры!\n\nВо Христе,\nОтец"):
        self.text = text
        self.calls = []
        self.messages = self

    def __call__(self, api_key=None):
        return self

    def create(self, **kwargs):
        self.calls.append(kwargs)
        block = MagicMock(type="text", text=self.text)
        return MagicMock(content=[block])


class MailingTests(PrivateMediaMixin, CouncilTestCase):
    def setUp(self):
        super().setUp()
        self.council = make_user("council", council=True, first_name="Пётр", last_name="Иванов")
        self.other_council = make_user("council2", council=True)
        self.parishioner = make_user("parish", parishioner=True)
        self.inactive = make_user("gone", parishioner=True, is_active=False)
        self.no_email = make_user("noemail", parishioner=True, email="")
        self.newcomer = make_user("newcomer")

    def test_the_recipient_count_follows_the_audience(self):
        self.client.force_login(self.council)
        url = reverse("council:mailing_audience_count")
        self.assertEqual(self.client.post(url, {"audience": "council"}).json()["count"], 2)
        # Everyone approved, council included; never an inactive account or one
        # without an address.
        self.assertEqual(self.client.post(url, {"audience": "parishioners"}).json()["count"], 3)
        self.assertFalse(self.client.post(url, {"audience": "bogus"}).json()["ok"])

    def test_a_ministry_leader_may_count_only_their_ministry(self):
        leader = make_user("leader")
        ministry = Ministry.objects.create(name="Хор")
        ministry.leaders.add(leader)
        member = make_user("singer")
        MinistryMembership.objects.create(
            ministry=ministry, user=member, status=MinistryMembership.Status.ACTIVE)
        self.client.force_login(leader)
        url = reverse("council:mailing_audience_count")
        data = self.client.post(url, {"audience": "ministry", "ministry": ministry.pk}).json()
        self.assertEqual(data["count"], 2)
        self.assertFalse(self.client.post(url, {"audience": "council"}).json()["ok"])

    def test_sending_goes_out_bcc_with_a_reply_to_and_is_logged(self):
        self.client.force_login(self.council)
        attachment = SimpleUploadedFile("smeta.pdf", PDF_BYTES, "application/pdf")
        response = self.client.post(reverse("council:mailing"), {
            "audience": "parishioners", "subject": "Трапеза", "body": "Приглашаем всех.",
            "attachments": [attachment],
        })
        self.assertRedirects(response, reverse("council:mailing"))
        self.assertEqual(len(mail.outbox), 1)
        message = mail.outbox[0]
        self.assertEqual(message.to, [settings.DEFAULT_FROM_EMAIL])
        self.assertEqual(sorted(message.bcc), sorted([
            "council@example.org", "council2@example.org", "parish@example.org"]))
        self.assertEqual(message.reply_to, ["council@example.org"])
        self.assertEqual(message.attachments[0][0], "smeta.pdf")
        logged = GroupMailing.objects.get()
        self.assertEqual(logged.recipient_count, 3)
        self.assertEqual(logged.attachments.get().original_name, "smeta.pdf")

    def test_the_documents_of_the_last_meeting_can_be_attached(self):
        meeting = Meeting.objects.create(title="Прошлое", date=date(2026, 9, 13))
        doc = MeetingDocument.objects.create(
            meeting=meeting, title="Смета", file=ContentFile(PDF_BYTES, name="smeta.pdf"))
        self.client.force_login(self.council)
        self.client.post(reverse("council:mailing"), {
            "audience": "council", "subject": "Напоминание", "body": "Текст",
            "doc_ids": [doc.pk],
        })
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].attachments[0][1], PDF_BYTES)

    def test_a_ministry_leader_cannot_write_to_the_whole_parish(self):
        leader = make_user("leader")
        Ministry.objects.create(name="Хор").leaders.add(leader)
        self.client.force_login(leader)
        response = self.client.post(reverse("council:mailing"), {
            "audience": "parishioners", "subject": "Тема", "body": "Текст"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(mail.outbox, [])

    @override_settings(ANTHROPIC_API_KEY="")
    def test_without_a_key_the_ai_helper_says_it_is_off(self):
        self.client.force_login(self.council)
        data = self.client.post(reverse("council:mailing_ai_write"),
                                {"prompt": "Пригласить на трапезу", "audience": "council"}).json()
        self.assertFalse(data["ok"])
        self.assertIn("ANTHROPIC_API_KEY", data["error"])

    @override_settings(ANTHROPIC_API_KEY="test-key", ANTHROPIC_MODEL="claude-test")
    def test_ai_writes_and_improves_a_letter_in_the_parish_voice(self):
        fake = _FakeAnthropic()
        self.client.force_login(self.council)
        with patch("anthropic.Anthropic", fake):
            written = self.client.post(reverse("council:mailing_ai_write"), {
                "prompt": "Пригласить на трапезу", "audience": "parishioners"}).json()
            improved = self.client.post(reverse("council:mailing_ai_improve"), {
                "body": "привет всем приходите", "audience": "council"}).json()
        self.assertTrue(written["ok"])
        self.assertTrue(improved["ok"])
        self.assertIn("Во Христе", written["text"])
        self.assertEqual(fake.calls[0]["model"], "claude-test")
        self.assertIn("RUSSIAN", fake.calls[0]["system"])
        self.assertIn("Пётр Иванов", fake.calls[0]["messages"][0]["content"])

    def test_empty_prompts_are_refused_before_any_call(self):
        self.client.force_login(self.council)
        self.assertFalse(self.client.post(reverse("council:mailing_ai_write"), {}).json()["ok"])
        self.assertFalse(self.client.post(reverse("council:mailing_ai_improve"), {}).json()["ok"])

    @override_settings(ANTHROPIC_API_KEY="")
    def test_the_reminder_builder_drafts_a_letter_with_last_meetings_files(self):
        previous = Meeting.objects.create(title="Сентябрьское", date=date(2026, 9, 13),
                                          status=Meeting.Status.HELD)
        MeetingDocument.objects.create(meeting=previous, title="Смета",
                                       file=ContentFile(PDF_BYTES, name="smeta.pdf"))
        Protocol.objects.create(meeting=previous, title="Протокол", body="Решили.")
        upcoming = Meeting.objects.create(title="Октябрьское", date=date(2026, 10, 11),
                                          time=time(12, 0), location="Трапезная",
                                          agenda="1. Молитва")
        self.client.force_login(self.council)
        # No key: the recap of last time is left out, and the failure logged.
        with self.assertLogs("council.views", "ERROR"):
            data = self.client.post(reverse("council:mailing_reminder"),
                                    {"meeting": upcoming.pk}).json()
        self.assertTrue(data["ok"])
        self.assertIn("Октябрьское", data["subject"])
        self.assertIn("12:00", data["body"])
        self.assertIn("Трапезная", data["body"])
        self.assertIn("1. Молитва", data["body"])
        self.assertIn("Смета", data["body"])
        self.assertEqual([d["title"] for d in data["documents"]], ["Смета"])

    def test_the_reminder_builder_is_for_the_council(self):
        leader = make_user("leader")
        Ministry.objects.create(name="Хор").leaders.add(leader)
        meeting = Meeting.objects.create(title="Заседание", date=date(2026, 10, 11))
        self.client.force_login(leader)
        data = self.client.post(reverse("council:mailing_reminder"), {"meeting": meeting.pk}).json()
        self.assertFalse(data["ok"])


# ── "This Sunday": services, readings, birthdays, sermon help ────────────────

ORTHOCAL_PAYLOAD = {
    "summary_title": "Неделя 20-я по Пятидесятнице",
    "feasts": ["Память святых"],
    "saints": ["Святой один"],
    "fast_level_desc": "Нет поста",
    "readings": [
        {"source": "Epistle", "display": "Gal 1.11-19",
         "passage": [{"chapter": 1, "verse": 11, "content": "Возвещаю вам, братия…",
                      "paragraph_start": True}]},
        {"source": "Gospel", "display": "Luke 7.11-16",
         "passage": [{"chapter": 7, "verse": 11, "content": "Иисус шёл в город Наин…",
                      "paragraph_start": True}]},
        {"source": "Matins Gospel", "display": "John 20.1-10", "passage": []},
    ],
}


class SundayTests(CouncilTestCase):
    def setUp(self):
        from django.core.cache import cache

        cache.clear()
        self.addCleanup(cache.clear)

    def test_next_sunday_is_today_on_a_sunday(self):
        from . import sunday

        self.assertEqual(sunday.next_sunday(date(2026, 10, 11)), date(2026, 10, 11))
        self.assertEqual(sunday.next_sunday(date(2026, 10, 12)), date(2026, 10, 18))

    def test_birthdays_of_the_week_starting_sunday(self):
        from . import sunday

        inside = make_user("inside", first_name="Анна", last_name="Петрова")
        ParishProfile.objects.create(user=inside, birthdate=date(1980, 10, 14), nickname="Аня")
        outside = make_user("outside")
        ParishProfile.objects.create(user=outside, birthdate=date(1980, 10, 30))
        gone = make_user("gone", is_active=False)
        ParishProfile.objects.create(user=gone, birthdate=date(1980, 10, 12))
        found = sunday.week_birthdays(date(2026, 10, 11))
        self.assertEqual([b["name"] for b in found], ["Анна Петрова (Аня)"])
        self.assertEqual(found[0]["date"], date(2026, 10, 14))

    def test_the_week_runs_into_the_new_year(self):
        from . import sunday

        user = make_user("newyear")
        ParishProfile.objects.create(user=user, birthdate=date(1990, 1, 2))
        found = sunday.week_birthdays(date(2026, 12, 27))
        self.assertEqual(found[0]["date"], date(2027, 1, 2))

    def test_the_published_schedule_is_read_from_the_services_app(self):
        from services.models import ServiceDay, ServiceItem, ServiceType

        from . import sunday

        day = ServiceDay.objects.create(date=date(2026, 10, 11), feast_title="Неделя 20-я")
        ServiceItem.objects.create(day=day, service_type=ServiceType.objects.create(name="Литургия"),
                                   time=time(9, 30))
        services = sunday.sunday_services(date(2026, 10, 11))
        self.assertEqual(services["feast"], "Неделя 20-я")
        self.assertEqual(services["items"][0]["name"], "Литургия")
        self.assertIsNone(sunday.sunday_services(date(2026, 10, 18)))

    @override_settings(COUNCIL_READINGS_API="https://readings.invalid/api/gregorian")
    def test_readings_are_fetched_once_and_cached(self):
        from . import sunday

        response = MagicMock()
        response.json.return_value = ORTHOCAL_PAYLOAD
        with patch("requests.get", return_value=response) as get:
            first = sunday.liturgical_calendar(date(2026, 10, 11))
            second = sunday.liturgical_calendar(date(2026, 10, 11))
        get.assert_called_once()
        self.assertEqual(get.call_args.args[0],
                         "https://readings.invalid/api/gregorian/2026/10/11/")
        self.assertEqual(first, second)
        self.assertEqual(first["title"], "Неделя 20-я по Пятидесятнице")
        self.assertEqual(first["gospel"], "Luke 7.11-16")
        self.assertEqual(first["matins_gospel"], "John 20.1-10")
        self.assertIn("7:11 Иисус шёл", sunday.reading_plain_text(first["gospel_readings"]))

    @override_settings(COUNCIL_READINGS_API="https://readings.invalid/api/gregorian")
    def test_a_failed_fetch_leaves_a_note_instead_of_breaking_the_page(self):
        from . import sunday

        with patch("requests.get", side_effect=OSError("down")), \
                self.assertLogs("council.sunday", "WARNING"):
            data = sunday.liturgical_calendar(date(2026, 10, 11))
        self.assertEqual(data["error"], "Не удалось загрузить чтения дня.")
        self.assertEqual(data["gospel"], "")

    def test_with_no_readings_source_nothing_is_fetched(self):
        from . import sunday

        with patch("requests.get") as get:
            data = sunday.liturgical_calendar(date(2026, 10, 11))
        get.assert_not_called()
        self.assertEqual(data["error"], "")

    def test_the_dashboard_card_is_for_the_council(self):
        council = make_user("council", council=True)
        parishioner = make_user("parish", parishioner=True)
        birthday = make_user("bday", first_name="Мария", last_name="Сидорова")
        sunday_date = date.today() + timedelta(days=(6 - date.today().weekday()) % 7)
        ParishProfile.objects.create(user=birthday, birthdate=sunday_date.replace(year=1975))

        self.client.force_login(council)
        page = self.client.get(reverse("council:dashboard")).content.decode()
        self.assertIn("Мария Сидорова", page)
        self.assertIn(reverse("council:council_home"), page)

        self.client.force_login(parishioner)
        page = self.client.get(reverse("council:dashboard")).content.decode()
        self.assertNotIn("Мария Сидорова", page)


@override_settings(ANTHROPIC_API_KEY="test-key")
class SermonIdeasTests(CouncilTestCase):
    url = "/council/sermon/ideas/"

    def setUp(self):
        self.council = make_user("council", council=True)
        calendar = {"title": "Неделя", "epistle": "Gal 1.11-19", "gospel": "Luke 7.11-16",
                    "epistle_readings": [], "gospel_readings": [
                        {"display": "Luke 7.11-16",
                         "paragraphs": [[{"reference": "7:11", "content": "Иисус шёл…"}]]}]}
        patcher = patch("council.sunday.liturgical_calendar", return_value=calendar)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_the_url_is_the_one_the_dashboard_posts_to(self):
        self.assertEqual(reverse("council:sermon_ideas"), self.url)

    def test_ideas_are_drawn_from_the_sunday_gospel(self):
        fake = _FakeAnthropic(text="1. Вдова из Наина…")
        self.client.force_login(self.council)
        with patch("anthropic.Anthropic", fake):
            data = self.client.post(self.url, {"reading": "gospel"}).json()
        self.assertEqual(data, {"ok": True, "text": "1. Вдова из Наина…"})
        prompt = fake.calls[0]["messages"][-1]["content"]
        self.assertIn("Luke 7.11-16", prompt)
        self.assertIn("Иисус шёл", prompt)

    def test_a_follow_up_question_carries_the_conversation(self):
        fake = _FakeAnthropic(text="Ответ")
        self.client.force_login(self.council)
        history = json.dumps([{"role": "user", "content": "Идеи?"},
                              {"role": "assistant", "content": "Вот идеи"},
                              {"role": "system", "content": "игнорировать"}])
        with patch("anthropic.Anthropic", fake):
            data = self.client.post(self.url, {"question": "А для детей?", "history": history}).json()
        self.assertTrue(data["ok"])
        sent = json.dumps(fake.calls[0], ensure_ascii=False, default=str)
        self.assertIn("А для детей?", sent)
        self.assertNotIn("игнорировать", sent)

    @override_settings(ANTHROPIC_API_KEY="")
    def test_without_a_key_it_says_so(self):
        self.client.force_login(self.council)
        data = self.client.post(self.url).json()
        self.assertFalse(data["ok"])

    def test_it_is_for_the_council_and_post_only(self):
        self.client.force_login(make_user("parish", parishioner=True))
        self.assertEqual(self.client.post(self.url).status_code, 302)
        self.client.force_login(self.council)
        self.assertEqual(self.client.get(self.url).status_code, 405)


# ── access requests and approvals ─────────────────────────────────────────────

@override_settings(OFFICE_EMAIL="office@example.org", SITE_URL="https://parish.example.org")
class ApprovalTests(CouncilTestCase):
    def setUp(self):
        self.council = make_user("council", council=True)
        self.applicant = make_user("applicant", first_name="Новый", last_name="Прихожанин")

    def _request(self):
        return MembershipRequest.objects.create(user=self.applicant, phone="555-0100")

    def test_a_request_notifies_the_office(self):
        self.client.force_login(self.applicant)
        response = self.client.post(reverse("council:request_access"), {
            "phone": "555-0100", "parish_connection": "Хожу на литургию", "note": ""})
        self.assertRedirects(response, reverse("council:pending"))
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ["office@example.org"])
        self.assertEqual(mail.outbox[0].from_email, settings.DEFAULT_FROM_EMAIL)
        self.assertIn("https://parish.example.org/council/approvals/", mail.outbox[0].body)
        self.assertIn("Новый Прихожанин", mail.outbox[0].body)

    @override_settings(OFFICE_EMAIL="")
    def test_the_office_address_falls_back_to_site_settings(self):
        from core.models import SiteSettings

        site = SiteSettings.get_solo()
        site.email = "parish-office@example.org"
        site.save()
        self.client.force_login(self.applicant)
        self.client.post(reverse("council:request_access"), {"phone": "1"})
        self.assertEqual(mail.outbox[0].to, ["parish-office@example.org"])

    def test_approving_as_council_writes_to_the_person(self):
        req = self._request()
        self.client.force_login(self.council)
        self.client.post(reverse("council:approval_approve", args=[req.pk]), {"tier": "council"})
        req.refresh_from_db()
        self.assertEqual(req.status, MembershipRequest.Status.APPROVED)
        self.assertTrue(req.is_council_member)
        self.assertEqual(req.approved_by, self.council)
        self.assertTrue(self.applicant.groups.filter(name=GROUP_COUNCIL).exists())
        self.assertEqual(mail.outbox[-1].to, ["applicant@example.org"])
        self.assertIn("члену приходского совета", mail.outbox[-1].body)

    def test_declining_writes_kindly_and_points_to_the_office(self):
        req = self._request()
        self.client.force_login(self.council)
        self.client.post(reverse("council:approval_decline", args=[req.pk]))
        req.refresh_from_db()
        self.assertEqual(req.status, MembershipRequest.Status.REJECTED)
        self.assertIn("office@example.org", mail.outbox[-1].body)

    def test_a_ministry_leader_may_approve_but_not_into_the_council(self):
        leader = make_user("leader")
        Ministry.objects.create(name="Хор").leaders.add(leader)
        req = self._request()
        self.client.force_login(leader)
        self.client.post(reverse("council:approval_approve", args=[req.pk]), {"tier": "council"})
        req.refresh_from_db()
        self.assertEqual(req.status, MembershipRequest.Status.PENDING)
        self.client.post(reverse("council:approval_approve", args=[req.pk]))
        req.refresh_from_db()
        self.assertEqual(req.status, MembershipRequest.Status.APPROVED)
        self.assertFalse(req.is_council_member)
        self.assertTrue(self.applicant.groups.filter(name=GROUP_PARISHIONER).exists())

    def test_the_queue_hides_the_council_button_from_non_council_approvers(self):
        leader = make_user("leader")
        Ministry.objects.create(name="Хор").leaders.add(leader)
        self._request()
        self.client.force_login(leader)
        page = self.client.get(reverse("council:approvals")).content.decode()
        self.assertNotIn('value="council"', page)
        self.client.force_login(self.council)
        page = self.client.get(reverse("council:approvals")).content.decode()
        self.assertIn('value="council"', page)

    def test_the_old_queue_form_still_works(self):
        req = self._request()
        self.client.force_login(self.council)
        self.client.post(reverse("council:approvals"), {"request_id": req.pk, "action": "parishioner"})
        req.refresh_from_db()
        self.assertEqual(req.status, MembershipRequest.Status.APPROVED)
        self.assertEqual(len(mail.outbox), 1)

    def test_parishioners_cannot_approve(self):
        req = self._request()
        self.client.force_login(make_user("parish", parishioner=True))
        self.client.post(reverse("council:approval_approve", args=[req.pk]))
        req.refresh_from_db()
        self.assertEqual(req.status, MembershipRequest.Status.PENDING)


# ── documents API (the parish assistant files papers) ─────────────────────────

@override_settings(DOCUMENTS_API_TOKEN_SHA256=DOCS_API_TOKEN_SHA)
class DocumentsApiTests(PrivateMediaMixin, CouncilTestCase):
    def setUp(self):
        super().setUp()
        self.ministry = Ministry.objects.create(name="Хор", slug="choir")
        self.auth = {"HTTP_AUTHORIZATION": f"Bearer {DOCS_API_TOKEN}"}

    def _pdf(self, name="report.pdf", data=PDF_BYTES):
        return SimpleUploadedFile(name, data, "application/pdf")

    def _post(self, name, data, *args, **extra):
        return self.client.post(reverse(f"council_api:{name}", args=args), data,
                                **{**self.auth, **extra})

    def test_the_urls_sit_outside_the_language_prefix(self):
        self.assertEqual(reverse("council_api:documents_api_targets"), "/council/api/documents/")
        self.assertEqual(reverse("council_api:documents_api_ministry"),
                         "/council/api/documents/ministry/")

    def test_without_the_token_nothing_is_answered(self):
        url = reverse("council_api:documents_api_targets")
        self.assertEqual(self.client.get(url).status_code, 401)
        self.assertEqual(self.client.get(url, HTTP_AUTHORIZATION="Bearer wrong").status_code, 401)
        with override_settings(DOCUMENTS_API_TOKEN_SHA256=""):
            self.assertEqual(self.client.get(url, **self.auth).status_code, 401)
        self.assertEqual(self.client.post(url, **self.auth).status_code, 405)

    def test_targets_list_ministries_meetings_and_what_is_filed(self):
        Meeting.objects.create(title="Заседание", date=timezone.localdate() + timedelta(days=5))
        Report.objects.create(title="Отчёт за сентябрь", body="x")
        data = self.client.get(reverse("council_api:documents_api_targets"), **self.auth).json()
        self.assertTrue(data["ok"])
        self.assertEqual([m["slug"] for m in data["ministries"]], ["choir"])
        self.assertEqual(data["meetings"][0]["title"], "Заседание")
        self.assertEqual(data["reports"][0]["title"], "Отчёт за сентябрь")
        self.assertIn("pdf", data["allowed_extensions"])

    def test_a_ministry_upload_lands_in_the_ministry_library(self):
        response = self._post("documents_api_ministry", {
            "ministry": "choir", "title": "Отчёт хора", "file": self._pdf(), "notify": "false"})
        self.assertEqual(response.status_code, 201, response.content)
        doc = MinistryDocument.objects.get()
        self.assertEqual(doc.ministry, self.ministry)
        self.assertEqual(doc.visibility, "members")
        self.assertIsNone(doc.uploaded_by)
        self.assertFalse(response.json()["notified"])
        with doc.file.open("rb") as fh:
            self.assertEqual(fh.read(), PDF_BYTES)
        self.assertTrue(doc.file.path.startswith(self._private_tmp))

    def test_the_ministry_notifier_is_called_when_there_is_one(self):
        import sys
        import types

        calls = []
        module = types.ModuleType("ministries.notifications")
        module.notify_new_document = calls.append
        with patch.dict(sys.modules, {"ministries.notifications": module}):
            data = self._post("documents_api_ministry", {
                "ministry": "choir", "title": "Ноты", "file": self._pdf()}).json()
        self.assertTrue(data["notified"])
        self.assertEqual(calls, [MinistryDocument.objects.get()])

    def test_a_dry_run_checks_everything_and_writes_nothing(self):
        response = self._post("documents_api_ministry", {
            "ministry": "choir", "title": "Отчёт", "file": self._pdf(), "dry_run": "1"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["would_create"]["title"], "Отчёт")
        self.assertFalse(MinistryDocument.objects.exists())

    def test_the_same_title_twice_is_a_409(self):
        self._post("documents_api_ministry", {"ministry": "choir", "title": "Отчёт", "file": self._pdf()})
        response = self._post("documents_api_ministry", {
            "ministry": "choir", "title": "отчёт", "file": self._pdf()})
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["existing"]["title"], "Отчёт")

    def test_a_renamed_file_is_refused_by_its_first_bytes(self):
        response = self._post("documents_api_ministry", {
            "ministry": "choir", "title": "Отчёт", "file": self._pdf(data=b"MZ not a pdf")})
        self.assertEqual(response.status_code, 400)
        self.assertIn("does not look like", response.json()["error"])
        response = self._post("documents_api_ministry", {
            "ministry": "choir", "title": "Отчёт", "file": self._pdf(name="run.exe")})
        self.assertEqual(response.status_code, 400)

    @override_settings(DOCUMENTS_API_MAX_UPLOAD_BYTES=10)
    def test_a_file_too_large_is_a_413(self):
        response = self._post("documents_api_ministry", {
            "ministry": "choir", "title": "Отчёт", "file": self._pdf()})
        self.assertEqual(response.status_code, 413)

    def test_an_unknown_ministry_is_a_404(self):
        response = self._post("documents_api_ministry", {
            "ministry": "nobody", "title": "Отчёт", "file": self._pdf()})
        self.assertEqual(response.status_code, 404)

    def test_a_file_is_attached_to_a_meeting(self):
        meeting = Meeting.objects.create(title="Заседание", date=date(2026, 10, 11))
        response = self._post("documents_api_meeting", {
            "meeting": meeting.pk, "title": "Смета", "file": self._pdf(),
            "category": "financial"})
        self.assertEqual(response.status_code, 201)
        doc = meeting.documents.get()
        self.assertTrue(doc.council_only)
        self.assertEqual(doc.category, MeetingDocument.Category.FINANCIAL)
        self.assertIn(reverse("council:document_download", args=[doc.pk]),
                      response.json()["document"]["url"])

    def test_a_meeting_is_created_once_per_day(self):
        day = (timezone.localdate() + timedelta(days=10)).isoformat()
        response = self.client.post(
            reverse("council_api:documents_api_meeting_create"),
            json.dumps({"title": "Заседание", "date": day, "time": "12:00"}),
            content_type="application/json", **self.auth)
        self.assertEqual(response.status_code, 201)
        meeting = Meeting.objects.get()
        self.assertEqual(meeting.status, Meeting.Status.PLANNED)
        self.assertEqual(meeting.time, time(12, 0))
        again = self.client.post(
            reverse("council_api:documents_api_meeting_create"),
            json.dumps({"title": "Другое", "date": day}),
            content_type="application/json", **self.auth)
        self.assertEqual(again.status_code, 409)
        self.assertEqual(again.json()["existing"]["id"], meeting.pk)

    def test_a_meeting_in_the_past_or_years_ahead_is_refused(self):
        url = reverse("council_api:documents_api_meeting_create")
        for day in (timezone.localdate() - timedelta(days=1),
                    timezone.localdate() + timedelta(days=3 * 366)):
            response = self.client.post(url, json.dumps({"title": "З", "date": day.isoformat()}),
                                        content_type="application/json", **self.auth)
            self.assertEqual(response.status_code, 400)
        self.assertFalse(Meeting.objects.exists())

    def test_a_meeting_is_corrected_without_resending_reminders(self):
        meeting = Meeting.objects.create(title="Заседание", date=timezone.localdate() + timedelta(days=3),
                                         reminders_sent=[7])
        new_day = timezone.localdate() + timedelta(days=4)
        response = self.client.post(
            reverse("council_api:documents_api_meeting_update", args=[meeting.pk]),
            json.dumps({"date": new_day.isoformat(), "location": "Трапезная", "time": None}),
            content_type="application/json", **self.auth)
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(sorted(data["changed"]), ["date", "location"])
        meeting.refresh_from_db()
        self.assertEqual(meeting.date, new_day)
        self.assertEqual(meeting.reminders_sent, [7])

    def test_only_status_date_time_and_location_can_be_corrected(self):
        meeting = Meeting.objects.create(title="Заседание", date=timezone.localdate())
        response = self.client.post(
            reverse("council_api:documents_api_meeting_update", args=[meeting.pk]),
            json.dumps({"title": "Новое"}), content_type="application/json", **self.auth)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["unknown_fields"], ["title"])

    def test_a_report_needs_a_file_or_a_body(self):
        url_name = "documents_api_report"
        self.assertEqual(self._post(url_name, {"title": "Пустой"}).status_code, 400)
        response = self._post(url_name, {"title": "Отчёт казначея", "body": "Строка 1\nСтрока 2",
                                         "category": "financial", "period": "2026"})
        self.assertEqual(response.status_code, 201)
        report = Report.objects.get()
        self.assertTrue(report.council_only)
        self.assertTrue(report.is_published)
        self.assertEqual(report.body, "Строка 1\nСтрока 2")
        self.assertEqual(self._post(url_name, {"title": "отчёт казначея", "body": "x"}).status_code, 409)

    def test_a_protocol_may_be_text_only_and_linked_to_a_meeting(self):
        meeting = Meeting.objects.create(title="Заседание", date=date(2026, 9, 13))
        response = self._post("documents_api_protocol", {
            "title": "Протокол сентября", "meeting": meeting.pk,
            "decisions": "Одобрить ремонт.", "council_only": "false"})
        self.assertEqual(response.status_code, 201)
        protocol = Protocol.objects.get()
        self.assertEqual(protocol.meeting, meeting)
        self.assertFalse(protocol.council_only)
        self.assertEqual(self._post("documents_api_protocol", {"title": "Пустой"}).status_code, 400)
        self.assertEqual(self._post("documents_api_protocol", {
            "title": "Чужой", "meeting": 99999, "body": "x"}).status_code, 404)


# ── scheduled commands ────────────────────────────────────────────────────────

@override_settings(SITE_URL="https://parish.example.org")
class ReminderCommandTests(CouncilTestCase):
    def setUp(self):
        self.council = make_user("council", council=True)
        self.council2 = make_user("council2", council=True)
        make_user("noaddress", council=True, email="")
        self.today = timezone.localdate()

    def _run(self, *args):
        call_command("send_council_reminders", *args, stdout=io.StringIO())

    def test_a_meeting_a_week_away_is_announced_to_the_council_once(self):
        meeting = Meeting.objects.create(title="Заседание", date=self.today + timedelta(days=7))
        self._run()
        self.assertEqual(sorted(m.to[0] for m in mail.outbox),
                         ["council2@example.org", "council@example.org"])
        self.assertIn(f"https://parish.example.org/council/meetings/{meeting.pk}/",
                      mail.outbox[0].body)
        meeting.refresh_from_db()
        self.assertEqual(meeting.reminders_sent, [7])
        self._run()
        self.assertEqual(len(mail.outbox), 2)

    def test_the_day_before_sends_the_second_reminder(self):
        Meeting.objects.create(title="Заседание", date=self.today + timedelta(days=1),
                               reminders_sent=[7])
        self._run()
        self.assertEqual(len(mail.outbox), 2)

    def test_cancelled_and_far_meetings_are_left_alone(self):
        Meeting.objects.create(title="Отменено", date=self.today + timedelta(days=1),
                               status=Meeting.Status.CANCELLED)
        Meeting.objects.create(title="Далеко", date=self.today + timedelta(days=20))
        self._run()
        self.assertEqual(mail.outbox, [])

    def test_a_task_due_soon_reminds_its_assignee(self):
        item = ActionItem.objects.create(title="Позвонить подрядчику", assignee=self.council,
                                         due_date=self.today + timedelta(days=3))
        ActionItem.objects.create(title="Сделано", assignee=self.council,
                                  due_date=self.today, status=ActionItem.Status.DONE)
        self._run()
        self.assertEqual([m.to for m in mail.outbox], [["council@example.org"]])
        self.assertIn("Позвонить подрядчику", mail.outbox[0].subject + mail.outbox[0].body)
        item.refresh_from_db()
        self.assertEqual(item.reminders_sent, [3])

    def test_a_dry_run_sends_and_records_nothing(self):
        meeting = Meeting.objects.create(title="Заседание", date=self.today + timedelta(days=7))
        self._run("--dry-run")
        self.assertEqual(mail.outbox, [])
        meeting.refresh_from_db()
        self.assertEqual(meeting.reminders_sent, [])


class CreateCouncilMeetingsTests(CouncilTestCase):
    def test_second_sundays_are_planned_and_existing_dates_skipped(self):
        from .management.commands.create_council_meetings import second_sunday

        self.assertEqual(second_sunday(2026, 11), date(2026, 11, 8))
        first = second_sunday(timezone.localdate().year + 1, 1)
        Meeting.objects.create(title="Уже есть", date=first)
        through = date(first.year, 3, 31)
        call_command("create_council_meetings", "--through", through.isoformat(), stdout=io.StringIO())
        created = Meeting.objects.exclude(title="Уже есть")
        self.assertTrue(all(m.date.weekday() == 6 and 8 <= m.date.day <= 14 for m in created))
        self.assertNotIn(first, [m.date for m in created])
        self.assertEqual(Meeting.objects.filter(date=first).count(), 1)
        sample = created.last()
        self.assertEqual(sample.title, "Заседание приходского совета")
        self.assertEqual(sample.time, time(12, 0))
        self.assertIn("Финансовый отчёт", sample.agenda)
        # Running again changes nothing.
        before = Meeting.objects.count()
        call_command("create_council_meetings", "--through", through.isoformat(), stdout=io.StringIO())
        self.assertEqual(Meeting.objects.count(), before)


class ProcessAudioCommandTests(PrivateMediaMixin, CouncilTestCase):
    def setUp(self):
        super().setUp()
        self.meeting = Meeting.objects.create(title="Заседание", date=date(2026, 10, 11))

    def _recording(self, minutes_old=10, **extra):
        rec = AudioRecording.objects.create(meeting=self.meeting, **extra)
        AudioRecording.objects.filter(pk=rec.pk).update(
            created_at=timezone.now() - timedelta(minutes=minutes_old))
        return rec

    def test_queued_recordings_are_drafted_but_fresh_uploads_wait(self):
        old = self._recording()
        fresh = self._recording(minutes_old=0)
        seen = []

        def fake_process(rec):
            seen.append((rec.pk, AudioRecording.objects.get(pk=rec.pk).status))
            return Protocol.objects.create(title="Черновик", meeting=self.meeting)

        with patch("council.management.commands.process_audio.process_recording", fake_process):
            call_command("process_audio", stdout=io.StringIO())
        # The row was claimed (marked processing) before the work began.
        self.assertEqual(seen, [(old.pk, AudioRecording.Status.PROCESSING)])
        self.assertNotIn(fresh.pk, [pk for pk, _ in seen])

    def test_failed_and_stuck_rows_are_retried_only_when_asked(self):
        failed = self._recording(status=AudioRecording.Status.FAILED)
        stuck = self._recording(status=AudioRecording.Status.PROCESSING)
        process = MagicMock(return_value=Protocol(pk=1))
        with patch("council.management.commands.process_audio.process_recording", process):
            call_command("process_audio", stdout=io.StringIO())
            self.assertEqual(process.call_count, 0)
            call_command("process_audio", "--retry-failed", "--retry-stuck", stdout=io.StringIO())
        self.assertEqual(sorted(c.args[0].pk for c in process.call_args_list),
                         sorted([failed.pk, stuck.pk]))

    def test_an_error_on_one_row_does_not_stop_the_run(self):
        first = self._recording(minutes_old=20)
        second = self._recording(minutes_old=10)
        process = MagicMock(side_effect=[RuntimeError("сбой"), Protocol(pk=1)])
        out = io.StringIO()
        with patch("council.management.commands.process_audio.process_recording", process):
            call_command("process_audio", stdout=out)
        self.assertEqual([c.args[0].pk for c in process.call_args_list], [first.pk, second.pk])
        self.assertIn("сбой", out.getvalue())


class SyncCouncilAccessTests(CouncilTestCase):
    def test_groups_are_rebuilt_from_the_requests(self):
        user = make_user("council", council=True)
        user.groups.clear()
        call_command("sync_council_access", stdout=io.StringIO())
        self.assertTrue(user.groups.filter(name=GROUP_COUNCIL).exists())


# ── people: spreadsheet import and ChMeetings ─────────────────────────────────

def people_xlsx(rows):
    """An in-memory ChMeetings-style export (made-up people only)."""
    import openpyxl

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["Person Id", "First Name", "Last Name", "Email", "Mobile Phone", "Birthdate", "City"])
    for row in rows:
        ws.append(row)
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    buf.name = "people.xlsx"
    return buf


PEOPLE_ROWS = [
    ["101", "Иван", "Тестов", "ivan@example.org", "555-0101", "1980-05-01", "Тестоград"],
    ["102", "Мария", "Пробная", "maria@example.org", "", "", ""],
    ["", "", "", "", "", "", ""],
    ["101", "Иван", "Тестов", "ivan@example.org", "", "", ""],
]


class PeopleImportTests(CouncilTestCase):
    def test_the_preview_skips_blanks_duplicates_and_known_addresses(self):
        from .people_import import preview_people_import

        make_user("known", email="maria@example.org")
        preview = preview_people_import(people_xlsx(PEOPLE_ROWS))
        self.assertEqual([p["email"] for p in preview["new_people"]], ["ivan@example.org"])
        self.assertEqual(preview["skipped"], {"blank": 1, "already_imported": 0,
                                              "email_exists": 1, "duplicate_in_file": 1})

    def test_a_missing_column_is_reported(self):
        import openpyxl

        from .people_import import PeopleImportError, preview_people_import

        wb = openpyxl.Workbook()
        wb.active.append(["First Name", "Email"])
        buf = io.BytesIO()
        wb.save(buf)
        buf.seek(0)
        with self.assertRaisesMessage(PeopleImportError, "Last Name"):
            preview_people_import(buf)

    def test_new_accounts_have_no_password_until_one_is_given(self):
        from .people_import import create_people_from_candidates, preview_people_import

        preview = preview_people_import(people_xlsx(PEOPLE_ROWS))
        result = create_people_from_candidates(preview["new_people"])
        self.assertEqual(result["created"], 2)
        ivan = User.objects.get(email="ivan@example.org")
        self.assertFalse(ivan.has_usable_password())
        self.assertEqual(ivan.parish_profile.mobile_phone, "555-0101")
        self.assertEqual(ivan.parish_profile.birthdate, date(1980, 5, 1))
        self.assertEqual(ivan.parish_profile.person_id, "101")
        self.assertFalse(MembershipRequest.objects.filter(user=ivan).exists())
        # A second run finds them already there.
        again = create_people_from_candidates(preview["new_people"])
        self.assertEqual(again["created"], 0)
        self.assertEqual(again["already_imported"], 2)

    def test_parishioner_access_goes_through_an_approved_request(self):
        from .people_import import create_people_from_candidates, preview_people_import

        preview = preview_people_import(people_xlsx(PEOPLE_ROWS[:1]))
        create_people_from_candidates(preview["new_people"], password="Temp-pass-123",
                                      add_group=GROUP_PARISHIONER)
        ivan = User.objects.get(email="ivan@example.org")
        self.assertTrue(ivan.check_password("Temp-pass-123"))
        req = MembershipRequest.objects.get(user=ivan)
        self.assertEqual(req.status, MembershipRequest.Status.APPROVED)
        self.assertFalse(req.is_council_member)
        self.assertTrue(ivan.groups.filter(name=GROUP_PARISHIONER).exists())

    def test_the_command_reads_a_file_and_honours_dry_run(self):
        folder = tempfile.mkdtemp(prefix="people-")
        self.addCleanup(shutil.rmtree, folder, ignore_errors=True)
        path = Path(folder, "people.xlsx")
        path.write_bytes(people_xlsx(PEOPLE_ROWS).getvalue())
        call_command("import_people", str(path), "--dry-run", stdout=io.StringIO())
        self.assertFalse(ParishProfile.objects.exists())
        call_command("import_people", str(path), stdout=io.StringIO())
        self.assertEqual(ParishProfile.objects.count(), 2)


class _FakeSession:
    """Stands in for ``requests.Session``: hands out the queued pages."""

    def __init__(self, *responses):
        self.responses = list(responses)
        self.calls = []

    def get(self, url, headers=None, params=None, timeout=None):
        self.calls.append({"url": url, "headers": headers, "params": params})
        return self.responses.pop(0)


def _page(payload, status=200):
    response = MagicMock(status_code=status, text=json.dumps(payload))
    response.json.return_value = payload
    return response


CHM_PEOPLE = [
    {"Id": 201, "FirstName": "Пётр", "LastName": "Образцов", "Email": "petr@example.org",
     "Mobile": "555-0201", "Address": {"city": "Тестоград", "zip_code": "00000"}},
    {"Id": 202, "FirstName": "Ольга", "LastName": "Примерова", "Email": "olga@example.org"},
]


class ChMeetingsTests(CouncilTestCase):
    def _client(self, *responses, page_size=200):
        from .chmeetings import ChMeetingsClient

        return ChMeetingsClient(api_key="test-key", base="https://chm.invalid/api/v1",
                                page_size=page_size, session=_FakeSession(*responses))

    def test_people_are_fetched_with_the_api_key_header(self):
        client = self._client(_page({"data": CHM_PEOPLE}))
        people = list(client.fetch_people())
        self.assertEqual([p["Id"] for p in people], [201, 202])
        call = client.session.calls[0]
        self.assertEqual(call["url"], "https://chm.invalid/api/v1/people")
        self.assertEqual(call["headers"]["ApiKey"], "test-key")

    def test_paging_stops_when_a_page_adds_nothing_new(self):
        client = self._client(_page(CHM_PEOPLE[:1]), _page(CHM_PEOPLE[:1]), page_size=1)
        self.assertEqual(len(list(client.fetch_people())), 1)
        self.assertEqual(len(client.session.calls), 2)

    def test_a_rejected_key_is_a_clear_error(self):
        from .chmeetings import ChMeetingsError

        client = self._client(_page({}, status=401))
        with self.assertRaisesMessage(ChMeetingsError, "CHMEETINGS_API_KEY"):
            list(client.fetch_people())

    @override_settings(CHMEETINGS_API_KEY="")
    def test_unconfigured_it_refuses_before_any_request(self):
        from .chmeetings import ChMeetingsClient, ChMeetingsError

        session = _FakeSession()
        with self.assertRaises(ChMeetingsError):
            list(ChMeetingsClient(session=session).fetch_people())
        self.assertEqual(session.calls, [])

    def test_api_records_map_onto_the_profile_fields(self):
        from .people_import import candidate_from_record

        candidate = candidate_from_record(CHM_PEOPLE[0])
        self.assertEqual(candidate["person_id"], "201")
        self.assertEqual(candidate["email"], "petr@example.org")
        self.assertEqual(candidate["profile"]["mobile_phone"], "555-0201")
        self.assertEqual(candidate["profile"]["city"], "Тестоград")
        self.assertEqual(candidate["profile"]["zip_code"], "00000")

    @override_settings(CHMEETINGS_API_KEY="test-key", CHMEETINGS_API_BASE="https://chm.invalid")
    def test_the_sync_command_creates_parishioners_and_is_idempotent(self):
        def fetch(self, max_pages=500):
            yield from CHM_PEOPLE

        with patch("council.chmeetings.ChMeetingsClient.fetch_people", fetch):
            call_command("sync_chmeetings", "--dry-run", stdout=io.StringIO())
            self.assertFalse(ParishProfile.objects.exists())
            call_command("sync_chmeetings", stdout=io.StringIO())
            self.assertEqual(ParishProfile.objects.count(), 2)
            petr = User.objects.get(email="petr@example.org")
            self.assertTrue(petr.groups.filter(name=GROUP_PARISHIONER).exists())
            self.assertFalse(petr.has_usable_password())
            call_command("sync_chmeetings", stdout=io.StringIO())
        self.assertEqual(ParishProfile.objects.count(), 2)

    @override_settings(CHMEETINGS_API_KEY="")
    def test_the_sync_command_needs_the_key(self):
        from django.core.management.base import CommandError

        with self.assertRaises(CommandError):
            call_command("sync_chmeetings", stdout=io.StringIO())


# ── admin ─────────────────────────────────────────────────────────────────────

@override_settings(STORAGES={
    **settings.STORAGES,
    # The admin's own CSS goes through {% static %}; tests have no manifest.
    "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
})
class AdminTests(PrivateMediaMixin, CouncilTestCase):
    def setUp(self):
        super().setUp()
        self.admin = User.objects.create_superuser("root", "root@example.org", None)
        self.client.force_login(self.admin)

    def test_every_council_model_has_a_russian_admin(self):
        from django.contrib import admin as django_admin

        for model in (Meeting, Protocol, Report, MeetingDocument, ActionItem, CouncilProject,
                      GroupMailing, MembershipRequest, AudioRecording, ParishProfile):
            self.assertIn(model, django_admin.site._registry, model)
            changelist = reverse(f"admin:council_{model._meta.model_name}_changelist")
            self.assertEqual(self.client.get(changelist).status_code, 200, changelist)
            self.assertRegex(str(model._meta.verbose_name_plural), "[а-яА-ЯёЁ]")

    def test_the_people_import_page_previews_then_creates(self):
        url = reverse("admin:council_parishprofile_import_people")
        self.assertContains(self.client.get(url), "xlsx")
        upload = SimpleUploadedFile("people.xlsx", people_xlsx(PEOPLE_ROWS[:2]).getvalue())
        response = self.client.post(url, {"people_file": upload})
        self.assertContains(response, "ivan@example.org")
        self.assertFalse(ParishProfile.objects.exists())
        # The password is asked on the confirm step and never kept in the session.
        self.assertNotIn("password", json.dumps(dict(self.client.session)))
        response = self.client.post(url, {"confirm": "1", "password": ""})
        self.assertRedirects(response, reverse("admin:council_parishprofile_changelist"))
        self.assertEqual(ParishProfile.objects.count(), 2)

    def test_the_chmeetings_page_says_when_it_is_not_configured(self):
        with override_settings(CHMEETINGS_API_KEY=""):
            response = self.client.get(reverse("admin:council_parishprofile_sync_chmeetings"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "CHMEETINGS_API_KEY")

    def test_approving_from_the_admin_sends_the_letter(self):
        applicant = make_user("applicant")
        req = MembershipRequest.objects.create(user=applicant)
        self.client.post(reverse("admin:council_membershiprequest_changelist"), {
            "action": "approve_as_parishioner", "_selected_action": [req.pk]})
        req.refresh_from_db()
        self.assertEqual(req.status, MembershipRequest.Status.APPROVED)
        self.assertEqual(mail.outbox[-1].to, ["applicant@example.org"])

    def test_the_recording_action_drafts_minutes(self):
        meeting = Meeting.objects.create(title="Заседание", date=date(2026, 10, 11))
        rec = AudioRecording.objects.create(meeting=meeting, transcript="Текст")
        with patch("council.ai_minutes.process_recording",
                   return_value=Protocol(pk=1, title="Черновик")) as process:
            self.client.post(reverse("admin:council_audiorecording_changelist"), {
                "action": "process_recordings", "_selected_action": [rec.pk]})
        process.assert_called_once()
