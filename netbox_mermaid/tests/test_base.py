# SPDX-License-Identifier: AGPL-3.0-or-later
"""Scope windows, host-resolution helpers and the ``Collector`` failure guard (``RECOVERABLE_ERRORS``)."""

from __future__ import annotations

from types import SimpleNamespace
from typing import ClassVar

from dcim.models import Device, Site
from django.core.exceptions import (
    AppRegistryNotReady,
    EmptyResultSet,
    FieldDoesNotExist,
    FieldError,
    ImproperlyConfigured,
    MultipleObjectsReturned,
    ObjectDoesNotExist,
    ValidationError,
)
from django.db import DatabaseError
from django.test import SimpleTestCase, TestCase
from tenancy.models import Tenant
from utilities.testing import create_test_device
from virtualization.models import Cluster, ClusterType, VirtualMachine

from netbox_mermaid.collectors.base import (
    RECOVERABLE_ERRORS,
    Collector,
    Edge,
    Node,
    Scope,
    device_ref,
    display,
    dual_host_in_scope,
    dual_host_ref,
    host_in_scope,
    host_ref,
    vm_hosts,
    vm_site_id,
)


class ScopeWindowTest(SimpleTestCase):
    def test_all_scope_includes_everything(self) -> None:
        scope = Scope()
        self.assertTrue(scope.includes_site(1))
        self.assertTrue(scope.includes_device(10, 1))
        self.assertTrue(scope.includes_vm(20, 1))

    def test_site_scope_keeps_only_that_site(self) -> None:
        scope = Scope(mode="site", site_id=1)
        self.assertTrue(scope.includes_site(1))
        self.assertFalse(scope.includes_site(2))
        self.assertTrue(scope.includes_device(10, 1))
        self.assertFalse(scope.includes_device(10, 2))
        self.assertTrue(scope.includes_vm(20, 1))
        self.assertFalse(scope.includes_vm(20, 2))

    def test_device_scope_keeps_one_device_and_no_guests(self) -> None:
        scope = Scope(mode="device", device_id=10)
        self.assertTrue(scope.includes_site(99))
        self.assertTrue(scope.includes_device(10, 1))
        self.assertFalse(scope.includes_device(11, 1))
        self.assertFalse(scope.includes_vm(20, 1))

    def test_vm_scope_keeps_one_guest_and_no_devices(self) -> None:
        scope = Scope(mode="vm", vm_id=20)
        self.assertTrue(scope.includes_site(99))
        self.assertTrue(scope.includes_vm(20, 1))
        self.assertFalse(scope.includes_vm(21, 1))
        self.assertFalse(scope.includes_device(10, 1))

    def test_from_params_picks_the_narrowest_mode_and_a_valid_view(self) -> None:
        self.assertEqual(Scope.from_params({}), Scope())
        self.assertEqual(Scope.from_params({"site": "3"}).mode, "site")
        self.assertEqual(Scope.from_params({"site": "3", "device": "4"}).mode, "device")
        self.assertEqual(Scope.from_params({"vm": "5"}).mode, "vm")
        self.assertEqual(Scope.from_params({"scope": "all", "site": "3"}).mode, "all")
        self.assertEqual(Scope.from_params({"site": "abc"}).site_id, None)
        self.assertEqual(Scope.from_params({"view": "physical"}).view, "physical")
        self.assertEqual(Scope.from_params({"view": "nonsense"}).view, "services")


class TenantWindowTest(TestCase):
    tenant: ClassVar[Tenant]
    own: ClassVar[Device]
    host: ClassVar[Device]
    cluster_mate: ClassVar[Device]
    stranger: ClassVar[Device]
    vm: ClassVar[VirtualMachine]

    @classmethod
    def setUpTestData(cls) -> None:
        site = Site.objects.create(name="Tenant Window Site", slug="tenant-window-site")
        cls.tenant = Tenant.objects.create(name="Window Tenant", slug="window-tenant")
        cluster = Cluster.objects.create(
            name="tw-cluster", type=ClusterType.objects.create(name="Tw PVE", slug="tw-pve"), scope=site
        )
        cls.own = create_test_device("tw-own", site=site, tenant=cls.tenant)
        cls.host = create_test_device("tw-host", site=site, cluster=cluster)
        cls.cluster_mate = create_test_device("tw-mate", site=site, cluster=cluster)
        cls.stranger = create_test_device("tw-stranger", site=site)
        cls.vm = VirtualMachine.objects.create(name="tw-vm", cluster=cluster, tenant=cls.tenant)

    def test_window_holds_the_tenants_devices_guests_and_their_hypervisors(self) -> None:
        scope = Scope(tenant_id=self.tenant.pk)
        self.assertEqual(scope.tenant_device_ids(), frozenset({self.own.pk, self.host.pk, self.cluster_mate.pk}))
        self.assertEqual(scope.tenant_vm_ids(), frozenset({self.vm.pk}))
        self.assertTrue(scope.includes_device(self.own.pk, self.own.site_id))
        self.assertFalse(scope.includes_device(self.stranger.pk, self.stranger.site_id))
        self.assertTrue(scope.includes_vm(self.vm.pk, self.own.site_id))
        self.assertFalse(scope.includes_vm(self.vm.pk + 1000, self.own.site_id))

    def test_no_tenant_means_no_tenant_filter(self) -> None:
        self.assertIsNone(Scope().tenant_device_ids())
        self.assertIsNone(Scope().tenant_vm_ids())

    def test_tenant_param_is_a_pk_or_a_slug_and_an_unknown_slug_matches_nothing(self) -> None:
        self.assertEqual(Scope.from_params({"tenant": str(self.tenant.pk)}).tenant_id, self.tenant.pk)
        self.assertEqual(Scope.from_params({"tenant": "window-tenant"}).tenant_id, self.tenant.pk)
        self.assertEqual(Scope.from_params({"tenant": "no-such-tenant"}).tenant_id, 0)
        self.assertIsNone(Scope.from_params({"tenant": ""}).tenant_id)

    def test_vm_hosts_resolves_a_cluster_once_and_caches_it(self) -> None:
        cache: dict[int, list[int]] = {}
        hosts = vm_hosts(self.vm, cache)
        self.assertEqual(sorted(hosts), sorted([self.host.pk, self.cluster_mate.pk]))
        self.assertEqual(cache, {self.vm.cluster_id: hosts})
        with self.assertNumQueries(0):
            self.assertEqual(vm_hosts(self.vm, cache), hosts)


class HostHelperTest(SimpleTestCase):
    def test_vm_site_is_its_own_site_else_its_clusters(self) -> None:
        self.assertEqual(vm_site_id(SimpleNamespace(site_id=4, cluster=None)), 4)
        self.assertEqual(vm_site_id(SimpleNamespace(site_id=None, cluster=SimpleNamespace(_site_id=7))), 7)
        self.assertIsNone(vm_site_id(SimpleNamespace(site_id=None, cluster=None)))

    def test_vm_hosts_prefers_the_pinned_device_and_handles_clusterless_guests(self) -> None:
        self.assertEqual(vm_hosts(SimpleNamespace(device_id=5, cluster_id=9), {}), [5])
        self.assertEqual(vm_hosts(SimpleNamespace(device_id=None, cluster_id=None), {}), [])
        self.assertEqual(vm_hosts(SimpleNamespace(device_id=None, cluster_id=9), {9: [1, 2]}), [1, 2])

    def test_host_ref_and_scope_for_a_device_a_vm_or_neither(self) -> None:
        on_device = SimpleNamespace(device_id=1, device=SimpleNamespace(site_id=9), virtual_machine_id=None)
        on_vm = SimpleNamespace(
            device_id=None,
            virtual_machine_id=2,
            virtual_machine=SimpleNamespace(site_id=None, cluster=SimpleNamespace(_site_id=7)),
        )
        nowhere = SimpleNamespace(device_id=None, virtual_machine_id=None)
        self.assertEqual(host_ref(on_device), ("dev_1", 9))
        self.assertEqual(host_ref(on_vm), ("vm_2", 7))
        self.assertEqual(host_ref(nowhere), (None, None))

        self.assertTrue(host_in_scope(Scope(), nowhere))
        self.assertTrue(host_in_scope(Scope(mode="device", device_id=1), on_device))
        self.assertFalse(host_in_scope(Scope(mode="device", device_id=2), on_device))
        self.assertTrue(host_in_scope(Scope(mode="vm", vm_id=2), on_vm))
        self.assertFalse(host_in_scope(Scope(mode="site", site_id=1), on_vm))
        self.assertFalse(host_in_scope(Scope(mode="device", device_id=1), nowhere))

    def test_dual_host_ref_and_scope_for_a_host_device_a_host_vm_or_neither(self) -> None:
        on_device = SimpleNamespace(host_device_id=1, host_device=SimpleNamespace(site_id=9), host_vm_id=None)
        on_vm = SimpleNamespace(
            host_device_id=None,
            host_vm_id=2,
            host_vm=SimpleNamespace(site_id=None, cluster=SimpleNamespace(_site_id=7)),
        )
        nowhere = SimpleNamespace(host_device_id=None, host_vm_id=None)
        self.assertEqual(dual_host_ref(on_device), ("dev_1", 9))
        self.assertEqual(dual_host_ref(on_vm), ("vm_2", 7))
        self.assertEqual(dual_host_ref(nowhere), (None, None))

        self.assertTrue(dual_host_in_scope(Scope(), nowhere))
        self.assertTrue(dual_host_in_scope(Scope(mode="device", device_id=1), on_device))
        self.assertFalse(dual_host_in_scope(Scope(mode="device", device_id=2), on_device))
        self.assertTrue(dual_host_in_scope(Scope(mode="vm", vm_id=2), on_vm))
        self.assertFalse(dual_host_in_scope(Scope(mode="site", site_id=1), on_vm))
        self.assertFalse(dual_host_in_scope(Scope(mode="device", device_id=1), nowhere))

    def test_device_ref_and_display(self) -> None:
        self.assertEqual(device_ref(None), (None, None))
        self.assertEqual(device_ref(SimpleNamespace(pk=3, site_id=8)), ("dev_3", 8))
        self.assertEqual(display(SimpleNamespace(name="", slug="web"), "name", "slug"), "web")
        self.assertEqual(
            display(SimpleNamespace(name="", slug=""), "name", "slug"), str(SimpleNamespace(name="", slug=""))
        )


class _Fine(Collector):
    kind: str = "fine"

    def collect(self, scope: Scope) -> tuple[list[Node], list[Edge]]:
        return [Node("fine_1", "Fine", "fine")], []


class _Absent(Collector):
    app_label: str = "mm_not_installed"

    def collect(self, scope: Scope) -> tuple[list[Node], list[Edge]]:
        raise AssertionError("an unavailable collector must not be collected")


class _Present(_Fine):
    app_label: str = "dcim"


class _Raises(Collector):
    def __init__(self, error: BaseException) -> None:
        self.error = error

    def collect(self, scope: Scope) -> tuple[list[Node], list[Edge]]:
        raise self.error


class _Bug(Exception):
    """Not one of the failures a source can really raise, so it must not be swallowed."""


_RAISED: list[Exception] = [
    ImportError("x"),
    AttributeError("x"),
    KeyError("x"),
    ValueError("x"),
    TypeError("x"),
    FieldError("x"),
    FieldDoesNotExist("x"),
    ImproperlyConfigured("x"),
    ObjectDoesNotExist("x"),
    MultipleObjectsReturned("x"),
    DatabaseError("x"),
    AppRegistryNotReady("x"),
    EmptyResultSet("x"),
    ValidationError("x"),
    RuntimeError("x"),
    ZeroDivisionError("x"),
    OSError("x"),
]


class CollectorGuardTest(SimpleTestCase):
    def test_availability_follows_the_app_label(self) -> None:
        self.assertTrue(_Fine().available())
        self.assertTrue(_Present().available())
        self.assertFalse(_Absent().available())

    def test_available_collector_passes_its_output_through(self) -> None:
        self.assertEqual(_Fine().safe_collect(Scope()), ([Node("fine_1", "Fine", "fine")], []))

    def test_absent_plugin_is_skipped_without_being_collected(self) -> None:
        self.assertEqual(_Absent().safe_collect(Scope()), ([], []))

    def test_every_recoverable_error_degrades_to_empty_and_is_logged(self) -> None:
        for error in _RAISED:
            with self.subTest(error=type(error).__name__):
                with self.assertLogs("netbox_mermaid", level="ERROR") as logs:
                    result = _Raises(error).safe_collect(Scope())
                self.assertEqual(result, ([], []))
                self.assertIn("collector _Raises failed", logs.output[0])

    def test_every_listed_error_type_is_exercised_above(self) -> None:
        for error_type in RECOVERABLE_ERRORS:
            with self.subTest(error_type=error_type.__name__):
                self.assertTrue(any(isinstance(error, error_type) for error in _RAISED))

    def test_an_unexpected_error_still_propagates(self) -> None:
        with self.assertRaises(_Bug):
            _Raises(_Bug("real bug")).safe_collect(Scope())

    def test_the_base_collect_is_abstract(self) -> None:
        with self.assertRaises(NotImplementedError):
            Collector().collect(Scope())
