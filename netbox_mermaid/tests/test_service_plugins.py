# SPDX-License-Identifier: AGPL-3.0-or-later
"""Collectors for the service-layer plugins (ai, cloudflare, database, email, guests, wordpress) over
real rows: the nodes, nesting and relationship edges each draws, and what a scope window removes.

The plugins are imported as modules typed ``Any``; every id is rebuilt from the row's pk the way the
collectors do, so a renamed plugin field or a changed id scheme fails here rather than silently
emptying a section in production.
"""

from __future__ import annotations

from importlib import import_module
from typing import Any, ClassVar

from dcim.models import Device
from django.contrib.contenttypes.models import ContentType
from django.test import TestCase
from utilities.testing import create_test_device, create_test_virtualmachine

from netbox_mermaid.collectors.ai import AiCollector
from netbox_mermaid.collectors.base import Edge, Node, Scope
from netbox_mermaid.collectors.cloudflare import CloudflareCollector
from netbox_mermaid.collectors.database import DatabaseCollector
from netbox_mermaid.collectors.email import EmailCollector
from netbox_mermaid.collectors.guests import GuestsCollector
from netbox_mermaid.collectors.wordpress import WordPressCollector


class _ServiceFixtures(TestCase):
    device: ClassVar[Device]
    other: ClassVar[Device]

    @classmethod
    def setUpTestData(cls) -> None:
        cls.device = create_test_device("svcp-host")
        cls.other = create_test_device("svcp-other")

    @classmethod
    def service_instance(cls, hostname: str, catalog_name: str = "scope-app") -> Any:
        svc: Any = import_module("netbox_services.models")
        catalog, _ = svc.ServiceCatalog.objects.get_or_create(
            name=catalog_name, defaults={"display_name": catalog_name.title()}
        )
        return svc.ServiceInstance.objects.create(
            catalog=catalog,
            parent_object_type=ContentType.objects.get_for_model(Device),
            parent_object_id=cls.device.pk,
            hostname=hostname,
        )


class AiCollectorTest(_ServiceFixtures):
    def test_gpus_catalog_variants_deployments_and_routes(self) -> None:
        ai: Any = import_module("netbox_ai.models")
        gpu = ai.GpuDevice.objects.create(device=self.device, index=0, vram_total_gb_override=24.0)
        catalog = ai.ModelCatalog.objects.create(name="qwen3", display_name="Qwen3", source="hf.co/qwen3")
        variant = ai.ModelVariant.objects.create(model=catalog, quant="q4_k_m", weights_vram_gb=18.0)
        runner = self.service_instance("vllm1", "vllm")
        deployment = ai.InferenceDeployment.objects.create(
            service_instance=runner, variant=variant, served_model_name="qwen"
        )
        deployment.gpus.set([gpu])
        gateway = self.service_instance("bifrost", "bifrost")
        route = ai.GatewayRoute.objects.create(service_instance=gateway, public_name="gpt-4o")
        ai.GatewayRouteTarget.objects.create(route=route, deployment=deployment)

        nodes, edges = AiCollector().collect(Scope())

        self.assertIn(Node(f"gpu_{gpu.pk}", "GPU0", "gpu", parent=f"dev_{self.device.pk}"), nodes)
        self.assertIn(Node(f"aicatalog_{catalog.pk}", "Qwen3", "aicatalog"), nodes)
        self.assertIn(Node(f"aivariant_{variant.pk}", "q4_k_m", "aivariant", parent=f"aicatalog_{catalog.pk}"), nodes)
        self.assertIn(Node(f"aideploy_{deployment.pk}", "qwen", "aideploy", parent=f"svc_{runner.pk}"), nodes)
        self.assertIn(Node(f"airoute_{route.pk}", "gpt-4o", "airoute", parent=f"svc_{gateway.pk}"), nodes)
        self.assertIn(Edge(f"aideploy_{deployment.pk}", f"aivariant_{variant.pk}", "model"), edges)
        self.assertIn(Edge(f"aideploy_{deployment.pk}", f"gpu_{gpu.pk}", "gpu"), edges)
        self.assertIn(Edge(f"airoute_{route.pk}", f"aideploy_{deployment.pk}", "target"), edges)

    def test_a_device_window_draws_only_that_devices_gpus(self) -> None:
        ai: Any = import_module("netbox_ai.models")
        mine = ai.GpuDevice.objects.create(device=self.device, index=0, vram_total_gb_override=24.0)
        ai.GpuDevice.objects.create(device=self.other, index=0, vram_total_gb_override=24.0)
        catalog = ai.ModelCatalog.objects.create(name="flux", display_name="Flux", source="hf.co/flux")
        nodes, edges = AiCollector().collect(Scope(mode="device", device_id=self.device.pk))
        self.assertEqual(nodes, [Node(f"gpu_{mine.pk}", "GPU0", "gpu", parent=f"dev_{self.device.pk}")])
        self.assertEqual(edges, [])
        self.assertNotIn(f"aicatalog_{catalog.pk}", {n.id for n in nodes})


class CloudflareCollectorTest(_ServiceFixtures):
    def test_tunnels_records_pools_origins_and_load_balancers(self) -> None:
        cf: Any = import_module("netbox_cloudflare.models")
        dns: Any = import_module("netbox_dns.models")
        nameserver = dns.NameServer.objects.create(name="ns1.example.com")
        zone = dns.Zone.objects.create(name="example.com", soa_mname=nameserver, soa_rname="hostmaster.example.com")

        tunnel = cf.CloudflareTunnel.objects.create(name="house", account="acct-1", tunnel_id="uuid-1")
        ingress = cf.CloudflareIngress.objects.create(
            tunnel=tunnel, hostname="app.example.com", service="http://192.0.2.1:80", order=1
        )
        catch_all = cf.CloudflareIngress.objects.create(tunnel=tunnel, service="http_status:404", order=999)
        tunnelled = cf.CloudflareRecord.objects.create(zone=zone, name="www", type="CNAME", tunnel=tunnel)
        plain = cf.CloudflareRecord.objects.create(zone=zone, name="mail", type="A", content="192.0.2.5")
        monitor = cf.CloudflareMonitor.objects.create(
            name="wp-https", account="acct-1", type="https", path="/", expected_codes="200"
        )
        pool = cf.CloudflareLBPool.objects.create(name="origin-pool", account="acct-1", monitor=monitor)
        origin = cf.CloudflareLBOrigin.objects.create(pool=pool, name="wan", address="192.0.2.7")
        lb = cf.CloudflareLoadBalancer.objects.create(zone=zone, name="lb.example.com", fallback_pool=pool)
        cf.CloudflareLBDefaultPool.objects.create(load_balancer=lb, pool=pool, order=1)

        nodes, edges = CloudflareCollector().collect(Scope())

        self.assertIn(Node(f"cftunnel_{tunnel.pk}", "house", "cftunnel"), nodes)
        self.assertIn(
            Node(f"cfingress_{ingress.pk}", "app.example.com", "cfingress", parent=f"cftunnel_{tunnel.pk}"), nodes
        )
        self.assertIn(
            Node(f"cfingress_{catch_all.pk}", "(catch-all)", "cfingress", parent=f"cftunnel_{tunnel.pk}"), nodes
        )
        self.assertIn(
            Node(f"cfrecord_{tunnelled.pk}", "www [CNAME]", "cfrecord", parent=f"cftunnel_{tunnel.pk}"), nodes
        )
        self.assertIn(Node(f"cfrecord_{plain.pk}", "mail [A]", "cfrecord", parent=None), nodes)
        self.assertIn(Node(f"cfmonitor_{monitor.pk}", "wp-https", "cfmonitor"), nodes)
        self.assertIn(Node(f"cfpool_{pool.pk}", "origin-pool", "cfpool"), nodes)
        self.assertIn(Node(f"cforigin_{origin.pk}", "wan", "cforigin", parent=f"cfpool_{pool.pk}"), nodes)
        self.assertIn(Node(f"cflb_{lb.pk}", "lb.example.com", "cflb"), nodes)
        self.assertIn(Edge(f"cfpool_{pool.pk}", f"cfmonitor_{monitor.pk}", "monitor"), edges)
        self.assertIn(Edge(f"cflb_{lb.pk}", f"cfpool_{pool.pk}", "fallback"), edges)
        self.assertIn(Edge(f"cflb_{lb.pk}", f"cfpool_{pool.pk}", "pool"), edges)

    def test_a_pool_without_a_monitor_and_a_balancer_without_a_fallback_have_no_lines(self) -> None:
        cf: Any = import_module("netbox_cloudflare.models")
        dns: Any = import_module("netbox_dns.models")
        nameserver = dns.NameServer.objects.create(name="ns1.bare.example")
        zone = dns.Zone.objects.create(name="bare.example", soa_mname=nameserver, soa_rname="hostmaster.bare.example")
        pool = cf.CloudflareLBPool.objects.create(name="bare-pool", account="acct-1")
        balancer = cf.CloudflareLoadBalancer(zone=zone, name="lb.bare.example")
        balancer.save()
        nodes, edges = CloudflareCollector().collect(Scope())
        self.assertLessEqual({f"cfpool_{pool.pk}", f"cflb_{balancer.pk}"}, {n.id for n in nodes})
        self.assertEqual(edges, [])

    def test_only_the_whole_sot_scope_draws_cloudflare(self) -> None:
        self.assertEqual(CloudflareCollector().collect(Scope(mode="device", device_id=self.device.pk)), ([], []))


class DatabaseCollectorTest(_ServiceFixtures):
    def test_servers_databases_users_grants_and_cluster_membership(self) -> None:
        db: Any = import_module("netbox_database.models")
        ch: Any = import_module("netbox_database.choices")
        service = self.service_instance("db-svc", "mariadb")
        server = db.DatabaseServer.objects.create(
            name="maria1",
            engine=ch.DatabaseEngineChoices.MARIADB,
            version="10.11",
            port=3306,
            device=self.device,
            service_instance=service,
        )
        guest = db.DatabaseServer.objects.create(
            name="pg1",
            engine=ch.DatabaseEngineChoices.POSTGRESQL,
            version="16",
            port=5432,
            virtual_machine=create_test_virtualmachine("svcp-pg-vm"),
        )
        database = db.Database.objects.create(server=server, name="app")
        user = db.DatabaseUser.objects.create(server=server, username="app")
        db.DatabaseGrant.objects.create(user=user, database=database, privileges="ALL")
        galera = db.GaleraCluster.objects.create(name="galera-a")
        db.GaleraNode.objects.create(cluster=galera, server=server, node_address="192.0.2.11", is_bootstrap=True)
        patroni = db.PostgresCluster.objects.create(name="pg-a", ha_mode=ch.PostgresHAModeChoices.PATRONI)
        db.PostgresClusterNode.objects.create(cluster=patroni, server=guest, role=ch.PostgresRoleChoices.PRIMARY)

        nodes, edges = DatabaseCollector().collect(Scope())

        self.assertIn(
            Node(
                f"dbserver_{server.pk}",
                "maria1",
                "dbserver",
                parent=f"dev_{self.device.pk}",
                raw_attrs={"engine": "mariadb", "version": "10.11"},
            ),
            nodes,
        )
        self.assertIn(
            Node(
                f"dbserver_{guest.pk}",
                "pg1",
                "dbserver",
                parent=f"vm_{guest.virtual_machine_id}",
                raw_attrs={"engine": "postgresql", "version": "16"},
            ),
            nodes,
        )
        self.assertIn(Node(f"db_{database.pk}", "app", "database", parent=f"dbserver_{server.pk}"), nodes)
        self.assertIn(Node(f"dbuser_{user.pk}", "app", "dbuser", parent=f"dbserver_{server.pk}"), nodes)
        self.assertIn(Node(f"galera_{galera.pk}", "galera-a", "cluster"), nodes)
        self.assertIn(Node(f"pgcluster_{patroni.pk}", "pg-a", "cluster"), nodes)
        self.assertIn(Edge(f"dbserver_{server.pk}", f"svc_{service.pk}", "service"), edges)
        self.assertIn(Edge(f"dbuser_{user.pk}", f"db_{database.pk}", "grants"), edges)
        self.assertIn(Edge(f"dbserver_{server.pk}", f"galera_{galera.pk}", "galera member"), edges)
        self.assertIn(Edge(f"dbserver_{guest.pk}", f"pgcluster_{patroni.pk}", "postgres member"), edges)

    def test_servers_outside_the_window_and_their_children_are_dropped(self) -> None:
        db: Any = import_module("netbox_database.models")
        ch: Any = import_module("netbox_database.choices")
        server = db.DatabaseServer.objects.create(
            name="maria2", engine=ch.DatabaseEngineChoices.MARIADB, version="10.11", port=3306, device=self.device
        )
        db.Database.objects.create(server=server, name="app")
        self.assertEqual(DatabaseCollector().collect(Scope(mode="device", device_id=self.other.pk)), ([], []))


class EmailCollectorTest(_ServiceFixtures):
    def test_domains_mailboxes_aliases_and_relays(self) -> None:
        mail: Any = import_module("netbox_email.models")
        ch: Any = import_module("netbox_email.choices")
        service = self.service_instance("mail-svc", "stalwart")
        domain = mail.MailDomain.objects.create(name="mail.example.com", service_instance=service)
        bare = mail.MailDomain.objects.create(name="bare.example.com")
        mailbox = mail.Mailbox.objects.create(local_part="alice", domain=domain)
        alias = mail.MailAlias.objects.create(
            source_local_part="team", domain=domain, destinations=["alice@mail.example.com"]
        )
        relay = mail.MailRelay.objects.create(
            name="smarthost",
            upstream_host="smtp.example.com",
            auth_type=ch.RelayAuthChoices.PLAIN,
            service_instance=service,
        )

        nodes, edges = EmailCollector().collect(Scope())

        self.assertEqual(edges, [])
        self.assertIn(
            Node(f"maildomain_{domain.pk}", "mail.example.com", "maildomain", parent=f"svc_{service.pk}"), nodes
        )
        self.assertIn(Node(f"maildomain_{bare.pk}", "bare.example.com", "maildomain", parent=None), nodes)
        self.assertIn(Node(f"mailbox_{mailbox.pk}", "alice", "mailbox", parent=f"maildomain_{domain.pk}"), nodes)
        self.assertIn(Node(f"mailalias_{alias.pk}", "team", "mailalias", parent=f"maildomain_{domain.pk}"), nodes)
        self.assertIn(Node(f"mailrelay_{relay.pk}", "smarthost", "mailrelay", parent=f"svc_{service.pk}"), nodes)

    def test_only_the_whole_sot_scope_draws_mail(self) -> None:
        self.assertEqual(EmailCollector().collect(Scope(mode="device", device_id=self.device.pk)), ([], []))


class GuestsCollectorTest(_ServiceFixtures):
    def test_devices_and_mounts_nest_under_their_guest_and_follow_the_window(self) -> None:
        guests: Any = import_module("netbox_guests.models")
        vm = create_test_virtualmachine("svcp-ct")
        other_vm = create_test_virtualmachine("svcp-ct-other")
        gpu = guests.GuestDevice.objects.create(virtual_machine=vm, kind="gpu", selector="/dev/nvidia0", index=0)
        mount = guests.GuestMount.objects.create(virtual_machine=vm, mp=0, volume="local-zfs:vol-0", path="/data")
        guests.GuestDevice.objects.create(virtual_machine=other_vm, kind="gpu", selector="/dev/nvidia1", index=1)
        guests.GuestMount.objects.create(virtual_machine=other_vm, mp=1, volume="local-zfs:vol-1", path="/srv")

        nodes, edges = GuestsCollector().collect(Scope(mode="vm", vm_id=vm.pk))

        self.assertEqual(edges, [])
        self.assertEqual(
            nodes,
            [
                Node(f"guestdev_{gpu.pk}", "gpu//dev/nvidia0", "guestdev", parent=f"vm_{vm.pk}"),
                Node(f"guestmount_{mount.pk}", "mp0 → /data", "guestmount", parent=f"vm_{vm.pk}"),
            ],
        )
        self.assertEqual(len(GuestsCollector().collect(Scope())[0]), 4)


class WordPressCollectorTest(_ServiceFixtures):
    def test_site_links_its_database_user_service_and_cache_and_lists_components(self) -> None:
        wp: Any = import_module("netbox_wordpress.models")
        db: Any = import_module("netbox_database.models")
        ch: Any = import_module("netbox_database.choices")
        server = db.DatabaseServer.objects.create(
            name="wp-maria", engine=ch.DatabaseEngineChoices.MARIADB, version="10.11", port=3306, device=self.device
        )
        database = db.Database.objects.create(server=server, name="wp")
        db_user = db.DatabaseUser.objects.create(server=server, username="wp")
        service = self.service_instance("wp-svc", "wordpress")
        cache = self.service_instance("wp-cache", "valkey")
        site = wp.WordPressSite.objects.create(
            name="blog",
            device=self.device,
            database=database,
            db_user=db_user,
            service_instance=service,
            object_cache_instance=cache,
        )
        plugin = wp.WordPressPlugin.objects.create(site=site, slug="woocommerce")
        theme = wp.WordPressTheme.objects.create(site=site, slug="twentytwentyfour")

        nodes, edges = WordPressCollector().collect(Scope())

        self.assertIn(Node(f"wp_{site.pk}", "blog", "wpsite", parent=f"dev_{self.device.pk}"), nodes)
        self.assertIn(Node(f"wpplug_{plugin.pk}", "woocommerce", "wpcomponent", parent=f"wp_{site.pk}"), nodes)
        self.assertIn(Node(f"wptheme_{theme.pk}", "twentytwentyfour", "wpcomponent", parent=f"wp_{site.pk}"), nodes)
        self.assertIn(Edge(f"wp_{site.pk}", f"db_{database.pk}", "db"), edges)
        self.assertIn(Edge(f"wp_{site.pk}", f"dbuser_{db_user.pk}", "db user"), edges)
        self.assertIn(Edge(f"wp_{site.pk}", f"svc_{service.pk}", "service"), edges)
        self.assertIn(Edge(f"wp_{site.pk}", f"svc_{cache.pk}", "cache"), edges)

    def test_a_site_without_links_is_a_lone_box(self) -> None:
        wp: Any = import_module("netbox_wordpress.models")
        site = wp.WordPressSite.objects.create(name="plain", device=self.device)
        nodes, edges = WordPressCollector().collect(Scope())
        self.assertEqual(nodes, [Node(f"wp_{site.pk}", "plain", "wpsite", parent=f"dev_{self.device.pk}")])
        self.assertEqual(edges, [])

    def test_sites_outside_the_window_and_their_components_are_dropped(self) -> None:
        wp: Any = import_module("netbox_wordpress.models")
        site = wp.WordPressSite.objects.create(name="away", device=self.device)
        wp.WordPressPlugin.objects.create(site=site, slug="jetpack")
        self.assertEqual(WordPressCollector().collect(Scope(mode="device", device_id=self.other.pk)), ([], []))
