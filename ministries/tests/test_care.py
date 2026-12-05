"""Attendance and follow-up; catechumens and inquirers; the newcomer hook."""

from datetime import date, timedelta

from django.urls import reverse

from ministries.catechesis import record_inquiry
from ministries.followup import FOLLOWUP_MISS_THRESHOLD, attendance_stats
from ministries.models import Catechumen, Inquirer, ServiceAttendance, ServiceWeekend, catechesis_ministry

from .base import MinistryTestCase, add_leader, add_member, make_ministry, make_user, next_sunday


class AttendanceTests(MinistryTestCase):
    def setUp(self):
        self.ministry = make_ministry("Забота о прихожанах", tracks_attendance=True)
        self.leader = make_user("leader")
        add_leader(self.ministry, self.leader)
        self.regular = make_user("regular", first_name="Постоянный")
        self.absent = make_user("absent", first_name="Пропавший")
        for person in (self.regular, self.absent):
            add_member(make_ministry(f"Хор {person.username}"), person)

    def test_a_leader_opens_a_weekend_and_ticks_who_came(self):
        self.client.force_login(self.leader)
        sunday = next_sunday()
        response = self.client.post(reverse("ministries:attendance_new", args=[self.ministry.slug]),
                                    {"date": sunday.isoformat(), "note": ""})
        weekend = ServiceWeekend.objects.get(ministry=self.ministry, date=sunday)
        self.assertRedirects(response, reverse("ministries:attendance", args=[weekend.pk]))
        page = self.client.get(reverse("ministries:attendance", args=[weekend.pk]))
        self.assertContains(page, "Постоянный")
        self.client.post(reverse("ministries:attendance", args=[weekend.pk]),
                         {"saturday": [str(self.regular.pk)], "sunday": [str(self.regular.pk)]})
        mark = ServiceAttendance.objects.get(weekend=weekend, user=self.regular)
        self.assertTrue(mark.saturday and mark.sunday)
        self.assertFalse(ServiceAttendance.objects.filter(weekend=weekend, user=self.absent).exists())

    def test_someone_missing_three_weekends_needs_a_call(self):
        first = next_sunday() - timedelta(weeks=5)
        weekends = [ServiceWeekend.objects.create(ministry=self.ministry, date=first + timedelta(weeks=i))
                    for i in range(4)]
        ServiceAttendance.objects.create(weekend=weekends[0], user=self.absent, sunday=True)
        for weekend in weekends:
            ServiceAttendance.objects.create(weekend=weekend, user=self.regular, sunday=True)
        stats = {s["user"].username: s for s in attendance_stats(self.ministry)}
        self.assertEqual(stats["absent"]["miss_streak"], 3)
        self.assertGreaterEqual(stats["absent"]["miss_streak"], FOLLOWUP_MISS_THRESHOLD)
        self.assertTrue(stats["absent"]["needs_followup"])
        self.assertFalse(stats["regular"]["needs_followup"])
        self.client.force_login(self.leader)
        page = self.client.get(reverse("ministries:ministry_detail", args=[self.ministry.slug]))
        self.assertContains(page, "Пропавший")

    def test_only_members_tick(self):
        weekend = ServiceWeekend.objects.create(ministry=self.ministry, date=next_sunday())
        self.client.force_login(make_user("stranger"))
        self.client.post(reverse("ministries:attendance", args=[weekend.pk]), {"sunday": [str(self.regular.pk)]})
        self.assertFalse(ServiceAttendance.objects.exists())


class CatechesisTests(MinistryTestCase):
    def setUp(self):
        self.ministry = make_ministry("Катехизация", tracks_catechumens=True)
        self.leader = make_user("leader")
        add_leader(self.ministry, self.leader)

    def test_the_catechism_ministry_is_found(self):
        make_ministry("Хор")
        self.assertEqual(catechesis_ministry(), self.ministry)

    def test_an_enquiry_lands_with_the_catechists(self):
        inquirer = record_inquiry("Гость Тестовый", phone="000", email="guest@example.org", age=30, message="Хочу креститься")
        self.assertEqual(inquirer.ministry, self.ministry)
        self.client.force_login(self.leader)
        page = self.client.get(reverse("ministries:ministry_detail", args=[self.ministry.slug]))
        self.assertContains(page, "Гость Тестовый")

    def test_receiving_an_inquirer_is_idempotent(self):
        inquirer = record_inquiry("Гость Тестовый")
        first = inquirer.make_catechumen()
        second = inquirer.make_catechumen()
        self.assertEqual(first, second)
        self.assertEqual(Catechumen.objects.count(), 1)
        self.assertEqual(inquirer.status, Inquirer.STATUS_CATECHUMEN)

    def test_the_leader_receives_contacts_and_archives_through_the_page(self):
        new = record_inquiry("Первый")
        other = record_inquiry("Второй")
        self.client.force_login(self.leader)
        self.client.post(reverse("ministries:inquirer_contacted", args=[other.pk]))
        self.client.post(reverse("ministries:inquirer_receive", args=[new.pk]))
        new.refresh_from_db()
        other.refresh_from_db()
        self.assertTrue(new.is_catechumen)
        self.assertEqual(other.status, Inquirer.STATUS_CONTACTED)
        self.client.post(reverse("ministries:inquirer_archive", args=[other.pk]))
        other.refresh_from_db()
        self.assertEqual(other.status, Inquirer.STATUS_ARCHIVED)

    def test_a_catechumen_is_added_by_hand(self):
        self.client.force_login(self.leader)
        self.client.post(reverse("ministries:catechumen_add", args=[self.ministry.slug]),
                         {"name": "Оглашаемая", "since": "2026-09-01", "email": "", "note": ""})
        self.assertTrue(Catechumen.objects.filter(ministry=self.ministry, name="Оглашаемая").exists())

    def test_catechumens_are_for_members_only(self):
        Catechumen.objects.create(ministry=self.ministry, name="Оглашаемая", since=date(2026, 9, 1))
        response = self.client.get(reverse("ministries:ministry_detail", args=[self.ministry.slug]))
        self.assertNotContains(response, "Оглашаемая")

    def test_the_coffee_hour_never_shows_catechumens(self):
        coffee = make_ministry("Трапеза", tracks_coffee_hour=True, tracks_catechumens=True)
        self.assertFalse(coffee.shows_catechumens)

    def test_the_newcomer_card_hook_creates_an_inquirer(self):
        """commemorations.newcomers.make_inquirer, against the real model."""
        from commemorations.models import Newcomer
        from commemorations.newcomers import make_inquirer

        newcomer = Newcomer.objects.create(name="Гость Тестовый", email="guest@example.org", phone="000",
                                           wants_catechesis=True)
        inquirer = make_inquirer(newcomer)
        self.assertIsInstance(inquirer, Inquirer)
        self.assertEqual(inquirer.ministry, self.ministry)
        self.assertIn(str(newcomer.pk), inquirer.admin_notes)
        self.assertEqual(make_inquirer(newcomer), inquirer)  # idempotent
