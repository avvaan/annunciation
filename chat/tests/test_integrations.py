# -*- coding: utf-8 -*-
"""The other apps the bot reads — news, events, the gallery, the blog with its
sermons, the sent newsletters — through ``chat.integrations``, against the
real models.

The first class checks the names written in ``integrations.SOURCES`` against
the models themselves, so a renamed field fails here rather than quietly
emptying a section of the bot's knowledge. The rest check that each app's own
idea of "public" is honoured: a draft, a post held back until next week, an
album still waiting for its photographs or a closed ministry's event never
reaches the bot.
"""
from datetime import timedelta
from unittest.mock import patch

from django.core.exceptions import FieldDoesNotExist
from django.urls import NoReverseMatch, reverse
from django.utils import timezone, translation

from blog.models import BlogPost
from events.models import Event
from gallery.models import Album, Photo
from ministries.models import Ministry
from news.models import NewsPost
from newsletter.models import EmailCampaign

from chat import integrations
from chat.church_calendar import describe_days
from chat.knowledge import events_by_date, live_context, read_article, search_site

from .helpers import OfflineTestCase


def _found(query, kind):
    return [r for r in search_site(query) if r["kind"] == kind]


class SourceNamesTests(OfflineTestCase):
    """Every name in SOURCES is real."""

    # Reverse relations are attributes of the instance, not fields one can
    # filter on by that name from this side; they are checked separately.
    REVERSE = {("campaigns", "blog_post")}

    def test_every_source_has_its_model(self):
        for key in integrations.SOURCES:
            self.assertIsNotNone(integrations.model(key), key)

    def test_every_field_name_is_a_field_of_the_model(self):
        for key, spec in integrations.SOURCES.items():
            cls = integrations.model(key)
            for ours, theirs in spec["fields"].items():
                if (key, ours) in self.REVERSE:
                    continue
                try:
                    cls._meta.get_field(theirs)
                except FieldDoesNotExist:
                    self.fail(f"{key}: {cls.__name__} has no field {theirs!r} (for {ours!r})")

    def test_the_reverse_relations_exist(self):
        for key, ours in self.REVERSE:
            cls = integrations.model(key)
            names = {rel.get_accessor_name() for rel in cls._meta.related_objects}
            self.assertIn(integrations.field(key, ours), names, key)

    def test_the_public_querysets_and_filters_exist(self):
        for key, spec in integrations.SOURCES.items():
            cls = integrations.model(key)
            method = spec.get("queryset")
            if method:
                self.assertTrue(callable(getattr(cls._default_manager.all(), method, None)),
                                f"{key}: no queryset method {method!r}")
            for lookup in spec.get("public", {}):
                cls._meta.get_field(lookup.split("__")[0])
            list(integrations.public(key)[:1])  # the query runs

    def test_the_url_names_reverse(self):
        for key, spec in integrations.SOURCES.items():
            if spec.get("index"):
                self.assertTrue(integrations.index_url(key), f"{key}: no index URL reverses")
            for name in spec.get("detail", ()):
                try:
                    reverse(name, args=["x"])
                except NoReverseMatch:
                    self.fail(f"{key}: {name!r} does not reverse")


class NewsTests(OfflineTestCase):
    def setUp(self):
        super().setUp()
        self.post = NewsPost.objects.create(
            title="Освящение колоколов", slug="bells", summary="Колокола освятят в субботу.",
            content="<p>После литургии — <strong>освящение колоколов</strong>.</p>")

    def test_found_read_and_linked(self):
        news = _found("колоколов", "news")
        self.assertEqual([r["title"] for r in news], ["Освящение колоколов"])
        self.assertEqual(news[0]["url"], "/news/bells/")
        self.assertEqual(news[0]["summary"], "Колокола освятят в субботу.")
        text = read_article(news[0]["ref"])["text"]
        self.assertIn("освящение колоколов", text)
        self.assertIn("Recent parish news", live_context())

    def test_links_follow_the_language(self):
        with translation.override("en"):
            self.assertEqual(_found("колоколов", "news")[0]["url"], "/en/news/bells/")

    def test_drafts_and_posts_held_back_are_unknown(self):
        NewsPost.objects.create(title="Колокола: черновик", slug="draft", content="—",
                                is_published=False)
        NewsPost.objects.create(title="Колокола: на следующей неделе", slug="later", content="—",
                                published_at=timezone.now() + timedelta(days=7))
        self.assertEqual([r["title"] for r in _found("колокола", "news")], ["Освящение колоколов"])
        self.assertIn("error", read_article("news:draft"))
        self.assertIn("error", read_article("news:later"))


class EventsTests(OfflineTestCase):
    def setUp(self):
        super().setUp()
        self.day = timezone.localdate() + timedelta(days=3)

    def test_an_upcoming_event_reaches_the_calendar_and_search(self):
        Event.objects.create(title="Приходская трапеза", date=self.day,
                             location="Церковный зал", description="<p>Все приглашены.</p>")
        self.assertEqual(events_by_date(timezone.localdate(), 7),
                         {self.day: ["Приходская трапеза — Церковный зал"]})
        days = describe_days(timezone.localdate(), 7, with_orthocal=False)
        self.assertEqual(days[3]["parish_events"], ["Приходская трапеза — Церковный зал"])
        self.assertIn("Upcoming parish events", live_context())
        found = _found("трапеза", "event")
        self.assertEqual(found[0]["url"], "/events/")
        self.assertIn("Все приглашены.", read_article(found[0]["ref"])["text"])

    def test_hidden_and_closed_ministry_events_are_unknown(self):
        closed = Ministry.objects.create(name="Закрытое служение", is_private=True)
        Event.objects.create(title="Собрание служения", date=self.day, ministry=closed)
        Event.objects.create(title="Скрытое собрание", date=self.day, is_active=False)
        self.assertEqual(events_by_date(timezone.localdate(), 7), {})
        self.assertEqual(_found("собрание", "event"), [])


class BlogTests(OfflineTestCase):
    def test_sermons_and_articles_are_told_apart(self):
        BlogPost.objects.create(title="Слово в Неделю о мытаре", slug="sermon-1",
                                category=BlogPost.CATEGORY_SERMON,
                                html_content="<p>О смирении мытаря.</p>")
        BlogPost.objects.create(title="Как мы готовились к празднику", slug="post-1",
                                html_content="<p>О смирении и труде.</p>")
        BlogPost.objects.create(title="Черновик о смирении", slug="draft-1",
                                html_content="<p>О смирении.</p>", is_published=False)
        results = search_site("смирении")
        sermons = [r for r in results if r["kind"] == "sermon"]
        articles = [r for r in results if r["kind"] == "article"]
        self.assertEqual([r["url"] for r in sermons], ["/sermons/sermon-1/"])
        self.assertEqual([r["url"] for r in articles], ["/blog/post-1/"])
        self.assertIn("О смирении мытаря.", read_article(sermons[0]["ref"])["text"])
        self.assertIn("error", read_article("blog:draft-1"))
        self.assertIn("[sermon] Слово в Неделю о мытаре", live_context())


class GalleryAlbumTests(OfflineTestCase):
    def test_only_albums_with_something_to_show_are_known(self):
        shown = Album.objects.create(title="Престольный праздник", slug="feast")
        Photo.objects.create(album=shown, image="gallery/photos/a.png", is_approved=True)
        waiting = Album.objects.create(title="Праздник: ждёт проверки", slug="waiting")
        Photo.objects.create(album=waiting, image="gallery/photos/b.png", is_approved=False)
        Album.objects.create(title="Скрытый праздник", slug="hidden", is_active=False)
        albums = _found("праздник", "photo album")
        self.assertEqual([r["url"] for r in albums], ["/gallery/feast/"])


class CampaignTests(OfflineTestCase):
    def test_a_sent_newsletter_is_searchable_and_a_draft_is_not(self):
        EmailCampaign.objects.create(title="Рождество", subject="Письмо к Рождеству",
                                     preheader="Поздравляем приход", status="sent",
                                     sent_at=timezone.now(),
                                     html_content="<p>Поздравляем всех с праздником.</p>")
        EmailCampaign.objects.create(title="Черновик", subject="Поздравляем: черновик",
                                     html_content="<p>Поздравляем.</p>")
        found = _found("поздравляем", "newsletter")
        self.assertEqual([r["title"] for r in found], ["Письмо к Рождеству"])
        self.assertIn("Поздравляем всех", read_article(found[0]["ref"])["text"])

    def test_a_newsletter_published_as_a_post_is_found_once_as_the_post(self):
        campaign = EmailCampaign.objects.create(
            title="Пасха", subject="Пасхальное письмо", status="sent", sent_at=timezone.now(),
            html_content="<p>Христос воскресе, дорогие прихожане.</p>")
        BlogPost.objects.create(title="Пасхальное письмо", slug="pascha-letter",
                                campaign=campaign, body_format=BlogPost.FORMAT_EMAIL,
                                html_content="<p>Христос воскресе, дорогие прихожане.</p>")
        results = search_site("прихожане")
        self.assertEqual([r["kind"] for r in results if "Пасхальное" in r["title"]], ["article"])


class AbsentSourceTests(OfflineTestCase):
    def test_an_app_that_is_switched_off_is_simply_absent(self):
        gone = {key: dict(spec, model="nope.Thing") for key, spec in integrations.SOURCES.items()}
        NewsPost.objects.create(title="Новость", slug="n", content="Текст")
        with patch.dict(integrations.SOURCES, gone):
            for key in gone:
                self.assertIsNone(integrations.public(key), key)
                self.assertFalse(integrations.available(key), key)
            self.assertNotIn("Recent parish news", live_context())
            self.assertEqual(events_by_date(timezone.localdate(), 7), {})
            self.assertIn("page:schedule", [r["ref"] for r in search_site("расписание")])

    def test_a_wrong_field_name_costs_only_that_source(self):
        NewsPost.objects.create(title="Новость о расписании", slug="n", content="Текст")
        broken = dict(integrations.SOURCES["news"], public={"no_such_field": True})
        with patch.dict(integrations.SOURCES, {"news": broken}):
            self.assertIn("page:schedule", [r["ref"] for r in search_site("расписание")])
            self.assertIn("Church (old-style) date", live_context())
