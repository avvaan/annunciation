"""Installs the parish's AdminSite in place of Django's default one.

Django's documented way of replacing the admin site: settings names this
config in INSTALLED_APPS instead of 'django.contrib.admin', and
`django.contrib.admin.site` then *is* ParishAdminSite — so every
@admin.register across the project keeps working with no change at all.

It lives in a module of its own rather than beside CoreConfig in apps.py:
Django resolves the plain 'core' entry by scanning core/apps.py for AppConfig
subclasses, and an AdminConfig imported there counts as a second candidate
("declares more than one default AppConfig").
"""

from django.contrib.admin.apps import AdminConfig


class ParishAdminConfig(AdminConfig):
    default_site = "core.admin_site.ParishAdminSite"
