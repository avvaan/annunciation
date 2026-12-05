"""The fasting guidance: computed old calendar, the service schedule's level,
and a leader's own note — in that order of authority, reversed."""

from datetime import date

from services import fasting
from services.models import ServiceDay

from ministries.fasting import guidance_map, sunday_guidance
from ministries.models import FastingWeekNote

from .base import MinistryTestCase


class CalendarTests(MinistryTestCase):
    def test_orthodox_pascha(self):
        self.assertEqual(fasting.orthodox_pascha(2024), date(2024, 5, 5))
        self.assertEqual(fasting.orthodox_pascha(2025), date(2025, 4, 20))
        self.assertEqual(fasting.orthodox_pascha(2026), date(2026, 4, 12))
        self.assertEqual(fasting.orthodox_pascha(2027), date(2027, 5, 2))

    def test_holy_week_is_a_fast_and_bright_week_is_not(self):
        self.assertEqual(fasting.fasting_key(date(2026, 4, 8)), fasting.HOLY_WEEK)
        self.assertTrue(fasting.fasting_for_day(date(2026, 4, 8))["is_fast"])
        self.assertFalse(fasting.fasting_for_day(date(2026, 4, 14))["is_fast"])

    def test_the_old_calendar_dates_the_nativity_fast(self):
        # 6 December civil is 23 November old style: inside the Nativity fast.
        self.assertEqual(fasting.fasting_key(date(2026, 12, 6)), fasting.NATIVITY)
        # 10 January civil is 28 December old style: Christmastide, no fast.
        self.assertEqual(fasting.fasting_key(date(2027, 1, 10)), fasting.FAST_FREE)
        # 14 November civil is 1 November old style: an ordinary day.
        self.assertEqual(fasting.fasting_key(date(2026, 11, 14)), fasting.ORDINARY)

    def test_the_apostles_fast(self):
        self.assertEqual(fasting.fasting_key(date(2026, 6, 20)), fasting.APOSTLES)


class PrecedenceTests(MinistryTestCase):
    day = date(2026, 11, 15)  # a Sunday, ordinary by the calendar

    def test_the_calendar_when_the_schedule_says_nothing(self):
        self.assertEqual(fasting.fasting_for_date(self.day)["source"], "calendar")

    def test_a_published_service_day_with_a_level_wins(self):
        ServiceDay.objects.create(date=self.day, fasting_level="fish_wine_oil", feast_title="Память святого")
        guidance = fasting.fasting_for_date(self.day)
        self.assertEqual(guidance["source"], "service_day")
        self.assertTrue(guidance["is_fast"])
        self.assertIn("Память святого", guidance["label_ru"])

    def test_an_unpublished_day_or_the_default_level_is_ignored(self):
        ServiceDay.objects.create(date=self.day, fasting_level="strict", is_published=False)
        self.assertEqual(fasting.fasting_for_date(self.day)["source"], "calendar")
        other = date(2026, 11, 22)
        ServiceDay.objects.create(date=other, fasting_level="none")
        self.assertEqual(fasting.fasting_for_date(other)["source"], "calendar")

    def test_a_leaders_note_wins_over_both(self):
        ServiceDay.objects.create(date=self.day, fasting_level="dry")
        FastingWeekNote.objects.create(date=self.day, is_fast=False, label_ru="Праздник", note_ru="Можно всё")
        guidance = sunday_guidance(self.day)
        self.assertFalse(guidance["is_fast"])
        self.assertEqual(guidance["label"], "Праздник")

    def test_many_sundays_in_one_go(self):
        days = [date(2026, 11, 15), date(2026, 11, 29), date(2026, 12, 6)]
        result = guidance_map(days)
        self.assertEqual(set(result), set(days))
        self.assertTrue(result[date(2026, 12, 6)]["is_fast"])
