# SPDX-License-Identifier: AGPL-3.0-or-later
"""Report edge cases: dangling foreign keys, secret redaction, tags, broken models, markdown corners,
and the TOON encoder's quoting and list-item forms."""

from __future__ import annotations

from typing import Any, ClassVar

from dcim.models import Device
from django.contrib.contenttypes.models import ContentType
from django.db import DatabaseError
from django.test import SimpleTestCase, TestCase
from extras.models import Tag, Webhook
from ipam.models import IPAddress
from tenancy.models import Tenant
from utilities.testing import create_test_device

from netbox_mermaid.report import render_report, toon
from netbox_mermaid.report.introspect import REDACTED, collect_model, fk_value


class _BrokenMeta:
    """Just the ``Model._meta`` attributes ``collect_model`` reads."""

    label_lower: str = "mm.broken"
    verbose_name_plural: str = "brokens"
    model_name: str = "broken"
    object_name: str = "Broken"
    concrete_fields: ClassVar[list[Any]] = []
    many_to_many: ClassVar[list[Any]] = []


class _BrokenManager:
    @staticmethod
    def all() -> Any:
        raise DatabaseError("boom")


class _BrokenModel:
    """A model whose table query fails, as a model with a missing table does."""

    _meta = _BrokenMeta
    objects = _BrokenManager


class ForeignKeyValueTest(TestCase):
    device: ClassVar[Device]
    tenant: ClassVar[Tenant]

    @classmethod
    def setUpTestData(cls) -> None:
        cls.tenant = Tenant.objects.create(name="Fk Tenant", slug="fk-tenant")
        cls.device = create_test_device("fk-host", tenant=cls.tenant)

    def test_related_object_renders_as_its_display_string(self) -> None:
        device = Device.objects.get(pk=self.device.pk)
        self.assertEqual(fk_value(device, Device._meta.get_field("tenant")), "Fk Tenant")

    def test_unset_relation_is_none(self) -> None:
        device = Device.objects.get(pk=self.device.pk)
        self.assertIsNone(fk_value(device, Device._meta.get_field("rack")))

    def test_dangling_relation_falls_back_to_label_and_pk(self) -> None:
        device = Device.objects.get(pk=self.device.pk)
        device.tenant_id = 987654
        self.assertEqual(fk_value(device, Device._meta.get_field("tenant")), "tenancy.tenant:987654")


class CollectModelTest(TestCase):
    def test_secret_valued_field_is_redacted_and_the_key_kept(self) -> None:
        Webhook.objects.create(name="mm-hook", payload_url="https://example.com/hook", secret="s3cret-value")
        section = collect_model(Webhook)
        self.assertIsNone(section.error)
        self.assertEqual(len(section.objects), 1)
        self.assertEqual(section.objects[0]["secret"], REDACTED)
        self.assertIn("secret", section.fields)
        self.assertNotIn("s3cret-value", str(section.objects))

    def test_tags_are_listed_by_name(self) -> None:
        device = create_test_device("tag-host")
        tag = Tag.objects.create(name="mm-tag", slug="mm-tag")
        device.tags.add(tag)
        section = collect_model(Device)
        row = next(o for o in section.objects if o["name"] == "tag-host")
        self.assertEqual(row["tags"], ["mm-tag"])

    def test_a_model_without_tags_lists_none(self) -> None:
        section = collect_model(ContentType)
        self.assertIsNone(section.error)
        self.assertNotIn("tags", section.objects[0])

    def test_generic_fk_with_an_unresolvable_target_is_left_out(self) -> None:
        stale = ContentType.objects.create(app_label="mm_gone", model="gone")
        IPAddress.objects.create(address="192.0.2.99/24", assigned_object_type=stale, assigned_object_id=1)
        section = collect_model(IPAddress)
        self.assertIsNone(section.error)
        self.assertEqual(section.count, 1)
        self.assertNotIn("assigned_object", section.objects[0])

    def test_a_model_whose_query_fails_becomes_an_error_marker(self) -> None:
        section = collect_model(_BrokenModel)
        self.assertEqual(section.error, "DatabaseError: boom")
        self.assertEqual((section.model, section.label, section.count), ("Broken", "mm.broken", 0))
        self.assertEqual((section.fields, section.objects), ([], []))


class MarkdownCornerTest(SimpleTestCase):
    def test_header_without_generated_version_or_sections(self) -> None:
        content, content_type, filename = render_report({"summary": {}, "sections": []}, "markdown")
        self.assertEqual(content_type, "text/markdown; charset=utf-8")
        self.assertTrue(filename.endswith(".md"))
        self.assertIn("**Apps:** 0 · **Models:** 0 · **Objects:** 0", content)
        self.assertNotIn("**Generated:**", content)
        self.assertNotIn("**NetBox:**", content)
        self.assertNotIn("## Contents", content)

    def test_model_error_and_empty_model_are_shown(self) -> None:
        data: dict[str, Any] = {
            "summary": {"apps": 1, "models": 2, "objects": 0},
            "generated": "2026-01-01T00:00:00+00:00",
            "netbox_version": "4.6.0",
            "sections": [
                {
                    "group": "plugin",
                    "app_label": "netbox_x",
                    "app_name": "X",
                    "models": [
                        {
                            "model": "Broken",
                            "label": "netbox_x.broken",
                            "count": 0,
                            "error": "DatabaseError: boom",
                            "fields": [],
                            "objects": [],
                        },
                        {"model": "Empty", "label": "netbox_x.empty", "count": 0, "fields": [], "objects": []},
                    ],
                }
            ],
        }
        content, _, _ = render_report(data, "markdown")
        self.assertIn("**Generated:** 2026-01-01T00:00:00+00:00", content)
        self.assertIn("**NetBox:** 4.6.0", content)
        self.assertIn("- **In-house plugins**", content)
        self.assertIn("> ⚠️ could not introspect: DatabaseError: boom", content)
        self.assertIn("#### Empty — `netbox_x.empty` (0)\n\n_none_", content)


class ToonCornerTest(SimpleTestCase):
    def test_root_scalar_and_root_arrays(self) -> None:
        self.assertEqual(toon.encode("hello"), "hello")
        self.assertEqual(toon.encode(None), "null")
        self.assertEqual(toon.encode(["a", "b"]), "root[2]: a,b")
        self.assertEqual(toon.encode(("a", "b")), "root[2]: a,b")

    def test_float_and_dash_quoting(self) -> None:
        self.assertEqual(toon.scalar(2.5), "2.5")
        self.assertEqual(toon.scalar(float("inf")), '"inf"')
        self.assertEqual(toon.scalar("-"), '"-"')
        self.assertEqual(toon.scalar("- item"), '"- item"')

    def test_keys_with_spaces_or_delimiters_are_quoted(self) -> None:
        self.assertEqual(toon.encode({"a b": 1}), '"a b": 1')
        self.assertEqual(toon.encode({"k,x": "v"}), '"k,x": v')

    def test_empty_nested_mapping(self) -> None:
        self.assertEqual(toon.encode({"cfg": {}}), "cfg:")

    def test_list_items_of_every_shape(self) -> None:
        self.assertEqual(toon.encode({"rows": [{}, {"a": 1}]}).splitlines(), ["rows[2]:", "  -", "  - a: 1"])
        self.assertEqual(toon.encode({"m": [[1, 2], [3]]}).splitlines(), ["m[2]:", "  - [2]: 1,2", "  - [1]: 3"])
        self.assertEqual(toon.encode({"m": [[{"a": 1}]]}).splitlines(), ["m[1]:", "  -", "    - a: 1"])
        self.assertEqual(toon.encode({"m": [1, {"a": 1}]}).splitlines(), ["m[2]:", "  - 1", "  - a: 1"])

    def test_objects_with_different_key_order_are_not_tabular(self) -> None:
        out = toon.encode({"rows": [{"a": 1, "b": 2}, {"b": 2, "a": 1}]})
        self.assertEqual(out.splitlines()[0], "rows[2]:")
        self.assertNotIn("{", out)
