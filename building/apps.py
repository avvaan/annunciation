from django.apps import AppConfig
from django.utils.translation import gettext_lazy as _


class BuildingConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "building"
    # The group heading in the admin.
    verbose_name = _("Строительство храма")
