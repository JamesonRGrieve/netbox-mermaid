# SPDX-License-Identifier: AGPL-3.0-or-later
"""netbox-reticulum collector: ReticulumNodes nested under their host (a device XOR a VM: netbox-services'
``HostScopedModel`` fields ``device`` / ``virtual_machine``, N3), each with
a ``network`` edge to the ReticulumNetwork they join. A node with no host nests under its network.
Interface / destination leaf detail is omitted from the diagram for brevity and lives in full in the
SoT report. Optional — skipped when the plugin is absent.
"""

from __future__ import annotations

from importlib import import_module
from typing import Any

from .base import Collector, Edge, Node, Scope, display, host_in_scope, host_ref, nid

_SELECT = (
    "device",
    "device__site",
    "virtual_machine",
    "virtual_machine__site",
    "virtual_machine__cluster",
    "reticulum_network",
)


class ReticulumCollector(Collector):
    app_label = "netbox_reticulum"
    kind = "retnode"

    def collect(self, scope: Scope) -> tuple[list[Node], list[Edge]]:
        # import_module types the models Any: NetBox ships no Django stubs, so a direct import is Unknown under --strict
        models: Any = import_module("netbox_reticulum.models")

        nodes: list[Node] = []
        edges: list[Edge] = []

        if scope.mode == "all":
            for net in models.ReticulumNetwork.objects.all():
                nodes.append(Node(nid("retnet", net.pk), display(net, "name"), "retnet"))

        for node in models.ReticulumNode.objects.select_related(*_SELECT):
            if not host_in_scope(scope, node):
                continue
            host_id, _ = host_ref(node)
            # No host resolvable: nest under the network (only present in whole-SoT scope).
            parent = host_id or (nid("retnet", node.reticulum_network_id) if scope.mode == "all" else None)
            if parent is None:
                continue
            nodes.append(Node(nid("retnode", node.pk), display(node, "name"), "retnode", parent=parent))
            if host_id and node.reticulum_network_id:
                edges.append(Edge(nid("retnode", node.pk), nid("retnet", node.reticulum_network_id), "network"))

        return nodes, edges
