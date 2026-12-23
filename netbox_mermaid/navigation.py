# SPDX-License-Identifier: AGPL-3.0-or-later
from netbox.plugins import PluginMenu, PluginMenuItem

from .menuperms import guarded

menu: PluginMenu = PluginMenu(
    label="SoT Diagram",
    groups=(
        (
            "Visualization",
            (
                PluginMenuItem(
                    link="plugins:netbox_mermaid:diagram",
                    link_text="SoT Diagram",
                    staff_only=True,
                ),
                PluginMenuItem(
                    link="plugins:netbox_mermaid:report",
                    link_text="SoT Report",
                    staff_only=True,
                ),
            ),
        ),
    ),
    icon_class="mdi mdi-sitemap",
)
menu = guarded(menu)
