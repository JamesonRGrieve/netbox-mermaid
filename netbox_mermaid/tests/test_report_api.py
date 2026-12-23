# SPDX-License-Identifier: AGPL-3.0-or-later
"""Report API tests against a real DB + real authenticated API client (no mocks).

Exercises ``GET /api/plugins/mermaid/report/`` across all three formats: the right content-type per
format, a parseable JSON body, the seeded object surfacing in the output, and the download
disposition when requested.
"""

import json

from utilities.testing import APITestCase, create_test_device

_URL = "/api/plugins/mermaid/report/"


class ReportAPITest(APITestCase):
    header: dict[str, str]

    @classmethod
    def setUpTestData(cls) -> None:
        create_test_device("rpt-api-host")

    def test_json_format(self) -> None:
        response = self.client.get(f"{_URL}?format=json", HTTP_AUTHORIZATION=self.header["HTTP_AUTHORIZATION"])
        self.assertEqual(response.status_code, 200)
        self.assertIn("application/json", response["Content-Type"])
        body = json.loads(response.content)
        self.assertEqual(body["report"], "netbox-sot")
        labels = {s["app_label"] for s in body["sections"]}
        self.assertIn("dcim", labels)

    def test_markdown_format_default(self) -> None:
        response = self.client.get(_URL, HTTP_AUTHORIZATION=self.header["HTTP_AUTHORIZATION"])
        self.assertEqual(response.status_code, 200)
        self.assertIn("text/markdown", response["Content-Type"])
        self.assertIn(b"# NetBox Source-of-Truth Report", response.content)
        self.assertIn(b"rpt-api-host", response.content)

    def test_toon_format(self) -> None:
        response = self.client.get(f"{_URL}?format=toon", HTTP_AUTHORIZATION=self.header["HTTP_AUTHORIZATION"])
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.content.startswith(b"report: netbox-sot"))

    def test_download_disposition(self) -> None:
        response = self.client.get(
            f"{_URL}?format=json&download=1", HTTP_AUTHORIZATION=self.header["HTTP_AUTHORIZATION"]
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn("attachment", response["Content-Disposition"])
        self.assertIn("netbox-sot-report.json", response["Content-Disposition"])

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
