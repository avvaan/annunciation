"""Every portal page renders, for the people who use it, and the seed
commands can be run twice."""

from datetime import date, timedelta
from io import StringIO

from django.core.management import call_command
from django.urls import reverse
from django.utils import timezone

from events.models import Event
from ministries.models import (
    Catechumen, CoffeeHourParticipant, Inquirer, Ministry, MinistryDocument, MinistryPhoto, MinistryProject,
    MinistryReport, MinistryScheduleEntry, MinistryTopic, ServiceWeekend, Sponsor,
)

from .base import MinistryTestCase, add_leader, add_member, image_upload, make_ministry, make_user, next_sunday, \
    text_upload


class PortalPagesTests(MinistryTestCase):
    @classmethod
    def setUpTestData(cls):
        cls.leader = make_user("leader", first_name="Ведущая", last_name="Тестовая")
        cls.member = make_user("member", first_name="Участник")
        cls.general = make_ministry("Хор")
        cls.coffee = make_ministry("Трапеза", tracks_coffee_hour=True)
        cls.followup = make_ministry("Забота о прихожанах", tracks_attendance=True)
        cls.catechesis = make_ministry("Катехизация", tracks_catechumens=True)
        cls.fair = make_ministry("Праздники", tracks_sponsors=True)
        for ministry in (cls.general, cls.coffee, cls.followup, cls.catechesis, cls.fair):
            add_leader(ministry, cls.leader)
            add_member(ministry, cls.member)
        cls.day = timezone.localdate() + timedelta(days=7)
        cls.project = MinistryProject.objects.create(ministry=cls.general, title="Новые ноты")
        cls.report = MinistryReport.objects.create(ministry=cls.general, title="Итоги года", body="Текст")
        cls.topic = MinistryTopic.objects.create(ministry=cls.general, title="Расписание спевок", author=cls.member)
        cls.document = MinistryDocument.objects.create(ministry=cls.general, title="Устав", file=text_upload())
        cls.entry = MinistryScheduleEntry.objects.create(ministry=cls.general, date=cls.day, person=cls.member)
        cls.event = Event.objects.create(title="Спевка", date=cls.day, ministry=cls.general)
        cls.photo = MinistryPhoto.objects.create(ministry=cls.general, image=image_upload(), uploaded_by=cls.member)
        cls.volunteer = CoffeeHourParticipant.objects.create(ministry=cls.coffee, user=cls.member,
                                                             full_name="Участник", phone="000-000-0000")
        MinistryScheduleEntry.objects.create(ministry=cls.coffee, date=next_sunday(), person=cls.member)
        cls.weekend = ServiceWeekend.objects.create(ministry=cls.followup, date=next_sunday())
        Catechumen.objects.create(ministry=cls.catechesis, name="Оглашаемый", since=date(2026, 9, 1))
        Inquirer.objects.create(name="Интересующийся")
        cls.sponsor = Sponsor.objects.create(ministry=cls.fair, name="Пекарня", added_by=cls.member)

    def assertPage(self, url, contains=None):
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200, f"{url} -> {response.status_code}")
        if contains:
            self.assertContains(response, contains)
        return response

    def test_the_leaders_pages(self):
        self.client.force_login(self.leader)
        g, slug = self.general, self.general.slug
        # Supplies and the rota filler are inline forms on the ministry page
        # (POST only), so they are not in this list.
        for url in [
            reverse("ministries:ministry_list"),
            reverse("ministries:dashboard"),
            reverse("ministries:ministry_detail", args=[slug]),
            reverse("ministries:ministry_members", args=[slug]),
            reverse("ministries:ministry_edit", args=[slug]),
            reverse("ministries:project_add", args=[slug]),
            reverse("ministries:event_add", args=[slug]),
            reverse("ministries:event_edit", args=[self.event.pk]),
            reverse("ministries:document_add", args=[slug]),
            reverse("ministries:report_add", args=[slug]),
            reverse("ministries:report_detail", args=[self.report.pk]),
            reverse("ministries:task_add", args=[slug]),
            reverse("ministries:ministry_gallery", args=[slug]),
            reverse("ministries:topic_detail", args=[self.topic.pk]),
            reverse("ministries:schedule_add", args=[slug]),
            reverse("ministries:schedule_edit", args=[self.entry.pk]),
            reverse("ministries:account_approvals"),
            reverse("ministries:profile"),
            reverse("ministries:notification_settings"),
            reverse("ministries:password_change"),
            reverse("ministries:password_change_done"),
        ]:
            with self.subTest(url=url):
                self.assertPage(url)
        self.assertEqual(self.client.get(reverse("ministries:document_download", args=[self.document.pk])).status_code,
                         200)
        self.assertEqual(self.client.get(reverse("ministries:photo", args=[self.photo.pk])).status_code, 200)
        self.assertEqual(g.events.count(), 1)
        # Russian has three plural forms: 2 участника, not "2 участников".
        self.assertContains(self.client.get(reverse("ministries:ministry_detail", args=[slug])), "2 участника")

    def test_the_special_ministries(self):
        self.client.force_login(self.leader)
        coffee = self.coffee.slug
        for url in [
            reverse("ministries:ministry_detail", args=[coffee]),
            reverse("ministries:coffee_handout", args=[coffee]),
            reverse("ministries:coffee_person", args=[coffee, self.member.pk]),
            reverse("ministries:ministry_detail", args=[self.followup.slug]),
            reverse("ministries:attendance", args=[self.weekend.pk]),
            reverse("ministries:ministry_detail", args=[self.catechesis.slug]),
            reverse("ministries:ministry_detail", args=[self.fair.slug]),
            reverse("ministries:sponsors", args=[self.fair.slug]),
            reverse("ministries:sponsors_import", args=[self.fair.slug]),
            reverse("ministries:sponsor_edit", args=[self.sponsor.pk]),
        ]:
            with self.subTest(url=url):
                self.assertPage(url)
        self.assertContains(self.client.get(reverse("ministries:ministry_detail", args=[self.catechesis.slug])),
                            "Оглашаемый")

    def test_a_members_view_of_the_ministry(self):
        self.client.force_login(self.member)
        for url in [
            reverse("ministries:dashboard"),
            reverse("ministries:ministry_detail", args=[self.general.slug]),
            reverse("ministries:ministry_members", args=[self.general.slug]),
            reverse("ministries:ministry_gallery", args=[self.general.slug]),
            reverse("ministries:ministry_detail", args=[self.coffee.slug]),
            reverse("ministries:coffee_handout", args=[self.coffee.slug]),
        ]:
            with self.subTest(url=url):
                self.assertPage(url)

    def test_the_public_pages(self):
        for url in [
            reverse("ministries:ministry_list"),
            reverse("ministries:ministry_detail", args=[self.general.slug]),
            reverse("ministries:ministry_detail", args=[self.coffee.slug]),
            reverse("ministries:coffee_hour_schedule"),
            reverse("ministries:coffee_hour_schedule_print"),
            reverse("ministries:login"),
            reverse("ministries:signup"),
            reverse("ministries:account_pending"),
            reverse("ministries:password_reset"),
            reverse("ministries:password_reset_done"),
            reverse("ministries:password_reset_complete"),
        ]:
            with self.subTest(url=url):
                self.assertPage(url)
        self.assertContains(self.client.get(reverse("ministries:ministry_detail", args=[self.general.slug])),
                            "Спевка")

    def test_the_portal_pages_need_a_login(self):
        for name in ("dashboard", "profile", "account_approvals", "notification_settings"):
            with self.subTest(name=name):
                response = self.client.get(reverse(f"ministries:{name}"))
                self.assertEqual(response.status_code, 302)
                self.assertIn(reverse("ministries:login"), response["Location"])


class SeedCommandTests(MinistryTestCase):
    def test_seed_ministries_twice(self):
        call_command("seed_ministries", stdout=StringIO())
        count = Ministry.objects.count()
        self.assertGreaterEqual(count, 10)
        self.assertTrue(Ministry.objects.get(slug="trapeza").tracks_coffee_hour)
        self.assertTrue(Ministry.objects.get(slug="katekhizatsiya").is_catechists)
        call_command("seed_ministries", stdout=StringIO())
        self.assertEqual(Ministry.objects.count(), count)

    def test_seed_ministries_keeps_what_the_parish_wrote(self):
        Ministry.objects.create(name="Хор", slug="khor", description="Своё описание")
        call_command("seed_ministries", stdout=StringIO())
        self.assertEqual(Ministry.objects.get(slug="khor").description, "Своё описание")

    def test_seed_ministry_questions_twice(self):
        author = make_user("admin", is_superuser=True, is_staff=True)
        make_ministry("Хор")
        make_ministry("Алтарь")
        call_command("seed_ministry_questions", stdout=StringIO())
        call_command("seed_ministry_questions", stdout=StringIO())
        self.assertEqual(MinistryTopic.objects.count(), 2)
        self.assertTrue(all(t.is_pinned and t.author == author for t in MinistryTopic.objects.all()))
