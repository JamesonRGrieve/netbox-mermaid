# SPDX-License-Identifier: AGPL-3.0-or-later
"""API tests against a real DB + real authenticated API client (no mocks).

Exercises ``GET /api/plugins/mermaid/diagram/`` (and its ``?sanitize=true`` variant): a 200, a
non-empty ``mermaid`` string, integer counts, and the ``sanitized`` flag echoing the request.
"""

from utilities.testing import APITestCase, create_test_device

_URL = "/api/plugins/mermaid/diagram/"


class DiagramAPITest(APITestCase):
    header: dict[str, str]

    @classmethod
    def setUpTestData(cls) -> None:
        create_test_device("mm-api-host")

    def test_get_diagram(self) -> None:
        response = self.client.get(_URL, HTTP_AUTHORIZATION=self.header["HTTP_AUTHORIZATION"])
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertIn("mermaid", body)
        self.assertIn("\nflowchart TD\n", body["mermaid"])
        self.assertIsInstance(body["node_count"], int)
        self.assertIsInstance(body["edge_count"], int)
        self.assertGreater(body["node_count"], 0)
        self.assertFalse(body["sanitized"])

    def test_get_diagram_sanitized(self) -> None:
        response = self.client.get(f"{_URL}?sanitize=true", HTTP_AUTHORIZATION=self.header["HTTP_AUTHORIZATION"])
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertTrue(body["mermaid"])
        self.assertTrue(body["sanitized"])
        # The seeded device's real name must not appear in the public-safe diagram.
        self.assertNotIn("mm-api-host", body["mermaid"])

    def test_get_diagram_scoped(self) -> None:
        response = self.client.get(f"{_URL}?scope=all", HTTP_AUTHORIZATION=self.header["HTTP_AUTHORIZATION"])
        self.assertEqual(response.status_code, 200)
        self.assertIn("\nflowchart TD\n", response.json()["mermaid"])

    def setUp(self) -> None:
        super().setUp()
        self.user.is_superuser = True
        self.user.save()

    def test_a_user_who_is_not_superuser_is_denied(self) -> None:
        self.user.is_superuser = False
        self.user.save()
        response = self.client.get(_URL, HTTP_AUTHORIZATION=self.header["HTTP_AUTHORIZATION"])
        self.assertEqual(response.status_code, 403)

    def test_unauthenticated_denied(self) -> None:
        response = self.client.get(_URL)
        self.assertIn(response.status_code, (401, 403))
