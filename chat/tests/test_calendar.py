# -*- coding: utf-8 -*-
"""The church calendar the bot reads dates from: the old (Julian) calendar,
the great feasts, the fasts, and the parish's own schedule on top."""
from datetime import date, time, timedelta
from unittest.mock import MagicMock, patch

from django.core.cache import cache
from django.test import override_settings

from services.models import ServiceDay, ServiceItem, ServiceType

from chat import church_calendar as cal
from chat.knowledge import church_calendar

from .helpers import OfflineTestCase


class OldCalendarTests(OfflineTestCase):
    """The parish keeps the old calendar: thirteen days behind the civil one."""

    def test_old_style_date_of_a_civil_day(self):
        self.assertEqual(cal.old_style(date(2026, 9, 11)), date(2026, 8, 29))

    def test_the_church_date_is_written_in_both_languages(self):
        self.assertEqual(cal.church_date_display(date(2026, 9, 11), "en"), "29 August")
        self.assertEqual(cal.church_date_display(date(2026, 9, 11), "ru"), "29 августа")

    def test_christmas_is_kept_on_january_7(self):
        feasts = cal.great_feasts(date(2026, 12, 20), 3)
        nativity = next(f for f in feasts if f["church_date"] == date(2026, 12, 25))
        self.assertEqual(nativity["civil_date"], date(2027, 1, 7))

    def test_christmas_is_found_from_the_first_days_of_january(self):
        first = cal.great_feasts(date(2027, 1, 2), 1)[0]
        self.assertEqual(first["civil_date"], date(2027, 1, 7))
        self.assertIn("Рождество", first["name_ru"])

    def test_the_beheading_had_not_passed_on_september_5(self):
        """29 August in the church calendar is 11 September — still ahead."""
        upcoming = [f["civil_date"] for f in cal.great_feasts(date(2026, 9, 5), 3)]
        self.assertIn(date(2026, 9, 11), upcoming)

    def test_pascha_and_the_movable_feasts(self):
        self.assertEqual(cal.orthodox_pascha(2026), date(2026, 4, 12))
        self.assertEqual(cal.orthodox_pascha(2027), date(2027, 5, 2))
        feasts = cal.great_feasts(date(2026, 4, 1), 6)
        pascha = next(f for f in feasts if f["civil_date"] == date(2026, 4, 12))
        self.assertTrue(pascha["movable"])
        palm = next(f for f in feasts if f["civil_date"] == date(2026, 4, 5))
        self.assertTrue(palm["movable"])

    def test_the_patronal_feast_is_marked(self):
        feasts = cal.great_feasts(date(2027, 3, 1), 4)
        annunciation = next(f for f in feasts if f["church_date"] == date(2027, 3, 25))
        self.assertEqual(annunciation["civil_date"], date(2027, 4, 7))
        self.assertTrue(annunciation["patronal"])
        self.assertIn("престольный", annunciation["name_ru"])

    @override_settings(PARISH_PATRONAL_FEAST=None)
    def test_the_patronal_mark_can_be_turned_off(self):
        feasts = cal.great_feasts(date(2027, 3, 1), 4)
        self.assertFalse(any(f["patronal"] for f in feasts))


class FastingTests(OfflineTestCase):
    def test_wednesday_and_friday(self):
        self.assertEqual(cal.fasting_key(date(2026, 10, 14)), cal.WED_FRI)   # a Wednesday
        self.assertEqual(cal.fasting_key(date(2026, 10, 15)), cal.ORDINARY)  # a Thursday

    def test_the_nativity_fast(self):
        self.assertEqual(cal.fasting_key(date(2026, 12, 5)), cal.NATIVITY)
        self.assertEqual(cal.fasting_key(date(2027, 1, 3)), cal.NATIVITY_STRICT)
        self.assertEqual(cal.fasting_key(date(2027, 1, 7)), cal.CHRISTMASTIDE)

    def test_great_lent_holy_week_and_bright_week(self):
        self.assertEqual(cal.fasting_key(date(2026, 3, 4)), cal.GREAT_LENT)
        self.assertEqual(cal.fasting_key(date(2026, 4, 10)), cal.HOLY_WEEK)  # Great Friday
        self.assertEqual(cal.fasting_key(date(2026, 4, 15)), cal.BRIGHT_WEEK)

    def test_the_annunciation_allows_fish_even_in_holy_week(self):
        # 2026: the Annunciation (7 April civil) falls on Great Tuesday.
        self.assertEqual(cal.fasting_key(date(2026, 4, 7)), cal.ANNUNCIATION)

    def test_one_day_fasts(self):
        self.assertEqual(cal.fasting_key(date(2026, 9, 11)), cal.BEHEADING)
        self.assertEqual(cal.fasting_key(date(2026, 9, 27)), cal.CROSS)

    def test_the_dormition_and_apostles_fasts(self):
        self.assertEqual(cal.fasting_key(date(2026, 8, 20)), cal.DORMITION)
        self.assertEqual(cal.fasting_key(date(2026, 6, 10)), cal.APOSTLES)

    def test_every_key_has_guidance_in_both_languages(self):
        day = date(2026, 1, 1)
        for offset in range(366):
            info = cal.fasting_for_day(day + timedelta(days=offset))
            self.assertTrue(info["label_ru"] and info["label_en"])


class DescribeDayTests(OfflineTestCase):
    def setUp(self):
        super().setUp()
        self.liturgy = ServiceType.objects.create(name="Литургия")
        self.vigil = ServiceType.objects.create(name="Всенощное бдение", order=1)

    def test_a_day_is_described_even_with_no_network(self):
        day = cal.describe_day(date(2026, 9, 11))
        self.assertEqual(day["church_date"], "29 August (old style)")
        self.assertIn("Beheading", day["great_feast"])
        self.assertEqual(day["saints"], "")
        self.assertIn("computed", day["fast_source"])

    def test_orthocal_enriches_the_day(self):
        fake = MagicMock()
        fake.json.return_value = {
            "summary_title": "Beheading of the Glorious Prophet",
            "readings": [{"display": "Mark 6.14-30"}],
            "fast_level_desc": "Strict Fast",
        }
        with patch("chat.church_calendar.requests.get", return_value=fake) as get:
            day = cal.describe_day(date(2026, 9, 11))
            cal.describe_day(date(2026, 9, 11))
        self.assertEqual(day["saints"], "Beheading of the Glorious Prophet")
        self.assertEqual(day["readings"], ["Mark 6.14-30"])
        self.assertEqual(get.call_count, 1, "the feed is cached per day")

    @override_settings(CHAT_ORTHOCAL_URL="")
    def test_orthocal_can_be_turned_off(self):
        with patch("chat.church_calendar.requests.get") as get:
            cal.describe_day(date(2026, 9, 11))
        get.assert_not_called()

    def test_a_dead_feed_is_not_retried_for_every_message(self):
        with patch("chat.church_calendar.requests.get", side_effect=OSError("down")) as get:
            cal.orthocal_day(date(2026, 9, 11))
            cal.orthocal_day(date(2026, 9, 11))
        self.assertEqual(get.call_count, 1)

    def test_the_parish_schedule_comes_first(self):
        sd = ServiceDay.objects.create(date=date(2026, 9, 11), feast_title="Усекновение главы",
                                       is_major=True, fasting_level="strict", note="Крестный ход")
        ServiceItem.objects.create(day=sd, service_type=self.liturgy, time=time(9, 0))
        day = cal.describe_days(date(2026, 9, 11), 1)[0]
        self.assertEqual(day["parish_feast"], "Усекновение главы")
        self.assertEqual(day["services"], ["09:00 Литургия"])
        self.assertEqual(day["fast_source"], "the parish schedule")
        self.assertIn("strict fast", day["fast"])
        self.assertEqual(day["parish_note"], "Крестный ход")

    def test_an_unpublished_day_is_not_shown(self):
        sd = ServiceDay.objects.create(date=date(2026, 9, 12), is_published=False)
        ServiceItem.objects.create(day=sd, service_type=self.vigil, time=time(18, 0))
        self.assertEqual(cal.describe_days(date(2026, 9, 12), 1)[0]["services"], [])

    def test_the_default_fasting_level_does_not_override(self):
        ServiceDay.objects.create(date=date(2026, 12, 4), fasting_level="none")
        day = cal.describe_days(date(2026, 12, 4), 1)[0]
        self.assertIn("computed", day["fast_source"])


class ChurchCalendarToolTests(OfflineTestCase):
    def test_the_tool_returns_both_dates(self):
        out = church_calendar("2026-09-11", 1)
        self.assertEqual(out["days"][0]["civil_date"], "2026-09-11")
        self.assertEqual(out["days"][0]["church_date_ru"], "29 августа (ст. ст.)")

    def test_a_bad_date_is_reported_not_raised(self):
        self.assertIn("error", church_calendar("next tuesday", 3))

    def test_the_window_is_capped(self):
        self.assertEqual(len(church_calendar("2026-09-01", 500)["days"]), cal.MAX_WINDOW_DAYS)
        self.assertEqual(len(church_calendar("2026-09-01", 0)["days"]), 7)

    def test_orthocal_is_asked_for_the_first_week_only(self):
        cache.clear()
        with patch("chat.church_calendar.orthocal_day", return_value=None) as orthocal:
            church_calendar("2026-09-01", 30)
        self.assertEqual(orthocal.call_count, 7)

    def test_it_defaults_to_today(self):
        from django.utils import timezone

        out = church_calendar("", 1)
        self.assertEqual(out["days"][0]["civil_date"], timezone.localdate().isoformat())
