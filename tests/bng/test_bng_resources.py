"""Tests for BNG target resources and resource templates.

Glossary
- Namespace: a named folder inside Kubernetes. Every object lives in one namespace.
  The tests use `test-ns`, `nok-bng` and `ghost` (`ghost` does not exist).
- Alert rule (`PrometheusRule`): a Kubernetes object with groups of rules for Prometheus.
- Single rule: one condition in a group: `alert`, `expr`, `for`, `labels`, `annotations`.
- Flux: a program that keeps some objects equal to a copy in Git. It undoes our changes to them.
- Saved test data (fixture): the two example rules `system-resource-alerts` (not managed by
  Flux) and `network-baseline-alerts` (managed by Flux), both in `nok-bng`.
- Operator version: three numbers, for example `0.89.0`, read from the rule definition.
- Version check: our function `require_supported_operator_version`. It allows only `0.89`-`0.94`.
- Operator client (`PrometheusOperatorClient`): our code for alert rules and Prometheus objects.
- Resource (list of rules): data the AI can read. `bng://alerts/configured` lists all rules;
  `bng://alerts/configured/{namespace}` lists the rules of one namespace.
- Settings: the controller's configuration. The default namespace here is `test-ns`.
- Error code: the short error name the AI receives, for example `permission_denied`.
- RBAC: the Kubernetes system of access rights.
- Message channel to the AI (`ctx`): the way our code sends info and error messages to the AI.
- Fake (mock): a stand-in for a real part. It gives answers we choose and remembers its calls.
"""

import json
from unittest.mock import AsyncMock

import pytest
from mcp.server.fastmcp.exceptions import ResourceError

from mcp_controller.bng.common import _raise_resource_error, _serialize_targets, _target_summary
from mcp_controller.bng.types import TargetSummary
from mcp_controller.bng.resources import register_bng_resources
from mcp_controller.config import Settings
from mcp_controller.core.k8s_types import NetworkDeviceTarget, NetworkHostTarget
from mcp_controller.core.kubernetes_client import (
    KubernetesBadRequestError,
    KubernetesClientError,
    KubernetesNamespaceNotFoundError,
    KubernetesNotFoundError,
    KubernetesPermissionError,
    KubernetesSchemaError,
)
from mcp_controller.core.prometheus_client import PrometheusClientError
from mcp_controller.core.prometheus_operator_types import PrometheusRule

# Use a fixed namespace so tests don't depend on the default.
TEST_NAMESPACE = "test-ns"


# ---------------------------------------------------------------------------
# Helper unit tests
# ---------------------------------------------------------------------------


class TestTargetSummary:
    """Unit tests for `_target_summary`."""

    def test_device_summary(self, device_targets: list[NetworkDeviceTarget]) -> None:
        summary = _target_summary(device_targets[0])
        assert isinstance(summary, TargetSummary)
        assert summary == TargetSummary(
            name="bng1",
            address="10.0.0.1",
            hostname="bng1.lab.nok.dev",
            kind="NetworkDeviceTarget",
            namespace="nok",
        )

    def test_host_summary(self, host_targets: list[NetworkHostTarget]) -> None:
        summary = _target_summary(host_targets[0])
        assert isinstance(summary, TargetSummary)
        assert summary == TargetSummary(
            name="jumphost1",
            address="10.1.0.1",
            hostname="jumphost1.lab.nok.dev",
            kind="NetworkHostTarget",
            namespace="nok",
        )


class TestSerializeTargets:
    """Unit tests for `_serialize_targets`."""

    def test_round_trips_device_targets(
        self, device_targets: list[NetworkDeviceTarget]
    ) -> None:
        result = json.loads(_serialize_targets(device_targets))
        assert len(result) == 2
        assert result[0]["metadata"]["name"] == "bng1"
        # Aliases must be used in JSON output.
        assert "apiVersion" in result[0]
        assert "commonLabels" in result[0]["spec"]

    def test_round_trips_host_targets(
        self, host_targets: list[NetworkHostTarget]
    ) -> None:
        result = json.loads(_serialize_targets(host_targets))
        assert len(result) == 1
        assert result[0]["metadata"]["name"] == "jumphost1"


# ---------------------------------------------------------------------------
# Resource handler tests
# ---------------------------------------------------------------------------


def _make_mock_k8s(
    device_targets: list[NetworkDeviceTarget],
    host_targets: list[NetworkHostTarget],
) -> AsyncMock:
    """Build a mock `KubernetesClient` that returns fixture data.

    Args:
        device_targets: Validated device target fixtures.
        host_targets:   Validated host target fixtures.

    Returns:
        `AsyncMock` mimicking `KubernetesClient`.
    """
    mock = AsyncMock()
    mock.list_network_device_targets = AsyncMock(return_value=device_targets)
    mock.list_network_host_targets = AsyncMock(return_value=host_targets)
    return mock


class TestBngTargetsResource:
    """Tests for the `bng://targets` static resource."""

    async def test_returns_all_summaries(
        self,
        device_targets: list[NetworkDeviceTarget],
        host_targets: list[NetworkHostTarget],
    ) -> None:
        mock_k8s = _make_mock_k8s(device_targets, host_targets)
        settings = Settings(k8s_namespace=TEST_NAMESPACE)

        from mcp.server.fastmcp import FastMCP

        mcp = FastMCP(name="test")
        register_bng_resources(mcp, settings, mock_k8s, AsyncMock(), AsyncMock())

        resource = mcp._resource_manager._resources["bng://targets"]
        result = await resource.read()

        data = json.loads(result)
        assert len(data) == 3  # 2 devices + 1 host
        names = {entry["name"] for entry in data}
        assert names == {"bng1", "bng2", "jumphost1"}


class TestBngTargetDevicesResource:
    """Tests for the `bng://targets/devices` static resource."""

    async def test_returns_full_device_specs(
        self,
        device_targets: list[NetworkDeviceTarget],
        host_targets: list[NetworkHostTarget],
    ) -> None:
        mock_k8s = _make_mock_k8s(device_targets, host_targets)
        settings = Settings(k8s_namespace=TEST_NAMESPACE)

        from mcp.server.fastmcp import FastMCP

        mcp = FastMCP(name="test")
        register_bng_resources(mcp, settings, mock_k8s, AsyncMock(), AsyncMock())

        resource = mcp._resource_manager._resources["bng://targets/devices"]
        result = await resource.read()

        data = json.loads(result)
        assert len(data) == 2
        assert data[0]["spec"]["address"] == "10.0.0.1"
        mock_k8s.list_network_device_targets.assert_awaited_once()


class TestBngTargetHostsResource:
    """Tests for the `bng://targets/hosts` static resource."""

    async def test_returns_full_host_specs(
        self,
        device_targets: list[NetworkDeviceTarget],
        host_targets: list[NetworkHostTarget],
    ) -> None:
        mock_k8s = _make_mock_k8s(device_targets, host_targets)
        settings = Settings(k8s_namespace=TEST_NAMESPACE)

        from mcp.server.fastmcp import FastMCP

        mcp = FastMCP(name="test")
        register_bng_resources(mcp, settings, mock_k8s, AsyncMock(), AsyncMock())

        resource = mcp._resource_manager._resources["bng://targets/hosts"]
        result = await resource.read()

        data = json.loads(result)
        assert len(data) == 1
        assert data[0]["spec"]["hostname"] == "jumphost1.lab.nok.dev"


# ---------------------------------------------------------------------------
# Resource template handler tests
# ---------------------------------------------------------------------------


class TestBngTargetDevicesByNamespaceTemplate:
    """Tests for the `bng://targets/devices/{namespace}` template."""

    async def test_passes_namespace_to_client(
        self,
        mock_ctx: AsyncMock,
        device_targets: list[NetworkDeviceTarget],
        host_targets: list[NetworkHostTarget],
    ) -> None:
        mock_k8s = _make_mock_k8s(device_targets, host_targets)
        settings = Settings(k8s_namespace=TEST_NAMESPACE)

        from mcp.server.fastmcp import FastMCP

        mcp = FastMCP(name="test")
        register_bng_resources(mcp, settings, mock_k8s, AsyncMock(), AsyncMock())

        tpl = mcp._resource_manager._templates[
            "bng://targets/devices/{namespace}"
        ]
        result = await tpl.fn("production", mock_ctx)

        mock_k8s.list_network_device_targets.assert_awaited_once_with(
            namespace="production"
        )
        data = json.loads(result)
        assert len(data) == 2


class TestBngTargetHostsByNamespaceTemplate:
    """Tests for the `bng://targets/hosts/{namespace}` template."""

    async def test_passes_namespace_to_client(
        self,
        mock_ctx: AsyncMock,
        device_targets: list[NetworkDeviceTarget],
        host_targets: list[NetworkHostTarget],
    ) -> None:
        mock_k8s = _make_mock_k8s(device_targets, host_targets)
        settings = Settings(k8s_namespace=TEST_NAMESPACE)

        from mcp.server.fastmcp import FastMCP

        mcp = FastMCP(name="test")
        register_bng_resources(mcp, settings, mock_k8s, AsyncMock(), AsyncMock())

        tpl = mcp._resource_manager._templates[
            "bng://targets/hosts/{namespace}"
        ]
        result = await tpl.fn("staging", mock_ctx)

        mock_k8s.list_network_host_targets.assert_awaited_once_with(
            namespace="staging"
        )
        data = json.loads(result)
        assert len(data) == 1


# ---------------------------------------------------------------------------
# Error handling tests
# ---------------------------------------------------------------------------


class TestRaiseResourceError:
    """Unit tests for `_raise_resource_error`."""

    @pytest.mark.parametrize(
        "exc_class,expected_category",
        [
            (KubernetesBadRequestError, "bad_request"),
            (KubernetesNamespaceNotFoundError, "namespace_not_found"),
            (KubernetesNotFoundError, "not_found"),
            (KubernetesPermissionError, "permission_denied"),
            (KubernetesSchemaError, "schema_validation"),
            (KubernetesClientError, "api_error"),
        ],
    )
    async def test_error_categories(
        self,
        mock_ctx: AsyncMock,
        exc_class: type[KubernetesClientError],
        expected_category: str,
    ) -> None:
        exc = exc_class("something went wrong")
        with pytest.raises(ResourceError) as exc_info:
            await _raise_resource_error("bng://targets", exc, mock_ctx)

        data = json.loads(str(exc_info.value))
        assert data["error"] == expected_category
        assert data["uri"] == "bng://targets"
        assert "something went wrong" in data["detail"]
        mock_ctx.error.assert_awaited_once()

    async def test_ctx_error_receives_uri_and_detail(
        self,
        mock_ctx: AsyncMock,
    ) -> None:
        exc = KubernetesPermissionError("RBAC denied")
        with pytest.raises(ResourceError):
            await _raise_resource_error("bng://targets/devices", exc, mock_ctx)

        msg = mock_ctx.error.call_args[0][0]
        assert "bng://targets/devices" in msg
        assert "RBAC denied" in msg


class TestResourceK8sErrorHandling:
    """Integration tests: K8s errors in resource handlers raise `ResourceError`."""

    async def test_targets_raises_resource_error_on_k8s_failure(
        self,
    ) -> None:
        mock_k8s = AsyncMock()
        mock_k8s.list_network_device_targets = AsyncMock(
            side_effect=KubernetesPermissionError("RBAC denied for targets")
        )
        settings = Settings(k8s_namespace=TEST_NAMESPACE)

        from mcp.server.fastmcp import FastMCP

        mcp = FastMCP(name="test")
        register_bng_resources(mcp, settings, mock_k8s, AsyncMock(), AsyncMock())

        resource = mcp._resource_manager._resources["bng://targets"]
        with pytest.raises(ResourceError) as exc_info:
            await resource.fn()

        data = json.loads(str(exc_info.value))
        assert data["error"] == "permission_denied"

    async def test_devices_by_ns_raises_resource_error_on_namespace_not_found(
        self,
        mock_ctx: AsyncMock,
    ) -> None:
        mock_k8s = AsyncMock()
        mock_k8s.list_network_device_targets = AsyncMock(
            side_effect=KubernetesNamespaceNotFoundError(
                "Namespace 'ghost' does not exist"
            )
        )
        settings = Settings(k8s_namespace=TEST_NAMESPACE)

        from mcp.server.fastmcp import FastMCP

        mcp = FastMCP(name="test")
        register_bng_resources(mcp, settings, mock_k8s, AsyncMock(), AsyncMock())

        tpl = mcp._resource_manager._templates[
            "bng://targets/devices/{namespace}"
        ]
        with pytest.raises(ResourceError) as exc_info:
            await tpl.fn("ghost", mock_ctx)

        data = json.loads(str(exc_info.value))
        assert data["error"] == "namespace_not_found"
        assert "ghost" in data["detail"]


# ---------------------------------------------------------------------------
# bng://alerts/configured(+/{namespace}) resource tests
# ---------------------------------------------------------------------------


def _make_mock_prom_op_rules(rules: list[PrometheusRule]) -> AsyncMock:
    """Build a mock `PrometheusOperatorClient` returning `rules` from `list_prometheus_rules`."""
    mock = AsyncMock()
    mock.list_prometheus_rules = AsyncMock(return_value=rules)
    return mock


class TestBngAlertsConfiguredResource:
    """Tests for the `bng://alerts/configured` static resource."""

    async def test_returns_all_rules_across_namespaces(
        self, prometheus_rules: list[PrometheusRule]
    ) -> None:
        """The list of all rules covers all namespaces and keeps the field name `for`.

        Before:
            The fake operator client returns the two example rules.
        What to check:
            The AI reads `bng://alerts/configured`.
        Expected result:
            The rule list is asked for once with no namespace; two rules come back
            (`system-resource-alerts`, `network-baseline-alerts`); the first rule's field is written
            `for` (not `for_`) with value `1m`.

        Args:
            prometheus_rules: The two example rules, as rule models.
        """
        mock_prom_op = _make_mock_prom_op_rules(prometheus_rules)
        settings = Settings(k8s_namespace=TEST_NAMESPACE)

        from mcp.server.fastmcp import FastMCP

        mcp = FastMCP(name="test")
        register_bng_resources(mcp, settings, AsyncMock(), AsyncMock(), mock_prom_op)

        resource = mcp._resource_manager._resources["bng://alerts/configured"]
        result = await resource.fn()

        mock_prom_op.list_prometheus_rules.assert_awaited_once_with()
        data = json.loads(result)
        assert len(data) == 2
        names = {r["metadata"]["name"] for r in data}
        assert names == {"system-resource-alerts", "network-baseline-alerts"}
        # Aliases must be used in JSON output (e.g. `for`, not `for_`).
        assert data[0]["spec"]["groups"][0]["rules"][0]["for"] == "1m"

    async def test_raises_resource_error_on_k8s_failure(self) -> None:
        """A missing access right is reported as a read error.

        Before:
            The rule list fails with "RBAC denied for PrometheusRule".
        What to check:
            Read `bng://alerts/configured`.
        Expected result:
            A read error with code `permission_denied`.
        """
        mock_prom_op = AsyncMock()
        mock_prom_op.list_prometheus_rules = AsyncMock(
            side_effect=KubernetesPermissionError("RBAC denied for PrometheusRule")
        )
        settings = Settings(k8s_namespace=TEST_NAMESPACE)

        from mcp.server.fastmcp import FastMCP

        mcp = FastMCP(name="test")
        register_bng_resources(mcp, settings, AsyncMock(), AsyncMock(), mock_prom_op)

        resource = mcp._resource_manager._resources["bng://alerts/configured"]
        with pytest.raises(ResourceError) as exc_info:
            await resource.fn()

        data = json.loads(str(exc_info.value))
        assert data["error"] == "permission_denied"


class TestBngAlertsConfiguredByNamespaceTemplate:
    """Tests for the `bng://alerts/configured/{namespace}` template."""

    async def test_passes_namespace_to_client(
        self,
        mock_ctx: AsyncMock,
        prometheus_rules: list[PrometheusRule],
    ) -> None:
        """The list of one namespace asks for the rules of that namespace.

        Before:
            The fake returns the two example rules.
        What to check:
            Read `bng://alerts/configured/nok-bng`.
        Expected result:
            The rule list is asked for with namespace `nok-bng`; two rules come back.

        Args:
            mock_ctx: Fake message channel to the AI (`ctx`).
            prometheus_rules: The two example rules, as rule models.
        """
        mock_prom_op = _make_mock_prom_op_rules(prometheus_rules)
        settings = Settings(k8s_namespace=TEST_NAMESPACE)

        from mcp.server.fastmcp import FastMCP

        mcp = FastMCP(name="test")
        register_bng_resources(mcp, settings, AsyncMock(), AsyncMock(), mock_prom_op)

        tpl = mcp._resource_manager._templates["bng://alerts/configured/{namespace}"]
        result = await tpl.fn("nok-bng", mock_ctx)

        mock_prom_op.list_prometheus_rules.assert_awaited_once_with(namespace="nok-bng")
        data = json.loads(result)
        assert len(data) == 2

    async def test_raises_resource_error_on_namespace_not_found(
        self, mock_ctx: AsyncMock
    ) -> None:
        """A namespace that does not exist is reported as a read error.

        Before:
            The rule list fails with "Namespace 'ghost' does not exist".
        What to check:
            Read `bng://alerts/configured/ghost`.
        Expected result:
            A read error with code `namespace_not_found`.

        Args:
            mock_ctx: Fake message channel to the AI (`ctx`).
        """
        mock_prom_op = AsyncMock()
        mock_prom_op.list_prometheus_rules = AsyncMock(
            side_effect=KubernetesNamespaceNotFoundError("Namespace 'ghost' does not exist")
        )
        settings = Settings(k8s_namespace=TEST_NAMESPACE)

        from mcp.server.fastmcp import FastMCP

        mcp = FastMCP(name="test")
        register_bng_resources(mcp, settings, AsyncMock(), AsyncMock(), mock_prom_op)

        tpl = mcp._resource_manager._templates["bng://alerts/configured/{namespace}"]
        with pytest.raises(ResourceError) as exc_info:
            await tpl.fn("ghost", mock_ctx)

        data = json.loads(str(exc_info.value))
        assert data["error"] == "namespace_not_found"


class TestBngAlertsConfiguredNotGated:
    """The alert-rule lists do not use the operator version check."""

    @pytest.mark.parametrize(
        "uri",
        ["bng://alerts/configured", "bng://alerts/configured/nok-bng"],
        ids=["all-namespaces", "nok-bng"],
    )
    @pytest.mark.parametrize(
        "operator_version",
        ["0.85.0", "0.95.0", None],
        ids=["0.85.0", "0.95.0", "missing"],
    )
    async def test_read_resources_not_gated(
        self,
        mock_ctx: AsyncMock,
        prometheus_rules: list[PrometheusRule],
        operator_version: str | None,
        uri: str,
    ) -> None:
        """Both lists of rules work with any operator version.

        Before:
            Operator version `0.85.0`, `0.95.0` or missing; the rule list returns the two example
            rules.
        What to check:
            The AI reads `bng://alerts/configured` or `bng://alerts/configured/nok-bng`.
        Expected result:
            The list comes back normally (two rules); the operator version is never asked for.

        Args:
            mock_ctx: Fake message channel to the AI (`ctx`).
            prometheus_rules: The two example rules, as rule models.
            operator_version: Operator version given by the fake; parametrized: `0.85.0`, `0.95.0`,
                or missing (`None`).
            uri: List the AI reads; parametrized: `bng://alerts/configured` and
                `bng://alerts/configured/nok-bng`.
        """
        mock_prom_op = _make_mock_prom_op_rules(prometheus_rules)
        mock_prom_op.get_prometheus_operator_version = AsyncMock(return_value=operator_version)
        settings = Settings(k8s_namespace=TEST_NAMESPACE)

        from mcp.server.fastmcp import FastMCP

        mcp = FastMCP(name="test")
        register_bng_resources(mcp, settings, AsyncMock(), AsyncMock(), mock_prom_op)

        if uri == "bng://alerts/configured":
            result = await mcp._resource_manager._resources[uri].fn()
        else:
            tpl = mcp._resource_manager._templates["bng://alerts/configured/{namespace}"]
            result = await tpl.fn("nok-bng", mock_ctx)

        data = json.loads(result)
        assert len(data) == 2
        mock_prom_op.get_prometheus_operator_version.assert_not_awaited()


# ---------------------------------------------------------------------------
# bng://metrics/available resource tests
# ---------------------------------------------------------------------------


class TestBngMetricsAvailableResource:
    """Tests for the `bng://metrics/available` static resource."""

    async def test_classifies_metric_names(
        self, raw_metric_names_response: dict
    ) -> None:
        mock_prom = AsyncMock()
        mock_prom.label_values = AsyncMock(
            return_value=sorted(raw_metric_names_response["data"])
        )
        settings = Settings(k8s_namespace=TEST_NAMESPACE)

        from mcp.server.fastmcp import FastMCP

        mcp = FastMCP(name="test")
        register_bng_resources(mcp, settings, AsyncMock(), mock_prom, AsyncMock())

        resource = mcp._resource_manager._resources["bng://metrics/available"]
        result = await resource.fn()

        mock_prom.label_values.assert_awaited_once_with("__name__")
        data = json.loads(result)
        assert "state_system_cpu_summary_usage_cpu_usage" in data["device_metrics"]
        assert "ALERTS" in data["rule_generated_metrics"]
        assert "up" in data["scrape_meta_metrics"]
        assert data["total_count"] == len(raw_metric_names_response["data"])

    async def test_raises_resource_error_on_prometheus_failure(self) -> None:
        mock_prom = AsyncMock()
        mock_prom.label_values = AsyncMock(
            side_effect=PrometheusClientError("connection refused")
        )
        settings = Settings(k8s_namespace=TEST_NAMESPACE)

        from mcp.server.fastmcp import FastMCP

        mcp = FastMCP(name="test")
        register_bng_resources(mcp, settings, AsyncMock(), mock_prom, AsyncMock())

        resource = mcp._resource_manager._resources["bng://metrics/available"]
        with pytest.raises(ResourceError) as exc_info:
            await resource.fn()

        data = json.loads(str(exc_info.value))
        assert data["error"] == "prometheus_error"
