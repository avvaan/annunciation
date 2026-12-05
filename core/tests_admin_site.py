"""The parish's own admin site: core/admin_site.py, templates/admin/, admin.css.

Ported from St Nina's ParishAdminSiteTests / AdminStylesheetTests and
adapted: the cards count this site's models, the labels are Russian with
three plural forms, the header is the parish name from SiteSettings, and the
admin speaks Russian unless the person chose English.
"""

import re
from pathlib import Path

from django.conf import settings
from django.contrib import admin
from django.contrib.auth.models import Permission, User
from django.test import RequestFactory, TestCase, override_settings
from django.urls import reverse
from django.utils import translation

from commemorations.models import Commemoration, CommemorationBatch
from council.models import MembershipRequest
from ministries.models import Ministry, MinistryMembership

from .admin_site import CARDS, Card, ParishAdminSite, dashboard_cards
from .models import ContactMessage, Inquiry, SiteSettings
from .plurals import ru_plural, russian_form

# The site's static storage is ManifestStaticFilesStorage, which needs the
# manifest `collectstatic` writes; the test runner has none, and every admin
# page uses {% static %}. The plain storage gives the same URLs unhashed.
PLAIN_STATIC = {
    **settings.STORAGES,
    "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
}

CSS = Path(settings.BASE_DIR) / "static" / "css"


@override_settings(STORAGES=PLAIN_STATIC)
class ParishAdminSiteTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.rector = User.objects.create_superuser("rector", "rector@example.com", "x")

    def setUp(self):
        self.client.force_login(self.rector)
        self.addCleanup(translation.activate, settings.LANGUAGE_CODE)

    # ── the site itself ──────────────────────────────────────────────────
    def test_the_admin_site_is_the_parish_one(self):
        self.assertIsInstance(admin.site, ParishAdminSite)
        self.assertIn("core.admin_config.ParishAdminConfig", settings.INSTALLED_APPS)
        self.assertNotIn("django.contrib.admin", settings.INSTALLED_APPS)

    # Their changelist_view calls redirect() without importing it — a 500 on
    # main before this branch, in core/admin.py, which this branch was asked
    # to leave alone. Reported; drop these from the set once it is fixed.
    KNOWN_BROKEN_LISTS = {"core.FirstVisitPage", "core.DonationPage"}

    def test_every_registration_still_opens(self):
        """Replacing the site must not lose a single @admin.register: every
        registered model's list (and add form, where adding is allowed)
        opens for the rector. Singletons redirect to their one row."""
        self.assertGreater(len(admin.site._registry), 30)
        request = RequestFactory().get("/admin/")
        request.user = self.rector
        for model, model_admin in admin.site._registry.items():
            opts = model._meta
            if opts.label in self.KNOWN_BROKEN_LISTS:
                continue
            with self.subTest(model=opts.label):
                url = reverse("admin:%s_%s_changelist" % (opts.app_label, opts.model_name))
                self.assertIn(self.client.get(url).status_code, (200, 302))
                if model_admin.has_add_permission(request):
                    url = reverse("admin:%s_%s_add" % (opts.app_label, opts.model_name))
                    self.assertEqual(self.client.get(url).status_code, 200)

    def test_the_unowned_apps_have_russian_headings(self):
        """The admin's group headings come from AppConfig.verbose_name. This
        branch named the apps nobody owns; the others are their areas' own."""
        index = self.client.get(reverse("admin:index"))
        names = {app["app_label"]: str(app["name"]) for app in index.context["app_list"]}
        for label, name in (("core", "Сайт и приход"), ("services", "Богослужения"),
                            ("publications", "Издания"), ("building", "Строительство храма"),
                            ("school", "Школа"), ("history", "История"),
                            ("visits", "Посещения сайта")):
            with self.subTest(app=label):
                self.assertEqual(names[label], name)

    def test_the_header_and_the_tab_carry_the_parish_name(self):
        site = SiteSettings.get_solo()
        site.parish_name = "Приход Святой Троицы"
        site.parish_name_short = "Троица"
        site.save()
        body = self.client.get(reverse("admin:index")).content.decode()
        self.assertIn("Приход Святой Троицы</a>", body)
        self.assertRegex(body, r"<title>[^<]*\| Троица</title>")

    def test_every_kind_of_admin_page_wears_the_parish_skin(self):
        """One template links the stylesheet, so all of them have it — the
        index, a list, a form, and the login page nobody is signed in on."""
        self.client.logout()
        self.assertIn("css/admin.css", self.client.get(reverse("admin:login")).content.decode())

        self.client.force_login(self.rector)
        for url in (reverse("admin:index"),
                    reverse("admin:core_contactmessage_changelist"),
                    reverse("admin:core_announcement_add")):
            with self.subTest(page=url):
                body = self.client.get(url).content.decode()
                self.assertIn("css/admin.css", body)
                self.assertIn("an-admin-sub", body)

    # ── the language ─────────────────────────────────────────────────────
    def test_the_admin_speaks_russian_whatever_the_browser_says(self):
        """/admin/ is outside i18n_patterns, so LocaleMiddleware would follow
        an English Accept-Language — the usual setting on a phone bought here."""
        response = self.client.get(reverse("admin:index"), HTTP_ACCEPT_LANGUAGE="en-US,en;q=0.9")
        body = response.content.decode()
        self.assertIn('lang="ru"', body)
        self.assertIn("Ждёт вашего внимания", body)
        self.assertIn("Выйти", body)            # Django's own chrome, in Russian

        self.client.logout()
        login = self.client.get(reverse("admin:login"), HTTP_ACCEPT_LANGUAGE="en-US").content.decode()
        self.assertIn('lang="ru"', login)

    def test_english_when_the_site_switch_chose_english(self):
        self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = "en"
        body = self.client.get(reverse("admin:index")).content.decode()
        self.assertIn('lang="en"', body)
        self.assertIn("Log out", body)

    def test_the_switch_is_in_the_header(self):
        body = self.client.get(reverse("admin:index")).content.decode()
        self.assertIn('action="%s"' % reverse("set_language"), body)
        self.assertIn('value="ru" lang="ru" aria-current="true"', body)

    # ── the first page ───────────────────────────────────────────────────
    def _cards(self):
        return self.client.get(reverse("admin:index")).context["parish_dashboard"]

    def test_nothing_waiting_is_said_in_words_not_in_zeroes(self):
        """A grid of noughts would bury the one number that is not one."""
        body = self.client.get(reverse("admin:index")).content.decode()
        self.assertIn("Ничего не ждёт", body)
        self.assertNotIn('class="an-card"', body)

    def test_the_first_page_says_what_is_waiting(self):
        Commemoration.objects.create(living_names="Марии")
        Commemoration.objects.create(living_names="Иоанна")
        body = self.client.get(reverse("admin:index")).content.decode()
        self.assertIn("Ждёт вашего внимания", body)
        self.assertIn("записки ждут печати", body)
        self.assertIn("status__exact=pending", body)

    def test_each_card_opens_exactly_the_rows_it_counted(self):
        """The whole card is the deep link, and a deep link is only as good as
        the changelist filter behind it. One row waiting and one dealt with,
        for every card whose model exists today."""
        someone = User.objects.create_user("parishioner", "p@example.com", "x")
        other = User.objects.create_user("other", "o@example.com", "x")
        ministry = Ministry.objects.create(name="Хор")
        waiting = {
            "core.contactmessage": (
                ContactMessage.objects.create(name="А", email="a@example.com", message="?"),
                ContactMessage.objects.create(name="Б", email="b@example.com", message="!",
                                              is_read=True)),
            "core.inquiry": (
                Inquiry.objects.create(name="А", about=Inquiry.About.CURIOUS),
                Inquiry.objects.create(name="Б", about=Inquiry.About.PRIEST, is_handled=True)),
            "commemorations.commemoration": (
                Commemoration.objects.create(living_names="Марии"),
                Commemoration.objects.create(living_names="Анны",
                                             status=Commemoration.Status.COMPLETED)),
            "council.membershiprequest": (
                MembershipRequest.objects.create(user=someone),
                MembershipRequest.objects.create(user=other,
                                                 status=MembershipRequest.Status.REJECTED)),
            "ministries.ministrymembership": (
                MinistryMembership.objects.create(ministry=ministry, user=someone),
                MinistryMembership.objects.create(ministry=ministry, user=other,
                                                  status=MinistryMembership.Status.ACTIVE)),
        }
        batch_ready = CommemorationBatch.objects.create(status=CommemorationBatch.Status.PDF_READY)
        batch_failed = CommemorationBatch.objects.create(status=CommemorationBatch.Status.FAILED)
        CommemorationBatch.objects.create(status=CommemorationBatch.Status.PRINTED)

        cards = self._cards()
        self.assertEqual(len(cards), len(waiting) + 2)
        for card in cards:
            with self.subTest(card=card["label"]):
                self.assertEqual(card["count"], 1)
                response = self.client.get(card["url"])
                self.assertEqual(response.status_code, 200)
                rows = list(response.context["cl"].result_list)
                self.assertEqual(len(rows), 1)
                label = rows[0]._meta.label_lower
                if label == "commemorations.commemorationbatch":
                    self.assertIn(rows[0].pk, (batch_ready.pk, batch_failed.pk))
                else:
                    self.assertEqual(rows[0].pk, waiting[label][0].pk)

    def test_card_labels_agree_with_the_count_in_russian(self):
        for n in range(1, 6):
            Inquiry.objects.create(name="Гость %d" % n, about=Inquiry.About.CURIOUS)
        [card] = self._cards()
        self.assertEqual((card["count"], card["label"]), (5, "обращений новичков ждут ответа"))
        Inquiry.objects.filter(name__in=["Гость 2", "Гость 3", "Гость 4", "Гость 5"]).delete()
        [card] = self._cards()
        self.assertEqual((card["count"], card["label"]), (1, "обращение новичка ждёт ответа"))

    def test_a_card_is_not_shown_to_someone_who_cannot_open_it(self):
        """An editor with no rights on the notes would only get a 403 from the link."""
        Commemoration.objects.create(living_names="Марии")
        editor = User.objects.create_user("editor", "e@example.com", "x", is_staff=True)
        self.client.force_login(editor)
        self.assertEqual(self._cards(), [])

        editor.user_permissions.add(Permission.objects.get(codename="view_commemoration"))
        self.client.force_login(User.objects.get(pk=editor.pk))
        self.assertEqual([c["count"] for c in self._cards()], [1])

    def test_a_missing_models_card_is_skipped(self):
        """Some cards name models other areas are still building. Until they
        exist — or if a model is removed, or a field renamed — the card is
        missing, never the page."""
        request = RequestFactory().get("/admin/")
        request.user = self.rector
        Commemoration.objects.create(living_names="Марии")

        forms = ("x", "x", "x")
        broken = [Card("nosuchapp", "Nothing", {}, "", ("нет модели",) * 3),
                  Card("commemorations", "Commemoration", {"no_such_field": True}, "", forms),
                  Card("commemorations", "Commemoration", {"status": "pending"},
                       "status__exact=pending",
                       ("записка ждёт печати", "записки ждут печати", "записок ждут печати"))]
        self.assertEqual([c["label"] for c in dashboard_cards(request, cards=broken)],
                         ["записка ждёт печати"])

    def test_the_cards_for_models_still_being_built_are_listed(self):
        """The contract with the other areas: these exact names are counted
        as soon as the models appear."""
        named = {(c.app_label, c.model_name, tuple(c.filters.items())) for c in CARDS}
        for expected in (("gallery", "Photo", (("is_approved", False),)),
                         ("ministries", "AccountSignup", (("approved", False),)),
                         ("commemorations", "ServiceRequest", (("status", "pending"),)),
                         ("requests", "ServiceRequest", (("status", "pending"),)),
                         ("commemorations", "Newcomer", (("status", "new"),)),
                         ("requests", "Newcomer", (("status", "new"),))):
            with self.subTest(card=expected[:2]):
                self.assertIn(expected, named)

    def test_a_card_whose_model_appears_is_counted(self):
        """What happens the day `gallery.Photo` lands, simulated with a model
        that exists now standing in under the same Card mechanics."""
        request = RequestFactory().get("/admin/")
        request.user = self.rector
        ContactMessage.objects.create(name="А", email="a@example.com", message="?")
        card = Card("core", "ContactMessage", {"is_read": False}, "is_read__exact=0",
                    ("фотография ждёт проверки", "фотографии ждут проверки",
                     "фотографий ждут проверки"))
        [shown] = dashboard_cards(request, cards=[card])
        self.assertEqual(shown["label"], "фотография ждёт проверки")
        self.assertTrue(shown["url"].endswith("?is_read__exact=0"))


class PluralTests(TestCase):
    def test_russian_has_three_forms(self):
        for number, form in ((0, 2), (1, 0), (2, 1), (4, 1), (5, 2), (11, 2), (12, 2),
                             (14, 2), (21, 0), (22, 1), (25, 2), (101, 0), (111, 2), (1004, 1)):
            with self.subTest(number=number):
                self.assertEqual(russian_form(number), form)

    def test_the_phrase_follows_the_count(self):
        with translation.override("ru"):
            self.assertEqual(ru_plural(3, "записка", "записки", "записок"), "записки")
            self.assertEqual(ru_plural(21, "записка", "записки", "записок"), "записка")

    def test_other_languages_take_the_first_and_last_forms_through_gettext(self):
        with translation.override("en"):
            # without a translation in the catalogue, ngettext's own fallback
            self.assertEqual(ru_plural(1, "записка", "записки", "записок"), "записка")
            self.assertEqual(ru_plural(3, "записка", "записки", "записок"), "записок")


class AdminStylesheetTests(TestCase):
    """static/css/admin.css is the whole look, so the things that would break
    it silently are pinned here."""

    def _css(self, name="admin.css"):
        return (CSS / name).read_text(encoding="utf-8")

    def _block(self, css, selector):
        start = css.index(selector + " {")
        return css[start:css.index("}", start)]

    def test_the_admin_and_the_site_share_one_palette(self):
        """admin.css carries the palette as literals so it is correct on its
        own (the admin does not load base.css). That is only safe while the
        two agree."""
        admin_light = self._block(self._css(), ":root")
        site = self._block(self._css("base.css"), ":root")

        def value(css, name):
            found = re.search(re.escape(name) + r":\s*(#[0-9A-Fa-f]{6})", css)
            return found.group(1).lower() if found else None

        for ours, theirs in (("--an-board", "--paper"), ("--an-panel", "--surface"),
                             ("--an-well", "--paper-deep"), ("--an-tint", "--accent-tint"),
                             ("--an-band", "--deep"), ("--an-band-2", "--deep-2"),
                             ("--an-mid", "--mid"), ("--an-rule", "--accent"),
                             ("--an-link", "--accent-deep"), ("--an-hairline", "--line"),
                             ("--an-on-band-2", "--ink-on-deep-2"),
                             ("--an-on-band-accent", "--accent-on-deep"),
                             ("--an-focus", "--focus")):
            with self.subTest(token=ours):
                self.assertIsNotNone(value(site, theirs))
                self.assertEqual(value(admin_light, ours), value(site, theirs))

    def test_every_colour_is_declared_in_all_three_theme_states(self):
        """Django's toggle stamps data-theme="dark", "light" or "auto", so a
        colour declared in only one block renders one theme's text on the
        other theme's ground."""
        css = self._css()
        light = set(re.findall(r"(--an-[a-z0-9-]+):", self._block(css, ":root")))
        self.assertIn("--an-board", light)
        for selector in (':root:not([data-theme="light"])', 'html[data-theme="dark"]'):
            declared = set(re.findall(r"(--an-[a-z0-9-]+):", self._block(css, selector)))
            with self.subTest(block=selector):
                self.assertEqual(light - declared, set())

    def test_the_mapping_outranks_djangos_own_blocks(self):
        """Django sets its variables under `html[data-theme="light"], :root`
        and `html[data-theme="dark"]`, both (0,1,1). Written as `html:root`,
        ours matches that and, loading later, wins."""
        css = self._css()
        self.assertIn("html:root {", css)
        self.assertIn("--header-bg:", self._block(css, "html:root"))

    def test_the_sidebar_does_not_take_the_module_frame(self):
        """Every app group in the nav sidebar is a `.module`; the module rule
        must not paint or frame the column (St Nina's 1.3:1 trap)."""
        block = self._block(self._css(), "body #nav-sidebar .module")
        self.assertIn("background: transparent", block)
        self.assertIn("border: 0", block)

    def test_the_chart_has_its_own_colours_in_every_theme(self):
        css = self._css()
        self.assertEqual(css.count("--an-chart-bar:"), 3)
        self.assertEqual(css.count("--an-chart-today:"), 3)
        self.assertIn("background: var(--an-chart-bar)", css)
        self.assertIn("background: var(--an-chart-today)", css)

    def test_no_gold(self):
        """DESIGN.md: one blue family, no gold anywhere."""
        self.assertNotIn("gold", self._css().lower())
