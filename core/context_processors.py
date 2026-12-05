from django.utils.functional import SimpleLazyObject

from .models import SiteSettings


def _shop_in_menu():
    """The footer links the church store only when it is open and has
    something to show: an empty store is worse than no link. Lazy, so the
    query runs only on pages that render the footer."""
    try:
        from shop.models import Product, ShopSettings

        return bool(ShopSettings.get_solo().is_open
                    and Product.objects.filter(is_active=True).exists())
    except Exception:  # before migrate, or the app missing
        return False


def _coffee_in_menu():
    """The Coffee Hour rota is linked once a public ministry keeps one."""
    try:
        from ministries.coffee_hour import coffee_ministry

        ministry = coffee_ministry()
        return bool(ministry is not None and not ministry.is_private)
    except Exception:
        return False


def site_settings(request):
    return {
        "site_settings": SiteSettings.get_solo(),
        "shop_in_menu": SimpleLazyObject(_shop_in_menu),
        "coffee_in_menu": SimpleLazyObject(_coffee_in_menu),
    }
