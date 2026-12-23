# SPDX-License-Identifier: AGPL-3.0-or-later
"""UI view tests for DiagramView and ReportView against a real DB (no mocks)."""

from __future__ import annotations

from typing import ClassVar

from django.test import TestCase
from django.urls import reverse
from users.models import User


class MermaidViewsTest(TestCase):
    user: ClassVar[User]

    @classmethod
    def setUpTestData(cls) -> None:
        cls.user = User.objects.create_superuser("mermaid-viewer", "mv@example.com", "pass")

    def setUp(self) -> None:
        self.client.force_login(self.user)

    def test_only_a_superuser_sees_the_pages(self) -> None:
        other = User.objects.create_user("mermaid-other", "mo@example.com", "pass")
        self.client.force_login(other)
        for name in ("diagram", "report"):
            with self.subTest(page=name):
                self.assertEqual(self.client.get(reverse(f"plugins:netbox_mermaid:{name}")).status_code, 403)

    def test_diagram_view_renders_default_and_scoped_modes(self) -> None:
        url = reverse("plugins:netbox_mermaid:diagram")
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
        url = reverse("plugins:netbox_mermaid:report")
        for fmt in ("markdown", "json", "toon"):
            with self.subTest(fmt=fmt):
                resp = self.client.get(f"{url}?format={fmt}&include_empty=1")
                self.assertEqual(resp.status_code, 200)
                dl = self.client.get(f"{url}?format={fmt}&download=1")
                self.assertEqual(dl.status_code, 200)
                self.assertIn("attachment; filename=", dl["Content-Disposition"])
