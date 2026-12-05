"""Public pages of online giving (inside i18n_patterns: Russian unprefixed,
English under /en/). ``donate/pay/`` is the JSON endpoint the card forms
post to; it stays inside i18n_patterns, as at St Nina, so its messages come
back in the page's language."""
from django.urls import path

from . import views

app_name = "payments"

urlpatterns = [
    path("donate/online/", views.donate_online, name="donate_online"),
    path("donate/pay/", views.square_payment, name="square_payment"),
    path("donate/cancel/<str:token>/", views.donation_cancel_view, name="donation_cancel"),
    path("pledge/", views.pledge, name="pledge"),
    path("pledge/thank-you/", views.pledge_thanks, name="pledge_thanks"),
]
