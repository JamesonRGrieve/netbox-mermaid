# SPDX-License-Identifier: AGPL-3.0-or-later
"""Plugin collectors under a scope window that excludes their objects, and the service links they draw.

Each collector must draw only what its host's scope window includes (``includes_device`` /
``dual_host_in_scope``), so a device window on a *different* device draws nothing of the plugin's
host-anchored rows. The plugins are imported as modules typed ``Any``.
"""

from __future__ import annotations

from decimal import Decimal
from importlib import import_module
from typing import Any, ClassVar

from dcim.models import Device
from django.contrib.contenttypes.models import ContentType
from django.test import TestCase
from utilities.testing import create_test_device

from netbox_mermaid.collectors.base import Edge, Node, Scope
from netbox_mermaid.collectors.datalink import DataLinkCollector
from netbox_mermaid.collectors.dhcp import DhcpCollector
from netbox_mermaid.collectors.federation import FederationCollector
from netbox_mermaid.collectors.meshcore import MeshCoreCollector
from netbox_mermaid.collectors.pf import PfCollector
from netbox_mermaid.collectors.pki import PkiCollector
from netbox_mermaid.collectors.wireguard import WireGuardCollector
from netbox_mermaid.collectors.zfs import ZfsCollector


class PluginScopeWindowTest(TestCase):
    device: ClassVar[Device]
    other: ClassVar[Device]

    @classmethod
    def setUpTestData(cls) -> None:
        cls.device = create_test_device("scope-host")
        cls.other = create_test_device("scope-other")

    def _elsewhere(self) -> Scope:
        return Scope(mode="device", device_id=self.other.pk)

    def _here(self) -> Scope:
        return Scope(mode="device", device_id=self.device.pk)

    def _service_instance(self) -> Any:
        svc: Any = import_module("netbox_services.models")
        catalog = svc.ServiceCatalog.objects.create(name="scope-app", display_name="Scope App")
        return svc.ServiceInstance.objects.create(
            catalog=catalog,
            parent_object_type=ContentType.objects.get_for_model(Device),
            parent_object_id=self.device.pk,
            hostname="scope.example.com",
        )

    def test_datalink_rows_of_another_device_are_not_drawn(self) -> None:
        dl: Any = import_module("netbox_data_link.models")
        dl.STPConfig.objects.create(device=self.device)
        dl.LLDPConfig.objects.create(device=self.device)
        dl.DHCPSnoopingConfig.objects.create(device=self.device)
        self.assertEqual(DataLinkCollector().collect(self._elsewhere()), ([], []))
        self.assertEqual(len(DataLinkCollector().collect(self._here())[0]), 3)

    def test_dhcp_rows_of_another_device_are_not_drawn(self) -> None:
        dhcp: Any = import_module("netbox_dhcp.models")
        dhcp.DHCPScope.objects.create(device=self.device, name="lan", range_start="192.0.2.10", range_end="192.0.2.20")
        dhcp.DHCPv6Subnet.objects.create(device=self.device, name="lan6")
        dhcp.DHCPv6Peer.objects.create(device=self.device, name="ha6", url="http://192.0.2.2:8000/")
        self.assertEqual(DhcpCollector().collect(self._elsewhere()), ([], []))
        self.assertEqual(len(DhcpCollector().collect(self._here())[0]), 3)

    def test_wireguard_tunnels_and_peers_of_another_device_are_not_drawn(self) -> None:
        wg: Any = import_module("netbox_wireguard.models")
        tunnel = wg.WireGuardTunnel.objects.create(name="wg0", device=self.device)
        wg.WireGuardPeer.objects.create(tunnel=tunnel, name="wg-peer", public_key="A" * 43 + "=")
        self.assertEqual(WireGuardCollector().collect(self._elsewhere()), ([], []))

    def test_zfs_pools_follow_their_host_and_exported_pools_show_only_in_the_whole_sot(self) -> None:
        zfs: Any = import_module("netbox_zfs.models")
        pool = zfs.ZFSPool.objects.create(name="tank", host=self.device)
        exported = zfs.ZFSPool.objects.create(name="exported")
        vdev = zfs.ZFSVdev.objects.create(pool=pool)
        self.assertEqual(ZfsCollector().collect(self._elsewhere()), ([], []))
        here_nodes, _ = ZfsCollector().collect(self._here())
        self.assertEqual({n.id for n in here_nodes}, {f"zfspool_{pool.pk}", f"zfsvdev_{vdev.pk}"})
        all_nodes, _ = ZfsCollector().collect(Scope())
        self.assertIn(f"zfspool_{exported.pk}", {n.id for n in all_nodes})

    def test_pf_gateways_follow_their_device_but_group_links_and_aliases_follow_the_scope_mode(self) -> None:
        pf: Any = import_module("netbox_pf.models")
        gw = pf.Gateway.objects.create(device=self.device, name="WAN_GW", interface="wan")
        grp = pf.GatewayGroup.objects.create(device=self.device, name="FAILOVER")
        pf.GatewayGroupMember.objects.create(group=grp, gateway=gw, tier=1)
        pf.Alias.objects.create(name="ScopeAlias", type="host")
        nodes, edges = PfCollector().collect(self._elsewhere())
        self.assertEqual(nodes, [])  # no gateway, no group, and aliases only in the whole-SoT scope
        self.assertEqual(edges, [Edge(f"pfgwgroup_{grp.pk}", f"pfgw_{gw.pk}", "tier 1")])
        here_nodes, _ = PfCollector().collect(self._here())
        self.assertEqual({n.id for n in here_nodes}, {f"pfgw_{gw.pk}", f"pfgwgroup_{grp.pk}"})

    def test_pki_certificate_links_to_the_service_instance_it_secures(self) -> None:
        pki: Any = import_module("netbox_pki.models")
        si = self._service_instance()
        ca = pki.PkiCertificateAuthority.objects.create(name="scope-ca", ca_type="external")
        cert = pki.PkiCertificate.objects.create(
            common_name="scope.example.com", ca=ca, key_ref="prod/example/pki/scope/key", service_instance=si
        )
        _, edges = PkiCollector().collect(Scope())
        self.assertIn(Edge(f"cert_{cert.pk}", f"svc_{si.pk}", "secures"), edges)

    def test_federation_realm_nests_under_its_service_instance(self) -> None:
        fed: Any = import_module("netbox_federation.models")
        si = self._service_instance()
        realm = fed.FederationRealm.objects.create(
            name="fed-scope", protocol="matrix_s2s", server_name="matrix.example.com", service_instance=si
        )
        nodes, _ = FederationCollector().collect(Scope())
        self.assertIn(Node(f"realm_{realm.pk}", "fed-scope", "realm", parent=f"svc_{si.pk}"), nodes)

    def test_meshcore_hostless_nodes_are_outside_a_device_window(self) -> None:
        mc: Any = import_module("netbox_meshcore.models")
        net = mc.MeshNetwork.objects.create(
            name="mc-scope",
            region="us_ca",
            frequency=Decimal("910.525"),
            bandwidth=Decimal("62.5"),
            spreading_factor=7,
            coding_rate=5,
        )
        hosted = mc.MeshNode.objects.create(
            name="mc-hosted",
            role="companion",
            public_key="cc" * 32,
            mesh_network=net,
            tx_power=20,
            host_device=self.device,
        )
        hostless = mc.MeshNode.objects.create(
            name="mc-hostless", role="repeater", public_key="dd" * 32, mesh_network=net, tx_power=20
        )
        nodes, edges = MeshCoreCollector().collect(self._here())
        self.assertEqual(
            nodes, [Node(f"meshnode_{hosted.pk}", "mc-hosted", "meshnode", parent=f"dev_{self.device.pk}")]
        )
        self.assertEqual(edges, [Edge(f"meshnode_{hosted.pk}", f"meshnet_{net.pk}", "mesh")])
        self.assertNotIn(f"meshnode_{hostless.pk}", {n.id for n in nodes})
