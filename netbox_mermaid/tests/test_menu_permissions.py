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
from netbox.plugins import PluginMenu, PluginMenuButton, PluginMenuItem

PACKAGE: str = __name__.split(".")[0]
menuperms: ModuleType = importlib.import_module(f"{PACKAGE}.menuperms")
navigation: ModuleType = importlib.import_module(f"{PACKAGE}.navigation")


def _menu() -> Any:
    return vars(navigation).get("menu") or vars(navigation).get("menu_items")


def _permissions(entry: Any) -> list[str]:
    """An item's or button's permissions; NetBox's stubs don't declare the attribute."""
    return [str(p) for p in entry.permissions]


def _buttons(item: Any) -> list[Any]:
    return list(item.buttons)


def _entries() -> list[Any]:
    found: list[Any] = []
    for item in menuperms._items(_menu()):  # the same walk guarded() takes
        found.append(item)
        found.extend(_buttons(item))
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
        self.assertEqual(_permissions(bare), ["netbox_x.view_disk"])
        self.assertEqual(_permissions(_buttons(bare)[0]), ["netbox_x.add_disk"])
        self.assertEqual(_permissions(given), ["netbox_x.change_disk"])
        self.assertEqual(_permissions(_buttons(given)[0]), ["netbox_x.change_disk"])

    def test_walks_the_groups_of_a_plugin_menu(self) -> None:
        item = PluginMenuItem(link="plugins:netbox_x:pool_list", link_text="Pools")
        menu = PluginMenu(label="X", groups=(("Storage", (item,)),))
        self.assertIs(menuperms.guarded(menu), menu)
        self.assertEqual(_permissions(item), ["netbox_x.view_pool"])


class PluginMenuTest(SimpleTestCase):
    def test_every_item_and_button_needs_a_real_permission(self) -> None:
        entries = _entries()
        self.assertTrue(entries)
        for entry in entries:
            with self.subTest(link=entry.link):
                guard = _permissions(entry) or getattr(entry, "staff_only", False)  # staff_only: superusers only
                self.assertTrue(guard, f"{entry.link} shows to every user")
                for perm in _permissions(entry):
                    app_label, _, codename = perm.partition(".")
                    apps.get_model(app_label, codename.partition("_")[2])
