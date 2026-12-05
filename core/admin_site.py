"""The parish's own admin site — the stock Django admin with a first page.

Ported from St Nina's main/admin_site.py. Opening the admin used to land on
the plain list of every application, which says the same thing every
morning. This site keeps that list (it is how you reach every section) but
puts above it the short answer to "is there anything for me today": the
notes to print, the letters and enquiries nobody has answered yet, the
requests waiting for a decision — and, above even that, how many people have
been reading the site (visits/stats.py).

Every count is one COUNT over a column, run on the index page alone, and
every one of them is allowed to fail: a broken or missing piece loses its
card, never the page. A card is also skipped for a staff member who has no
permission to see that model — an editor should not be shown a number they
cannot open.

Some cards name models other parts of the site are still building (the
gallery's photographs, the account sign-ups, service requests, newcomers).
Until those models exist their cards are simply skipped, exactly like a
model that was removed.

Two things the parish site adds to St Nina's:

  · The header and the browser tab carry the parish name from SiteSettings,
    so a rename in the admin reaches the admin too.
  · The admin speaks Russian unless the person chose otherwise. Django's
    LocaleMiddleware would follow the browser's Accept-Language on /admin/
    (it is outside i18n_patterns), and many parishioners' phones and
    computers here are set to English — the secretary would get an English
    admin she never asked for. So the admin uses the language cookie the
    site's own RU/EN switch sets, and Russian when there is none.
"""

from functools import update_wrapper

from django.apps import apps
from django.conf import settings
from django.contrib.admin import AdminSite
from django.urls import NoReverseMatch, reverse
from django.utils import translation
from django.utils.translation import gettext_lazy as _

from .plurals import ru_plural


class Card:
    """One line of the worklist: what to count, and where it is edited.

    `forms` are the label's three Russian plural forms (one, few, many), the
    whole phrase agreeing with the count: 1 записка ждёт печати, 3 записки
    ждут печати, 5 записок ждут печати. See core/plurals.py.
    """

    def __init__(self, app_label, model_name, filters, query, forms):
        self.app_label = app_label
        self.model_name = model_name
        self.filters = filters
        self.query = query          # the changelist filter that shows exactly these
        self.forms = forms

    def label(self, count):
        return ru_plural(count, *self.forms)


# The order is the order of the parish's day: what the public sent in, then
# what the office owes them, then who is waiting to be let in.
#
# Service requests and newcomers may live in `commemorations` or in a new app
# `requests` — both labels are listed; the one that does not exist is skipped.
CARDS = [
    Card("gallery", "Photo", {"is_approved": False}, "is_approved__exact=0",
         ("фотография ждёт проверки", "фотографии ждут проверки",
          "фотографий ждут проверки")),
    Card("core", "ContactMessage", {"is_read": False}, "is_read__exact=0",
         ("непрочитанное письмо с сайта", "непрочитанных письма с сайта",
          "непрочитанных писем с сайта")),
    Card("core", "Inquiry", {"is_handled": False}, "is_handled__exact=0",
         ("обращение новичка ждёт ответа", "обращения новичков ждут ответа",
          "обращений новичков ждут ответа")),
    Card("commemorations", "Commemoration", {"status": "pending"}, "status__exact=pending",
         ("записка ждёт печати", "записки ждут печати", "записок ждут печати")),
    Card("commemorations", "CommemorationBatch", {"status": "pdf_ready"},
         "status__exact=pdf_ready",
         ("пачка записок не отмечена напечатанной", "пачки записок не отмечены напечатанными",
          "пачек записок не отмечены напечатанными")),
    Card("commemorations", "CommemorationBatch", {"status": "failed"}, "status__exact=failed",
         ("пачка записок с ошибкой PDF", "пачки записок с ошибкой PDF",
          "пачек записок с ошибкой PDF")),
    *[
        Card(label, "ServiceRequest", {"status": "pending"}, "status__exact=pending",
             ("просьба о требе ждёт ответа", "просьбы о требах ждут ответа",
              "просьб о требах ждут ответа"))
        for label in ("commemorations", "requests")
    ],
    *[
        Card(label, "Newcomer", {"status": "new"}, "status__exact=new",
             ("новичок ждёт приветствия", "новичка ждут приветствия",
              "новичков ждут приветствия"))
        for label in ("commemorations", "requests")
    ],
    Card("shop", "Order", {"status": "paid"}, "status__exact=paid",
         ("заказ из лавки ждёт выдачи", "заказа из лавки ждут выдачи",
          "заказов из лавки ждут выдачи")),
    Card("council", "MembershipRequest", {"status": "pending"}, "status__exact=pending",
         ("заявка в портал совета ждёт решения", "заявки в портал совета ждут решения",
          "заявок в портал совета ждут решения")),
    Card("ministries", "MinistryMembership", {"status": "pending"}, "status__exact=pending",
         ("заявка в служение ждёт решения", "заявки в служения ждут решения",
          "заявок в служения ждут решения")),
    Card("ministries", "AccountSignup", {"approved": False}, "approved__exact=0",
         ("регистрация ждёт одобрения", "регистрации ждут одобрения",
          "регистраций ждут одобрения")),
]


def dashboard_cards(request, cards=CARDS):
    """The cards that actually need attention, in the order of CARDS.

    A count of nought is left out on purpose: this is a worklist, not a menu —
    the application list underneath is the menu, and a grid of zeroes would
    bury the one number that is not.
    """
    waiting = []
    for card in cards:
        try:
            model = apps.get_model(card.app_label, card.model_name)
        except LookupError:            # not built yet, or removed or renamed
            continue

        opts = model._meta
        if not request.user.has_perm("%s.view_%s" % (opts.app_label, opts.model_name)):
            continue

        try:
            count = model._default_manager.filter(**card.filters).count()
            url = reverse("admin:%s_%s_changelist" % (opts.app_label, opts.model_name))
        except NoReverseMatch:         # the model is not registered in the admin
            continue
        except Exception:              # a missing table, a renamed field — never a 500
            continue

        if count:
            waiting.append({"count": count, "label": card.label(count),
                            "url": "%s?%s" % (url, card.query)})
    return waiting


def visits_panel(request):
    """The site's visits for the top of the first page (visits/stats.py), or
    None — for someone not allowed to see them, and for any failure at all:
    the office opens this page to work, and a broken counter must not stop it.
    """
    try:
        from visits.stats import dashboard
        return dashboard(request)
    except Exception:
        return None


def admin_language(request):
    """The language the admin speaks for this request: the one chosen with
    the site's RU/EN switch (its cookie), otherwise the site's default —
    never the browser's Accept-Language. See the module docstring."""
    chosen = request.COOKIES.get(settings.LANGUAGE_COOKIE_NAME)
    if chosen not in dict(settings.LANGUAGES):
        chosen = settings.LANGUAGE_CODE
    return chosen


def activate_admin_language(request):
    # Activated, not overridden in a `with` block: a TemplateResponse renders
    # after the view has returned, and must still see this language.
    # LocaleMiddleware activates afresh on the next request.
    language = admin_language(request)
    translation.activate(language)
    request.LANGUAGE_CODE = translation.get_language()


def parish_names():
    """(full name, short name) from SiteSettings, or the defaults if the
    table cannot be read (a fresh database before `migrate`)."""
    try:
        from .models import SiteSettings
        site = SiteSettings.get_solo()
        return site.parish_name, (site.parish_name_short or site.parish_name)
    except Exception:
        return ParishAdminSite.site_header, ParishAdminSite.site_title


class ParishAdminSite(AdminSite):
    """Installed through core.admin_config.ParishAdminConfig, so `admin.site`
    is this and every existing @admin.register keeps working untouched."""

    # Fallbacks only: each_context() puts the names from SiteSettings in.
    site_header = _("Приход Благовещения Пресвятой Богородицы")
    site_title = _("Благовещение")
    index_title = _("Приходская канцелярия")

    def admin_view(self, view, cacheable=False):
        inner = super().admin_view(view, cacheable)

        def in_parish_language(request, *args, **kwargs):
            activate_admin_language(request)
            return inner(request, *args, **kwargs)

        return update_wrapper(in_parish_language, inner)

    def login(self, request, extra_context=None):
        # The one admin view Django does not pass through admin_view().
        activate_admin_language(request)
        return super().login(request, extra_context)

    def each_context(self, request):
        context = super().each_context(request)
        context["site_header"], context["site_title"] = parish_names()
        return context

    def index(self, request, extra_context=None):
        context = {"parish_dashboard": dashboard_cards(request),
                   "site_visits": visits_panel(request)}
        context.update(extra_context or {})
        return super().index(request, context)
