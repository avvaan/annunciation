"""The home page's parish-life sections and the footer's links to them."""

import datetime

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone, translation

from blog.models import BlogPost
from events.models import Event
from news.models import NewsPost


class HomeParishLifeTests(TestCase):
    def setUp(self):
        # A request to /en/ leaves English active in this thread; titles
        # given in a create() must land in the Russian source fields.
        translation.activate("ru")
        self.addCleanup(translation.activate, "ru")

    def test_empty_sections_are_left_out(self):
        html = self.client.get("/").content.decode()
        self.assertNotIn("Из жизни прихода", html)
        self.assertNotIn("Скоро в приходе", html)
        self.assertNotIn("Слово с амвона", html)
        self.assertNotIn("Недавние альбомы", html)

    def test_news_events_and_sermons_are_shown(self):
        now = timezone.now()
        news = NewsPost.objects.create(title="Освящение колокола", published_at=now)
        NewsPost.objects.create(title="Черновик новости", published_at=now, is_published=False)
        Event.objects.create(title="Приходская ярмарка",
                             date=timezone.localdate() + datetime.timedelta(days=5))
        sermon = BlogPost.objects.create(title="Слово в неделю о мытаре",
                                         category=BlogPost.CATEGORY_SERMON, published_at=now,
                                         slug="slovo-o-mytare")
        html = self.client.get("/").content.decode()
        self.assertIn("Освящение колокола", html)
        self.assertIn(news.get_absolute_url(), html)
        self.assertNotIn("Черновик новости", html)
        self.assertIn("Приходская ярмарка", html)
        self.assertIn("Слово в неделю о мытаре", html)
        self.assertIn(sermon.get_absolute_url(), html)
        self.assertIn("/static/css/home.css", html)

    def test_english_home(self):
        NewsPost.objects.create(title="Освящение колокола", published_at=timezone.now())
        self.assertEqual(self.client.get("/en/").status_code, 200)

    def test_footer_links_to_the_new_sections(self):
        html = self.client.get(reverse("core:about")).content.decode()
        for name in ("news:list", "events:list", "sermons:list", "blog:list",
                     "gallery:list", "videos:list", "newsletter:subscribe"):
            self.assertIn(f'href="{reverse(name)}"', html, name)

    def test_first_visit_links_to_the_newcomer_card(self):
        html = self.client.get(reverse("core:first_visit")).content.decode()
        self.assertIn(reverse("requests:newcomer"), html)


class ChatWidgetTests(TestCase):
    """base.html carries the chat widget; it renders only with a key."""

    def test_hidden_without_a_key(self):
        with self.settings(ANTHROPIC_API_KEY=""):
            self.assertNotIn('id="pchat"', self.client.get("/").content.decode())

    def test_shown_with_a_key_and_switched_on(self):
        from chat.models import ChatSettings

        cfg = ChatSettings.load()
        cfg.enabled = True
        cfg.save()
        with self.settings(ANTHROPIC_API_KEY="test-key"):
            html = self.client.get("/").content.decode()
        self.assertIn('id="pchat"', html)
        self.assertIn("/static/js/chat.js", html)


class ShopLinkTests(TestCase):
    """The footer links the church store only when it has something to sell."""

    def setUp(self):
        translation.activate("ru")
        self.addCleanup(translation.activate, "ru")

    def test_hidden_while_the_store_is_empty(self):
        self.assertNotIn('href="/shop/"', self.client.get("/").content.decode())

    def test_shown_with_an_active_product_and_hidden_when_closed(self):
        from shop.models import ShopSettings
        from shop.tests.utils import make_product

        make_product()
        self.assertIn('href="/shop/"', self.client.get("/").content.decode())
        config = ShopSettings.get_solo()
        config.is_open = False
        config.save()
        self.assertNotIn('href="/shop/"', self.client.get("/").content.decode())


class PortalLinkTests(TestCase):
    def setUp(self):
        translation.activate("ru")
        self.addCleanup(translation.activate, "ru")

    def test_footer_links_to_the_parishioners_portal(self):
        html = self.client.get("/").content.decode()
        self.assertIn(f'href="{reverse("ministries:dashboard")}"', html)

    def test_coffee_hour_linked_only_with_a_public_coffee_ministry(self):
        from ministries.models import Ministry

        coffee = reverse("ministries:coffee_hour_schedule")
        self.assertNotIn(f'href="{coffee}"', self.client.get("/").content.decode())
        ministry = Ministry.objects.create(name="Трапеза", slug="trapeza", tracks_coffee_hour=True)
        self.assertIn(f'href="{coffee}"', self.client.get("/").content.decode())
        ministry.is_private = True
        ministry.save()
        self.assertNotIn(f'href="{coffee}"', self.client.get("/").content.decode())
