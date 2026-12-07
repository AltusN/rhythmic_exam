from django.urls import path

from accounts import views

urlpatterns = [
    path("me/", views.my_sittings, name="my_sittings"),
]
