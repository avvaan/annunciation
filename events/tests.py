"""События: ближайшие и прошедшие, события закрытых служений, форма лидера."""

from datetime import date, time, timedelta

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone, translation

from ministries.models import Ministry

from .forms import MinistryEventForm
from .home import upcoming_events
from .models import Event

PLAIN_STATIC = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
}


def event(days=0, **kwargs):
    kwargs.setdefault("title", "Приходская трапеза")
    kwargs.setdefault("date", timezone.localdate() + timedelta(days=days))
    return Event.objects.create(**kwargs)


class EventQueryTests(TestCase):
    def test_upcoming_and_past_are_split_by_today_and_ordered(self):
        later = event(10, title="Паломничество")
        sooner = event(2, title="Беседа", time=time(18, 0))
        today = event(0, title="Сегодня")
        past = event(-3, title="Субботник")
        older = event(-30, title="Ёлка")
        self.assertEqual(list(Event.objects.upcoming()), [today, sooner, later])
        self.assertEqual(list(Event.objects.past()), [past, older])

    def test_hidden_events_and_those_of_closed_or_retired_ministries_stay_off(self):
        closed = Ministry.objects.create(name="Совет", is_private=True)
        retired = Ministry.objects.create(name="Старое служение", is_active=False)
        open_ = Ministry.objects.create(name="Хор")
        shown = event(1, title="Спевка", ministry=open_)
        event(1, title="Скрытое", is_active=False)
        event(1, title="Заседание", ministry=closed)
        event(1, title="Прошлое служение", ministry=retired)
        self.assertEqual(list(Event.objects.upcoming()), [shown])
        # The ministry's own page still reads every event it holds.
        self.assertEqual(closed.events.count(), 1)

    def test_deleting_the_ministry_keeps_the_event(self):
        m = Ministry.objects.create(name="Сестричество")
        e = event(1, ministry=m)
        m.delete()
        e.refresh_from_db()
        self.assertIsNone(e.ministry)

    def test_the_home_helper_returns_the_next_events(self):
        a, b = event(1, title="А"), event(2, title="Б")
        event(3, title="В")
        event(-1, title="Прошло")
        self.assertEqual(upcoming_events(2), [a, b])


class EventPageTests(TestCase):
    def test_the_page_lists_upcoming_and_past_events(self):
        choir = Ministry.objects.create(name="Хор")
        event(5, title="Престольный праздник", location="Храм", time=time(10, 0),
              end_time=time(13, 0), ministry=choir,
              description="<p>Праздничная Литургия и трапеза.</p>",
              link_url="https://example.com/info", link_text="Программа")
        event(-5, title="Масленица")
        event(1, title="Закрытая встреча", is_active=False)

        r = self.client.get(reverse("events:list"))
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Престольный праздник")
        self.assertContains(r, "10:00–13:00")
        self.assertContains(r, "Праздничная Литургия и трапеза.")
        self.assertContains(r, "Программа")
        self.assertContains(r, "Хор")
        self.assertContains(r, "Прошедшие")
        self.assertContains(r, "Масленица")
        self.assertNotContains(r, "Закрытая встреча")

    def test_an_empty_page_says_so(self):
        r = self.client.get(reverse("events:list"))
        self.assertContains(r, "Ближайших событий пока нет")
        self.assertNotContains(r, "Прошедшие")

    def test_the_english_version_is_reachable(self):
        self.addCleanup(translation.activate, "ru")
        e = event(3, title_ru="Ёлка", title_en="Christmas party")
        r = self.client.get("/en/events/")
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, e.title_en)


class MinistryEventFormTests(TestCase):
    def setUp(self):
        self.ministry = Ministry.objects.create(name="Молодёжь")

    def data(self, **overrides):
        data = {
            "title": "Поход",
            "date": (timezone.localdate() + timedelta(days=7)).isoformat(),
            "time": "09:00",
            "end_time": "17:00",
            "location": "Парк",
            "description": "Берите воду.\n\nВстречаемся у храма.",
        }
        data.update(overrides)
        return data

    def save(self, form):
        self.assertTrue(form.is_valid(), form.errors)
        e = form.save(commit=False)
        e.ministry = self.ministry
        e.save()
        return e

    def test_the_leader_adds_an_event_to_the_ministry(self):
        e = self.save(MinistryEventForm(self.data()))
        self.assertEqual(e.ministry, self.ministry)
        self.assertEqual(list(self.ministry.events.all()), [e])
        self.assertIn(e, Event.objects.upcoming())
        self.assertEqual(e.description, "<p>Берите воду.</p>\n\n<p>Встречаемся у храма.</p>")

    def test_markup_typed_by_a_leader_is_escaped(self):
        e = self.save(MinistryEventForm(self.data(description="<script>alert(1)</script>")))
        self.assertNotIn("<script>", e.description)
        self.assertIn("&lt;script&gt;", e.description)

    def test_written_from_the_english_portal_it_still_fills_the_russian_fields(self):
        with translation.override("en"):
            e = self.save(MinistryEventForm(self.data(title="Поход в горы")))
        e.refresh_from_db()
        self.assertEqual(e.title_ru, "Поход в горы")
        self.assertIn(e.title_en, ("", None))
        with translation.override("ru"):
            self.assertEqual(Event.objects.get(pk=e.pk).title, "Поход в горы")

    def test_editing_from_the_english_portal_shows_the_russian_text(self):
        e = event(3, title_ru="Спевка", title_en="Rehearsal", ministry=self.ministry)
        with translation.override("en"):
            form = MinistryEventForm(instance=e)
        self.assertEqual(form.initial["title"], "Спевка")

    def test_the_end_must_come_after_the_start(self):
        form = MinistryEventForm(self.data(time="18:00", end_time="17:00"))
        self.assertFalse(form.is_valid())
        self.assertIn("end_time", form.errors)

    def test_a_title_and_a_date_are_required(self):
        form = MinistryEventForm(self.data(title="", date=""))
        self.assertFalse(form.is_valid())
        self.assertIn("title", form.errors)
        self.assertIn("date", form.errors)


@override_settings(STORAGES=PLAIN_STATIC)
class EventAdminTests(TestCase):
    def setUp(self):
        user = get_user_model().objects.create_superuser("root", "r@example.com", "pw")
        self.client.force_login(user)

    def test_the_admin_screens_open(self):
        e = event(2)
        for url in [reverse("admin:events_event_changelist"),
                    reverse("admin:events_event_add"),
                    reverse("admin:events_event_change", args=[e.pk])]:
            with self.subTest(url=url):
                self.assertEqual(self.client.get(url).status_code, 200)

    def test_an_event_can_be_added_in_both_languages(self):
        r = self.client.post(reverse("admin:events_event_add"), {
            "title_ru": "Крещенское купание", "title_en": "Theophany swim",
            "description_ru": "", "description_en": "",
            "date": (date.today() + timedelta(days=4)).strftime("%d.%m.%Y"),
            "time": "", "end_time": "",
            "location_ru": "", "location_en": "",
            "link_url": "", "link_text_ru": "", "link_text_en": "",
            "ministry": "", "is_active": "on",
        })
        self.assertEqual(r.status_code, 302, r.content.decode()[:3000])
        e = Event.objects.get()
        self.assertEqual(e.title_ru, "Крещенское купание")
        self.assertEqual(e.title_en, "Theophany swim")
