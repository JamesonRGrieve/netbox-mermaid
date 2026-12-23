# SPDX-License-Identifier: AGPL-3.0-or-later
"""Menu items and their buttons show only to a user who may use them (screen walk W1, card 593).

NetBox hides a menu item whose ``permissions`` the user lacks, and a menu group left empty, but a plugin item with
none shows to everyone: a client limited to one tenant's devices saw every plugin's menu. ``guarded`` gives each item
the view permission of its list and each button the permission its link names (``_add`` → add, ``_bulk_import`` →
add), unless the item or button already has some. The last line of ``navigation.py`` is ``menu = guarded(menu)`` (or
``menu_items = guarded(menu_items)``).

Byte-identical in every netbox-* plugin with a menu; the reference copy is netbox-services, and a change lands there
first (plugin map rule 32).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, TypeVar, cast

if TYPE_CHECKING:
    from collections.abc import Iterable

T = TypeVar("T")

_ACTIONS = {"list": "view", "add": "add", "bulk_import": "add"}


def needed(link: str) -> tuple[str, ...]:
    """The permission a link to ``plugins:<app>:<model>_<action>`` needs; none for any other link."""
    _, _, rest = link.partition("plugins:")
    app, _, view = rest.partition(":")
    for suffix, action in _ACTIONS.items():
        if app and view.endswith(f"_{suffix}"):
            return (f"{app}.{action}_{view[: -len(suffix) - 1]}",)
    return ()


def _guard(entry: Any) -> None:
    if not entry.permissions:
        entry.permissions = needed(str(entry.link))


def _items(menu: Any) -> Iterable[Any]:
    if isinstance(menu, (list, tuple)):
        return [*cast("Iterable[Any]", menu)]
    return [item for group in menu.groups for item in group.items]


def guarded(menu: T) -> T:
    """``menu`` (a PluginMenu, or a tuple of menu items) with every item and button guarded."""
    for item in _items(menu):
        _guard(item)
        for button in item.buttons:
            _guard(button)
    return menu
