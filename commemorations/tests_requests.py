"""Просьбы о требах и карточки гостей — перенесено с донора и дописано."""

import time
from datetime import date, time as clock
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from django.conf import settings
from django.contrib import admin, messages
from django.contrib.auth import get_user_model
from django.core import mail
from django.db import IntegrityError
from django.test import RequestFactory, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone, translation
from django.utils.html import escape

from core.models import ClergyMember, Inquiry
from newsletter.models import Subscriber

from .admin import NewcomerAdmin, ServiceRequestAdmin
from .antibot import signed_timestamp
from .forms import NewcomerForm, ServiceRequestForm
from .models import Newcomer, ServiceRequest
from .newcomers import make_inquirer
from .service_requests import mark_scheduled

Type = ServiceRequest.ServiceType

# Админка тянет свою статику, а collectstatic в тестах не запускают.
PLAIN_STATIC = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
}


def valid_ts():
    return signed_timestamp(time.time() - 10)


def request_data(**overrides):
    data = {
        "requester_name": "Анна",
        "email": "anna@example.com",
        "phone": "",
        "service_type": Type.MOLEBEN,
        "address": "",
        "names": "Марии",
        "preferred_date": "",
        "preferred_time_notes": "",
        "notes": "",
        "website": "",
        "ts": valid_ts(),
    }
    data.update(overrides)
    return data


def newcomer_data(**overrides):
    data = {
        "name": "Мария Иванова",
        "email": "Maria@Example.com",
        "phone": "(904) 555-0100",
        "address": "",
        "birthday": "",
        "wants_newsletter": "on",
        "website": "",
        "ts": valid_ts(),
    }
    data.update(overrides)
    return data


# ── просьбы о требах ────────────────────────────────────────────────────────

class ServiceRequestFormTests(TestCase):
    def test_valid_moleben_request(self):
        form = ServiceRequestForm(data=request_data())
        self.assertTrue(form.is_valid(), form.errors)

    def test_house_blessing_requires_an_address(self):
        form = ServiceRequestForm(data=request_data(
            service_type=Type.HOUSE_BLESSING, names="", address=""))
        self.assertFalse(form.is_valid())
        self.assertIn("address", form.errors)

    def test_house_blessing_with_an_address_is_valid(self):
        form = ServiceRequestForm(data=request_data(
            service_type=Type.HOUSE_BLESSING, names="", address="ул. Садовая, 1"))
        self.assertTrue(form.is_valid(), form.errors)

    def test_moleben_requires_names(self):
        form = ServiceRequestForm(data=request_data(names=""))
        self.assertFalse(form.is_valid())
        self.assertIn("хотя бы одно имя", str(form.errors["names"]))

    def test_requires_email_or_phone(self):
        form = ServiceRequestForm(data=request_data(email="", phone=""))
        self.assertFalse(form.is_valid())
        self.assertIn("e-mail или телефон", str(form.non_field_errors()))

    def test_panikhida_does_not_require_an_address(self):
        form = ServiceRequestForm(data=request_data(service_type=Type.PANIKHIDA))
        self.assertTrue(form.is_valid(), form.errors)

    def test_other_requires_neither_address_nor_names(self):
        form = ServiceRequestForm(data=request_data(
            service_type=Type.OTHER, names="", notes="Перезвоните, пожалуйста."))
        self.assertTrue(form.is_valid(), form.errors)

    def test_names_are_one_per_line(self):
        form = ServiceRequestForm(data=request_data(names="Марии, Иоанна; Елены"))
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.cleaned_data["names"], "Марии\nИоанна\nЕлены")

    def test_honeypot_rejects_bots(self):
        form = ServiceRequestForm(data=request_data(website="http://spam.example"))
        self.assertFalse(form.is_valid())
        self.assertIn("website", form.errors)

    def test_an_instant_submission_is_refused(self):
        form = ServiceRequestForm(data=request_data(ts=signed_timestamp()))
        self.assertFalse(form.is_valid())
        self.assertIn("ts", form.errors)

    def test_a_forged_timestamp_is_refused(self):
        form = ServiceRequestForm(data=request_data(ts="12345"))
        self.assertFalse(form.is_valid())
        self.assertIn("ts", form.errors)


@override_settings(OFFICE_EMAIL="office@example.com")
class ServiceRequestViewTests(TestCase):
    url = reverse("requests:service_request")

    def test_get_renders_the_form(self):
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Просьба о требе")
        self.assertContains(response, 'name="service_type"')
        self.assertContains(response, 'href="/static/css/commemorations.css"')
        self.assertNotContains(response, "form-alert")

    def test_a_link_from_the_trebas_page_preselects_the_treba(self):
        response = self.client.get(self.url + "?type=house-blessing")
        self.assertEqual(response.context["form"].initial["service_type"], Type.HOUSE_BLESSING)
        self.assertRegex(response.content.decode(), r'value="house_blessing"[^>]*checked')

    def test_an_unknown_treba_in_the_link_is_ignored(self):
        response = self.client.get(self.url + "?type=nonsense")
        self.assertNotIn("service_type", response.context["form"].initial)

    def test_post_creates_the_request_and_tells_office_and_requester(self):
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(self.url, request_data(
                service_type=Type.CAR_BLESSING, names="", address="ул. Садовая, 1"))

        self.assertRedirects(response, reverse("requests:service_request_sent"))
        sr = ServiceRequest.objects.get()
        self.assertEqual(sr.service_type, Type.CAR_BLESSING)
        self.assertEqual(sr.status, ServiceRequest.Status.PENDING)
        self.assertEqual(sr.language, "ru")

        self.assertEqual(len(mail.outbox), 2)
        office = next(m for m in mail.outbox if m.to == ["office@example.com"])
        requester = next(m for m in mail.outbox if m.to == ["anna@example.com"])
        self.assertEqual(office.reply_to, ["anna@example.com"])
        self.assertIn("ул. Садовая, 1", office.body)
        self.assertIn("/admin/commemorations/servicerequest/", office.body)
        self.assertEqual(requester.subject, "Мы получили вашу просьбу о требе")

    def test_the_confirmation_shows_the_request(self):
        self.client.post(self.url, request_data(names="Марии\nИоанна"))
        response = self.client.get(reverse("requests:service_request_sent"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, ServiceRequest.objects.get().get_service_type_display())
        self.assertContains(response, "Иоанна")

    def test_the_confirmation_is_only_for_this_session(self):
        self.client.post(self.url, request_data())
        stranger = self.client.__class__()
        response = stranger.get(reverse("requests:service_request_sent"))
        self.assertRedirects(response, self.url)

    def test_bot_screening_rejection_is_shown_to_the_visitor(self):
        # ts и website скрыты: если их ошибки не показать, страница молча
        # вернётся, и человек решит, что кнопка не работает.
        response = self.client.post(self.url, request_data(ts=signed_timestamp()))
        self.assertEqual(response.status_code, 200)
        self.assertFalse(ServiceRequest.objects.exists())
        self.assertContains(response, 'class="form-alert"')
        for errors in response.context["form"].errors.values():
            for message in errors:
                self.assertContains(response, escape(message))

    def test_every_field_error_is_shown(self):
        response = self.client.post(self.url, request_data(
            service_type=Type.HOUSE_BLESSING, names="", address="", email="", phone=""))
        self.assertEqual(response.status_code, 200)
        for errors in response.context["form"].errors.values():
            for message in errors:
                self.assertContains(response, escape(message))
        self.assertEqual(len(mail.outbox), 0)

    def test_the_english_page_opens_and_keeps_its_language(self):
        self.addCleanup(translation.activate, settings.LANGUAGE_CODE)
        with translation.override("en"):
            url = reverse("requests:service_request")
        self.assertTrue(url.startswith("/en/"))
        self.assertEqual(self.client.get(url).status_code, 200)
        self.client.post(url, request_data())
        self.assertEqual(ServiceRequest.objects.get().language, "en")


class TrebasPageTests(TestCase):
    def test_the_trebas_page_leads_to_the_request_form(self):
        response = self.client.get(reverse("core:trebas"))
        self.assertContains(response, f'href="{reverse("requests:service_request")}"')
        self.assertContains(response, "Попросить о требе")


class ServiceRequestSchedulingTests(TestCase):
    def setUp(self):
        self.sr = ServiceRequest.objects.create(
            requester_name="Анна", email="anna@example.com",
            service_type=Type.HOUSE_BLESSING, address="ул. Садовая, 1",
        )

    def test_mark_scheduled_sets_the_day_and_writes_to_the_requester(self):
        priest = ClergyMember.objects.create(name="Тестовый", title="Иерей")
        with self.captureOnCommitCallbacks(execute=True):
            mark_scheduled(self.sr, scheduled_date=date(2099, 1, 19),
                           scheduled_time=clock(11, 30), assigned_clergy=priest)
        self.sr.refresh_from_db()
        self.assertEqual(self.sr.status, ServiceRequest.Status.SCHEDULED)
        self.assertEqual(self.sr.scheduled_date, date(2099, 1, 19))
        self.assertEqual(len(mail.outbox), 1)
        letter = mail.outbox[0]
        self.assertEqual(letter.to, ["anna@example.com"])
        self.assertEqual(letter.subject, "Ваша треба назначена")
        self.assertIn("19 января 2099", letter.body)
        self.assertIn("11:30", letter.body)
        self.assertIn("Иерей Тестовый", letter.body)

    def test_no_letter_without_an_email(self):
        self.sr.email = ""
        self.sr.phone = "904 555 0100"
        self.sr.save()
        with self.captureOnCommitCallbacks(execute=True):
            mark_scheduled(self.sr, scheduled_date=date(2099, 1, 19))
        self.assertEqual(len(mail.outbox), 0)


class ServiceRequestAdminTests(TestCase):
    def setUp(self):
        self.sr = ServiceRequest.objects.create(
            requester_name="Анна", email="anna@example.com",
            service_type=Type.PANIKHIDA, names="Николая",
        )
        self.model_admin = ServiceRequestAdmin(ServiceRequest, admin.site)
        self.request = RequestFactory().post("/admin/commemorations/servicerequest/")

    def _act(self, action):
        with patch.object(self.model_admin, "message_user"):
            getattr(self.model_admin, action)(self.request, ServiceRequest.objects.all())
        self.sr.refresh_from_db()
        return self.sr.status

    def test_mark_contacted(self):
        self.assertEqual(self._act("mark_contacted"), ServiceRequest.Status.CONTACTED)

    def test_mark_completed(self):
        self.assertEqual(self._act("mark_completed"), ServiceRequest.Status.COMPLETED)

    def test_mark_cancelled(self):
        self.assertEqual(self._act("mark_cancelled"), ServiceRequest.Status.CANCELLED)

    def test_becoming_scheduled_in_the_admin_sends_the_date(self):
        self.sr.status = ServiceRequest.Status.SCHEDULED
        self.sr.scheduled_date = date(2099, 1, 19)
        with self.captureOnCommitCallbacks(execute=True):
            self.model_admin.save_model(self.request, self.sr, form=None, change=True)
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ["anna@example.com"])

    def test_saving_an_already_scheduled_request_sends_nothing_again(self):
        self.sr.status = ServiceRequest.Status.SCHEDULED
        self.sr.scheduled_date = date(2099, 1, 19)
        self.sr.save()
        self.sr.admin_notes = "Позвонить накануне."
        with self.captureOnCommitCallbacks(execute=True):
            self.model_admin.save_model(self.request, self.sr, form=None, change=True)
        self.assertEqual(len(mail.outbox), 0)


# ── карточки гостей ─────────────────────────────────────────────────────────

class NewcomerFormTests(TestCase):
    def test_a_minimal_card_is_valid(self):
        form = NewcomerForm(data=newcomer_data())
        self.assertTrue(form.is_valid(), form.errors)

    def test_name_email_and_phone_are_required(self):
        for field in ("name", "email", "phone"):
            with self.subTest(field=field):
                form = NewcomerForm(data=newcomer_data(**{field: ""}))
                self.assertFalse(form.is_valid())
                self.assertIn(field, form.errors)

    def test_address_and_birthday_are_optional(self):
        form = NewcomerForm(data=newcomer_data(address="", birthday=""))
        self.assertTrue(form.is_valid(), form.errors)
        record = form.save()
        self.assertEqual(record.address, "")
        self.assertIsNone(record.birthday)

    def test_optional_fields_are_saved_when_given(self):
        form = NewcomerForm(data=newcomer_data(address="ул. Садовая, 1", birthday="1985-04-17"))
        self.assertTrue(form.is_valid(), form.errors)
        record = form.save()
        self.assertEqual(record.address, "ул. Садовая, 1")
        self.assertEqual(record.birthday, date(1985, 4, 17))

    def test_email_is_lowercased_and_name_trimmed(self):
        form = NewcomerForm(data=newcomer_data(name="  Мария Иванова  "))
        self.assertTrue(form.is_valid(), form.errors)
        record = form.save()
        self.assertEqual(record.email, "maria@example.com")
        self.assertEqual(record.name, "Мария Иванова")

    def test_the_phone_needs_enough_digits(self):
        form = NewcomerForm(data=newcomer_data(phone="позвоните"))
        self.assertFalse(form.is_valid())
        self.assertIn("phone", form.errors)

    def test_honeypot_rejects_bots(self):
        form = NewcomerForm(data=newcomer_data(website="http://spam.example"))
        self.assertFalse(form.is_valid())
        self.assertIn("website", form.errors)

    def test_newsletter_is_offered_and_checked_by_default(self):
        self.assertIn("checked", str(NewcomerForm()["wants_newsletter"]))


@override_settings(OFFICE_EMAIL="office@example.com", SITE_URL="https://parish.example")
class NewcomerViewTests(TestCase):
    url = reverse("requests:newcomer")

    def _post(self, **overrides):
        with self.captureOnCommitCallbacks(execute=True):
            return self.client.post(self.url, newcomer_data(**overrides))

    def test_get_renders_the_form(self):
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'name="phone"')
        self.assertContains(response, 'name="birthday"')
        self.assertContains(response, 'name="wants_catechesis"')

    def test_post_saves_and_writes_to_office_guest_and_newsletter(self):
        response = self._post()
        self.assertRedirects(response, reverse("requests:newcomer_thanks"))
        record = Newcomer.objects.get()
        self.assertEqual(record.name, "Мария Иванова")
        self.assertEqual(record.status, Newcomer.Status.NEW)
        self.assertEqual(record.language, "ru")
        # канцелярии + приветствие + подтверждение подписки
        self.assertEqual(len(mail.outbox), 3)
        self.assertEqual([m.to for m in mail.outbox].count(["maria@example.com"]), 2)
        office = next(m for m in mail.outbox if m.to == ["office@example.com"])
        self.assertEqual(office.reply_to, ["maria@example.com"])
        self.assertIn("/admin/commemorations/newcomer/", office.body)

    def test_the_guest_joins_the_newsletter_after_confirming(self):
        self._post()
        subscriber = Subscriber.objects.get(email="maria@example.com")
        self.assertEqual(subscriber.name, "Мария Иванова")
        self.assertFalse(subscriber.is_active)
        link = f"https://parish.example/newsletter/confirm/{subscriber.confirmation_token}/"
        self.assertTrue(any(link in m.body for m in mail.outbox))

    def test_a_confirmed_subscriber_is_neither_duplicated_nor_asked_again(self):
        Subscriber.objects.create(email="maria@example.com", name="Мария", is_active=True)
        self._post()
        self.assertEqual(Subscriber.objects.filter(email="maria@example.com").count(), 1)
        self.assertEqual(len(mail.outbox), 2)

    def test_an_unconfirmed_subscriber_is_asked_again(self):
        Subscriber.objects.create(email="maria@example.com")
        self._post()
        self.assertEqual(Subscriber.objects.count(), 1)
        self.assertEqual(Subscriber.objects.get().name, "Мария Иванова")
        self.assertEqual(len(mail.outbox), 3)

    def test_no_newsletter_without_the_tick(self):
        data = newcomer_data()
        del data["wants_newsletter"]
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(self.url, data)
        self.assertFalse(Newcomer.objects.get().wants_newsletter)
        self.assertFalse(Subscriber.objects.exists())
        self.assertEqual(len(mail.outbox), 2)

    def test_an_invalid_card_saves_nothing_and_shows_every_error(self):
        response = self._post(name="", email="", phone="")
        self.assertEqual(response.status_code, 200)
        self.assertFalse(Newcomer.objects.exists())
        self.assertEqual(len(mail.outbox), 0)
        for errors in response.context["form"].errors.values():
            for message in errors:
                self.assertContains(response, escape(message))

    def test_bot_screening_rejection_is_shown_to_the_visitor(self):
        response = self._post(ts=signed_timestamp())
        self.assertEqual(response.status_code, 200)
        self.assertFalse(Newcomer.objects.exists())
        self.assertIn("ts", response.context["form"].errors)
        for message in response.context["form"].errors["ts"]:
            self.assertContains(response, escape(message))

    def test_the_thanks_page_renders(self):
        response = self.client.get(reverse("requests:newcomer_thanks"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Спасибо, мы получили вашу карточку")

    def test_a_wish_for_catechesis_is_told_to_the_office_even_without_the_list(self):
        # ministries.Inquirer now exists; its absence is simulated.
        with patch("commemorations.newcomers._inquirer_model", return_value=None):
            self._post(wants_catechesis="on")
        record = Newcomer.objects.get()
        self.assertTrue(record.wants_catechesis)
        self.assertIsNone(record.inquirer_id)
        office = next(m for m in mail.outbox if m.to == ["office@example.com"])
        self.assertIn("оглашение", office.body)

    def test_the_english_page_opens(self):
        self.addCleanup(translation.activate, settings.LANGUAGE_CODE)
        with translation.override("en"):
            url = reverse("requests:newcomer")
        self.assertTrue(url.startswith("/en/"))
        self.assertEqual(self.client.get(url).status_code, 200)


class MakeInquirerTests(TestCase):
    """Стык с участком ministries: модели Inquirer здесь ещё нет, поэтому
    её заменяет подделка с полями донорской council.Inquirer."""

    FIELDS = ("id", "name", "phone", "email", "address", "age", "ministry", "admin_notes")

    def setUp(self):
        years_ago = date(timezone.localdate().year - 30, 1, 1)   # ровно 30 в любой день года
        self.newcomer = Newcomer.objects.create(
            name="Мария Иванова", email="maria@example.com", phone="904 555 0100",
            address="ул. Садовая, 1", birthday=years_ago, wants_catechesis=True,
        )
        self.model = MagicMock()
        self.model._meta.get_fields.return_value = [SimpleNamespace(name=n) for n in self.FIELDS]
        self.model.objects.create.return_value = SimpleNamespace(pk=41)

    def _make(self):
        with patch("commemorations.newcomers._inquirer_model", return_value=self.model):
            return make_inquirer(self.newcomer)

    def test_without_the_model_nothing_happens(self):
        # ministries.Inquirer now exists; its absence is simulated.
        with patch("commemorations.newcomers._inquirer_model", return_value=None):
            self.assertIsNone(make_inquirer(self.newcomer))
        self.newcomer.refresh_from_db()
        self.assertIsNone(self.newcomer.inquirer_id)

    def test_the_guest_is_added_with_the_fields_the_model_has(self):
        inquirer = self._make()
        self.assertEqual(inquirer.pk, 41)
        values = self.model.objects.create.call_args.kwargs
        self.assertEqual(values["name"], "Мария Иванова")
        self.assertEqual(values["phone"], "904 555 0100")
        self.assertEqual(values["email"], "maria@example.com")
        self.assertEqual(values["address"], "ул. Садовая, 1")
        self.assertEqual(values["age"], 30)
        self.assertNotIn("birthday", values)          # такого поля у модели нет
        self.assertIn(f"№{self.newcomer.pk}", values["admin_notes"])
        self.newcomer.refresh_from_db()
        self.assertEqual(self.newcomer.inquirer_id, 41)

    def test_it_is_added_only_once(self):
        self._make()
        self.model.objects.filter.return_value.first.return_value = SimpleNamespace(pk=41)
        self._make()
        self.assertEqual(self.model.objects.create.call_count, 1)

    def test_a_refusal_by_the_model_is_logged_not_raised(self):
        self.model.objects.create.side_effect = IntegrityError("ministry_id may not be NULL")
        with self.assertLogs("commemorations.newcomers", "ERROR"):
            self.assertIsNone(self._make())
        self.newcomer.refresh_from_db()
        self.assertIsNone(self.newcomer.inquirer_id)

    def test_the_card_hands_the_guest_over_after_commit(self):
        with patch("commemorations.newcomers._inquirer_model", return_value=self.model), \
                self.captureOnCommitCallbacks(execute=True):
            self.client.post(reverse("requests:newcomer"),
                             newcomer_data(wants_catechesis="on", email="other@example.com"))
        self.assertEqual(self.model.objects.create.call_count, 1)
        self.assertEqual(Newcomer.objects.get(email="other@example.com").inquirer_id, 41)


class NewcomerAdminTests(TestCase):
    def setUp(self):
        self.record = Newcomer.objects.create(
            name="Мария Иванова", email="maria@example.com", phone="9045550100",
        )
        self.model_admin = NewcomerAdmin(Newcomer, admin.site)
        self.request = RequestFactory().post("/admin/commemorations/newcomer/")

    def test_mark_contacted_updates_the_status(self):
        with patch.object(self.model_admin, "message_user"):
            self.model_admin.mark_contacted(self.request, Newcomer.objects.all())
        self.record.refresh_from_db()
        self.assertEqual(self.record.status, Newcomer.Status.CONTACTED)

    def test_earlier_first_visit_inquiries_are_shown(self):
        inquiry = Inquiry.objects.create(
            name="Мария", email="MARIA@example.com", about=Inquiry.About.CURIOUS)
        Inquiry.objects.create(name="Другой", email="other@example.com",
                               about=Inquiry.About.ORTHODOX)
        shown = str(self.model_admin.inquiries(self.record))
        self.assertIn(reverse("admin:core_inquiry_change", args=[inquiry.pk]), shown)
        self.assertNotIn("Другой", shown)

    def test_without_the_catechesis_list_the_action_says_so(self):
        # ministries.Inquirer now exists; its absence is simulated.
        with patch.object(self.model_admin, "message_user") as message_user, \
                patch("commemorations.newcomers._inquirer_model", return_value=None):
            self.model_admin.send_to_catechesis(self.request, Newcomer.objects.all())
        self.assertEqual(message_user.call_args.kwargs["level"], messages.WARNING)

    def test_age_is_counted_from_the_birthday(self):
        today = timezone.localdate()
        self.record.birthday = date(today.year - 40, 12, 31)
        self.assertEqual(self.record.age, 40 if (today.month, today.day) == (12, 31) else 39)
        self.record.birthday = None
        self.assertIsNone(self.record.age)


@override_settings(STORAGES=PLAIN_STATIC)
class RequestsAdminPagesTests(TestCase):
    def test_list_and_change_pages_render(self):
        user = get_user_model().objects.create_superuser("nastoyatel", "n@example.com", "x")
        self.client.force_login(user)
        sr = ServiceRequest.objects.create(requester_name="Анна", phone="904 555 0100",
                                           service_type=Type.OTHER)
        guest = Newcomer.objects.create(name="Мария", email="m@example.com", phone="9045550100")
        for url in (
            reverse("admin:commemorations_servicerequest_changelist"),
            reverse("admin:commemorations_servicerequest_change", args=[sr.pk]),
            reverse("admin:commemorations_newcomer_changelist"),
            reverse("admin:commemorations_newcomer_change", args=[guest.pk]),
        ):
            with self.subTest(url=url):
                self.assertEqual(self.client.get(url).status_code, 200)
