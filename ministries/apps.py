from django.apps import AppConfig, apps


class MinistriesConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "ministries"
    verbose_name = "Служения"

    def ready(self):
        # Ministry photos are mirrored into the public gallery's albums when
        # the gallery app is installed (it owns Album and Photo).
        if apps.is_installed("gallery"):
            from . import gallery_sync

            gallery_sync.connect()
