# SPDX-License-Identifier: AGPL-3.0-or-later
from django.urls import URLPattern, path

from . import views

app_name = "netbox_mermaid"

urlpatterns: list[URLPattern] = [
    path("diagram/", views.DiagramAPIView.as_view(), name="diagram"),
    path("report/", views.ReportAPIView.as_view(), name="report"),
]
