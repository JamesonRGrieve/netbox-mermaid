# SPDX-License-Identifier: AGPL-3.0-or-later
"""Collector-registry + render-safety tests.

Two concerns:

* **Registry coverage** — every collector is wired in and de-duplicated, and running the full
  registry on an install where the sibling plugins are absent is a graceful no-op (the guarded
  imports skip, never raise).
* **Kind-id uniqueness** — every diagram ``kind`` that a collector can emit must have a *distinct*
  sanitizer id abbreviation. This is load-bearing: the sanitizer numbers synthetic ids per kind, so
  two kinds sharing an abbreviation (e.g. ``hostrole`` / ``hostroleassign`` both defaulting to
  ``HOS``) would mint colliding ids and silently merge unrelated nodes in the public-safe diagram.
"""

from decimal import Decimal
from importlib import import_module
from typing import Any

from django.test import SimpleTestCase, TestCase

from netbox_mermaid.builder import KIND_COLORS
from netbox_mermaid.collectors.base import Edge, Node, Scope
from netbox_mermaid.collectors.datalink import DataLinkCollector
from netbox_mermaid.collectors.dhcp import DhcpCollector
from netbox_mermaid.collectors.federation import FederationCollector
from netbox_mermaid.collectors.hostrole import HostRoleCollector
from netbox_mermaid.collectors.meshcore import MeshCoreCollector
from netbox_mermaid.collectors.pf import PfCollector
from netbox_mermaid.collectors.pki import PkiCollector
from netbox_mermaid.collectors.registry import COLLECTORS, anchor_to, collect_all, hosts_in_use
from netbox_mermaid.collectors.reticulum import ReticulumCollector
from netbox_mermaid.collectors.services import ServicesCollector
from netbox_mermaid.collectors.webserver import WebServerCollector
from netbox_mermaid.collectors.wireguard import WireGuardCollector
from netbox_mermaid.collectors.zfs import ZfsCollector
from netbox_mermaid.sanitizer import ID_ABBR


class RegistryTest(TestCase):
    def test_expected_collectors_registered(self) -> None:
        classnames = {type(c).__name__ for c in COLLECTORS}
        for expected in (
            "CoreCollector",
            "ServicesCollector",
            "HostRoleCollector",
            "AiCollector",
            "DnsCollector",
            "CloudflareCollector",
            "LbAclCollector",
            "PfCollector",
            "DhcpCollector",
            "DataLinkCollector",
            "WireGuardCollector",
            "ReticulumCollector",
            "MeshCoreCollector",
            "ZfsCollector",
            "GuestsCollector",
        ):
            self.assertIn(expected, classnames)

    def test_collect_all_is_graceful_without_plugins(self) -> None:
        # Guarded imports mean an absent plugin contributes nothing rather than raising.
        nodes, edges = collect_all(Scope())
        self.assertIsInstance(nodes, list)
        self.assertIsInstance(edges, list)


class KindAbbrUniquenessTest(SimpleTestCase):
    def test_id_abbreviations_are_unique(self) -> None:
        abbrs = list(ID_ABBR.values())
        dupes = {a for a in abbrs if abbrs.count(a) > 1}
        self.assertEqual(dupes, set(), f"colliding sanitizer id abbreviations: {dupes}")

    def test_every_coloured_kind_has_a_distinct_abbr(self) -> None:
        # A kind that has a colour is a kind a collector emits; it must map to a unique synthetic id
        # prefix so the sanitizer can't merge two kinds under one abbreviation.
        for kind in KIND_COLORS:
            self.assertIn(kind, ID_ABBR, f"kind {kind!r} missing a sanitizer id abbreviation")


class TenantAnchoringTest(SimpleTestCase):
    """Pure checks of the registry's tenant-window pruning (no DB rows needed)."""

    def test_global_objects_kept_only_when_tied_to_the_window(self) -> None:
        anchors = [Node("site_1", "S", "site"), Node("vm_1", "app", "vm", parent="site_1")]
        layered = [
            Node("svc_1", "web", "service", parent="vm_1"),  # nests in the window
            Node("aicatalog_1", "Model A", "aicatalog"),  # one hop from svc_1
            Node("aivariant_1", "A q4", "aivariant", parent="aicatalog_1"),
            Node("aicatalog_2", "Model B", "aicatalog"),  # nothing in the window uses it
        ]
        edges = [Edge("svc_1", "aivariant_1", "serves")]
        kept = {n.id for n in anchor_to(anchors, layered, edges)}
        self.assertEqual(kept, {"svc_1", "aivariant_1", "aicatalog_1"})

    def test_services_view_drops_idle_hosts(self) -> None:
        anchors = [
            Node("site_1", "S", "site"),
            Node("loc_1", "Rack", "location", parent="site_1"),
            Node("dev_1", "switch", "device", parent="loc_1"),
            Node("vm_1", "app", "vm", parent="site_1"),
        ]
        kept = {n.id for n in hosts_in_use(anchors, [Node("svc_1", "web", "service", parent="vm_1")], [])}
        self.assertEqual(kept, {"site_1", "vm_1"})

    def test_services_view_keeps_edge_targets_and_everything_without_service_data(self) -> None:
        anchors = [
            Node("site_1", "S", "site"),
            Node("dev_1", "firewall", "device", parent="site_1"),
            Node("dev_2", "switch", "device", parent="site_1"),
        ]
        zone = [Node("dnszone_1", "z", "dnszone"), Node("dnszone_1__r0", "A", "dnsrecord", parent="dnszone_1")]
        # The cable between the two hosts touches no service, so it keeps neither.
        links = [Edge("dnszone_1__r0", "dev_1", ""), Edge("dev_2", "dev_1", "", style="line")]
        kept = {n.id for n in hosts_in_use(anchors, zone, links)}
        self.assertEqual(kept, {"site_1", "dev_1"})
        self.assertEqual(hosts_in_use(anchors, [], []), anchors)


class PluginReaderDriftTest(TestCase):
    """A collector that reads a field its plugin renamed or removed must fail here. In prod, ``safe_collect`` swallows
    the error and the plugin's section goes silently empty (card 593: N3 renamed reticulum's host fields, and N2 made
    webserver's ``cert_ref`` the ``certificate`` FK, while these collectors still read the old names). The plugins are
    imported as modules typed ``Any``: NetBox ships no Django stubs."""

    def setUp(self) -> None:
        testing: Any = import_module("utilities.testing")
        self.device: Any = testing.create_test_device("mermaid-host")

    def test_reticulum_node_nests_under_its_device(self) -> None:
        rns: Any = import_module("netbox_reticulum.models")
        net = rns.ReticulumNetwork.objects.create(name="mesh")
        node = rns.ReticulumNode.objects.create(
            name="n1", reticulum_network=net, identity_hash="h1", role="endpoint", device=self.device
        )
        nodes, edges = ReticulumCollector().collect(Scope())
        self.assertIn(Node(f"retnode_{node.pk}", "n1", "retnode", parent=f"dev_{self.device.pk}"), nodes)
        self.assertIn(Edge(f"retnode_{node.pk}", f"retnet_{net.pk}", "network"), edges)

    def test_virtual_host_links_its_certificate(self) -> None:
        web: Any = import_module("netbox_webserver.models")
        pki: Any = import_module("netbox_pki.models")
        ca = pki.PkiCertificateAuthority.objects.create(name="ca", ca_type="external")
        cert = pki.PkiCertificate.objects.create(
            common_name="www.example.com", ca=ca, key_ref="prod/example/pki/www/key"
        )
        server = web.WebServer.objects.create(name="web1", engine="apache", device=self.device)
        vhost = web.VirtualHost.objects.create(
            server=server, server_name="www.example.com", docroot="/var/www/html", certificate=cert
        )
        nodes, edges = WebServerCollector().collect(Scope())
        self.assertIn(Node(f"vhost_{vhost.pk}", "www.example.com", "vhost", parent=f"web_{server.pk}"), nodes)
        self.assertIn(Edge(f"vhost_{vhost.pk}", f"cert_{cert.pk}", "tls"), edges)

    def test_pki_collector_emits_ca_acme_and_cert_edges(self) -> None:
        pki: Any = import_module("netbox_pki.models")
        ca = pki.PkiCertificateAuthority.objects.create(name="ca-mermaid", ca_type="external")
        acct = pki.ACMEAccount.objects.create(
            ca=ca, contact_email="ops@example.com", account_key_ref="prod/example/pki/acme"
        )
        cert = pki.PkiCertificate.objects.create(
            common_name="pki.example.com", ca=ca, acme_account=acct, key_ref="prod/example/pki/cert"
        )
        nodes, edges = PkiCollector().collect(Scope())
        self.assertIn(Node(f"ca_{ca.pk}", "ca-mermaid", "ca"), nodes)
        self.assertIn(Node(f"acme_{acct.pk}", "ops@example.com", "acme", parent=f"ca_{ca.pk}"), nodes)
        self.assertIn(Node(f"cert_{cert.pk}", "pki.example.com", "cert", parent=f"ca_{ca.pk}"), nodes)
        self.assertIn(Edge(f"cert_{cert.pk}", f"acme_{acct.pk}", "acme"), edges)
        self.assertEqual(PkiCollector().collect(Scope(mode="device", device_id=self.device.pk)), ([], []))

    def test_datalink_collector_emits_l2_configs_for_device(self) -> None:
        dl: Any = import_module("netbox_data_link.models")
        stp = dl.STPConfig.objects.create(device=self.device)
        lldp = dl.LLDPConfig.objects.create(device=self.device)
        snoop = dl.DHCPSnoopingConfig.objects.create(device=self.device)
        nodes, edges = DataLinkCollector().collect(Scope(mode="device", device_id=self.device.pk))
        self.assertEqual(edges, [])
        self.assertIn(Node(f"stp_{stp.pk}", "STP", "datalink", parent=f"dev_{self.device.pk}"), nodes)
        self.assertIn(Node(f"lldp_{lldp.pk}", "LLDP", "datalink", parent=f"dev_{self.device.pk}"), nodes)
        self.assertIn(Node(f"dhcpsnoop_{snoop.pk}", "DHCP snooping", "datalink", parent=f"dev_{self.device.pk}"), nodes)

    def test_federation_collector_emits_realm_and_peer(self) -> None:
        fed: Any = import_module("netbox_federation.models")
        realm = fed.FederationRealm.objects.create(name="fed1", protocol="matrix_s2s", server_name="matrix.example.com")
        peer = fed.FederationPeer.objects.create(realm=realm, peer_domain="peer.example.org")
        nodes, _ = FederationCollector().collect(Scope())
        self.assertIn(Node(f"realm_{realm.pk}", "fed1", "realm", parent=None), nodes)
        self.assertIn(Node(f"peer_{peer.pk}", "peer.example.org", "peer", parent=f"realm_{realm.pk}"), nodes)
        self.assertEqual(FederationCollector().collect(Scope(mode="device", device_id=self.device.pk)), ([], []))

    def test_meshcore_collector_emits_network_nodes_and_link(self) -> None:
        mc: Any = import_module("netbox_meshcore.models")
        net = mc.MeshNetwork.objects.create(
            name="mc1",
            region="us_ca",
            frequency=Decimal("910.525"),
            bandwidth=Decimal("62.5"),
            spreading_factor=7,
            coding_rate=5,
        )
        n1 = mc.MeshNode.objects.create(
            name="mc-a", role="companion", public_key="aa" * 32, mesh_network=net, tx_power=20, host_device=self.device
        )
        n2 = mc.MeshNode.objects.create(
            name="mc-b", role="repeater", public_key="bb" * 32, mesh_network=net, tx_power=20
        )
        mc.MeshLink.objects.create(a=n1, b=n2)
        nodes, edges = MeshCoreCollector().collect(Scope())
        self.assertIn(Node(f"meshnode_{n1.pk}", "mc-a", "meshnode", parent=f"dev_{self.device.pk}"), nodes)
        self.assertIn(Node(f"meshnode_{n2.pk}", "mc-b", "meshnode", parent=f"meshnet_{net.pk}"), nodes)
        self.assertIn(Edge(f"meshnode_{n1.pk}", f"meshnet_{net.pk}", "mesh"), edges)
        self.assertIn(Edge(f"meshnode_{n1.pk}", f"meshnode_{n2.pk}", "link"), edges)

    def test_wireguard_pf_dhcp_and_zfs_collectors(self) -> None:
        wg: Any = import_module("netbox_wireguard.models")
        tun = wg.WireGuardTunnel.objects.create(name="wg0", device=self.device)
        peer = wg.WireGuardPeer.objects.create(tunnel=tun, name="wg-peer", public_key="A" * 43 + "=")
        wg_nodes, _ = WireGuardCollector().collect(Scope(mode="device", device_id=self.device.pk))
        self.assertIn(Node(f"wgtunnel_{tun.pk}", "wg0", "wgtunnel", parent=f"dev_{self.device.pk}"), wg_nodes)
        self.assertIn(Node(f"wgpeer_{peer.pk}", "wg-peer", "wgpeer", parent=f"wgtunnel_{tun.pk}"), wg_nodes)

        pf: Any = import_module("netbox_pf.models")
        gw = pf.Gateway.objects.create(device=self.device, name="WAN_GW", interface="wan")
        grp = pf.GatewayGroup.objects.create(device=self.device, name="FAILOVER")
        pf.GatewayGroupMember.objects.create(group=grp, gateway=gw, tier=1)
        alias = pf.Alias.objects.create(name="MermaidAlias", type="host")
        pf_nodes, pf_edges = PfCollector().collect(Scope())
        self.assertIn(Node(f"pfgw_{gw.pk}", "WAN_GW", "pfgw", parent=f"dev_{self.device.pk}"), pf_nodes)
        self.assertIn(Node(f"pfalias_{alias.pk}", "MermaidAlias", "pfalias"), pf_nodes)
        self.assertIn(Edge(f"pfgwgroup_{grp.pk}", f"pfgw_{gw.pk}", "tier 1"), pf_edges)

        dhcp: Any = import_module("netbox_dhcp.models")
        sc = dhcp.DHCPScope.objects.create(
            device=self.device, name="lan", range_start="192.0.2.10", range_end="192.0.2.20"
        )
        v6 = dhcp.DHCPv6Subnet.objects.create(device=self.device, name="lan6")
        v6p = dhcp.DHCPv6Peer.objects.create(device=self.device, name="ha6", url="http://192.0.2.2:8000/")
        dhcp_nodes, _ = DhcpCollector().collect(Scope(mode="device", device_id=self.device.pk))
        self.assertIn(Node(f"dhcp_{sc.pk}", "lan", "dhcp", parent=f"dev_{self.device.pk}"), dhcp_nodes)
        self.assertIn(Node(f"dhcp6_{v6.pk}", "lan6", "dhcp", parent=f"dev_{self.device.pk}"), dhcp_nodes)
        self.assertIn(Node(f"dhcp6peer_{v6p.pk}", "ha6", "dhcp", parent=f"dev_{self.device.pk}"), dhcp_nodes)

        zfs: Any = import_module("netbox_zfs.models")
        pool = zfs.ZFSPool.objects.create(name="tank", host=self.device)
        exported = zfs.ZFSPool.objects.create(name="exported")
        vdev = zfs.ZFSVdev.objects.create(pool=pool)
        zfs_nodes, _ = ZfsCollector().collect(Scope())
        self.assertIn(Node(f"zfspool_{pool.pk}", "tank", "zfspool", parent=f"dev_{self.device.pk}"), zfs_nodes)
        self.assertIn(Node(f"zfspool_{exported.pk}", "exported", "zfspool", parent=None), zfs_nodes)
        self.assertTrue(any(n.id == f"zfsvdev_{vdev.pk}" for n in zfs_nodes))

    def test_services_and_hostrole_collectors(self) -> None:
        svc: Any = import_module("netbox_services.models")
        ct_mod: Any = import_module("django.contrib.contenttypes.models")
        cat = svc.ServiceCatalog.objects.create(name="mermaid-app", display_name="Mermaid App")
        dev_ct = ct_mod.ContentType.objects.get_for_model(self.device)
        si1 = svc.ServiceInstance.objects.create(
            catalog=cat, parent_object_type=dev_ct, parent_object_id=self.device.pk, hostname="app1.example.com"
        )
        si2 = svc.ServiceInstance.objects.create(
            catalog=cat, parent_object_type=dev_ct, parent_object_id=self.device.pk, hostname="app2.example.com"
        )
        svc.HAMirror.objects.create(primary=si1, mirror=si2)
        svc.IntegrationCatalog.objects.create(catalog=cat, type="db", requires_service="mermaid-app")
        svc.Integration.objects.create(consumer=si1, provider=si2, type="db")
        s_nodes, s_edges = ServicesCollector().collect(Scope(mode="device", device_id=self.device.pk))
        self.assertTrue(any(n.id == f"svc_{si1.pk}" and n.parent == f"dev_{self.device.pk}" for n in s_nodes))
        self.assertIn(Edge(f"svc_{si2.pk}", f"svc_{si1.pk}", "HA mirror"), s_edges)
        self.assertIn(Edge(f"svc_{si1.pk}", f"svc_{si2.pk}", "db"), s_edges)

        role = svc.HostRole.objects.create(name="mermaid-role", display_name="Mermaid Role")
        assign = svc.HostRoleAssignment.objects.create(
            role=role, target_object_type=dev_ct, target_object_id=self.device.pk
        )
        r_nodes, r_edges = HostRoleCollector().collect(Scope())
        self.assertIn(Node(f"hostrole_{role.pk}", "Mermaid Role", "hostrole"), r_nodes)
        self.assertIn(
            Node(f"hostroleassign_{assign.pk}", "mermaid-role", "hostroleassign", parent=f"dev_{self.device.pk}"),
            r_nodes,
        )
        self.assertIn(Edge(f"hostroleassign_{assign.pk}", f"hostrole_{role.pk}", "role"), r_edges)
