"""What the first page of the admin knows about who reads the public site.

Ported from St Nina's visits app. One row per page shown to one visitor.
Nothing in it names a person: the `visitor` column is a scrambled code that
only stays the same for one day (see visits/middleware.py), there is no
cookie, and the address the request came from is never written down. So the
counts are honest about what they are — a *visit* is one person on one day,
and somebody who reads on Saturday and again on Sunday is two visits.
"""

from django.db import models
from django.utils import timezone
from django.utils.translation import gettext_lazy as _


class PageView(models.Model):
    DEVICE_CHOICES = [
        ("phone", _("Телефон")),
        ("tablet", _("Планшет")),
        ("desktop", _("Компьютер")),
    ]

    at = models.DateTimeField(_("Когда"), default=timezone.now, db_index=True)
    # The parish's own calendar day (TIME_ZONE, America/New_York), kept beside
    # the moment so every count groups on a plain indexed date rather than
    # converting time zones inside the query.
    day = models.DateField(_("День"), db_index=True)
    # Without the /en/ prefix, so a page read in both languages is one page;
    # the language is its own column.
    path = models.CharField(_("Адрес страницы"), max_length=255)
    title = models.CharField(_("Заголовок"), max_length=200, blank=True)
    lang = models.CharField(_("Язык"), max_length=2, default="ru")
    visitor = models.CharField(_("Код посетителя"), max_length=16)
    # Where the visit came from: a known name ("Google", "Facebook"), another
    # site's host, or a newsletter's utm_source. Blank for a link inside this
    # site, a bookmark, or an address typed in.
    source = models.CharField(_("Откуда пришли"), max_length=100, blank=True)
    device = models.CharField(_("Устройство"), max_length=7, choices=DEVICE_CHOICES,
                              default="desktop")

    class Meta:
        ordering = ["-at"]
        verbose_name = _("просмотр страницы")
        verbose_name_plural = _("просмотры страниц")

    def __str__(self):
        return "%s · %s" % (self.day, self.path)
