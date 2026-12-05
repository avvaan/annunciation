"""Проверки записок: приём формы, отсев ботов, круг сорокоуста, сбор и
печать пачек, письма подавшим и черновик формы."""

import shutil
import tempfile
import time
from datetime import date, timedelta
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from django.contrib import admin
from django.contrib.auth import get_user_model
from django.contrib.staticfiles import finders
from django.core import mail
from django.core.management import CommandError, call_command
from django.test import RequestFactory, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from .admin import CommemorationAdmin, CommemorationBatchAdmin
from .forms import CommemorationForm
from .models import Commemoration, CommemorationBatch, NoteOffering
from .pdf import render_batch_pdf
from .services import collect_batch, mark_batch_printed


def payload(**overrides):
    data = {
        "kind": Commemoration.Kind.LITURGY,
        "requester_name": "Анна",
        "email": "anna@example.com",
        "phone": "",
        "living_names": "Марии\nИоанна",
        "departed_names": "мл. Николая",
        "notes": "",
        "website": "",
        "form_timestamp": str(time.time() - 30),
    }
    data.update(overrides)
    return data


class SubmitFormTests(TestCase):
    def test_accepts_a_normal_note(self):
        response = self.client.post(reverse("commemorations:submit"), payload())
        note = Commemoration.objects.get()
        self.assertRedirects(
            response, reverse("commemorations:accepted", args=[note.pk])
        )
        self.assertEqual(note.living_list, ["Марии", "Иоанна"])
        self.assertEqual(note.departed_list, ["мл. Николая"])
        self.assertEqual(note.total_liturgies, 1)

    def test_names_typed_through_commas_become_one_per_line(self):
        form = CommemorationForm(payload(living_names="Марии, Иоанна; Александра"))
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.cleaned_data["living_names"], "Марии\nИоанна\nАлександра")

    def test_note_without_a_single_name_is_refused(self):
        form = CommemorationForm(payload(living_names="", departed_names=""))
        self.assertFalse(form.is_valid())
        self.assertIn("хотя бы одно имя", str(form.errors))

    def test_note_without_any_contact_is_refused(self):
        form = CommemorationForm(payload(email="", phone=""))
        self.assertFalse(form.is_valid())
        self.assertIn("телефон", str(form.errors))

    def test_filled_honeypot_is_refused(self):
        form = CommemorationForm(payload(website="http://spam.example"))
        self.assertFalse(form.is_valid())
        self.assertEqual(Commemoration.objects.count(), 0)

    def test_instant_submission_is_refused(self):
        form = CommemorationForm(payload(form_timestamp=str(time.time())))
        self.assertFalse(form.is_valid())

    def test_overlong_list_is_refused(self):
        form = CommemorationForm(payload(living_names="\n".join(["Иоанна"] * 200)))
        self.assertFalse(form.is_valid())
        self.assertIn("Не больше", str(form.errors))

    def test_sorokoust_gets_forty_liturgies(self):
        self.client.post(
            reverse("commemorations:submit"),
            payload(kind=Commemoration.Kind.SOROKOUST),
        )
        note = Commemoration.objects.get()
        self.assertEqual(note.total_liturgies, Commemoration.SOROKOUST_LITURGIES)
        self.assertEqual(note.remaining_liturgies, Commemoration.SOROKOUST_LITURGIES)


class TempPrivateMedia:
    """PDF пишется на диск по-настоящему, поэтому уводим приватное
    хранилище во временный каталог — иначе тесты сорят в рабочей папке."""

    @classmethod
    def setUpClass(cls):
        cls._media_dir = tempfile.mkdtemp()
        cls._override = override_settings(PRIVATE_MEDIA_ROOT=cls._media_dir)
        cls._override.enable()
        super().setUpClass()

    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        cls._override.disable()
        shutil.rmtree(cls._media_dir, ignore_errors=True)


class PrintingTests(TempPrivateMedia, TestCase):
    def setUp(self):
        self.single = Commemoration.objects.create(
            requester_name="Пётр", living_names="Марии", departed_names="Иоанна"
        )
        self.sorokoust = Commemoration.objects.create(
            kind=Commemoration.Kind.SOROKOUST,
            requester_name="Ольга",
            departed_names="Николая\nЕлены",
        )

    def _collect_and_print(self):
        batch = CommemorationBatch.objects.create(title="Проба")
        for note in Commemoration.objects.all():
            if note.is_active:
                note.batches.add(batch)
        render_batch_pdf(batch)
        for note in batch.notes.all():
            note.mark_printed()
        return batch

    def test_pdf_is_produced_and_holds_the_names(self):
        batch = self._collect_and_print()
        batch.refresh_from_db()
        self.assertTrue(batch.pdf_file)
        self.assertEqual(batch.status, CommemorationBatch.Status.PDF_READY)
        with batch.pdf_file.open("rb") as handle:
            head = handle.read(5)
        self.assertEqual(head, b"%PDF-")

    def test_single_note_closes_after_one_printing(self):
        self._collect_and_print()
        self.single.refresh_from_db()
        self.assertEqual(self.single.status, Commemoration.Status.COMPLETED)
        self.assertFalse(self.single.is_active)

    def test_sorokoust_returns_to_the_queue_until_forty(self):
        self._collect_and_print()
        self.sorokoust.refresh_from_db()
        self.assertEqual(self.sorokoust.printed_count, 1)
        self.assertEqual(self.sorokoust.status, Commemoration.Status.PENDING)
        self.assertTrue(self.sorokoust.is_active)

        for _ in range(Commemoration.SOROKOUST_LITURGIES - 1):
            self._collect_and_print()

        self.sorokoust.refresh_from_db()
        self.assertEqual(self.sorokoust.printed_count, 40)
        self.assertEqual(self.sorokoust.remaining_liturgies, 0)
        self.assertEqual(self.sorokoust.status, Commemoration.Status.COMPLETED)
        self.assertIsNotNone(self.sorokoust.completed_at)

    def test_every_batch_keeps_its_own_note_list(self):
        first = self._collect_and_print()
        second = self._collect_and_print()
        # разовая записка закрылась после первой пачки, сорокоуст — в обеих
        self.assertIn(self.single, first.notes.all())
        self.assertNotIn(self.single, second.notes.all())
        self.assertIn(self.sorokoust, first.notes.all())
        self.assertIn(self.sorokoust, second.notes.all())


class AcceptedPageTests(TestCase):
    """Подтверждение показывает имена — значит, чужую записку по номеру
    открыть быть не должно."""

    def test_shows_the_names_that_were_submitted(self):
        self.client.post(reverse("commemorations:submit"), payload())
        note = Commemoration.objects.get()
        page = self.client.get(reverse("commemorations:accepted", args=[note.pk]))
        self.assertEqual(page.status_code, 200)
        body = page.content.decode()
        self.assertIn("Марии", body)
        self.assertIn("мл. Николая", body)

    def test_someone_elses_note_is_not_readable_by_number(self):
        self.client.post(reverse("commemorations:submit"), payload())
        note = Commemoration.objects.get()
        other = self.client.__class__()          # чистая сессия, как у чужого
        self.assertEqual(
            other.get(reverse("commemorations:accepted", args=[note.pk])).status_code,
            404,
        )


class BatchDownloadTests(TempPrivateMedia, TestCase):
    def setUp(self):
        note = Commemoration.objects.create(requester_name="Пётр", living_names="Марии")
        self.batch = CommemorationBatch.objects.create(title="Проба")
        note.batches.add(self.batch)
        render_batch_pdf(self.batch)
        self.url = reverse("commemorations:batch_pdf", args=[self.batch.pk])

    def test_anonymous_visitor_cannot_reach_the_pdf(self):
        self.assertEqual(self.client.get(self.url).status_code, 404)

    def test_ordinary_account_cannot_reach_the_pdf(self):
        get_user_model().objects.create_user("gost", password="x")
        self.client.login(username="gost", password="x")
        self.assertEqual(self.client.get(self.url).status_code, 404)

    def test_staff_downloads_the_pdf(self):
        get_user_model().objects.create_user("sekretar", password="x", is_staff=True)
        self.client.login(username="sekretar", password="x")
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "application/pdf")


# ── перенесено с донора и дописано при переносе ─────────────────────────────

SOROKOUST = Commemoration.Kind.SOROKOUST


@override_settings(OFFICE_EMAIL="office@example.com")
class SubmitExtrasTests(TestCase):
    def test_sorokoust_is_given_its_span(self):
        self.client.post(reverse("commemorations:submit"), payload(kind=SOROKOUST))
        note = Commemoration.objects.get()
        self.assertIsNotNone(note.first_service_date)
        self.assertEqual(note.last_service_date, note.first_service_date + timedelta(weeks=39))

    def test_the_form_names_the_span_of_a_sorokoust_submitted_today(self):
        body = self.client.get(reverse("commemorations:submit")).content.decode()
        self.assertIn("Сорокоуст, поданный сегодня, начнётся", body)

    def test_the_office_is_told_and_can_reply_to_the_requester(self):
        self.client.post(reverse("commemorations:submit"), payload())
        self.assertEqual(len(mail.outbox), 1)
        letter = mail.outbox[0]
        self.assertEqual(letter.to, ["office@example.com"])
        self.assertEqual(letter.reply_to, ["anna@example.com"])
        self.assertIn("Новая записка о поминовении", letter.subject)
        self.assertIn("Марии", letter.body)
        self.assertIn("/admin/commemorations/commemoration/", letter.body)

    @override_settings(OFFICE_EMAIL="")
    def test_without_any_office_address_the_note_is_still_accepted(self):
        response = self.client.post(reverse("commemorations:submit"), payload())
        self.assertEqual(response.status_code, 302)
        self.assertEqual(Commemoration.objects.count(), 1)
        self.assertEqual(len(mail.outbox), 0)

    def test_a_failing_mail_server_does_not_lose_the_note(self):
        with patch("django.core.mail.EmailMessage.send", side_effect=OSError("smtp down")), \
                self.assertLogs("commemorations.mail", "ERROR"):
            response = self.client.post(reverse("commemorations:submit"), payload())
        self.assertEqual(response.status_code, 302)
        self.assertEqual(Commemoration.objects.count(), 1)

    def test_the_note_remembers_the_language_of_the_page(self):
        from django.conf import settings
        from django.utils import translation

        # Запрос на /en/ включает английский для всего потока — вернём как было.
        self.addCleanup(translation.activate, settings.LANGUAGE_CODE)
        with translation.override("en"):
            url = reverse("commemorations:submit")
        self.assertTrue(url.startswith("/en/"))
        self.client.post(url, payload())
        self.assertEqual(Commemoration.objects.get().language, "en")

    def test_notify_commemoration_is_importable_where_other_areas_look_for_it(self):
        from commemorations import services, views

        self.assertIs(views.notify_commemoration, services.notify_commemoration)


class DraftTests(TestCase):
    """Черновик формы в sessionStorage — с донора, где Safari перезагружал
    страницу при автозаполнении карты и уносил набранные имена."""

    def _draft_script(self):
        path = finders.find("js/commemorations.js")
        self.assertIsNotNone(path)
        script = Path(path).read_text(encoding="utf-8")
        start = script.index("window.commemorationDraft = (function")
        return script[start:script.index("})();", start)]

    def test_typed_names_are_kept_in_session_storage_without_the_hidden_fields(self):
        draft = self._draft_script()
        self.assertIn("sessionStorage", draft)
        self.assertNotIn("localStorage", draft)
        for selector in ("#id_requester_name", "#id_email", "#id_phone",
                         "#id_living_names", "#id_departed_names", "#id_notes"):
            self.assertIn(f"'{selector}'", draft)
        for secret in ("website", "form_timestamp", "csrfmiddlewaretoken"):
            self.assertNotIn(secret, draft)

    def test_only_empty_fields_are_filled_from_the_draft(self):
        self.assertIn("if (!field.value && saved[selector])", self._draft_script())

    def test_the_form_page_carries_the_draft_hooks(self):
        body = self.client.get(reverse("commemorations:submit")).content.decode()
        self.assertIn('data-draft="names"', body)
        self.assertIn('data-bound="0"', body)
        self.assertIn('src="/static/js/commemorations.js"', body)
        self.assertIn('href="/static/css/commemorations.css"', body)

    def test_a_form_returned_with_errors_is_marked_bound(self):
        response = self.client.post(
            reverse("commemorations:submit"), payload(living_names="", departed_names="")
        )
        self.assertContains(response, 'data-bound="1"')

    def test_page_after_a_successful_post_marks_the_draft_as_sent(self):
        response = self.client.post(reverse("commemorations:submit"), payload(), follow=True)
        self.assertContains(response, "data-commemoration-received")
        self.assertNotContains(
            self.client.get(reverse("commemorations:submit")), "data-commemoration-received"
        )


@override_settings(OFFICE_EMAIL="office@example.com")
class ProcessCommemorationNotesCommandTests(TempPrivateMedia, TestCase):
    PRINT = "commemorations.management.commands.process_commemoration_notes._print_pdf"

    def setUp(self):
        self.single = Commemoration.objects.create(
            requester_name="Пётр", email="petr@example.com", living_names="Марии",
        )
        self.sorokoust = Commemoration.objects.create(
            kind=SOROKOUST, requester_name="Ольга", departed_names="Николая",
        )

    def _run(self, **options):
        out = StringIO()
        call_command("process_commemoration_notes", stdout=out, **options)
        return out.getvalue()

    def test_dry_run_does_not_create_a_batch(self):
        out = self._run(dry_run=True)
        self.assertIn("Записок к печати: 1, действующих сорокоустов: 1", out)
        self.assertEqual(CommemorationBatch.objects.count(), 0)
        self.single.refresh_from_db()
        self.assertEqual(self.single.status, Commemoration.Status.PENDING)

    def test_says_so_when_there_is_nothing_to_print(self):
        Commemoration.objects.all().delete()
        self.assertIn("Нет записок для печати.", self._run())
        self.assertEqual(CommemorationBatch.objects.count(), 0)

    def test_without_print_the_batch_waits_with_its_pdf(self):
        out = self._run(service_date="2026-12-06")
        batch = CommemorationBatch.objects.get()
        self.assertEqual(batch.status, CommemorationBatch.Status.PDF_READY)
        self.assertEqual(batch.service_date, date(2026, 12, 6))
        self.assertTrue(Path(batch.pdf_file.path).exists())
        self.assertEqual(set(batch.notes.all()), {self.single, self.sorokoust})
        self.single.refresh_from_db()
        self.sorokoust.refresh_from_db()
        self.assertEqual(self.single.status, Commemoration.Status.BATCHED)
        self.assertEqual(self.sorokoust.printed_count, 0)
        self.assertIn("PDF готов", out)
        self.assertEqual(len(mail.outbox), 0)

    def test_print_includes_the_active_sorokoust_and_counts_one_liturgy(self):
        with patch(self.PRINT, return_value="request id is altar-7") as printer, \
                self.captureOnCommitCallbacks(execute=True):
            self._run(print_pdf=True, printer="altar")

        batch = CommemorationBatch.objects.get()
        self.assertEqual(batch.status, CommemorationBatch.Status.PRINTED)
        self.assertEqual(batch.printer_name, "altar")
        self.assertEqual(batch.print_job_id, "request id is altar-7")
        self.assertEqual(printer.call_args.kwargs["printer_name"], "altar")
        self.sorokoust.refresh_from_db()
        self.single.refresh_from_db()
        self.assertEqual(self.sorokoust.printed_count, 1)
        self.assertEqual(self.sorokoust.remaining_liturgies, 39)
        self.assertEqual(self.sorokoust.status, Commemoration.Status.PENDING)
        self.assertEqual(self.single.status, Commemoration.Status.COMPLETED)
        # письмо только тому, кто оставил e-mail
        self.assertEqual([m.to for m in mail.outbox], [["petr@example.com"]])

    @override_settings(COMMEMORATION_PRINTER_NAME="office-printer")
    def test_the_printer_comes_from_settings_when_not_named(self):
        with patch(self.PRINT, return_value="") as printer:
            self._run(print_pdf=True)
        self.assertEqual(printer.call_args.kwargs["printer_name"], "office-printer")

    def test_a_printer_failure_leaves_the_batch_for_printing_by_hand(self):
        with patch(self.PRINT, side_effect=CommandError("lp: нет такого принтера")):
            with self.assertRaises(CommandError) as caught:
                self._run(print_pdf=True)
        batch = CommemorationBatch.objects.get()
        self.assertEqual(batch.status, CommemorationBatch.Status.FAILED)
        self.assertIn("вручную", str(caught.exception))
        self.sorokoust.refresh_from_db()
        self.assertEqual(self.sorokoust.printed_count, 0)

    def test_a_pdf_failure_returns_the_notes_to_the_queue(self):
        with patch(
            "commemorations.management.commands.process_commemoration_notes.render_batch_pdf",
            side_effect=RuntimeError("нет шрифта"),
        ):
            with self.assertRaises(CommandError):
                self._run()
        batch = CommemorationBatch.objects.get()
        self.assertEqual(batch.status, CommemorationBatch.Status.FAILED)
        self.assertFalse(batch.notes.exists())
        self.single.refresh_from_db()
        self.assertEqual(self.single.status, Commemoration.Status.PENDING)

    def test_a_malformed_date_is_refused(self):
        with self.assertRaises(CommandError):
            self._run(service_date="06.12.2026")

    def test_lp_and_lpr_are_given_the_printer_their_own_way(self):
        from types import SimpleNamespace

        from commemorations.management.commands.process_commemoration_notes import _print_pdf

        done = SimpleNamespace(returncode=0, stdout="request id is x-1", stderr="")
        with patch("subprocess.run", return_value=done) as run:
            with override_settings(COMMEMORATION_PRINT_COMMAND="lp"):
                self.assertEqual(_print_pdf("/tmp/a.pdf", "altar"), "request id is x-1")
            self.assertEqual(run.call_args.args[0], ["lp", "-d", "altar", "/tmp/a.pdf"])
            with override_settings(COMMEMORATION_PRINT_COMMAND="lpr"):
                _print_pdf("/tmp/a.pdf", "altar")
            self.assertEqual(run.call_args.args[0], ["lpr", "-P", "altar", "/tmp/a.pdf"])

        refused = SimpleNamespace(returncode=1, stdout="", stderr="lp: error")
        with patch("subprocess.run", return_value=refused):
            with self.assertRaises(CommandError):
                _print_pdf("/tmp/a.pdf")


class MarkBatchPrintedTests(TestCase):
    def setUp(self):
        self.note = Commemoration.objects.create(
            requester_name="Анна", email="anna@example.com",
            living_names="Марии", departed_names="Елены",
        )
        self.sorokoust = Commemoration.objects.create(
            kind=SOROKOUST, requester_name="Пётр", email="petr@example.com",
            living_names="Иоанна", printed_count=38,
        )

    def _batch(self, *notes, service_date=None):
        batch = CommemorationBatch.objects.create(title="Проба", service_date=service_date)
        batch.notes.add(*notes)
        return batch

    def test_notifies_requesters_and_counts_one_liturgy(self):
        with self.captureOnCommitCallbacks(execute=True):
            mark_batch_printed(self._batch(self.note, self.sorokoust))

        self.note.refresh_from_db()
        self.sorokoust.refresh_from_db()
        self.assertEqual(self.note.status, Commemoration.Status.COMPLETED)
        self.assertEqual(self.sorokoust.printed_count, 39)
        self.assertEqual(self.sorokoust.status, Commemoration.Status.PENDING)
        self.assertEqual({m.to[0] for m in mail.outbox}, {"anna@example.com", "petr@example.com"})
        self.assertTrue(all("частица" in m.body for m in mail.outbox))
        letter = next(m for m in mail.outbox if m.to == ["petr@example.com"])
        self.assertIn("литургия 39 из 40", letter.body)
        self.assertIn("осталось 1", letter.body)

    def test_the_next_batch_completes_the_sorokoust(self):
        with self.captureOnCommitCallbacks(execute=True):
            mark_batch_printed(self._batch(self.sorokoust))
        mail.outbox.clear()
        with self.captureOnCommitCallbacks(execute=True):
            mark_batch_printed(self._batch(self.sorokoust))

        self.sorokoust.refresh_from_db()
        self.assertEqual(self.sorokoust.remaining_liturgies, 0)
        self.assertIsNotNone(self.sorokoust.completed_at)
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn("сорокоуст завершается", mail.outbox[0].body)

    def test_marking_the_same_batch_twice_changes_nothing(self):
        batch = self._batch(self.note, self.sorokoust)
        with self.captureOnCommitCallbacks(execute=True):
            mark_batch_printed(batch)
        with self.captureOnCommitCallbacks(execute=True):
            mark_batch_printed(batch)
        self.sorokoust.refresh_from_db()
        self.assertEqual(self.sorokoust.printed_count, 39)
        self.assertEqual(len(mail.outbox), 2)

    def test_a_batch_for_a_coming_liturgy_says_when_the_names_will_be_read(self):
        coming = timezone.localdate() + timedelta(days=3)
        with self.captureOnCommitCallbacks(execute=True):
            mark_batch_printed(self._batch(self.note, service_date=coming))
        self.assertEqual(mail.outbox[0].subject, "Ваша записка передана в алтарь")
        self.assertIn("будут помянуты", mail.outbox[0].body)
        self.note.refresh_from_db()
        self.assertEqual(self.note.first_service_date, coming)

    def test_no_letter_without_an_email(self):
        self.note.email = ""
        self.note.save()
        with self.captureOnCommitCallbacks(execute=True):
            mark_batch_printed(self._batch(self.note))
        self.assertEqual(len(mail.outbox), 0)
        self.note.refresh_from_db()
        self.assertEqual(self.note.status, Commemoration.Status.COMPLETED)


class CommemorationAdminActionTests(TempPrivateMedia, TestCase):
    def setUp(self):
        self.model_admin = CommemorationAdmin(Commemoration, admin.site)
        self.request = RequestFactory().post("/admin/commemorations/commemoration/")

    def _collect(self, queryset):
        with patch.object(self.model_admin, "message_user") as message_user:
            self.model_admin.collect_batch(self.request, queryset)
        return message_user

    def test_the_batch_takes_every_active_sorokoust(self):
        note = Commemoration.objects.create(requester_name="Анна", living_names="Марии")
        active = Commemoration.objects.create(kind=SOROKOUST, living_names="Иоанна", printed_count=35)
        Commemoration.objects.create(  # закрытый — в пачку не идёт
            kind=SOROKOUST, living_names="Петра", printed_count=40,
            status=Commemoration.Status.COMPLETED, completed_at=timezone.now(),
        )
        self._collect(Commemoration.objects.filter(pk=note.pk))
        batch = CommemorationBatch.objects.get()
        self.assertEqual(set(batch.notes.all()), {note, active})

    def test_a_week_with_only_a_sorokoust_is_still_printed(self):
        # У донора неделя без новых записок оставляла пачку «ненапечатанной»
        # навсегда, и сорокоуст стоял на месте.
        sorokoust = Commemoration.objects.create(kind=SOROKOUST, living_names="Иоанна", printed_count=35)
        self._collect(Commemoration.objects.none())
        batch = CommemorationBatch.objects.get()
        sorokoust.refresh_from_db()
        self.assertEqual(batch.status, CommemorationBatch.Status.PRINTED)
        self.assertIsNotNone(batch.printed_at)
        self.assertEqual(sorokoust.printed_count, 36)

    def test_nothing_to_collect_is_said_plainly(self):
        from django.contrib import messages

        message_user = self._collect(Commemoration.objects.none())
        self.assertEqual(CommemorationBatch.objects.count(), 0)
        self.assertEqual(message_user.call_args.kwargs["level"], messages.WARNING)

    def test_a_pdf_failure_returns_the_notes_to_the_queue(self):
        note = Commemoration.objects.create(living_names="Марии")
        with patch("commemorations.admin.render_batch_pdf", side_effect=RuntimeError("сбой")):
            self._collect(Commemoration.objects.all())
        note.refresh_from_db()
        batch = CommemorationBatch.objects.get()
        self.assertEqual(note.status, Commemoration.Status.PENDING)
        self.assertEqual(note.printed_count, 0)
        self.assertEqual(batch.status, CommemorationBatch.Status.FAILED)

    def test_a_lost_sheet_returns_the_note_to_the_queue(self):
        note = Commemoration.objects.create(living_names="Марии")
        note.mark_printed()
        with patch.object(self.model_admin, "message_user"):
            self.model_admin.return_to_queue(self.request, Commemoration.objects.all())
        note.refresh_from_db()
        self.assertEqual(note.status, Commemoration.Status.PENDING)
        self.assertEqual(note.remaining_liturgies, 1)
        self.assertIsNone(note.completed_at)

    def test_the_batch_list_marks_printed_only_once(self):
        sorokoust = Commemoration.objects.create(kind=SOROKOUST, living_names="Иоанна")
        batch = collect_batch([], service_date=date(2026, 12, 6))
        batch_admin = CommemorationBatchAdmin(CommemorationBatch, admin.site)
        with patch.object(batch_admin, "message_user"):
            batch_admin.mark_printed(self.request, CommemorationBatch.objects.all())
            batch_admin.mark_printed(self.request, CommemorationBatch.objects.all())
        sorokoust.refresh_from_db()
        batch.refresh_from_db()
        self.assertEqual(sorokoust.printed_count, 1)
        self.assertEqual(batch.status, CommemorationBatch.Status.PRINTED)

    def test_the_pdf_is_built_for_notes_with_offerings(self):
        note = Commemoration.objects.create(requester_name="Анна", living_names="Марии")
        NoteOffering.objects.create(note=note, purpose="prosphora", title="Просфора", amount=7)
        batch = collect_batch([note])
        render_batch_pdf(batch)
        batch.refresh_from_db()
        self.assertEqual(batch.status, CommemorationBatch.Status.PDF_READY)


# Админка тянет свою статику; в тестах collectstatic не запускают, поэтому
# хранилище с манифестом подменяем обычным.
PLAIN_STATIC = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
}


@override_settings(STORAGES=PLAIN_STATIC)
class AdminPagesTests(TestCase):
    """Страницы админки открываются — поля, фильтры и столбцы на месте."""

    def setUp(self):
        user = get_user_model().objects.create_superuser("nastoyatel", "n@example.com", "x")
        self.client.force_login(user)

    def test_list_and_change_pages_render(self):
        note = Commemoration.objects.create(requester_name="Анна", living_names="Марии")
        NoteOffering.objects.create(note=note, purpose="commemoration", amount=12)
        batch = collect_batch([note])
        for url in (
            reverse("admin:commemorations_commemoration_changelist"),
            reverse("admin:commemorations_commemoration_change", args=[note.pk]),
            reverse("admin:commemorations_commemorationbatch_changelist"),
            reverse("admin:commemorations_commemorationbatch_change", args=[batch.pk]),
            reverse("admin:commemorations_offering_changelist"),
            reverse("admin:commemorations_offering_add"),
        ):
            with self.subTest(url=url):
                self.assertEqual(self.client.get(url).status_code, 200)
