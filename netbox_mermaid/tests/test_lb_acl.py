# SPDX-License-Identifier: AGPL-3.0-or-later
"""The load-balancer routing collector against real netbox-load-balancing rows.

A listener on an in-scope device becomes a ``HAProxy`` node on that device; each routing rule that
sends a host name (or the default) to a pool becomes a line from the balancer to every host holding
one of the pool's enabled members. Listeners of unassigned services, disabled members, members on
hosts outside the window and rules that match nothing draw nothing.

The plugins are imported as modules typed ``Any``: they ship no stubs for this repo's type check.
"""

from __future__ import annotations

from importlib import import_module
from typing import Any, ClassVar

from dcim.models import Device, Interface, Site
from django.contrib.contenttypes.models import ContentType
from django.test import TestCase
from ipam.models import IPAddress
from utilities.testing import create_test_device, create_test_virtualmachine
from virtualization.models import VMInterface

from netbox_mermaid.collectors.base import Edge, Node, Scope
from netbox_mermaid.collectors.lb_acl import LbAclCollector


class LbAclCollectorTest(TestCase):
    balancer: ClassVar[Device]
    backend: ClassVar[Device]
    far_backend: ClassVar[Device]

    @classmethod
    def setUpTestData(cls) -> None:
        lb: Any = import_module("netbox_load_balancing.models")
        acl: Any = import_module("netbox_load_balancing_acl.models")
        device_ct = ContentType.objects.get_for_model(Device)

        cls.balancer = create_test_device("lb-balancer")
        cls.backend = create_test_device("lb-backend")
        cls.far_backend = create_test_device("lb-far-backend", site=Site.objects.create(name="Lb Far", slug="lb-far"))

        service = lb.LBService.objects.create(name="lb-edge", reference="ref-lb-edge")
        lb.LBServiceAssignment.objects.create(
            service=service, assigned_object_type=device_ct, assigned_object_id=cls.balancer.pk
        )
        listener = lb.Listener.objects.create(name="https", service=service, port=443)
        # A service nobody runs on a device: its listener must not be drawn.
        orphan_service = lb.LBService.objects.create(name="lb-orphan", reference="ref-lb-orphan")
        orphan_listener = lb.Listener.objects.create(name="orphan", service=orphan_service, port=8443)

        pool = lb.Pool.objects.create(name="web-pool")
        pool.member_port = 8080
        pool.save()
        pool_ct = ContentType.objects.get_for_model(pool)
        for host, address, disabled in (
            (cls.backend, "192.0.2.10/24", False),
            (cls.far_backend, "192.0.2.20/24", False),
            (cls.backend, "192.0.2.11/24", True),
        ):
            iface = Interface.objects.create(device=host, name=f"eth-{address[:-3]}", type="1000base-t")
            ip = IPAddress.objects.create(address=address, assigned_object=iface)
            member = lb.Member.objects.create(name=f"m-{address[:-3]}", reference=f"ref-{address[:-3]}", ip_address=ip)
            lb.MemberAssignment.objects.create(
                assigned_object_type=pool_ct, assigned_object_id=pool.pk, member=member, disabled=disabled
            )
        # A member whose address sits on no device or guest interface.
        loose_ip = IPAddress.objects.create(address="192.0.2.30/24")
        loose = lb.Member.objects.create(name="m-loose", reference="ref-loose", ip_address=loose_ip)
        lb.MemberAssignment.objects.create(assigned_object_type=pool_ct, assigned_object_id=pool.pk, member=loose)

        acl.LBRoutingRule.objects.create(
            listener=listener, order=10, match_type="host_matches", pattern="erp.example.com", target_pool=pool
        )
        acl.LBRoutingRule.objects.create(listener=listener, order=20, action_type="default_backend", target_pool=pool)
        # Neither a positive host match nor the default backend: contributes no route.
        acl.LBRoutingRule.objects.create(
            listener=listener,
            order=30,
            match_type="host_matches",
            pattern="skip.example.com",
            negate=True,
            target_pool=pool,
        )
        acl.LBRoutingRule.objects.create(
            listener=orphan_listener, order=10, action_type="default_backend", target_pool=pool
        )

    def test_listener_node_and_route_lines_to_enabled_in_scope_members(self) -> None:
        nodes, edges = LbAclCollector().collect(Scope())
        self.assertEqual(
            nodes,
            [
                Node(
                    f"lb_{self.balancer.pk}",
                    "HAProxy\nlb-edge: https :443",
                    "lblistener",
                    parent=f"dev_{self.balancer.pk}",
                )
            ],
        )
        expected = "erp.example.com\n(default)\n→ :8080"
        self.assertEqual(
            sorted(edges, key=lambda e: e.dst),
            sorted(
                [
                    Edge(f"lb_{self.balancer.pk}", f"dev_{self.backend.pk}", expected),
                    Edge(f"lb_{self.balancer.pk}", f"dev_{self.far_backend.pk}", expected),
                ],
                key=lambda e: e.dst,
            ),
        )

    def test_members_outside_the_device_window_are_not_drawn(self) -> None:
        nodes, edges = LbAclCollector().collect(Scope(mode="site", site_id=self.balancer.site_id))
        self.assertEqual([n.id for n in nodes], [f"lb_{self.balancer.pk}"])
        self.assertEqual([e.dst for e in edges], [f"dev_{self.backend.pk}"])

    def test_a_window_without_the_balancer_draws_nothing(self) -> None:
        self.assertEqual(LbAclCollector().collect(Scope(mode="device", device_id=self.backend.pk)), ([], []))

    def test_a_guest_member_of_a_pool_without_a_port_gets_a_plain_line(self) -> None:
        lb: Any = import_module("netbox_load_balancing.models")
        acl: Any = import_module("netbox_load_balancing_acl.models")
        guest = create_test_virtualmachine("lb-guest")
        port = VMInterface.objects.create(virtual_machine=guest, name="eth0")
        address = IPAddress.objects.create(address="192.0.2.40/24", assigned_object=port)
        pool = lb.Pool.objects.create(name="guest-pool")
        pool.member_port = None
        pool_ct = ContentType.objects.get_for_model(pool)
        lb.MemberAssignment.objects.create(
            assigned_object_type=pool_ct,
            assigned_object_id=pool.pk,
            member=lb.Member.objects.create(name="m-guest", reference="ref-guest", ip_address=address),
        )
        acl.LBRoutingRule.objects.create(
            listener=lb.Listener.objects.get(name="https"),
            order=40,
            match_type="host_matches",
            pattern="guest.example.com",
            target_pool=pool,
        )
        _, edges = LbAclCollector().collect(Scope())
        line = next(e for e in edges if e.dst == f"vm_{guest.pk}")
        self.assertIn("guest.example.com", line.label)
