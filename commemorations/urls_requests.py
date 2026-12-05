"""Заявки на требы и карточка гостя.

Отдельное пространство имён, а не commemorations: пункт «Записки» в шапке
подсвечивается по пространству имён commemorations, и на этих страницах
он гореть не должен.
"""

from django.urls import path

from . import views

app_name = "requests"

urlpatterns = [
    path("trebas/request/", views.service_request, name="service_request"),
    path("trebas/request/sent/", views.service_request_sent, name="service_request_sent"),
    path("welcome/", views.newcomer, name="newcomer"),
    path("welcome/thanks/", views.newcomer_thanks, name="newcomer_thanks"),
]
