# SPDX-License-Identifier: AGPL-3.0-or-later
"""netbox-webserver collector: WebServer (nested under its host), its VirtualHosts and PHP-FPM
pools as nested detail, the server→ServiceInstance link, and each VirtualHost's ``tls`` edge to the
netbox-pki certificate it serves (``VirtualHost.certificate``, an FK since N2; the edge is dropped where
the certificate isn't drawn, as outside the whole-SoT scope). Optional — skipped when the plugin is absent.
"""

from __future__ import annotations

from importlib import import_module
from typing import Any

from .base import Collector, Edge, Node, Scope, host_in_scope, host_ref, nid

_HOST_SELECT = (
    "device",
    "device__site",
    "virtual_machine",
    "virtual_machine__site",
    "virtual_machine__cluster",
    "virtual_machine__cluster___site",
)


class WebServerCollector(Collector):
    app_label = "netbox_webserver"
    kind = "webserver"

    def collect(self, scope: Scope) -> tuple[list[Node], list[Edge]]:
        # import_module types the models Any: NetBox ships no Django stubs, so a direct import is Unknown under --strict
        models: Any = import_module("netbox_webserver.models")

        nodes: list[Node] = []
        edges: list[Edge] = []
        included: set[int] = set()

        for server in models.WebServer.objects.select_related("service_instance", *_HOST_SELECT):
            if not host_in_scope(scope, server):
                continue
            included.add(server.pk)
            host_id, _ = host_ref(server)
            nodes.append(Node(nid("web", server.pk), server.name, "webserver", parent=host_id))
            if server.service_instance_id:
                edges.append(Edge(nid("web", server.pk), nid("svc", server.service_instance_id), "service"))

        for vhost in models.VirtualHost.objects.filter(server_id__in=included):
            nodes.append(Node(nid("vhost", vhost.pk), vhost.server_name, "vhost", parent=nid("web", vhost.server_id)))
            if vhost.certificate_id:
                edges.append(Edge(nid("vhost", vhost.pk), nid("cert", vhost.certificate_id), "tls"))
        for pool in models.PHPFPMPool.objects.filter(server_id__in=included):
            nodes.append(Node(nid("fpm", pool.pk), pool.name, "fpmpool", parent=nid("web", pool.server_id)))

        return nodes, edges
