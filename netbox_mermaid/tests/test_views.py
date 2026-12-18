# SPDX-License-Identifier: AGPL-3.0-or-later
"""UI view tests for DiagramView and ReportView against a real DB (no mocks)."""

from __future__ import annotations

from importlib import import_module
from typing import Any



_django_test: Any = import_module("django.test")
_django_urls: Any = import_module("django.urls")
_TestCase: Any = _django_test.TestCase
_reverse: Any = _django_urls.reverse


class MermaidViewsTest(_TestCase):
    user: Any

    @classmethod
    def setUpTestData(cls) -> None:
        users_mod: Any = import_module("users.models")
        cls.user = users_mod.User.objects.create_superuser("mermaid-viewer", "mv@example.com", "pass")

    def setUp(self) -> None:
        self.client.force_login(self.user)

    def test_diagram_view_renders_default_and_scoped_modes(self) -> None:
        url = _reverse("plugins:netbox_mermaid:diagram")
        for query in (
            "",
            "?view=services&sanitize=1",
            "?view=physical",
            "?view=logical",
            "?view=all&tenant=missing",
        ):
            with self.subTest(query=query):
                resp = self.client.get(f"{url}{query}")
                self.assertEqual(resp.status_code, 200)

    def test_report_view_renders_formats_and_downloads(self) -> None:
        url = _reverse("plugins:netbox_mermaid:report")
        for fmt in ("markdown", "json", "toon"):
            with self.subTest(fmt=fmt):
                resp = self.client.get(f"{url}?format={fmt}&include_empty=1")
                self.assertEqual(resp.status_code, 200)
                dl = self.client.get(f"{url}?format={fmt}&download=1")
                self.assertEqual(dl.status_code, 200)
                self.assertIn("attachment; filename=", dl["Content-Disposition"])
