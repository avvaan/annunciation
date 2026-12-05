# -*- coding: utf-8 -*-
"""What the bot knows: the fixed facts, the live snapshot, and the searchable
public site — and that nothing private is reachable."""
from datetime import date, time, timedelta
from unittest.mock import patch

from django.utils import timezone, translation

from building.models import BuildingProject, BuildingProjectUpdate
from commemorations.models import Commemoration
from core.models import Announcement, ClergyMember, ContactMessage, Inquiry, PageText, SiteSettings
from ministries.models import Ministry
from services.models import RecurringServiceItem, RecurringServiceRule, ServiceDay, ServiceItem, ServiceType

from chat.knowledge import MAX_ARTICLE_CHARS, live_context, parish_facts, read_article, search_site

from .helpers import OfflineTestCase


def _site(**fields):
    site = SiteSettings.get_solo()
    for k, v in fields.items():
        setattr(site, k, v)
    site.save()
    return site


class ParishFactsTests(OfflineTestCase):
    def test_the_facts_come_from_site_settings(self):
        _site(address="100 Example Street", phone="+1 555 0100", email="office@example.org")
        facts = parish_facts()
        self.assertIn("100 Example Street", facts)
        self.assertIn("+1 555 0100", facts)
        self.assertIn("office@example.org", facts)
        self.assertIn("Orthodox Church in America", facts)

    def test_the_old_calendar_is_stated(self):
        self.assertIn("OLD (JULIAN) CALENDAR", parish_facts())

    def test_the_key_pages_include_the_online_forms(self):
        from chat.knowledge import key_page_links

        links = key_page_links()
        self.assertIn("/commemorations/", links)
        self.assertIn("/trebas/request/", links)
        with translation.override("en"):
            self.assertIn("/en/trebas/request/", key_page_links())

    def test_no_other_parish_leaks_in(self):
        facts = parish_facts().lower()
        for word in ("nina", "нина"):
            self.assertNotIn(word, facts)


class KnowledgeSearchTests(OfflineTestCase):
    def test_finds_a_parish_page(self):
        refs = [r["ref"] for r in search_site("расписание")]
        self.assertIn("page:schedule", refs)

    def test_finds_a_page_in_english_too(self):
        refs = [r["ref"] for r in search_site("schedule of services")]
        self.assertIn("page:schedule", refs)

    def test_finds_a_treba_by_an_inflected_word(self):
        refs = [r["ref"] for r in search_site("крещения")]
        self.assertIn("treba:baptism", refs)

    def test_finds_the_commemoration_page(self):
        refs = [r["ref"] for r in search_site("сорокоуст")]
        self.assertIn("page:commemorations", refs)

    def test_finds_a_building_update(self):
        project = BuildingProject.get_solo()
        BuildingProjectUpdate.objects.create(project=project, date=date(2026, 5, 1),
                                             title="Залит фундамент", body="<p>Фундамент готов.</p>")
        refs = [r["ref"] for r in search_site("фундамент")]
        self.assertTrue(any(r.startswith("building:") for r in refs))

    def test_a_private_ministry_is_not_searchable(self):
        Ministry.objects.create(name="Хор прихода", slug="hor", description="Поём на литургии.")
        Ministry.objects.create(name="Совет казначеев", slug="kazna", description="Закрытое.",
                                is_private=True)
        refs = [r["ref"] for r in search_site("хор")]
        self.assertIn("ministry:hor", refs)
        self.assertNotIn("ministry:kazna", [r["ref"] for r in search_site("казначеев")])

    def test_every_result_carries_a_url(self):
        for r in search_site("храм church"):
            self.assertTrue(r["url"], r)

    def test_links_follow_the_active_language(self):
        with translation.override("en"):
            urls = [r["url"] for r in search_site("schedule")]
        self.assertTrue(any(u.startswith("/en/") for u in urls), urls)
        with translation.override("ru"):
            urls = [r["url"] for r in search_site("расписание")]
        self.assertTrue(all(not u.startswith("/en/") for u in urls), urls)

    def test_empty_query_returns_nothing(self):
        self.assertEqual(search_site(""), [])
        self.assertEqual(search_site("и в на"), [])

    def test_limit_is_clamped(self):
        self.assertLessEqual(len(search_site("храм приход church", limit=500)), 10)
        self.assertLessEqual(len(search_site("храм приход church", limit="x")), 6)

    def test_submitted_notes_and_messages_are_never_searchable(self):
        """Private submissions are not indexed at all, whatever they contain."""
        Commemoration.objects.create(kind=Commemoration.Kind.LITURGY, living_names="Зосимы",
                                     email="someone@example.com")
        ContactMessage.objects.create(name="Гость", email="guest@example.com", message="Зосимы")
        Inquiry.objects.create(name="Гость", about=Inquiry.About.choices[0][0], message="Зосимы")
        self.assertEqual(search_site("Зосимы"), [])


class KnowledgeReadTests(OfflineTestCase):
    def test_reads_a_treba(self):
        out = read_article("treba:baptism")
        self.assertEqual(out["title"], "Крещение")
        self.assertTrue(out["url"].endswith("#baptism"))
        self.assertTrue(out["text"])

    def test_an_edited_treba_text_wins(self):
        PageText.objects.create(page="trebas", block="baptism", body="<p>Свой текст настоятеля.</p>")
        self.assertIn("Свой текст настоятеля.", read_article("treba:baptism")["text"])

    def test_reads_a_page_with_its_edited_blocks(self):
        PageText.objects.create(page="history", block="intro", body="<p>Приход основан давно.</p>")
        out = read_article("page:history")
        self.assertIn("Приход основан давно.", out["text"])

    def test_reads_the_schedule_page_from_the_schedule(self):
        liturgy = ServiceType.objects.create(name="Литургия")
        day = ServiceDay.objects.create(date=timezone.localdate() + timedelta(days=2))
        ServiceItem.objects.create(day=day, service_type=liturgy, time=time(9, 30))
        self.assertIn("09:30 Литургия", read_article("page:schedule")["text"])

    def test_reads_every_page_without_error(self):
        from chat.knowledge import PAGES

        for key in PAGES:
            out = read_article(f"page:{key}")
            self.assertNotIn("error", out, key)

    def test_the_commemoration_page_explains_the_sorokoust(self):
        self.assertIn("40", read_article("page:commemorations")["text"])

    def test_unknown_ref_reports_an_error(self):
        self.assertIn("error", read_article("page:nope"))
        self.assertIn("error", read_article("garbage"))
        self.assertIn("error", read_article("news:anything"))  # the app is not installed

    def test_text_is_capped(self):
        project = BuildingProject.get_solo()
        update = BuildingProjectUpdate.objects.create(project=project, date=date(2026, 5, 1),
                                                      title="Длинный отчёт", body="слово " * 5000)
        self.assertLessEqual(len(read_article(f"building:{update.pk}")["text"]), MAX_ARTICLE_CHARS)


class LiveContextTests(OfflineTestCase):
    def test_includes_clergy_announcements_and_the_schedule(self):
        ClergyMember.objects.create(name="о. Иоанн Пример", title="Настоятель")
        Announcement.objects.create(title="Трапеза после литургии", content="Все приглашены.")
        Announcement.objects.create(title="Старое объявление", content="—", is_active=False)
        liturgy = ServiceType.objects.create(name="Литургия")
        day = ServiceDay.objects.create(date=timezone.localdate() + timedelta(days=1),
                                        feast_title="Неделя 25-я по Пятидесятнице")
        ServiceItem.objects.create(day=day, service_type=liturgy, time=time(9, 30))
        ctx = live_context()
        self.assertIn("о. Иоанн Пример", ctx)
        self.assertIn("Трапеза после литургии", ctx)
        self.assertNotIn("Старое объявление", ctx)
        self.assertIn("09:30 Литургия", ctx)
        self.assertIn("Неделя 25-я по Пятидесятнице", ctx)

    def test_the_weekly_round_is_stated(self):
        vigil = ServiceType.objects.create(name="Всенощное бдение")
        rule = RecurringServiceRule.objects.create(title="Субботнее", weekday=5)
        RecurringServiceItem.objects.create(rule=rule, service_type=vigil, time=time(17, 0))
        self.assertIn("Saturdays: 17:00 Всенощное бдение", live_context())

    def test_the_church_day_and_the_feasts_are_in_the_snapshot(self):
        ctx = live_context()
        self.assertIn("Church (old-style) date", ctx)
        self.assertIn("The next great feasts", ctx)

    def test_a_broken_source_costs_only_its_own_section(self):
        ClergyMember.objects.create(name="о. Иоанн Пример", title="Настоятель")
        with patch("chat.knowledge._announcement_lines", side_effect=RuntimeError("boom")):
            ctx = live_context()
        self.assertIn("о. Иоанн Пример", ctx)
