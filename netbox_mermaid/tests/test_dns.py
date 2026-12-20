# SPDX-License-Identifier: AGPL-3.0-or-later
"""DNS collector tests against a real NetBox DB (no mocks), skipped when netbox-dns is absent.

Seeds a tenant's zone whose ``www`` and ``@`` A records point at the tenant router's address, plus a
TXT record, and asserts the zone box sits in the tenant box, the A records collapse into one entry
listing both names, the entry arrows to the router, and TXT-style strings stay out.
"""

from importlib import import_module
from typing import Any, ClassVar
from unittest import skipUnless

from dcim.models import Device, Interface
from django.apps import apps
from django.test import TestCase
from ipam.models import IPAddress
from tenancy.models import Tenant
from utilities.testing import create_test_device, create_test_virtualmachine
from virtualization.models import VMInterface

from netbox_mermaid.builder import build_diagram
from netbox_mermaid.collectors.base import Edge, Scope, nid
from netbox_mermaid.collectors.dns import DnsCollector


@skipUnless(apps.is_installed("netbox_dns"), "netbox-dns not installed")
class DnsZoneTest(TestCase):
    tenant: ClassVar[Tenant]
    router: ClassVar[Device]
    zone: ClassVar[Any]

    @classmethod
    def setUpTestData(cls) -> None:
        from netbox_dns.models import NameServer, Record, Zone

        cls.tenant = Tenant.objects.create(name="Tenant Dns", slug="tenant-dns")
        cls.router = create_test_device("mm-dns-router", tenant=cls.tenant)
        port = Interface.objects.create(device=cls.router, name="lan0", type="1000base-t")
        IPAddress.objects.create(address="198.51.100.10/24", assigned_object=port)
        ns = NameServer.objects.create(name="ns1.mm-dns.example")
        cls.zone = Zone.objects.create(
            name="mm-dns.example", soa_mname=ns, soa_rname="hostmaster.mm-dns.example", tenant=cls.tenant
        )
        for name in ("www", "@"):
            Record.objects.create(zone=cls.zone, name=name, type="A", value="198.51.100.10")
        Record.objects.create(zone=cls.zone, name="@", type="TXT", value='"v=spf1 -all"')

    def test_zone_box_in_tenant_box_with_grouped_records_resolving_to_router(self) -> None:
        mermaid = build_diagram(Scope(view="services", tenant_id=self.tenant.pk)).mermaid
        zone = nid("dnszone", self.zone.pk)
        self.assertIn(f'subgraph {zone}["mm-dns.example<br/>DNS zone"]', mermaid)
        tenant_at = mermaid.index(f"subgraph {nid('tenant', self.tenant.pk)}")
        self.assertLess(tenant_at, mermaid.index(f"subgraph {zone}"))
        self.assertIn("A 198.51.100.10<br/>@ · www", mermaid)
        self.assertRegex(mermaid, rf"{zone}__r\d+ --> {nid('dev', self.router.pk)}")
        self.assertNotIn("spf1", mermaid)

    def test_name_servers_guest_targets_and_cloudflare_records(self) -> None:
        dns: Any = import_module("netbox_dns.models")
        cf: Any = import_module("netbox_cloudflare.models")
        guest = create_test_virtualmachine("mm-dns-guest")
        port = VMInterface.objects.create(virtual_machine=guest, name="eth0")
        IPAddress.objects.create(address="198.51.100.20/24", assigned_object=port)
        dns.Record.objects.create(zone=self.zone, name="app", type="A", value="198.51.100.20")
        self.zone.nameservers.add(dns.NameServer.objects.get(name="ns1.mm-dns.example"))
        for name, rtype, content, proxied in (
            ("cdn", "A", "203.0.113.7", True),
            ("alias", "CNAME", "www.mm-dns.example", False),
            ("@", "TXT", "cf-verification", False),
        ):
            cf.CloudflareRecord.objects.create(zone=self.zone, name=name, type=rtype, content=content, proxied=proxied)

        nodes, edges = DnsCollector().collect(Scope())

        labels = {n.label for n in nodes}
        self.assertIn("NS\nns1.mm-dns.example", labels)
        self.assertIn("A 203.0.113.7 (Cloudflare, proxied)\ncdn", labels)
        self.assertIn("CNAME www.mm-dns.example (Cloudflare)\nalias", labels)
        self.assertFalse([label for label in labels if "cf-verification" in label])
        by_label = {n.label: n.id for n in nodes}
        self.assertIn(Edge(by_label["A 198.51.100.20\napp"], nid("vm", guest.pk), ""), edges)
        # No host holds the proxied record's address, so it points nowhere.
        self.assertNotIn(by_label["A 203.0.113.7 (Cloudflare, proxied)\ncdn"], {e.src for e in edges})

    def test_a_zone_resolving_only_to_hosts_outside_the_window_is_not_drawn(self) -> None:
        elsewhere = create_test_device("mm-dns-elsewhere")
        self.assertEqual(DnsCollector().collect(Scope(mode="device", device_id=elsewhere.pk)), ([], []))

    def test_without_netbox_cloudflare_only_the_dns_records_are_drawn(self) -> None:
        registry: Any = apps
        registry.set_available_apps([c.name for c in registry.get_app_configs() if c.name != "netbox_cloudflare"])
        try:
            nodes, _ = DnsCollector().collect(Scope())
        finally:
            registry.unset_available_apps()
        labels = {n.label for n in nodes}
        self.assertIn("A 198.51.100.10\n@ · www", labels)
        self.assertFalse([label for label in labels if "Cloudflare" in label])
