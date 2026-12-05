from django.urls import path

from . import views

app_name = "shop"

urlpatterns = [
    path("", views.shop_index, name="index"),
    path("cart/", views.cart_view, name="cart"),
    path("cart/add/<int:product_id>/", views.cart_add, name="cart_add"),
    path("cart/update/<int:product_id>/", views.cart_update, name="cart_update"),
    path("cart/remove/<int:product_id>/", views.cart_remove, name="cart_remove"),
    path("checkout/", views.checkout, name="checkout"),
    path("checkout/pay/", views.checkout_pay, name="checkout_pay"),
    path("order/confirmation/", views.order_confirmation, name="order_confirmation"),
    # Last: product slugs may be Cyrillic (see models.unique_slug), and never
    # take the reserved words above.
    path("<str:slug>/", views.product_detail, name="product_detail"),
]
