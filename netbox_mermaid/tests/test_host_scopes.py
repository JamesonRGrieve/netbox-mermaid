# SPDX-License-Identifier: AGPL-3.0-or-later
"""Host-anchored collectors (services, host roles, web servers, reticulum) across scope windows.

A service instance or role assignment sits on a device, a guest, or something else (a site): the
collector nests it under the host it can resolve and keeps it only when that host is inside the
window. Rows on a host outside the window, and rows whose target is neither a device nor a guest,
are dropped from a scoped diagram.
"""

from __future__ import annotations

from importlib import import_module
from typing import Any, ClassVar

from dcim.models import Device, Site
from django.contrib.contenttypes.models import ContentType
from django.test import TestCase
from utilities.testing import create_test_device, create_test_virtualmachine
from virtualization.models import VirtualMachine

from netbox_mermaid.collectors.base import Edge, Node, Scope
from netbox_mermaid.collectors.hostrole import HostRoleCollector
from netbox_mermaid.collectors.reticulum import ReticulumCollector
from netbox_mermaid.collectors.services import ServicesCollector
from netbox_mermaid.collectors.webserver import WebServerCollector

#: A primary key no device has.
GONE = 10**9


class _HostFixtures(TestCase):
    device: ClassVar[Device]
    other: ClassVar[Device]
    vm: ClassVar[VirtualMachine]
    site: ClassVar[Site]

    @classmethod
    def setUpTestData(cls) -> None:
        cls.device = create_test_device("hs-device")
        cls.other = create_test_device("hs-other")
        cls.vm = create_test_virtualmachine("hs-vm")
        cls.site = cls.device.site


class ServicesScopeTest(_HostFixtures):
    def _instances(self) -> tuple[Any, Any, Any]:
        svc: Any = import_module("netbox_services.models")
        catalog = svc.ServiceCatalog.objects.create(name="hs-app", display_name="Hs App")

        def make(model: type, pk: int, hostname: str) -> Any:
            return svc.ServiceInstance.objects.create(
                catalog=catalog,
                parent_object_type=ContentType.objects.get_for_model(model),
                parent_object_id=pk,
                hostname=hostname,
            )

        return (
            make(Device, self.device.pk, "dev.example.com"),
            make(VirtualMachine, self.vm.pk, "vm.example.com"),
            make(Site, self.site.pk, "site.example.com"),
        )

    def test_whole_sot_nests_each_instance_under_the_host_it_resolves(self) -> None:
        on_device, on_vm, on_site = self._instances()
        nodes, _ = ServicesCollector().collect(Scope())
        self.assertIn(
            Node(
                f"svc_{on_device.pk}",
                "Hs App\ndev.example.com",
                "service",
                parent=f"dev_{self.device.pk}",
                raw_attrs={"catalog": "Hs App"},
            ),
            nodes,
        )
        self.assertIn(
            Node(
                f"svc_{on_vm.pk}",
                "Hs App\nvm.example.com",
                "service",
                parent=f"vm_{self.vm.pk}",
                raw_attrs={"catalog": "Hs App"},
            ),
            nodes,
        )
        self.assertIn(
            Node(
                f"svc_{on_site.pk}", "Hs App\nsite.example.com", "service", parent=None, raw_attrs={"catalog": "Hs App"}
            ),
            nodes,
        )

    def test_device_window_keeps_only_that_devices_instances(self) -> None:
        on_device, _, _ = self._instances()
        nodes, _ = ServicesCollector().collect(Scope(mode="device", device_id=self.device.pk))
        self.assertEqual([n.id for n in nodes], [f"svc_{on_device.pk}"])
        nodes, _ = ServicesCollector().collect(Scope(mode="device", device_id=self.other.pk))
        self.assertEqual(nodes, [])

    def test_vm_window_keeps_only_that_guests_instances(self) -> None:
        _, on_vm, _ = self._instances()
        nodes, _ = ServicesCollector().collect(Scope(mode="vm", vm_id=self.vm.pk))
        self.assertEqual([n.id for n in nodes], [f"svc_{on_vm.pk}"])

    def test_an_instance_whose_host_is_gone_is_in_no_window(self) -> None:
        svc: Any = import_module("netbox_services.models")
        svc.ServiceInstance.objects.create(
            catalog=svc.ServiceCatalog.objects.create(name="hs-gone"),
            parent_object_type=ContentType.objects.get_for_model(Device),
            parent_object_id=GONE,
        )
        self.assertEqual(ServicesCollector().collect(Scope(mode="device", device_id=GONE))[0], [])


class HostRoleScopeTest(_HostFixtures):
    def _assignments(self) -> tuple[Any, Any, Any, Any]:
        svc: Any = import_module("netbox_services.models")
        role = svc.HostRole.objects.create(name="hs-role", display_name="Hs Role")

        def assign(model: type, pk: int) -> Any:
            return svc.HostRoleAssignment.objects.create(
                role=role, target_object_type=ContentType.objects.get_for_model(model), target_object_id=pk
            )

        return role, assign(Device, self.device.pk), assign(VirtualMachine, self.vm.pk), assign(Site, self.site.pk)

    def test_whole_sot_draws_roles_and_device_and_guest_assignments_but_not_other_targets(self) -> None:
        role, on_device, on_vm, on_site = self._assignments()
        nodes, edges = HostRoleCollector().collect(Scope())
        ids = {n.id for n in nodes}
        self.assertIn(f"hostrole_{role.pk}", ids)
        self.assertIn(
            Node(f"hostroleassign_{on_device.pk}", "hs-role", "hostroleassign", parent=f"dev_{self.device.pk}"), nodes
        )
        self.assertIn(Node(f"hostroleassign_{on_vm.pk}", "hs-role", "hostroleassign", parent=f"vm_{self.vm.pk}"), nodes)
        self.assertNotIn(f"hostroleassign_{on_site.pk}", ids)
        self.assertEqual(
            sorted(edges, key=lambda e: e.src),
            sorted(
                [
                    Edge(f"hostroleassign_{on_device.pk}", f"hostrole_{role.pk}", "role"),
                    Edge(f"hostroleassign_{on_vm.pk}", f"hostrole_{role.pk}", "role"),
                ],
                key=lambda e: e.src,
            ),
        )

    def test_windows_keep_only_assignments_on_their_host_and_no_role_nodes(self) -> None:
        _, on_device, on_vm, _ = self._assignments()
        nodes, edges = HostRoleCollector().collect(Scope(mode="device", device_id=self.device.pk))
        self.assertEqual([n.id for n in nodes], [f"hostroleassign_{on_device.pk}"])
        self.assertEqual(edges, [])
        nodes, _ = HostRoleCollector().collect(Scope(mode="vm", vm_id=self.vm.pk))
        self.assertEqual([n.id for n in nodes], [f"hostroleassign_{on_vm.pk}"])
        self.assertEqual(HostRoleCollector().collect(Scope(mode="device", device_id=self.other.pk)), ([], []))

    def test_an_assignment_whose_host_is_gone_is_in_no_window(self) -> None:
        svc: Any = import_module("netbox_services.models")
        svc.HostRoleAssignment.objects.create(
            role=svc.HostRole.objects.create(name="hs-gone-role"),
            target_object_type=ContentType.objects.get_for_model(Device),
            target_object_id=GONE,
        )
        self.assertEqual(HostRoleCollector().collect(Scope(mode="device", device_id=GONE)), ([], []))


class WebServerScopeTest(_HostFixtures):
    def test_server_links_its_service_and_nests_vhosts_and_pools(self) -> None:
        web: Any = import_module("netbox_webserver.models")
        svc: Any = import_module("netbox_services.models")
        catalog = svc.ServiceCatalog.objects.create(name="hs-web", display_name="Hs Web")
        service = svc.ServiceInstance.objects.create(
            catalog=catalog,
            parent_object_type=ContentType.objects.get_for_model(Device),
            parent_object_id=self.device.pk,
            hostname="web.example.com",
        )
        server = web.WebServer.objects.create(
            name="web1", engine="apache", device=self.device, service_instance=service
        )
        vhost = web.VirtualHost.objects.create(server=server, server_name="www.example.com", docroot="/var/www/html")
        pool = web.PHPFPMPool.objects.create(server=server, name="www")

        nodes, edges = WebServerCollector().collect(Scope(mode="device", device_id=self.device.pk))

        self.assertIn(Node(f"web_{server.pk}", "web1", "webserver", parent=f"dev_{self.device.pk}"), nodes)
        self.assertIn(Node(f"vhost_{vhost.pk}", "www.example.com", "vhost", parent=f"web_{server.pk}"), nodes)
        self.assertIn(Node(f"fpm_{pool.pk}", "www", "fpmpool", parent=f"web_{server.pk}"), nodes)
        self.assertEqual(edges, [Edge(f"web_{server.pk}", f"svc_{service.pk}", "service")])
        self.assertEqual(WebServerCollector().collect(Scope(mode="device", device_id=self.other.pk)), ([], []))


class ReticulumScopeTest(_HostFixtures):
    def test_nodes_on_another_device_are_outside_the_window(self) -> None:
        rns: Any = import_module("netbox_reticulum.models")
        net = rns.ReticulumNetwork.objects.create(name="hs-mesh")
        node = rns.ReticulumNode.objects.create(
            name="hs-n1", reticulum_network=net, identity_hash="hs-hash", role="endpoint", device=self.device
        )
        nodes, edges = ReticulumCollector().collect(Scope(mode="device", device_id=self.device.pk))
        self.assertEqual(nodes, [Node(f"retnode_{node.pk}", "hs-n1", "retnode", parent=f"dev_{self.device.pk}")])
        self.assertEqual(edges, [Edge(f"retnode_{node.pk}", f"retnet_{net.pk}", "network")])
        self.assertEqual(ReticulumCollector().collect(Scope(mode="device", device_id=self.other.pk)), ([], []))
