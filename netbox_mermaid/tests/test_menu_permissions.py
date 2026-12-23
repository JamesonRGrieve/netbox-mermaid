# SPDX-License-Identifier: AGPL-3.0-or-later
"""Every menu item and button shows only to a user who may use it (``menuperms.py``, plugin map rule 32).

Byte-identical in every plugin with a menu, like ``menuperms.py``.
"""

from __future__ import annotations

import importlib
from types import ModuleType
from typing import Any

from django.apps import apps
from django.test import SimpleTestCase
from netbox.plugins import PluginMenuButton, PluginMenuItem

PACKAGE: str = __name__.split(".")[0]
menuperms: ModuleType = importlib.import_module(f"{PACKAGE}.menuperms")
navigation: ModuleType = importlib.import_module(f"{PACKAGE}.navigation")


def _menu() -> Any:
    return vars(navigation).get("menu") or vars(navigation).get("menu_items")


def _entries() -> list[Any]:
    found: list[Any] = []
    for item in menuperms._items(_menu()):  # noqa: SLF001 - the same walk guarded() takes
        found.append(item)
        found.extend(item.buttons)
    return found


class NeededTest(SimpleTestCase):
    def test_list_add_and_import(self) -> None:
        self.assertEqual(menuperms.needed("plugins:netbox_x:disk_list"), ("netbox_x.view_disk",))
        self.assertEqual(menuperms.needed("plugins:netbox_x:disk_add"), ("netbox_x.add_disk",))
        self.assertEqual(menuperms.needed("plugins:netbox_x:disk_bulk_import"), ("netbox_x.add_disk",))

    def test_other_links_need_nothing(self) -> None:
        self.assertEqual(menuperms.needed("plugins:netbox_x:diagram"), ())
        self.assertEqual(menuperms.needed("dcim:site_list"), ())


class GuardedTest(SimpleTestCase):
    def test_sets_missing_and_keeps_given(self) -> None:
        bare = PluginMenuItem(
            link="plugins:netbox_x:disk_list",
            link_text="Disks",
            buttons=(PluginMenuButton("plugins:netbox_x:disk_add", "Add", "mdi mdi-plus-thick"),),
        )
        given = PluginMenuItem(
            link="plugins:netbox_x:disk_list",
            link_text="Disks",
            permissions=["netbox_x.change_disk"],
            buttons=(
                PluginMenuButton(
                    "plugins:netbox_x:disk_add", "Add", "mdi mdi-plus-thick", permissions=["netbox_x.change_disk"]
                ),
            ),
        )
        menu = (bare, given)
        self.assertIs(menuperms.guarded(menu), menu)
        self.assertEqual(tuple(bare.permissions), ("netbox_x.view_disk",))
        self.assertEqual(tuple(bare.buttons[0].permissions), ("netbox_x.add_disk",))
        self.assertEqual(list(given.permissions), ["netbox_x.change_disk"])
        self.assertEqual(list(given.buttons[0].permissions), ["netbox_x.change_disk"])


class PluginMenuTest(SimpleTestCase):
    def test_every_item_and_button_needs_a_real_permission(self) -> None:
        entries = _entries()
        self.assertTrue(entries)
        for entry in entries:
            with self.subTest(link=entry.link):
                guard = entry.permissions or getattr(entry, "staff_only", False)  # staff_only: superusers only
                self.assertTrue(guard, f"{entry.link} shows to every user")
                for perm in entry.permissions:
                    app_label, _, codename = str(perm).partition(".")
                    apps.get_model(app_label, codename.partition("_")[2])
