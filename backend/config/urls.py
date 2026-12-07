from django.contrib import admin
from django.urls import path

from yard import views_api, views_ui

urlpatterns = [
    path("", views_ui.overview, name="overview"),
    path("yard/", views_ui.yard, name="yard"),
    path("sessions/", views_ui.sessions, name="sessions"),
    path("gate-audit/", views_ui.audit, name="audit"),
    path("devices/", views_ui.devices, name="devices"),
    path("api/v1/edge/events/", views_api.events, name="api-events"),
    path("api/v1/edge/heartbeat/", views_api.heartbeat, name="api-heartbeat"),
    path("admin/", admin.site.urls),
]
