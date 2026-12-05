"""The visit counter and the panel it feeds at the top of the admin.

Ported from St Nina's visits/tests.py and adapted: Russian is the site's
unprefixed language and English lives under /en/, the portals are
/ministries/ and /council/, the address arrives through a Cloudflare Tunnel,
and the panel speaks Russian with three plural forms.
"""

from datetime import date, datetime, time, timedelta
from unittest import mock

from django.conf import settings
from django.contrib.auth.models import Permission, User
from django.core.cache import cache
from django.http import HttpResponse
from django.test import RequestFactory, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone, translation

from . import middleware
from .models import PageView
from .stats import DIRECT, nice_top, prune, summary

BROWSER = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
           "(KHTML, like Gecko) Chrome/129.0.0.0 Safari/537.36")
IPHONE = ("Mozilla/5.0 (iPhone; CPU iPhone OS 17_6 like Mac OS X) AppleWebKit/605.1.15 "
          "(KHTML, like Gecko) Version/17.6 Mobile/15E148 Safari/604.1")
A_READER = {"HTTP_USER_AGENT": BROWSER, "HTTP_ACCEPT_LANGUAGE": "ru-RU,ru;q=0.9,en;q=0.8",
            "REMOTE_ADDR": "93.184.216.34"}

# See core/tests_admin_site.py: admin pages use {% static %}, and the manifest
# storage needs a manifest the test runner does not have.
PLAIN_STATIC = {
    **settings.STORAGES,
    "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
}


@override_settings(STORAGES=PLAIN_STATIC)
class CountingTests(TestCase):
    """What the middleware writes down, and what it leaves alone."""

    def setUp(self):
        # LocaleMiddleware leaves the last request's language active; an /en/
        # request would otherwise make reverse() answer /en/… for the next test.
        self.addCleanup(translation.activate, settings.LANGUAGE_CODE)

    def _read(self, url, **extra):
        return self.client.get(url, **{**A_READER, **extra})

    def test_a_page_read_in_a_browser_is_counted(self):
        response = self._read("/trebas/")
        self.assertEqual(response.status_code, 200)

        view = PageView.objects.get()
        self.assertEqual(view.path, "/trebas/")
        self.assertEqual(view.lang, "ru")
        self.assertEqual(view.device, "desktop")
        self.assertEqual(view.day, timezone.localdate())
        self.assertEqual(len(view.visitor), 16)
        self.assertEqual(view.title, "Требы", "the parish name is cut off the end of the title")

    def test_an_english_page_is_the_same_page_in_another_language(self):
        self._read("/en/trebas/", HTTP_USER_AGENT=IPHONE)
        view = PageView.objects.get()
        self.assertEqual(view.path, "/trebas/")
        self.assertEqual(view.lang, "en")
        self.assertEqual(view.device, "phone")

    def test_robots_are_not_visitors(self):
        for agent in (
            "Mozilla/5.0 (compatible; Googlebot/2.1; +http://www.google.com/bot.html)",
            "Mozilla/5.0 (compatible; YandexBot/3.0; +http://yandex.com/bots)",
            "Mozilla/5.0 AppleWebKit/537.36 (KHTML, like Gecko; compatible; GPTBot/1.2)",
            "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 HeadlessChrome/129.0 Safari/537.36",
            "facebookexternalhit/1.1 (+http://www.facebook.com/externalhit_uatext.php)",
            "WhatsApp/2.23.20.0",
            "TelegramBot (like TwitterBot)",
            "curl/8.5.0",
            "",
        ):
            with self.subTest(agent=agent):
                self._read("/trebas/", HTTP_USER_AGENT=agent)
        self.assertEqual(PageView.objects.count(), 0)

    def test_a_request_with_no_accept_language_is_not_a_browser(self):
        self._read("/trebas/", HTTP_ACCEPT_LANGUAGE="")
        self.assertEqual(PageView.objects.count(), 0)

    def test_browsers_with_unlucky_names_are_still_people(self):
        """The narrow words are narrow on purpose: the DuckDuckGo and Yandex
        browsers, and a Cubot phone, are readers, not crawlers."""
        factory = RequestFactory()
        for agent in (
            IPHONE.replace("Safari/604.1", "DuckDuckGo/7 Safari/604.1"),
            BROWSER + " YaBrowser/24.7.0.0",
            "Mozilla/5.0 (Linux; Android 12; CUBOT X30) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/129.0 Mobile Safari/537.36",
        ):
            with self.subTest(agent=agent):
                request = factory.get("/", HTTP_USER_AGENT=agent, HTTP_ACCEPT_LANGUAGE="ru")
                self.assertFalse(middleware.is_robot(request))

    def test_what_is_not_a_page_read_is_not_counted(self):
        self.client.post("/trebas/", **A_READER)                          # a form post
        self._read("/no-such-page-at-all/")                              # a 404
        self._read("/healthz/")                                          # not HTML
        self._read("/trebas/", HTTP_SEC_PURPOSE="prefetch")              # a guess
        self._read(reverse("admin:login"))                               # the office
        self.assertEqual(PageView.objects.count(), 0)

    def test_the_portals_are_not_the_public_site(self):
        """/ministries/ and /council/ are the members' rooms, in either language."""
        for path in ("/ministries/", "/council/", "/en/ministries/", "/en/council/"):
            with self.subTest(path=path):
                request = RequestFactory().get(path, **A_READER)
                request.user = mock.Mock(is_authenticated=False)
                response = HttpResponse("<title>x</title>")
                self.assertFalse(middleware.should_count(request, response))
        request = RequestFactory().get("/trebas/", **A_READER)
        request.user = mock.Mock(is_authenticated=False)
        self.assertTrue(middleware.should_count(request, HttpResponse("<title>x</title>")))

    def test_the_office_reading_its_own_site_is_not_a_visitor(self):
        staff = User.objects.create_user("office", "o@example.com", "x", is_staff=True)
        self.client.force_login(staff)
        self._read("/trebas/")
        self.assertEqual(PageView.objects.count(), 0)

        parishioner = User.objects.create_user("reader", "r@example.com", "x")
        self.client.force_login(parishioner)
        self._read("/trebas/")
        self.assertEqual(PageView.objects.count(), 1)

    @override_settings(VISITS_ENABLED=False)
    def test_the_counter_can_be_switched_off(self):
        self._read("/trebas/")
        self.assertEqual(PageView.objects.count(), 0)

    def test_a_broken_counter_costs_the_count_not_the_page(self):
        with mock.patch.object(PageView.objects, "create", side_effect=RuntimeError("db")):
            with self.assertLogs("visits.middleware", level="WARNING"):
                response = self._read("/trebas/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(PageView.objects.count(), 0)

    def test_the_counter_is_last_in_the_middleware(self):
        """It reads request.user, which AuthenticationMiddleware sets."""
        self.assertEqual(settings.MIDDLEWARE[-1], "visits.middleware.VisitCounterMiddleware")


class VisitorCodeTests(TestCase):
    """Nobody can be followed from one day to the next, or traced to an address."""

    def test_the_same_reader_has_one_code_a_day_and_a_new_one_tomorrow(self):
        request = RequestFactory().get("/", **A_READER)
        today = date(2026, 12, 5)
        code = middleware.visitor_code(request, today)
        self.assertEqual(code, middleware.visitor_code(request, today))
        self.assertNotEqual(code, middleware.visitor_code(request, today + timedelta(days=1)))
        self.assertNotIn("93.184", code)

    def test_two_readers_on_one_address_are_two_visitors(self):
        """A family behind one router, on a phone and a computer."""
        day = date(2026, 12, 5)
        one = RequestFactory().get("/", **A_READER)
        two = RequestFactory().get("/", **{**A_READER, "HTTP_USER_AGENT": IPHONE})
        self.assertNotEqual(middleware.visitor_code(one, day), middleware.visitor_code(two, day))


class ClientAddressTests(TestCase):
    """The site sits behind a Cloudflare Tunnel: REMOTE_ADDR is cloudflared's
    private Docker address, the visitor is in CF-Connecting-IP."""

    def _ip(self, remote, cf=None):
        extra = {"REMOTE_ADDR": remote}
        if cf is not None:
            extra["HTTP_CF_CONNECTING_IP"] = cf
        return middleware.client_ip(RequestFactory().get("/", **extra))

    def test_the_visitor_is_read_through_the_tunnel(self):
        self.assertEqual(self._ip("172.18.0.3", "198.51.100.4"), "198.51.100.4")
        self.assertEqual(self._ip("10.0.0.5", "2001:db8::1"), "2001:db8::1")
        self.assertEqual(self._ip("127.0.0.1", "198.51.100.4"), "198.51.100.4")
        self.assertEqual(self._ip("::ffff:172.18.0.3", "198.51.100.4"), "198.51.100.4")

    def test_the_header_is_not_believed_from_the_open_internet(self):
        """Anyone can send CF-Connecting-IP; only the tunnel's word counts.
        (A real public address: Python counts the documentation ranges such
        as 203.0.113.0/24 as private.)"""
        self.assertEqual(self._ip("93.184.216.34", "198.51.100.4"), "93.184.216.34")

    def test_a_garbled_header_falls_back_to_the_peer(self):
        self.assertEqual(self._ip("172.18.0.3", "not-an-address"), "172.18.0.3")
        self.assertEqual(self._ip("172.18.0.3"), "172.18.0.3")

    def test_behind_the_tunnel_two_visitors_are_two_codes(self):
        """Without the header every visitor would share cloudflared's address,
        and a family's phone and a stranger's phone could merge into one."""
        day = date(2026, 12, 5)
        one = RequestFactory().get("/", REMOTE_ADDR="172.18.0.3",
                                   HTTP_CF_CONNECTING_IP="198.51.100.4", HTTP_USER_AGENT=IPHONE)
        two = RequestFactory().get("/", REMOTE_ADDR="172.18.0.3",
                                   HTTP_CF_CONNECTING_IP="198.51.100.9", HTTP_USER_AGENT=IPHONE)
        self.assertNotEqual(middleware.visitor_code(one, day), middleware.visitor_code(two, day))


class SourceTests(TestCase):
    def _source(self, referrer="", query=""):
        request = RequestFactory().get("/about/" + query, HTTP_REFERER=referrer,
                                       HTTP_HOST="annon.citrustack.com")
        return middleware.source_of(request)

    def test_known_places_are_named(self):
        self.assertEqual(self._source("https://www.google.com/"), "Google")
        self.assertEqual(self._source("https://www.google.ru/search?q=x"), "Google")
        self.assertEqual(self._source("https://mail.google.com/mail/u/0/"), "Gmail")
        self.assertEqual(self._source("https://l.facebook.com/l.php?u=x"), "Facebook")
        self.assertEqual(self._source("https://m.facebook.com/"), "Facebook")
        self.assertEqual(self._source("https://yandex.ru/search/?text=x"), "Яндекс")
        self.assertEqual(self._source("https://ok.ru/group/1"), "Одноклассники")
        self.assertEqual(self._source("https://vk.com/wall1"), "ВКонтакте")
        self.assertEqual(self._source("https://www.oca.org/parishes"), "OCA")
        self.assertEqual(self._source("android-app://com.google.android.gm/"), "Gmail")

    def test_another_site_is_named_by_its_host(self):
        self.assertEqual(self._source("https://www.example.org/links/"), "example.org")

    def test_a_link_inside_this_site_is_not_a_source(self):
        self.assertEqual(self._source("https://annon.citrustack.com/"), "")
        self.assertEqual(self._source("https://annon.citrustack.com/en/"), "")
        self.assertEqual(self._source(""), "")

    @override_settings(SITE_URL="https://www.annunciationjax.org")
    def test_the_sites_own_address_is_not_a_source_either(self):
        self.assertEqual(self._source("https://annunciationjax.org/schedule/"), "")

    def test_a_newsletter_link_names_itself(self):
        self.assertEqual(self._source("https://mail.google.com/", "?utm_source=newsletter"),
                         "newsletter")


class TitleTests(TestCase):
    def test_the_parish_name_is_cut_and_entities_read(self):
        for raw, expected in (
            ("Расписание богослужений — Приход Благовещения Пресвятой Богородицы",
             "Расписание богослужений"),
            ("Schedule — Annunciation of the Most Holy Theotokos", "Schedule"),
            ("История &amp; люди | Приход Благовещения", "История & люди"),
            ("Приход Благовещения Пресвятой Богородицы", "Приход Благовещения Пресвятой Богородицы"),
        ):
            with self.subTest(raw=raw):
                response = HttpResponse("<html><head><title>\n  %s\n</title></head></html>" % raw)
                self.assertEqual(middleware.title_of(response), expected)


def _view(day, visitor, path="/trebas/", title="Требы", lang="ru", source="",
          device="desktop"):
    return PageView(at=timezone.make_aware(datetime.combine(day, time(10))), day=day,
                    path=path, title=title, lang=lang, visitor=visitor, source=source,
                    device=device)


class SummaryTests(TestCase):
    today = date(2026, 12, 3)        # a Thursday

    def _seed(self, rows):
        PageView.objects.bulk_create(rows)

    def _tiles(self, result):
        return {tile["key"]: tile for tile in result["tiles"]}

    def test_nothing_counted_yet_says_so(self):
        self.assertTrue(summary(30, self.today)["empty"])

    def test_the_four_figures(self):
        t, y = self.today, self.today - timedelta(days=1)
        self._seed([
            _view(t, "a"), _view(t, "a", path="/"), _view(t, "b"),        # today: 2 people, 3 pages
            _view(y, "c"),                                                # yesterday: 1
            _view(t - timedelta(days=6), "d"),                            # still in the week
            _view(t - timedelta(days=7), "e"),                            # the week before
            _view(t - timedelta(days=40), "f"),                           # counting began here
        ])
        tiles = self._tiles(summary(30, t))
        self.assertEqual((tiles["today"]["value"], tiles["today"]["views"]), (2, 3))
        self.assertEqual(tiles["yesterday"]["value"], 1)
        self.assertEqual(tiles["week"]["value"], 4)
        self.assertEqual(tiles["month"]["value"], 5)
        # the week before was counted in full: 1 → 4 is three times as many more
        self.assertEqual(tiles["week"]["delta"], {"pct": 300, "up": True, "same": False})

    def test_no_change_is_claimed_against_a_period_not_counted_in_full(self):
        """Counting began nine days ago, so 'the 30 days before' are mostly
        days nobody counted — a percentage against them would be invented."""
        t = self.today
        self._seed([_view(t, "a"), _view(t - timedelta(days=9), "b")])
        tiles = self._tiles(summary(30, t))
        self.assertIsNone(tiles["month"]["delta"])
        self.assertIsNone(tiles["week"]["delta"], "nor against a week only partly counted")

    def test_one_column_a_day_with_today_last(self):
        self._seed([_view(self.today, "a"), _view(self.today - timedelta(days=3), "b"),
                    _view(self.today - timedelta(days=3), "c")])
        for days in (7, 30, 90):
            with self.subTest(days=days):
                result = summary(days, self.today)
                self.assertEqual(len(result["days"]), days)
                self.assertTrue(result["days"][-1]["is_today"])
                self.assertEqual(result["peak"]["visitors"], 2)

    def test_the_dates_under_the_bars(self):
        """Every day across a week, the Sundays across a month, the first of
        each month across three."""
        self._seed([_view(self.today, "a")])
        week = summary(7, self.today)["days"]
        self.assertEqual({d["label"] for d in week}, {"weekday"})
        month = summary(30, self.today)["days"]
        self.assertTrue(all(d["day"].weekday() == 6 for d in month if d["label"] == "day"))
        quarter = summary(90, self.today)["days"]
        self.assertTrue(all(d["day"].day == 1 or i == 0
                            for i, d in enumerate(quarter) if d["label"] == "month"))

    def test_days_before_the_counting_began_are_not_days_with_nobody(self):
        self._seed([_view(self.today - timedelta(days=2), "a")])
        result = summary(7, self.today)
        self.assertEqual([d["counted"] for d in result["days"]],
                         [False, False, False, False, True, True, True])
        self.assertTrue(result["partial"])

    def test_bar_heights_are_written_for_css(self):
        """A string with a point, never a float the template would print as
        50,00 in Russian."""
        self._seed([_view(self.today, "a"), _view(self.today, "b"),
                    _view(self.today - timedelta(days=1), "c")])
        days = summary(7, self.today)["days"]
        self.assertEqual(days[-1]["height"], "50.00")
        self.assertEqual(days[-2]["height"], "25.00")

    def test_an_unknown_range_falls_back_to_thirty_days(self):
        self._seed([_view(self.today, "a")])
        self.assertEqual(summary(12345, self.today)["range"], 30)

    def test_the_most_read_pages_carry_their_russian_titles(self):
        """The office reads Russian: a page is named by its Russian title when
        one was seen, by any title otherwise."""
        t = self.today
        self._seed([
            _view(t, "a", path="/schedule/", title="Schedule", lang="en"),
            _view(t, "b", path="/schedule/", title="Расписание богослужений"),
            _view(t, "c", path="/schedule/", title="Schedule", lang="en"),
            _view(t, "a", path="/trebas/", title="Требы"),
            _view(t, "d", path="/english-only/", title="Only in English", lang="en"),
        ])
        pages = summary(30, t)["pages"]
        self.assertEqual([(p["path"], p["title"], p["visitors"]) for p in pages],
                         [("/schedule/", "Расписание богослужений", 3),
                          ("/english-only/", "Only in English", 1),
                          ("/trebas/", "Требы", 1)])
        self.assertEqual(pages[0]["href"], "/schedule/")

    def test_where_they_came_from_counts_visits_and_names_the_rest_direct(self):
        t = self.today
        self._seed([
            _view(t, "a", source="Google"), _view(t, "a", path="/"),     # one visit from Google
            _view(t, "b", source="Google"),
            _view(t, "c", source="Facebook"),
            _view(t, "d"), _view(t, "e"),                                # typed in / bookmarked
        ])
        sources = {str(s["name"]): (s["visits"], s["share"]) for s in summary(30, t)["sources"]}
        self.assertEqual(sources, {"Google": (2, 40), str(DIRECT): (2, 40), "Facebook": (1, 20)})

    def test_language_and_device_shares(self):
        t = self.today
        self._seed([_view(t, "a"), _view(t, "a", path="/"),
                    _view(t, "b", lang="en", device="phone"),
                    _view(t, "c", lang="en", device="phone")])
        result = summary(30, t)
        self.assertEqual([(str(r["name"]), r["share"]) for r in result["langs"]],
                         [("Английский", 50), ("Русский", 50)])
        self.assertEqual([(str(r["name"]), r["share"]) for r in result["devices"]],
                         [("Телефон", 67), ("Компьютер", 33)])

    def test_the_scale_ends_on_a_round_even_number(self):
        for most, top in ((0, 4), (3, 4), (5, 6), (9, 10), (11, 12), (13, 20),
                          (21, 30), (45, 50), (55, 60), (130, 150), (999, 1000)):
            with self.subTest(most=most):
                self.assertEqual(nice_top(most), top)
                self.assertEqual(nice_top(most) % 2, 0)

    @override_settings(VISITS_KEEP_DAYS=100)
    def test_old_rows_are_pruned_once_a_day(self):
        cache.clear()
        self._seed([_view(self.today - timedelta(days=101), "old"),
                    _view(self.today - timedelta(days=99), "kept")])
        self.assertEqual(prune(self.today), 1)
        self._seed([_view(self.today - timedelta(days=150), "later")])
        self.assertEqual(prune(self.today), 0, "already pruned today")
        self.assertEqual(sorted(PageView.objects.values_list("visitor", flat=True)),
                         ["kept", "later"])


@override_settings(STORAGES=PLAIN_STATIC)
class AdminPanelTests(TestCase):
    """The panel at the top of the admin's first page."""

    @classmethod
    def setUpTestData(cls):
        cls.rector = User.objects.create_superuser("rector", "rector@example.com", "x")

    def setUp(self):
        self.addCleanup(translation.activate, settings.LANGUAGE_CODE)
        self.client.force_login(self.rector)
        today = timezone.localdate()
        PageView.objects.bulk_create([
            _view(today, "a", source="Google"), _view(today, "b"),
            _view(today - timedelta(days=1), "c", path="/schedule/",
                  title="Расписание богослужений"),
        ])

    def _index(self, query=""):
        return self.client.get(reverse("admin:index") + query)

    def test_the_visits_stand_above_the_worklist(self):
        body = self._index().content.decode()
        self.assertIn("Посещения сайта", body)
        self.assertLess(body.index("Посещения сайта"), body.index("Ждёт вашего внимания"))
        self.assertIn("Самые читаемые страницы", body)
        self.assertIn("Откуда пришли", body)
        self.assertIn("Расписание богослужений", body)

    def test_the_words_agree_with_the_numbers(self):
        """Two visitors today, one yesterday, three visits in the week."""
        body = self._index().content.decode()
        self.assertIn("2</b>\n        <span class=\"an-vtile-unit\">посетителя ·", body)
        self.assertIn("1</b>\n        <span class=\"an-vtile-unit\">посетитель ·", body)
        self.assertIn("3</b>\n        <span class=\"an-vtile-unit\">визита ·", body)
        self.assertIn(">7 дней</a>", body)

    def test_the_range_row_changes_the_days_shown(self):
        self.assertEqual(len(self._index("?visits=7").context["site_visits"]["days"]), 7)
        self.assertEqual(len(self._index("?visits=90").context["site_visits"]["days"]), 90)
        self.assertEqual(len(self._index("?visits=nonsense").context["site_visits"]["days"]), 30)

    def test_bar_heights_are_written_for_css_in_every_language(self):
        """The admin speaks Russian, where Django prints a float as 50,00 —
        not a length CSS can read. So the heights are formatted by hand."""
        for language in ("ru", "en"):
            with self.subTest(language=language):
                self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = language
                body = self._index("?visits=7").content.decode()
                self.assertIn("--h: 50.00%", body)
                self.assertNotIn("--h: 50,00%", body)

    def test_dates_are_russian(self):
        body = self._index("?visits=7").content.decode()
        months = ("января", "февраля", "марта", "апреля", "мая", "июня", "июля",
                  "августа", "сентября", "октября", "ноября", "декабря")
        self.assertTrue(any(month in body for month in months))

    def test_staff_without_the_permission_do_not_see_it(self):
        editor = User.objects.create_user("editor", "e@example.com", "x", is_staff=True)
        self.client.force_login(editor)
        response = self._index()
        self.assertIsNone(response.context["site_visits"])
        self.assertNotIn("Посещения сайта", response.content.decode())

        editor.user_permissions.add(Permission.objects.get(codename="view_pageview"))
        self.client.force_login(User.objects.get(pk=editor.pk))
        self.assertIn("Посещения сайта", self._index().content.decode())

    def test_before_anything_is_counted_it_says_so(self):
        PageView.objects.all().delete()
        body = self._index().content.decode()
        self.assertIn("Пока ничего не подсчитано", body)
        self.assertNotIn("an-vbars", body)

    def test_a_broken_panel_loses_the_panel_not_the_admin(self):
        with mock.patch("visits.stats.summary", side_effect=RuntimeError("db")):
            response = self._index()
        self.assertEqual(response.status_code, 200)
        self.assertIsNone(response.context["site_visits"])
        self.assertIn("Ждёт вашего внимания", response.content.decode())

    def test_opening_the_admin_is_not_a_visit(self):
        PageView.objects.all().delete()
        self.client.get(reverse("admin:index"), **A_READER)
        self.assertEqual(PageView.objects.count(), 0)

    def test_the_raw_rows_are_read_only(self):
        self.assertEqual(self.client.get(reverse("admin:visits_pageview_changelist")).status_code, 200)
        self.assertEqual(self.client.get(reverse("admin:visits_pageview_add")).status_code, 403)
