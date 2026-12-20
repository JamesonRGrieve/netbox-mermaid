# SPDX-License-Identifier: AGPL-3.0-or-later
"""Core, logical and physical collectors against real NetBox objects, across scope modes.

Each test builds the objects it asserts on and checks the exact nodes and edges the collector
returns, including the scope windows (site / device / vm) that drop objects outside them.
"""

from __future__ import annotations

from typing import ClassVar

from dcim.models import Cable, Device, DeviceRole, Interface, Location, PowerFeed, PowerPanel, PowerPort, Region, Site
from django.test import TestCase
from ipam.models import VLAN, VRF, IPAddress, Prefix, VLANGroup
from tenancy.models import Tenant
from utilities.testing import create_test_device
from virtualization.models import Cluster, ClusterType, VirtualMachine, VMInterface

from netbox_mermaid.collectors.base import Edge, Node, Scope
from netbox_mermaid.collectors.core import CoreCollector
from netbox_mermaid.collectors.logical import LogicalCollector
from netbox_mermaid.collectors.physical import PhysicalCollector


def _ids(nodes: list[Node]) -> set[str]:
    return {n.id for n in nodes}


class CoreCollectorScopeTest(TestCase):
    tenant: ClassVar[Tenant]
    site_a: ClassVar[Site]
    site_b: ClassVar[Site]
    hall: ClassVar[Location]
    rack_room: ClassVar[Location]
    dev_a: ClassVar[Device]
    dev_b: ClassVar[Device]
    vm: ClassVar[VirtualMachine]

    @classmethod
    def setUpTestData(cls) -> None:
        cls.tenant = Tenant.objects.create(name="Core Tenant", slug="core-tenant")
        cls.site_a = Site.objects.create(name="Core Site A", slug="core-site-a", tenant=cls.tenant)
        cls.site_b = Site.objects.create(name="Core Site B", slug="core-site-b")
        cls.hall = Location.objects.create(name="Hall", slug="hall", site=cls.site_a, status="active")
        cls.rack_room = Location.objects.create(
            name="Rack Room", slug="rack-room", site=cls.site_a, parent=cls.hall, status="active"
        )
        cls.dev_a = create_test_device("core-a", site=cls.site_a, location=cls.rack_room)
        cls.dev_a.primary_ip4 = IPAddress.objects.create(address="192.0.2.5/24")
        cls.dev_a.save()
        cls.dev_b = create_test_device("core-b", site=cls.site_b)
        cluster = Cluster.objects.create(
            name="core-cluster", type=ClusterType.objects.create(name="Core PVE", slug="core-pve"), scope=cls.site_a
        )
        cls.vm = VirtualMachine.objects.create(name="core-vm", cluster=cluster)
        cls.vm.primary_ip6 = IPAddress.objects.create(address="2001:db8::5/64")
        cls.vm.save()

    def test_whole_sot_draws_tenant_site_location_device_and_vm(self) -> None:
        nodes, edges = CoreCollector().collect(Scope())
        self.assertEqual(edges, [])
        self.assertIn(Node(f"tenant_{self.tenant.pk}", "Core Tenant", "tenant"), nodes)
        self.assertIn(Node(f"site_{self.site_a.pk}", "Core Site A", "site", parent=f"tenant_{self.tenant.pk}"), nodes)
        self.assertIn(Node(f"site_{self.site_b.pk}", "Core Site B", "site", parent=None), nodes)
        self.assertIn(Node(f"loc_{self.hall.pk}", "Hall", "location", parent=f"site_{self.site_a.pk}"), nodes)
        self.assertIn(Node(f"loc_{self.rack_room.pk}", "Rack Room", "location", parent=f"loc_{self.hall.pk}"), nodes)
        self.assertIn(
            Node(
                f"dev_{self.dev_a.pk}", "core-a\nDevice Role 1 · 192.0.2.5", "device", parent=f"loc_{self.rack_room.pk}"
            ),
            nodes,
        )
        self.assertIn(
            Node(f"dev_{self.dev_b.pk}", "core-b\nDevice Role 1", "device", parent=f"site_{self.site_b.pk}"), nodes
        )
        self.assertIn(Node(f"vm_{self.vm.pk}", "core-vm\n2001:db8::5", "vm", parent=f"site_{self.site_a.pk}"), nodes)

    def test_site_window_keeps_only_that_site(self) -> None:
        nodes, _ = CoreCollector().collect(Scope(mode="site", site_id=self.site_b.pk))
        self.assertEqual(_ids(nodes), {f"dev_{self.dev_b.pk}", f"site_{self.site_b.pk}"})
        nodes, _ = CoreCollector().collect(Scope(mode="site", site_id=self.site_a.pk))
        self.assertIn(f"vm_{self.vm.pk}", _ids(nodes))
        self.assertNotIn(f"dev_{self.dev_b.pk}", _ids(nodes))

    def test_device_window_draws_the_device_its_locations_site_and_tenant(self) -> None:
        nodes, _ = CoreCollector().collect(Scope(mode="device", device_id=self.dev_a.pk))
        self.assertEqual(
            _ids(nodes),
            {
                f"dev_{self.dev_a.pk}",
                f"loc_{self.rack_room.pk}",
                f"loc_{self.hall.pk}",
                f"site_{self.site_a.pk}",
                f"tenant_{self.tenant.pk}",
            },
        )

    def test_vm_window_draws_only_the_guest_and_its_site(self) -> None:
        nodes, _ = CoreCollector().collect(Scope(mode="vm", vm_id=self.vm.pk))
        self.assertEqual(_ids(nodes), {f"vm_{self.vm.pk}", f"site_{self.site_a.pk}", f"tenant_{self.tenant.pk}"})

    def test_logical_view_draws_sites_but_no_hosts(self) -> None:
        nodes, _ = CoreCollector().collect(Scope(view="logical"))
        self.assertEqual({n.kind for n in nodes}, {"site", "tenant"})
        self.assertEqual(_ids(nodes), {f"site_{self.site_a.pk}", f"site_{self.site_b.pk}", f"tenant_{self.tenant.pk}"})

    def test_tenant_window_boxes_the_tenants_sites(self) -> None:
        self.dev_b.tenant = self.tenant
        self.dev_b.save()
        nodes, _ = CoreCollector().collect(Scope(tenant_id=self.tenant.pk))
        self.assertIn(Node(f"site_{self.site_b.pk}", "Core Site B", "site", parent=f"tenant_{self.tenant.pk}"), nodes)
        self.assertIn(Node(f"tenant_{self.tenant.pk}", "Core Tenant", "tenant"), nodes)

    def test_an_unknown_scope_mode_draws_nothing(self) -> None:
        self.assertEqual(CoreCollector().collect(Scope(mode="galaxy")), ([], []))

    def test_a_tenant_without_hosts_gets_no_box(self) -> None:
        idle = Tenant.objects.create(name="Core Idle", slug="core-idle")
        self.assertEqual(CoreCollector().collect(Scope(tenant_id=idle.pk)), ([], []))


class LogicalCollectorTest(TestCase):
    site: ClassVar[Site]
    other_site: ClassVar[Site]

    @classmethod
    def setUpTestData(cls) -> None:
        cls.site = Site.objects.create(name="Logical Site", slug="logical-site")
        cls.other_site = Site.objects.create(name="Logical Other", slug="logical-other")

    def _address(self, device: Device, name: str, address: str, vrf: VRF | None = None) -> IPAddress:
        iface = Interface.objects.create(device=device, name=name, type="1000base-t")
        return IPAddress.objects.create(address=address, assigned_object=iface, vrf=vrf)

    def test_site_window_draws_vlanless_prefix_with_gateway_hosts_and_guests(self) -> None:
        prefix = Prefix.objects.create(prefix="192.0.2.0/24", scope=self.site)
        router = create_test_device("lg-router", site=self.site)
        router.role = DeviceRole.objects.create(name="Router", slug="router", color="ff0000")
        router.save()
        host = create_test_device("lg-host", site=self.site)
        elsewhere = create_test_device("lg-elsewhere", site=self.other_site)
        vm = VirtualMachine.objects.create(name="lg-vm", site=self.site)
        self._address(router, "svi", "192.0.2.1/24")
        self._address(host, "eth0", "192.0.2.10/24")
        self._address(host, "eth1", "203.0.113.9/24")  # inside no drawn prefix: ignored
        self._address(elsewhere, "eth0", "192.0.2.77/24")  # outside the site window: ignored
        VMInterface.objects.create(virtual_machine=vm, name="eth0")
        IPAddress.objects.create(
            address="192.0.2.20/24", assigned_object=VMInterface.objects.get(virtual_machine=vm, name="eth0")
        )

        nodes, edges = LogicalCollector().collect(Scope(mode="site", site_id=self.site.pk, view="logical"))

        net = f"net_{prefix.pk}"
        parent = f"site_{self.site.pk}"
        self.assertIn(Node(net, "192.0.2.0/24\ngw 192.0.2.1 · lg-router", "vlan", parent=parent), nodes)
        self.assertIn(Node(f"dev_{host.pk}", "lg-host\n192.0.2.10", "device", parent=parent), nodes)
        self.assertIn(Node(f"vm_{vm.pk}", "lg-vm\n192.0.2.20", "vm", parent=parent), nodes)
        self.assertEqual(_ids(nodes), {net, f"dev_{host.pk}", f"vm_{vm.pk}"})
        self.assertEqual(
            sorted(edges, key=lambda e: e.dst),
            sorted(
                [Edge(net, f"dev_{host.pk}", "", style="line"), Edge(net, f"vm_{vm.pk}", "", style="line")],
                key=lambda e: e.dst,
            ),
        )

    def test_vrf_prefix_titles_name_the_vrf_and_edges_carry_addresses_in_all_view(self) -> None:
        vrf = VRF.objects.create(name="VRF X")
        prefix = Prefix.objects.create(prefix="198.51.100.0/24", vrf=vrf, scope=self.site)
        host = create_test_device("lg-vrf-host", site=self.site)
        self._address(host, "eth0", "198.51.100.5/24", vrf=vrf)
        self._address(host, "eth1", "198.51.100.6/24")  # global table: not in the VRF's prefix

        nodes, edges = LogicalCollector().collect(Scope(mode="site", site_id=self.site.pk, view="all"))

        net = f"net_{prefix.pk}"
        self.assertIn(Node(net, "198.51.100.0/24 (VRF X)", "vlan", parent=f"site_{self.site.pk}"), nodes)
        self.assertEqual(edges, [Edge(net, f"dev_{host.pk}", "198.51.100.5", style="line")])

    def test_vlan_scoped_through_its_group_and_site_window_vlans_without_hosts(self) -> None:
        group = VLANGroup.objects.create(name="Group A", slug="group-a", scope=self.site)
        vlan = VLAN.objects.create(vid=40, name="GROUPED", group=group)
        Prefix.objects.create(prefix="192.0.2.0/24", vlan=vlan)
        host = create_test_device("lg-group-host", site=self.site)
        self._address(host, "eth0", "192.0.2.50/24")
        empty = VLAN.objects.create(vid=41, name="EMPTY", site=self.site)

        nodes, _ = LogicalCollector().collect(Scope(mode="site", site_id=self.site.pk, view="logical"))

        parent = f"site_{self.site.pk}"
        self.assertIn(Node(f"vlan_{vlan.pk}", "VLAN 40 GROUPED\n192.0.2.0/24", "vlan", parent=parent), nodes)
        self.assertIn(Node(f"vlan_{empty.pk}", "VLAN 41 EMPTY", "vlan", parent=parent), nodes)

    def test_vlan_group_scope_decides_the_site_box(self) -> None:
        location = Location.objects.create(name="Room", slug="room", site=self.site)
        region = Region.objects.create(name="Wide", slug="wide")
        tenant = Tenant.objects.create(name="Boxed Tenant", slug="boxed-tenant")
        boxes: dict[str, str | None] = {}
        for vid, scope, parent in ((60, location, f"site_{self.site.pk}"), (61, region, None), (62, None, None)):
            group = VLANGroup.objects.create(name=f"Group {vid}", slug=f"group-{vid}", scope=scope)
            vlan = VLAN.objects.create(vid=vid, name=f"V{vid}", group=group, tenant=tenant)
            boxes[f"vlan_{vlan.pk}"] = parent
        nodes, _ = LogicalCollector().collect(Scope(tenant_id=tenant.pk, view="logical"))
        self.assertEqual({node.id: node.parent for node in nodes if node.id in boxes}, boxes)

    def test_tenant_window_keeps_its_vlans_and_shared_ones(self) -> None:
        tenant = Tenant.objects.create(name="Logical Tenant", slug="logical-tenant")
        other = Tenant.objects.create(name="Logical Other Tenant", slug="logical-other-tenant")
        mine = VLAN.objects.create(vid=50, name="MINE", tenant=tenant)
        VLAN.objects.create(vid=51, name="THEIRS", tenant=other)
        nodes, _ = LogicalCollector().collect(Scope(tenant_id=tenant.pk, view="logical"))
        self.assertEqual(_ids(nodes), {f"vlan_{mine.pk}"})

    def test_a_host_only_on_another_tenants_vlan_is_not_drawn(self) -> None:
        mine = Tenant.objects.create(name="Lg Mine", slug="lg-mine")
        theirs = Tenant.objects.create(name="Lg Theirs", slug="lg-theirs")
        vlan = VLAN.objects.create(vid=77, name="theirs", tenant=theirs)
        Prefix.objects.create(prefix="198.51.100.0/24", vlan=vlan)
        device = create_test_device("lg-visitor", site=self.site, tenant=mine)
        self._address(device, "eth0", "198.51.100.7/24")
        self.assertEqual(LogicalCollector().collect(Scope(tenant_id=mine.pk, view="logical")), ([], []))


class PhysicalCollectorTest(TestCase):
    site: ClassVar[Site]

    @classmethod
    def setUpTestData(cls) -> None:
        cls.site = Site.objects.create(name="Physical Site", slug="physical-site")

    def _iface(self, device: Device, name: str) -> Interface:
        return Interface.objects.create(device=device, name=name, type="1000base-t")

    def test_cables_merge_per_device_pair_oriented_low_to_high_pk(self) -> None:
        low = create_test_device("ph-low", site=self.site)
        high = create_test_device("ph-high", site=self.site)
        # The first cable runs high -> low, so its A end is the higher pk: it must flip.
        Cable(a_terminations=[self._iface(high, "h0")], b_terminations=[self._iface(low, "l0")]).save()
        Cable(a_terminations=[self._iface(low, "l1")], b_terminations=[self._iface(high, "h1")]).save()
        # A cable between two ports of one device draws nothing.
        Cable(a_terminations=[self._iface(low, "l2")], b_terminations=[self._iface(low, "l3")]).save()

        nodes, edges = PhysicalCollector().collect(Scope())

        self.assertEqual(nodes, [])
        self.assertEqual(edges, [Edge(f"dev_{low.pk}", f"dev_{high.pk}", "l0 ↔ h0\nl1 ↔ h1", style="line")])

    def test_cable_leaving_the_device_window_is_dropped(self) -> None:
        one = create_test_device("ph-one", site=self.site)
        two = create_test_device("ph-two", site=self.site)
        Cable(a_terminations=[self._iface(one, "o0")], b_terminations=[self._iface(two, "t0")]).save()
        _, edges = PhysicalCollector().collect(Scope(mode="device", device_id=one.pk))
        self.assertEqual(edges, [])
        _, edges = PhysicalCollector().collect(Scope(mode="site", site_id=self.site.pk))
        self.assertEqual(len(edges), 1)

    def test_a_cable_to_something_that_is_not_a_device_is_dropped(self) -> None:
        device = create_test_device("ph-powered", site=self.site)
        panel = PowerPanel.objects.create(site=self.site, name="ph-panel")
        feed = PowerFeed.objects.create(power_panel=panel, name="ph-feed")
        inlet = PowerPort.objects.create(device=device, name="psu0")
        Cable(a_terminations=[inlet], b_terminations=[feed]).save()
        self.assertEqual(PhysicalCollector().collect(Scope()), ([], []))

    def test_guest_of_a_multi_host_cluster_can_run_on_each_host(self) -> None:
        cluster = Cluster.objects.create(
            name="ph-cluster", type=ClusterType.objects.create(name="Ph PVE", slug="ph-pve"), scope=self.site
        )
        host_a = create_test_device("ph-host-a", site=self.site, cluster=cluster)
        host_b = create_test_device("ph-host-b", site=self.site, cluster=cluster)
        vm = VirtualMachine.objects.create(name="ph-vm", cluster=cluster)

        _, edges = PhysicalCollector().collect(Scope())
        self.assertEqual(
            sorted(edges, key=lambda e: e.dst),
            sorted(
                [
                    Edge(f"vm_{vm.pk}", f"dev_{host_a.pk}", "can run on"),
                    Edge(f"vm_{vm.pk}", f"dev_{host_b.pk}", "can run on"),
                ],
                key=lambda e: e.dst,
            ),
        )
        # A device window excludes guests, so no "can run on" lines are drawn.
        _, edges = PhysicalCollector().collect(Scope(mode="device", device_id=host_a.pk))
        self.assertEqual(edges, [])
