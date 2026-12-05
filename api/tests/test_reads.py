# -*- coding: utf-8 -*-
"""The reads: the church day, the schedule, announcements, news, the parish
facts and the trebas — each in the asked language, from what the site shows.
Adapted from St Nina's api/tests.py."""
from datetime import time, timedelta
from unittest.mock import patch

from django.test import override_settings
from django.utils import timezone

from core.models import Announcement, ClergyMember, SiteSettings
from events.models import Event
from news.models import NewsPost
from services.models import (RecurringServiceItem, RecurringServiceRule, ServiceDay, ServiceItem,
                             ServiceType)

from chat import integrations

from .helpers import ApiTestCase

SITE = "https://parish.example.org"


def _service_day(day, *services, **fields):
    entry = ServiceDay.objects.create(date=day, **fields)
    for i, (clock, name) in enumerate(services):
        kind, _ = ServiceType.objects.get_or_create(name=name)
        ServiceItem.objects.create(day=entry, service_type=kind, time=clock, order=i)
    return entry


def _weekly_rule(weekday, clock, name):
    kind, _ = ServiceType.objects.get_or_create(name=name)
    rule = RecurringServiceRule.objects.create(title=name, weekday=weekday)
    RecurringServiceItem.objects.create(rule=rule, service_type=kind, time=clock)
    return rule


class IndexTests(ApiTestCase):
    def test_lists_what_is_there(self):
        data = self.get("index").json()
        self.assertEqual(data["version"], 1)
        self.assertIn("today", data["endpoints"])
        self.assertIn("news", data["endpoints"])
        # The site does not take treba requests yet.
        self.assertNotIn("service-requests", data["endpoints"])


class TodayTests(ApiTestCase):
    def test_old_style_date_is_thirteen_days_behind(self):
        en = self.get("today", date="2026-10-10", lang="en").json()
        self.assertEqual(en["date"], "2026-10-10")
        self.assertEqual(en["church_date"]["iso"], "2026-09-27")
        self.assertEqual(en["church_date"]["display"], "27 September")
        self.assertEqual(en["lang"], "en")

    def test_russian_is_the_default(self):
        data = self.get("today", date="2026-10-10").json()
        self.assertEqual(data["lang"], "ru")
        self.assertEqual(data["church_date"]["display"], "27 сентября")
        self.assertEqual(data["weekday"], "Суббота")
        self.assertRegex(data["fast"]["label"], "[а-яА-Я]")

    def test_great_feast_is_named_in_both_languages(self):
        # The Nativity of Christ, 25 December old style = 7 January.
        en = self.get("today", date="2027-01-07", lang="en").json()
        ru = self.get("today", date="2027-01-07").json()
        self.assertEqual(en["feast"], "The Nativity of Christ (Christmas)")
        self.assertEqual(ru["feast"], "Рождество Христово")
        self.assertFalse(en["fast"]["is_fast"])

    def test_the_patronal_feast_is_marked(self):
        # The Annunciation, 25 March old style = 7 April.
        data = self.get("today", date="2027-04-07").json()
        self.assertTrue(data["patronal"])
        self.assertIn("Благовещение", data["feast"])
        self.assertIn("престольный", data["feast"])

    def test_an_ordinary_day_has_no_feast_but_lists_the_next(self):
        data = self.get("today", date="2026-10-10").json()
        self.assertEqual(data["feast"], "")
        self.assertTrue(data["next_feasts"])
        self.assertGreater(data["next_feasts"][0]["date"], "2026-10-10")

    def test_the_parish_schedule_gives_the_services_and_its_fast_wins(self):
        day = timezone.localdate() + timedelta(days=2)
        _service_day(day, (time(9, 0), "Часы"), (time(9, 30), "Литургия"),
                     feast_title="Память святого", fasting_level="strict")
        data = self.get("today", date=day.isoformat()).json()
        self.assertEqual([s["title"] for s in data["services"]], ["Часы", "Литургия"])
        self.assertEqual(data["services"][1]["starts_at"], f"{day.isoformat()}T09:30")
        self.assertEqual(data["feast_title"], "Память святого")
        self.assertEqual(data["fast"]["source"], "parish")
        self.assertEqual(data["fast"]["label"], "Строгий пост")
        self.assertTrue(data["fast"]["is_fast"])

    def test_an_unpublished_day_shows_nothing(self):
        day = timezone.localdate() + timedelta(days=2)
        _service_day(day, (time(9, 30), "Литургия"), is_published=False)
        self.assertEqual(self.get("today", date=day.isoformat()).json()["services"], [])

    def test_next_service_comes_from_the_schedule(self):
        day = timezone.localdate() + timedelta(days=1)
        _service_day(day, (time(17, 0), "Всенощное бдение"))
        service = self.get("today").json()["next_service"]
        self.assertEqual(service["title"], "Всенощное бдение")
        self.assertEqual(service["starts_at"], f"{day.isoformat()}T17:00")
        self.assertNotIn("from_weekly_schedule", service)

    def test_next_service_falls_back_to_the_weekly_round(self):
        day = timezone.localdate() + timedelta(days=2)
        _weekly_rule(day.weekday(), time(10, 0), "Литургия")
        service = self.get("today").json()["next_service"]
        self.assertTrue(service["from_weekly_schedule"])
        self.assertEqual(service["date"], day.isoformat())

    def test_the_weekly_round_does_not_fill_a_day_the_secretary_cleared(self):
        today = timezone.localdate()
        cleared, later = today + timedelta(days=1), today + timedelta(days=3)
        ServiceDay.objects.create(date=cleared, is_published=False)
        _weekly_rule(cleared.weekday(), time(10, 0), "Литургия")
        _weekly_rule(later.weekday(), time(18, 0), "Вечерня")
        self.assertEqual(self.get("today").json()["next_service"]["date"], later.isoformat())

    def test_no_next_service_for_another_day(self):
        self.assertIsNone(self.get("today", date="2026-10-10").json()["next_service"])

    def test_a_bad_date_falls_back_to_today(self):
        data = self.get("today", date="not-a-date").json()
        self.assertEqual(data["date"], timezone.localdate().isoformat())

    def test_the_saints_feed_is_not_asked_about_distant_days(self):
        with patch("chat.church_calendar.orthocal_day", return_value=None) as feed:
            self.get("today", date="2031-01-01")
            feed.assert_not_called()
            self.get("today")
            feed.assert_called_once()

    def test_reads_are_cacheable(self):
        self.assertEqual(self.get("today")["Cache-Control"], "public, max-age=300")


class ServicesTests(ApiTestCase):
    def test_the_schedule_carries_church_dates_fasts_and_services(self):
        today = timezone.localdate()
        _service_day(today + timedelta(days=1), (time(9, 30), "Литургия"),
                     feast_title="Праздник", is_major=True, fasting_level="fish_wine_oil")
        _service_day(today + timedelta(days=2), (time(18, 0), "Вечерня"), is_published=False)
        data = self.get("services", days=30).json()
        self.assertEqual(len(data["schedule"]), 1)
        day = data["schedule"][0]
        self.assertEqual(day["services"][0]["title"], "Литургия")
        self.assertTrue(day["is_major"])
        self.assertEqual(day["fasting"]["level"], "fish_wine_oil")
        self.assertEqual(day["fasting"]["tier"], "light")
        self.assertEqual(day["church_date"]["iso"],
                         (today + timedelta(days=1) - timedelta(days=13)).isoformat())

    def test_an_empty_schedule_still_gives_the_weekly_round(self):
        _weekly_rule(6, time(9, 30), "Литургия")
        ru = self.get("services").json()
        self.assertEqual(ru["schedule"], [])
        self.assertEqual(ru["weekly"], [{"weekday": 7, "day": "Воскресенье", "services": [
            {"time": "09:30", "title": "Литургия", "note": ""}]}])

    def test_days_are_bounded(self):
        today = timezone.localdate()
        _service_day(today + timedelta(days=100), (time(9, 30), "Литургия"))
        _service_day(today + timedelta(days=130), (time(9, 30), "Литургия"))
        data = self.get("services", days=9999).json()
        self.assertEqual(data["days"], 120)
        self.assertEqual(len(data["schedule"]), 1)
        self.assertEqual(self.get("services", days="lots").json()["days"], 60)

    def test_parish_events_in_the_window_come_along(self):
        today = timezone.localdate()
        Event.objects.create(title="Приходская трапеза", date=today + timedelta(days=3),
                             time=time(13, 0), location="Церковный зал")
        Event.objects.create(title="Далёкое событие", date=today + timedelta(days=90))
        Event.objects.create(title="Скрытое", date=today + timedelta(days=3), is_active=False)
        events = self.get("services", days=30).json()["events"]
        self.assertEqual([(e["title"], e["time"], e["location"]) for e in events],
                         [("Приходская трапеза", "13:00", "Церковный зал")])
        self.assertTrue(events[0]["url"].endswith("/events/"))


class AnnouncementTests(ApiTestCase):
    def test_announcements_in_each_language(self):
        Announcement.objects.all().delete()
        Announcement.objects.create(title_ru="Спевка", title_en="Choir practice",
                                    content_ru="После литургии.", content_en="After Liturgy.")
        Announcement.objects.create(title="Старое объявление", content="—", is_active=False)
        ru = self.get("announcements").json()["announcements"]
        en = self.get("announcements", lang="en").json()["announcements"]
        self.assertEqual([a["title"] for a in ru], ["Спевка"])
        self.assertEqual(en[0]["title"], "Choir practice")
        self.assertEqual(en[0]["text"], "After Liturgy.")

    def test_english_falls_back_to_russian(self):
        Announcement.objects.all().delete()
        Announcement.objects.create(title_ru="Только по-русски", content_ru="Текст.")
        self.assertEqual(self.get("announcements", lang="en").json()["announcements"][0]["title"],
                         "Только по-русски")


@override_settings(SITE_URL=SITE)
class NewsTests(ApiTestCase):
    def test_list_and_detail_are_cleaned(self):
        NewsPost.objects.create(
            title="Праздник", slug="feast-day", summary="Приглашаем всех.",
            content='<p>Приходите <script>alert(1)</script><a href="/schedule/">смотреть</a></p>'
                    '<img src="/media/news/a.jpg" onerror="x()">')
        NewsPost.objects.create(title="Черновик", slug="draft", content="x", is_published=False)
        NewsPost.objects.create(title="Позже", slug="later", content="x",
                                published_at=timezone.now() + timedelta(days=3))

        listing = self.get("news").json()
        self.assertEqual([n["slug"] for n in listing["news"]], ["feast-day"])
        self.assertEqual(listing["news"][0]["summary"], "Приглашаем всех.")
        self.assertEqual(listing["news"][0]["url"], f"{SITE}/news/feast-day/")
        self.assertEqual(self.get("news", lang="en").json()["news"][0]["url"],
                         f"{SITE}/en/news/feast-day/")

        html = self.get("news_detail", "feast-day").json()["news"]["html"]
        self.assertNotIn("<script", html)
        self.assertNotIn("onerror", html)
        self.assertIn(f'href="{SITE}/schedule/"', html)
        self.assertIn(f'src="{SITE}/media/news/a.jpg"', html)
        self.assertEqual(self.get("news_detail", "draft").status_code, 404)
        self.assertEqual(self.get("news_detail", "later").status_code, 404)

    def test_a_missing_page_is_404(self):
        self.assertEqual(self.get("news", page=7).status_code, 404)

    def test_without_the_news_app_the_endpoint_says_so(self):
        gone = dict(integrations.SOURCES["news"], model="nope.Thing")
        with patch.dict(integrations.SOURCES, {"news": gone}):
            resp = self.get("news")
            self.assertEqual(resp.status_code, 404)
            self.assertFalse(resp.json()["ok"])
            self.assertNotIn("news", self.get("index").json()["endpoints"])


@override_settings(SITE_URL=SITE)
class ParishTests(ApiTestCase):
    def setUp(self):
        super().setUp()
        site = SiteSettings.get_solo()
        site.phone = "+1 (555) 010-0199"
        site.email = "office@example.org"
        site.save()
        ClergyMember.objects.create(name="о. Иоанн Пример", title_ru="Настоятель",
                                    title_en="Rector", photo="clergy/rector.jpg")

    def test_facts_clergy_and_links(self):
        data = self.get("parish").json()
        self.assertEqual(data["phone"], "+1 (555) 010-0199")
        self.assertEqual(data["phone_tel"], "+15550100199")
        self.assertEqual(data["email"], "office@example.org")
        self.assertEqual(data["clergy"][0]["title"], "Настоятель")
        self.assertEqual(data["clergy"][0]["photo"], f"{SITE}/media/clergy/rector.jpg")
        self.assertEqual(data["links"]["commemorations"], f"{SITE}/commemorations/")
        self.assertEqual(data["links"]["news"], f"{SITE}/news/")
        self.assertEqual(data["website"], f"{SITE}/")
        self.assertEqual(data["name"], SiteSettings.get_solo().parish_name)

    def test_english_links_carry_the_prefix(self):
        data = self.get("parish", lang="en").json()
        self.assertEqual(data["clergy"][0]["title"], "Rector")
        self.assertEqual(data["links"]["donation"], f"{SITE}/en/donation/")
        self.assertEqual(data["website"], f"{SITE}/en/")

    def test_cached_for_an_hour(self):
        self.assertEqual(self.get("parish")["Cache-Control"], "public, max-age=3600")

    @override_settings(SITE_URL="")
    def test_without_site_url_the_request_address_is_used(self):
        data = self.get("parish").json()
        self.assertEqual(data["links"]["contact"], "http://testserver/contact/")


class ServiceTypeTests(ApiTestCase):
    def test_the_trebas_the_site_describes(self):
        types = {t["key"]: t for t in self.get("service_types").json()["service_types"]}
        self.assertEqual(types["baptism"]["title"], "Крещение")
        self.assertTrue(types["baptism"]["text"])
        self.assertTrue(types["panikhida"]["url"].endswith("/trebas/#panikhida"))

    def test_no_request_types_while_the_site_takes_no_requests(self):
        data = self.get("service_types").json()
        self.assertFalse(data["requests_open"])
        self.assertEqual(data["request_types"], [])
