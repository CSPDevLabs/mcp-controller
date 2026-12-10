"""Tests for BNG MCP tools.

Glossary
- Namespace: a named folder inside Kubernetes. Every object lives in one namespace.
- Labels: short `key: value` tags on an object, for example `role: alert-rules`.
- Header (`metadata`): the part of an object with its name, namespace and labels.
- Fields that only Kubernetes may set: `uid`, `resourceVersion`, `creationTimestamp`,
  `managedFields`. Kubernetes fills these in itself; we must not send them.
- Rule definition (CRD): tells Kubernetes what an alert rule may contain.
- Version label (annotation): the tag `operator.prometheus.io/version` on the rule definition.
- Operator version: three numbers, for example `0.89.0`. Only the first two are checked.
- Prometheus object: the Kubernetes object for one Prometheus server.
- Rule-picking labels (`ruleSelector`): the labels a Prometheus object asks for in a rule.
- Flux: a program that keeps some objects equal to a copy in Git. It undoes our changes to them.
  These objects carry a label that starts with `kustomize.toolkit.fluxcd.io/`.
- Alert rule (`PrometheusRule`): a Kubernetes object with groups of rules for Prometheus.
- Rule group: a named list of rules inside an alert rule, for example `system-usage`.
- Single rule: one condition in a group: `alert`, `expr`, `for`, `labels`, `annotations`.
- Recording rule: a rule with `record` instead of `alert`. Our tool does not accept it.
- Manifest: the text of an object, written in YAML.
- Example rule: `system-resource-alerts` in `nok-bng`, label `role: alert-rules`,
  one group `system-usage` with one rule `HighCpuUsage`.
- Kubernetes client (`KubernetesClient`): our general code that talks to Kubernetes.
- Operator client (`PrometheusOperatorClient`): our code for alert rules and Prometheus objects.
- Tool: an action the AI can call. Here: `create_prometheus_alert_rule` and
  `delete_prometheus_alert_rule`.
- Tool hints (`ToolAnnotations`): tags on a tool that tell the AI app how careful to be, for
  example `destructiveHint` ("this tool can remove data").
- Flux example rule: `network-baseline-alerts` in `nok-bng`, managed by Flux.
- Settings: the controller's configuration. The default namespace is used when a rule has none.
- Writing switched on (`alerts_write_enabled`): the tool may write rules. It is off by default.
- Trial run (dry-run): Kubernetes checks the rule but does not save it.
- Real write: the step after the trial run. It creates the rule (or deletes and creates it).
- Error code: the short error name the AI receives, for example `write_disabled`.
- Message channel to the AI (`ctx`): the way our code sends info and error messages to the AI.
- Fake (mock): a stand-in for a real part. It gives answers we choose and remembers its calls.
"""

from unittest.mock import AsyncMock

import pytest
import yaml

from mcp_controller.bng.tools import register_bng_tools
from mcp_controller.config import Settings
from mcp_controller.core.k8s_types import NetworkDeviceTarget, NetworkHostTarget
from mcp_controller.core.kubernetes_client import (
    KubernetesBadRequestError,
    KubernetesClient,
    KubernetesClientError,
    KubernetesNotFoundError,
    KubernetesPermissionError,
)
from mcp_controller.core.prometheus_operator_client import (
    PROMETHEUS,
    PROMETHEUS_RULE,
    PrometheusOperatorClient,
)
from mcp_controller.core.types import ErrorResponse

TEST_NAMESPACE = "test-ns"

_CANONICAL_MANIFEST = """\
apiVersion: monitoring.coreos.com/v1
kind: PrometheusRule
metadata:
  name: system-resource-alerts
  namespace: nok-bng
  labels:
    role: alert-rules
spec:
  groups:
  - name: system-usage
    rules:
    - alert: HighCpuUsage
      expr: state_system_cpu_summary_usage_cpu_usage > 12
      for: 1m
      labels:
        severity: warning
      annotations:
        summary: "High CPU usage on {{ $labels.source }}"
        description: "CPU usage is at {{ $value }}% (threshold 12%)"
"""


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


# ---------------------------------------------------------------------------
# Tool handler tests
# ---------------------------------------------------------------------------


class TestBngTargetsByLabelTool:
    """Tests for the `bng_targets_by_label` tool."""

    async def test_passes_label_selector_to_client(
        self,
        mock_ctx: AsyncMock,
        device_targets: list[NetworkDeviceTarget],
        host_targets: list[NetworkHostTarget],
    ) -> None:
        mock_k8s = _make_mock_k8s(device_targets, host_targets)
        settings = Settings(k8s_namespace=TEST_NAMESPACE)

        from mcp.server.fastmcp import FastMCP

        mcp = FastMCP(name="test")
        register_bng_tools(mcp, settings, mock_k8s, AsyncMock(), AsyncMock())

        tool = mcp._tool_manager._tools["bng_targets_by_label"]
        result = await tool.fn(label_selector="role=bng", ctx=mock_ctx)

        mock_k8s.list_network_device_targets.assert_awaited_once_with(
            label_selector="role=bng"
        )
        mock_k8s.list_network_host_targets.assert_awaited_once_with(
            label_selector="role=bng"
        )
        assert isinstance(result, list)
        assert len(result) == 3

    async def test_raises_error_on_bad_request(
        self,
        mock_ctx: AsyncMock,
    ) -> None:
        mock_k8s = AsyncMock()
        mock_k8s.list_network_device_targets = AsyncMock(
            side_effect=KubernetesBadRequestError("invalid label selector: Bad Request")
        )
        settings = Settings(k8s_namespace=TEST_NAMESPACE)

        from mcp.server.fastmcp import FastMCP

        mcp = FastMCP(name="test")
        register_bng_tools(mcp, settings, mock_k8s, AsyncMock(), AsyncMock())

        tool = mcp._tool_manager._tools["bng_targets_by_label"]
        with pytest.raises(ErrorResponse) as exc_info:
            await tool.fn(label_selector="=bad", ctx=mock_ctx)

        assert exc_info.value.error == "bad_request"
        mock_ctx.error.assert_awaited_once()

    async def test_raises_error_on_k8s_failure(
        self,
        mock_ctx: AsyncMock,
    ) -> None:
        mock_k8s = AsyncMock()
        mock_k8s.list_network_device_targets = AsyncMock(
            side_effect=KubernetesClientError("connection refused")
        )
        settings = Settings(k8s_namespace=TEST_NAMESPACE)

        from mcp.server.fastmcp import FastMCP

        mcp = FastMCP(name="test")
        register_bng_tools(mcp, settings, mock_k8s, AsyncMock(), AsyncMock())

        tool = mcp._tool_manager._tools["bng_targets_by_label"]
        with pytest.raises(ErrorResponse) as exc_info:
            await tool.fn(label_selector="role=bng", ctx=mock_ctx)

        assert exc_info.value.error == "api_error"


# ---------------------------------------------------------------------------
# create_prometheus_alert_rule tool tests
# ---------------------------------------------------------------------------


def _make_mock_k8s_for_alert_tool(
    *,
    prometheuses: list[dict] | None = None,
    existing_rule: dict | None = None,
    operator_version: str | None = "0.89.0",
) -> AsyncMock:
    """Build a mock `KubernetesClient` for `create_prometheus_alert_rule` tests.

    The tool is wired to a real `PrometheusOperatorClient` around this mock, so
    the operator-client code (version read, dry-run, apply with its Flux check,
    `Prometheus` parsing) runs as well.

    Args:
        prometheuses:     Raw `Prometheus` items returned by `list_custom_objects`.
        existing_rule:    Raw object returned by `get_custom_object`; `None`
                          means the rule does not exist yet.
        operator_version: `operator.prometheus.io/version` on the CRD, or
                          `None` to omit the annotation.
    """
    mock = AsyncMock(spec=KubernetesClient)
    annotations = (
        {"operator.prometheus.io/version": operator_version} if operator_version else {}
    )
    mock.read_custom_resource_definition.return_value = {"metadata": {"annotations": annotations}}
    mock.dry_run_create_custom_object.return_value = None
    if existing_rule is None:
        mock.get_custom_object.side_effect = KubernetesNotFoundError("not found")
    else:
        mock.get_custom_object.return_value = existing_rule
    mock.create_custom_object.return_value = {}
    mock.list_custom_objects.return_value = prometheuses or []
    return mock


def _register_alert_tool(
    mock_k8s: AsyncMock, settings: Settings, tool_name: str = "create_prometheus_alert_rule"
):
    """Register BNG tools around `mock_k8s` and return one alert-rule tool.

    Args:
        mock_k8s:  Fake `KubernetesClient`, wrapped in a real `PrometheusOperatorClient`.
        settings:  Settings passed to `register_bng_tools`.
        tool_name: Registered tool to return.
    """
    from mcp.server.fastmcp import FastMCP

    mcp = FastMCP(name="test")
    register_bng_tools(mcp, settings, mock_k8s, AsyncMock(), PrometheusOperatorClient(mock_k8s))
    return mcp._tool_manager._tools[tool_name]


class TestCreatePrometheusAlertRuleTool:
    """Tests for the `create_prometheus_alert_rule` tool."""

    async def test_write_disabled_by_default(self, mock_ctx: AsyncMock) -> None:
        """With writing switched off, the tool refuses to write.

        Before:
            Writing switched off.
        What to check:
            The example rule.
        Expected result:
            Error code `write_disabled`; no trial run.

        Args:
            mock_ctx: Fake message channel to the AI (`ctx`).
        """
        settings = Settings(k8s_namespace=TEST_NAMESPACE, alerts_write_enabled=False)
        mock_k8s = _make_mock_k8s_for_alert_tool()
        tool = _register_alert_tool(mock_k8s, settings)

        with pytest.raises(ErrorResponse) as exc_info:
            await tool.fn(manifest=_CANONICAL_MANIFEST, ctx=mock_ctx)

        assert exc_info.value.error == "write_disabled"
        mock_k8s.dry_run_create_custom_object.assert_not_awaited()

    async def test_invalid_yaml_manifest(self, mock_ctx: AsyncMock) -> None:
        """A manifest that is not valid YAML is refused.

        Before:
            The common fake (writing switched on).
        What to check:
            The text `not: valid: yaml: [`.
        Expected result:
            Error code `invalid_manifest`.

        Args:
            mock_ctx: Fake message channel to the AI (`ctx`).
        """
        settings = Settings(k8s_namespace=TEST_NAMESPACE, alerts_write_enabled=True)
        mock_k8s = _make_mock_k8s_for_alert_tool()
        tool = _register_alert_tool(mock_k8s, settings)

        with pytest.raises(ErrorResponse) as exc_info:
            await tool.fn(manifest="not: valid: yaml: [", ctx=mock_ctx)

        assert exc_info.value.error == "invalid_manifest"

    async def test_rejects_wrong_kind(self, mock_ctx: AsyncMock) -> None:
        """A manifest of another object type is refused.

        Before:
            The common fake (writing switched on).
        What to check:
            A manifest of kind `ConfigMap` (another Kubernetes object type) named `x`.
        Expected result:
            `invalid_manifest`; the error text mentions `PrometheusRule`.

        Args:
            mock_ctx: Fake message channel to the AI (`ctx`).
        """
        settings = Settings(k8s_namespace=TEST_NAMESPACE, alerts_write_enabled=True)
        mock_k8s = _make_mock_k8s_for_alert_tool()
        tool = _register_alert_tool(mock_k8s, settings)

        manifest = "apiVersion: v1\nkind: ConfigMap\nmetadata:\n  name: x\n"
        with pytest.raises(ErrorResponse) as exc_info:
            await tool.fn(manifest=manifest, ctx=mock_ctx)

        assert exc_info.value.error == "invalid_manifest"
        assert "PrometheusRule" in exc_info.value.detail

    async def test_rejects_missing_api_version(self, mock_ctx: AsyncMock) -> None:
        """A manifest without `apiVersion` is refused.

        Before:
            The common fake (writing switched on).
        What to check:
            An alert rule named `x` without the `apiVersion` field (the field that says which object
            format is used).
        Expected result:
            `invalid_manifest`.

        Args:
            mock_ctx: Fake message channel to the AI (`ctx`).
        """
        settings = Settings(k8s_namespace=TEST_NAMESPACE, alerts_write_enabled=True)
        mock_k8s = _make_mock_k8s_for_alert_tool()
        tool = _register_alert_tool(mock_k8s, settings)

        manifest = "kind: PrometheusRule\nmetadata:\n  name: x\nspec:\n  groups: []\n"
        with pytest.raises(ErrorResponse) as exc_info:
            await tool.fn(manifest=manifest, ctx=mock_ctx)

        assert exc_info.value.error == "invalid_manifest"

    async def test_rejects_recording_rule(self, mock_ctx: AsyncMock) -> None:
        """A recording rule is refused before any trial run.

        Before:
            The common fake (writing switched on).
        What to check:
            Rule `recording-rules` in `nok-bng` with `record: job:up:avg` and condition `avg(up)`.
        Expected result:
            `recording_rule_rejected`; no trial run.

        Args:
            mock_ctx: Fake message channel to the AI (`ctx`).
        """
        settings = Settings(k8s_namespace=TEST_NAMESPACE, alerts_write_enabled=True)
        mock_k8s = _make_mock_k8s_for_alert_tool()
        tool = _register_alert_tool(mock_k8s, settings)

        manifest = """\
apiVersion: monitoring.coreos.com/v1
kind: PrometheusRule
metadata:
  name: recording-rules
  namespace: nok-bng
spec:
  groups:
  - name: g
    rules:
    - record: job:up:avg
      expr: avg(up)
"""
        with pytest.raises(ErrorResponse) as exc_info:
            await tool.fn(manifest=manifest, ctx=mock_ctx)

        assert exc_info.value.error == "recording_rule_rejected"
        mock_k8s.dry_run_create_custom_object.assert_not_awaited()

    async def test_happy_path_create(
        self, mock_ctx: AsyncMock, raw_prometheuses: list[dict]
    ) -> None:
        """A correct rule gets a trial run, is written, and Prometheus will use it.

        Before:
            Kubernetes returns the example Prometheus object.
        What to check:
            The example rule.
        Expected result:
            One trial run, then one create; the result has name `system-resource-alerts`, namespace
            `nok-bng`, labels `role: alert-rules`, groups `[system-usage]`, 1 rule, "Prometheus will
            use it", no warnings.

        Args:
            mock_ctx: Fake message channel to the AI (`ctx`).
            raw_prometheuses: The example Prometheus object, as raw data from Kubernetes.
        """
        settings = Settings(k8s_namespace=TEST_NAMESPACE, alerts_write_enabled=True)
        mock_k8s = _make_mock_k8s_for_alert_tool(prometheuses=raw_prometheuses)
        tool = _register_alert_tool(mock_k8s, settings)

        result = await tool.fn(manifest=_CANONICAL_MANIFEST, ctx=mock_ctx)

        mock_k8s.dry_run_create_custom_object.assert_awaited_once()
        mock_k8s.create_custom_object.assert_awaited_once()
        assert result.name == "system-resource-alerts"
        assert result.namespace == "nok-bng"
        assert result.labels == {"role": "alert-rules"}
        assert result.groups == ["system-usage"]
        assert result.rules_applied == 1
        assert result.matches_rule_selector is True
        assert result.warnings == []

    async def test_defaults_missing_namespace_to_settings(
        self, mock_ctx: AsyncMock
    ) -> None:
        """A rule without a namespace is written into the default namespace.

        Before:
            Default namespace `default-ns`.
        What to check:
            Rule `no-namespace-rule` without a namespace.
        Expected result:
            The result's namespace is `default-ns`.

        Args:
            mock_ctx: Fake message channel to the AI (`ctx`).
        """
        settings = Settings(k8s_namespace="default-ns", alerts_write_enabled=True)
        mock_k8s = _make_mock_k8s_for_alert_tool()
        tool = _register_alert_tool(mock_k8s, settings)

        manifest = """\
apiVersion: monitoring.coreos.com/v1
kind: PrometheusRule
metadata:
  name: no-namespace-rule
  labels:
    role: alert-rules
spec:
  groups:
  - name: g
    rules:
    - alert: A
      expr: up == 0
      for: 1m
"""
        result = await tool.fn(manifest=manifest, ctx=mock_ctx)

        assert result.namespace == "default-ns"

    async def test_flux_managed_conflict(self, mock_ctx: AsyncMock) -> None:
        """A rule managed by Flux is not replaced.

        Before:
            "get one object" returns an existing `system-resource-alerts` with a Flux label.
        What to check:
            The example rule.
        Expected result:
            `flux_managed_conflict`; an error message is sent to the AI.

        Args:
            mock_ctx: Fake message channel to the AI (`ctx`).
        """
        settings = Settings(k8s_namespace=TEST_NAMESPACE, alerts_write_enabled=True)
        mock_k8s = _make_mock_k8s_for_alert_tool(
            existing_rule={
                "metadata": {
                    "name": "system-resource-alerts",
                    "labels": {"kustomize.toolkit.fluxcd.io/name": "prometheus-rules"},
                }
            }
        )
        tool = _register_alert_tool(mock_k8s, settings)

        with pytest.raises(ErrorResponse) as exc_info:
            await tool.fn(manifest=_CANONICAL_MANIFEST, ctx=mock_ctx)

        assert exc_info.value.error == "flux_managed_conflict"
        mock_ctx.error.assert_awaited()

    async def test_dry_run_failure_raises_bad_request(self, mock_ctx: AsyncMock) -> None:
        """A failed trial run stops the tool; nothing is written.

        Before:
            The trial run fails with "unknown field 'spec.groups[0].bogus'".
        What to check:
            The example rule.
        Expected result:
            `bad_request`; "create" is not called.

        Args:
            mock_ctx: Fake message channel to the AI (`ctx`).
        """
        settings = Settings(k8s_namespace=TEST_NAMESPACE, alerts_write_enabled=True)
        mock_k8s = _make_mock_k8s_for_alert_tool()
        mock_k8s.dry_run_create_custom_object.side_effect = KubernetesBadRequestError(
            "unknown field 'spec.groups[0].bogus'"
        )
        tool = _register_alert_tool(mock_k8s, settings)

        with pytest.raises(ErrorResponse) as exc_info:
            await tool.fn(manifest=_CANONICAL_MANIFEST, ctx=mock_ctx)

        assert exc_info.value.error == "bad_request"
        mock_k8s.create_custom_object.assert_not_awaited()

    async def test_warns_when_no_prometheus_selects_the_rule(
        self, mock_ctx: AsyncMock
    ) -> None:
        """Without a Prometheus object, the result warns that the rule will not be used.

        Before:
            No Prometheus objects.
        What to check:
            The example rule.
        Expected result:
            The rule is written, but the result says Prometheus will not use it; exactly one warning
            containing `test-ns` and "will not be evaluated"; Prometheus objects were asked for once
            in `test-ns`.

        Args:
            mock_ctx: Fake message channel to the AI (`ctx`).
        """
        settings = Settings(k8s_namespace=TEST_NAMESPACE, alerts_write_enabled=True)
        # No Prometheus instances at all -> label mismatch warning.
        mock_k8s = _make_mock_k8s_for_alert_tool(prometheuses=[])
        tool = _register_alert_tool(mock_k8s, settings)

        result = await tool.fn(manifest=_CANONICAL_MANIFEST, ctx=mock_ctx)

        assert result.matches_rule_selector is False
        assert len(result.warnings) == 1
        assert TEST_NAMESPACE in result.warnings[0]
        assert "will not be evaluated" in result.warnings[0]
        mock_k8s.list_custom_objects.assert_awaited_once_with(PROMETHEUS, namespace=TEST_NAMESPACE)

    async def test_warns_when_labels_do_not_match_selector(
        self, mock_ctx: AsyncMock
    ) -> None:
        """Labels that the Prometheus object does not ask for give one warning.

        Before:
            One Prometheus object in `nok-bng` that picks `role: some-other-role`.
        What to check:
            The example rule.
        Expected result:
            The result says Prometheus will not use it; exactly one warning.

        Args:
            mock_ctx: Fake message channel to the AI (`ctx`).
        """
        settings = Settings(k8s_namespace=TEST_NAMESPACE, alerts_write_enabled=True)
        raw_prom = {
            "metadata": {"name": "p", "namespace": "nok-bng"},
            "spec": {"ruleSelector": {"matchLabels": {"role": "some-other-role"}}},
        }
        mock_k8s = _make_mock_k8s_for_alert_tool(prometheuses=[raw_prom])
        tool = _register_alert_tool(mock_k8s, settings)

        result = await tool.fn(manifest=_CANONICAL_MANIFEST, ctx=mock_ctx)

        assert result.matches_rule_selector is False
        assert len(result.warnings) == 1

    async def test_rule_typo_reaches_dry_run(self, mock_ctx: AsyncMock) -> None:
        """A misspelled field in a rule is sent to the trial run unchanged.

        Before:
            The common fake (writing switched on, version `0.89.0`, rule does not exist).
        What to check:
            The example rule with `annotation` instead of `annotations` in its single rule.
        Expected result:
            The data sent for the trial run still contains the misspelled `annotation` field.

        Args:
            mock_ctx: Fake message channel to the AI (`ctx`).
        """
        settings = Settings(k8s_namespace=TEST_NAMESPACE, alerts_write_enabled=True)
        mock_k8s = _make_mock_k8s_for_alert_tool()
        tool = _register_alert_tool(mock_k8s, settings)

        manifest = _CANONICAL_MANIFEST.replace("      annotations:\n", "      annotation:\n")
        await tool.fn(manifest=manifest, ctx=mock_ctx)

        _, body = mock_k8s.dry_run_create_custom_object.await_args.args
        sent_rule = body["spec"]["groups"][0]["rules"][0]
        assert "annotation" in sent_rule
        assert "annotations" not in sent_rule

    async def test_metadata_typo_reaches_dry_run(self, mock_ctx: AsyncMock) -> None:
        """A misspelled field in the header is sent to the trial run unchanged.

        Before:
            The common fake (writing switched on, version `0.89.0`, rule does not exist).
        What to check:
            The example rule with `label` instead of `labels` in its header.
        Expected result:
            The data sent for the trial run still contains the misspelled `label` field.

        Args:
            mock_ctx: Fake message channel to the AI (`ctx`).
        """
        settings = Settings(k8s_namespace=TEST_NAMESPACE, alerts_write_enabled=True)
        mock_k8s = _make_mock_k8s_for_alert_tool()
        tool = _register_alert_tool(mock_k8s, settings)

        manifest = _CANONICAL_MANIFEST.replace("\n  labels:\n", "\n  label:\n")
        await tool.fn(manifest=manifest, ctx=mock_ctx)

        _, body = mock_k8s.dry_run_create_custom_object.await_args.args
        assert "label" in body["metadata"]
        assert "labels" not in body["metadata"]

    async def test_valid_manifest_sent_as_written(self, mock_ctx: AsyncMock) -> None:
        """A correct rule is sent as written; only the default namespace is added.

        Before:
            The common fake (writing switched on, version `0.89.0`, rule does not exist).
        What to check:
            A correct rule without a namespace.
        Expected result:
            The data sent for the trial run equals the input with only `namespace: test-ns` added;
            the real write receives the same data; the field is still named `for` (not `for_`).

        Args:
            mock_ctx: Fake message channel to the AI (`ctx`).
        """
        settings = Settings(k8s_namespace=TEST_NAMESPACE, alerts_write_enabled=True)
        mock_k8s = _make_mock_k8s_for_alert_tool()
        tool = _register_alert_tool(mock_k8s, settings)

        manifest = _CANONICAL_MANIFEST.replace("  namespace: nok-bng\n", "")
        await tool.fn(manifest=manifest, ctx=mock_ctx)

        expected = yaml.safe_load(manifest)
        expected["metadata"]["namespace"] = TEST_NAMESPACE
        dry_run = mock_k8s.dry_run_create_custom_object.await_args
        assert dry_run.args == (PROMETHEUS_RULE, expected)
        assert dry_run.kwargs == {"namespace": TEST_NAMESPACE}
        create = mock_k8s.create_custom_object.await_args
        assert create.args == (PROMETHEUS_RULE, expected)
        assert create.kwargs == {"namespace": TEST_NAMESPACE}
        sent_rule = dry_run.args[1]["spec"]["groups"][0]["rules"][0]
        assert "for" in sent_rule
        assert "for_" not in sent_rule

    async def test_strips_server_managed_metadata(self, mock_ctx: AsyncMock) -> None:
        """Fields that only Kubernetes may set are removed before sending.

        Before:
            The common fake (writing switched on, version `0.89.0`, rule does not exist).
        What to check:
            The example rule with `uid`, `resourceVersion`, `creationTimestamp` and `managedFields`
            added to its header.
        Expected result:
            These four fields are not in the data sent; the name, namespace and labels are still
            there.

        Args:
            mock_ctx: Fake message channel to the AI (`ctx`).
        """
        settings = Settings(k8s_namespace=TEST_NAMESPACE, alerts_write_enabled=True)
        mock_k8s = _make_mock_k8s_for_alert_tool()
        tool = _register_alert_tool(mock_k8s, settings)

        manifest = _CANONICAL_MANIFEST.replace(
            "  namespace: nok-bng\n",
            "  namespace: nok-bng\n"
            "  uid: 0b7c3f9e-1111-2222-3333-444455556666\n"
            '  resourceVersion: "12345"\n'
            '  creationTimestamp: "2026-01-01T00:00:00Z"\n'
            "  managedFields:\n"
            "  - manager: kubectl\n"
            "    operation: Update\n",
        )
        await tool.fn(manifest=manifest, ctx=mock_ctx)

        server_managed = ("uid", "resourceVersion", "creationTimestamp", "managedFields")
        for call in (
            mock_k8s.dry_run_create_custom_object.await_args,
            mock_k8s.create_custom_object.await_args,
        ):
            metadata = call.args[1]["metadata"]
            for key in server_managed:
                assert key not in metadata
            assert metadata["name"] == "system-resource-alerts"
            assert metadata["namespace"] == "nok-bng"
            assert metadata["labels"] == {"role": "alert-rules"}

    async def test_create_tool_rejects_unsupported_operator(self, mock_ctx: AsyncMock) -> None:
        """The tool refuses to write when the operator version is not supported.

        Before:
            Writing switched on; operator version `0.88.0`.
        What to check:
            The example rule.
        Expected result:
            `unsupported_operator_version`; no trial run and no real write.

        Args:
            mock_ctx: Fake message channel to the AI (`ctx`).
        """
        settings = Settings(k8s_namespace=TEST_NAMESPACE, alerts_write_enabled=True)
        mock_k8s = _make_mock_k8s_for_alert_tool(operator_version="0.88.0")
        tool = _register_alert_tool(mock_k8s, settings)

        with pytest.raises(ErrorResponse) as exc_info:
            await tool.fn(manifest=_CANONICAL_MANIFEST, ctx=mock_ctx)

        assert exc_info.value.error == "unsupported_operator_version"
        mock_k8s.dry_run_create_custom_object.assert_not_awaited()
        mock_k8s.create_custom_object.assert_not_awaited()

    async def test_create_tool_checks_write_flag_before_version(
        self, mock_ctx: AsyncMock
    ) -> None:
        """The "writing switched on" setting is checked before the operator version.

        Before:
            Writing switched off.
        What to check:
            The example rule.
        Expected result:
            `write_disabled`; the operator version is never asked for (the rule definition is never
            read).

        Args:
            mock_ctx: Fake message channel to the AI (`ctx`).
        """
        settings = Settings(k8s_namespace=TEST_NAMESPACE, alerts_write_enabled=False)
        mock_k8s = _make_mock_k8s_for_alert_tool()
        tool = _register_alert_tool(mock_k8s, settings)

        with pytest.raises(ErrorResponse) as exc_info:
            await tool.fn(manifest=_CANONICAL_MANIFEST, ctx=mock_ctx)

        assert exc_info.value.error == "write_disabled"
        mock_k8s.read_custom_resource_definition.assert_not_awaited()


# ---------------------------------------------------------------------------
# delete_prometheus_alert_rule tool tests
# ---------------------------------------------------------------------------


def _register_delete_tool(mock_k8s: AsyncMock, settings: Settings):
    """Register BNG tools around `mock_k8s`, return the `delete_prometheus_alert_rule` tool."""
    return _register_alert_tool(mock_k8s, settings, "delete_prometheus_alert_rule")


class TestDeletePrometheusAlertRuleTool:
    """Tests for the `delete_prometheus_alert_rule` tool."""

    async def test_deletes_rule(
        self, mock_ctx: AsyncMock, raw_prometheus_rules: list[dict]
    ) -> None:
        """An alert rule not managed by Flux is deleted, and the result describes it.

        Before:
            The common fake (writing switched on, version `0.89.0`); "get one object" returns the
            example rule `system-resource-alerts`.
        What to check:
            `name="system-resource-alerts"`, `namespace="nok-bng"`.
        Expected result:
            "delete" is called once with the alert-rule type, `system-resource-alerts` and
            `nok-bng`; the result has name `system-resource-alerts`, namespace `nok-bng`, labels
            `role: alert-rules`, groups `[system-usage]` and 2 rules deleted.

        Args:
            mock_ctx: Fake message channel to the AI (`ctx`).
            raw_prometheus_rules: The two example rules, as raw data from Kubernetes.
        """
        settings = Settings(k8s_namespace=TEST_NAMESPACE, alerts_write_enabled=True)
        mock_k8s = _make_mock_k8s_for_alert_tool(existing_rule=raw_prometheus_rules[0])
        tool = _register_delete_tool(mock_k8s, settings)

        result = await tool.fn(name="system-resource-alerts", namespace="nok-bng", ctx=mock_ctx)

        mock_k8s.delete_custom_object.assert_awaited_once_with(
            PROMETHEUS_RULE, "system-resource-alerts", namespace="nok-bng"
        )
        assert result.name == "system-resource-alerts"
        assert result.namespace == "nok-bng"
        assert result.labels == {"role": "alert-rules"}
        assert result.groups == ["system-usage"]
        assert result.rules_deleted == 2

    async def test_defaults_namespace_to_settings(
        self, mock_ctx: AsyncMock, raw_prometheus_rules: list[dict]
    ) -> None:
        """Without a namespace, the tool works in the default namespace.

        Before:
            The common fake (writing switched on, version `0.89.0`, default namespace `test-ns`);
            "get one object" returns the example rule `system-resource-alerts`.
        What to check:
            Only `name="system-resource-alerts"`.
        Expected result:
            Every "get one object" call and the "delete" call use namespace `test-ns`; the result
            namespace is `test-ns`.

        Args:
            mock_ctx: Fake message channel to the AI (`ctx`).
            raw_prometheus_rules: The two example rules, as raw data from Kubernetes.
        """
        settings = Settings(k8s_namespace=TEST_NAMESPACE, alerts_write_enabled=True)
        mock_k8s = _make_mock_k8s_for_alert_tool(existing_rule=raw_prometheus_rules[0])
        tool = _register_delete_tool(mock_k8s, settings)

        result = await tool.fn(name="system-resource-alerts", ctx=mock_ctx)

        for call in mock_k8s.get_custom_object.await_args_list:
            assert call.kwargs == {"namespace": TEST_NAMESPACE}
        mock_k8s.delete_custom_object.assert_awaited_once_with(
            PROMETHEUS_RULE, "system-resource-alerts", namespace=TEST_NAMESPACE
        )
        assert result.namespace == TEST_NAMESPACE

    async def test_write_disabled(
        self, mock_ctx: AsyncMock, raw_prometheus_rules: list[dict]
    ) -> None:
        """With writing switched off, the tool refuses before touching Kubernetes.

        Before:
            Writing switched off; "get one object" would return `system-resource-alerts`.
        What to check:
            Delete `system-resource-alerts`.
        Expected result:
            `write_disabled`; the rule definition is never read, and "get one object" and
            "delete" are never called.

        Args:
            mock_ctx: Fake message channel to the AI (`ctx`).
            raw_prometheus_rules: The two example rules, as raw data from Kubernetes.
        """
        settings = Settings(k8s_namespace=TEST_NAMESPACE, alerts_write_enabled=False)
        mock_k8s = _make_mock_k8s_for_alert_tool(existing_rule=raw_prometheus_rules[0])
        tool = _register_delete_tool(mock_k8s, settings)

        with pytest.raises(ErrorResponse) as exc_info:
            await tool.fn(name="system-resource-alerts", ctx=mock_ctx)

        assert exc_info.value.error == "write_disabled"
        mock_k8s.read_custom_resource_definition.assert_not_awaited()
        mock_k8s.get_custom_object.assert_not_awaited()
        mock_k8s.delete_custom_object.assert_not_awaited()

    async def test_rejects_unsupported_operator(
        self, mock_ctx: AsyncMock, raw_prometheus_rules: list[dict]
    ) -> None:
        """The tool refuses to delete when the operator version is not supported.

        Before:
            Writing switched on; operator version `0.95.0`; "get one object" would return
            `system-resource-alerts`.
        What to check:
            Delete `system-resource-alerts`.
        Expected result:
            `unsupported_operator_version`; "get one object" and "delete" are not called.

        Args:
            mock_ctx: Fake message channel to the AI (`ctx`).
            raw_prometheus_rules: The two example rules, as raw data from Kubernetes.
        """
        settings = Settings(k8s_namespace=TEST_NAMESPACE, alerts_write_enabled=True)
        mock_k8s = _make_mock_k8s_for_alert_tool(
            existing_rule=raw_prometheus_rules[0], operator_version="0.95.0"
        )
        tool = _register_delete_tool(mock_k8s, settings)

        with pytest.raises(ErrorResponse) as exc_info:
            await tool.fn(name="system-resource-alerts", ctx=mock_ctx)

        assert exc_info.value.error == "unsupported_operator_version"
        mock_k8s.get_custom_object.assert_not_awaited()
        mock_k8s.delete_custom_object.assert_not_awaited()

    async def test_rejects_empty_name(self, mock_ctx: AsyncMock) -> None:
        """An empty name is refused before any rule is read.

        Before:
            The common fake (writing switched on, version `0.89.0`).
        What to check:
            `name=""`.
        Expected result:
            `invalid_name`; "get one object" and "delete" are not called.

        Args:
            mock_ctx: Fake message channel to the AI (`ctx`).
        """
        settings = Settings(k8s_namespace=TEST_NAMESPACE, alerts_write_enabled=True)
        mock_k8s = _make_mock_k8s_for_alert_tool()
        tool = _register_delete_tool(mock_k8s, settings)

        with pytest.raises(ErrorResponse) as exc_info:
            await tool.fn(name="", ctx=mock_ctx)

        assert exc_info.value.error == "invalid_name"
        mock_k8s.get_custom_object.assert_not_awaited()
        mock_k8s.delete_custom_object.assert_not_awaited()

    async def test_missing_rule_returns_not_found(self, mock_ctx: AsyncMock) -> None:
        """A rule that does not exist gives `not_found`.

        Before:
            The common fake (writing switched on, version `0.89.0`); no existing rule ("get one
            object" answers "not found").
        What to check:
            Delete `ghost-rule`.
        Expected result:
            `not_found`; "delete" is not called.

        Args:
            mock_ctx: Fake message channel to the AI (`ctx`).
        """
        settings = Settings(k8s_namespace=TEST_NAMESPACE, alerts_write_enabled=True)
        mock_k8s = _make_mock_k8s_for_alert_tool()
        tool = _register_delete_tool(mock_k8s, settings)

        with pytest.raises(ErrorResponse) as exc_info:
            await tool.fn(name="ghost-rule", ctx=mock_ctx)

        assert exc_info.value.error == "not_found"
        mock_k8s.delete_custom_object.assert_not_awaited()

    async def test_refuses_recording_rules(self, mock_ctx: AsyncMock) -> None:
        """An object that holds a recording rule is not deleted.

        Before:
            The common fake (writing switched on, version `0.89.0`); "get one object" returns rule
            `recording-rules` in `nok-bng` with one rule `record: job:up:avg`, condition
            `avg(up)`.
        What to check:
            Delete `recording-rules` in `nok-bng`.
        Expected result:
            `recording_rule_rejected`; "delete" is not called.

        Args:
            mock_ctx: Fake message channel to the AI (`ctx`).
        """
        settings = Settings(k8s_namespace=TEST_NAMESPACE, alerts_write_enabled=True)
        mock_k8s = _make_mock_k8s_for_alert_tool(
            existing_rule={
                "metadata": {"name": "recording-rules", "namespace": "nok-bng"},
                "spec": {
                    "groups": [
                        {"name": "g", "rules": [{"record": "job:up:avg", "expr": "avg(up)"}]}
                    ]
                },
            }
        )
        tool = _register_delete_tool(mock_k8s, settings)

        with pytest.raises(ErrorResponse) as exc_info:
            await tool.fn(name="recording-rules", namespace="nok-bng", ctx=mock_ctx)

        assert exc_info.value.error == "recording_rule_rejected"
        mock_k8s.delete_custom_object.assert_not_awaited()

    async def test_refuses_flux_managed_rule(
        self, mock_ctx: AsyncMock, raw_prometheus_rules: list[dict]
    ) -> None:
        """A rule managed by Flux is not deleted.

        Before:
            The common fake (writing switched on, version `0.89.0`); "get one object" returns the
            Flux example rule `network-baseline-alerts`.
        What to check:
            Delete `network-baseline-alerts` in `nok-bng`.
        Expected result:
            `flux_managed_conflict`; an error message is sent to the AI; "delete" is not called.

        Args:
            mock_ctx: Fake message channel to the AI (`ctx`).
            raw_prometheus_rules: The two example rules, as raw data from Kubernetes.
        """
        settings = Settings(k8s_namespace=TEST_NAMESPACE, alerts_write_enabled=True)
        mock_k8s = _make_mock_k8s_for_alert_tool(existing_rule=raw_prometheus_rules[1])
        tool = _register_delete_tool(mock_k8s, settings)

        with pytest.raises(ErrorResponse) as exc_info:
            await tool.fn(name="network-baseline-alerts", namespace="nok-bng", ctx=mock_ctx)

        assert exc_info.value.error == "flux_managed_conflict"
        mock_ctx.error.assert_awaited()
        mock_k8s.delete_custom_object.assert_not_awaited()

    async def test_permission_denied_on_delete(
        self, mock_ctx: AsyncMock, raw_prometheus_rules: list[dict]
    ) -> None:
        """A "permission denied" answer from Kubernetes reaches the AI as `permission_denied`.

        Before:
            The common fake (writing switched on, version `0.89.0`); "get one object" returns
            `system-resource-alerts`; "delete" fails with a permission error.
        What to check:
            Delete `system-resource-alerts` in `nok-bng`.
        Expected result:
            `permission_denied`.

        Args:
            mock_ctx: Fake message channel to the AI (`ctx`).
            raw_prometheus_rules: The two example rules, as raw data from Kubernetes.
        """
        settings = Settings(k8s_namespace=TEST_NAMESPACE, alerts_write_enabled=True)
        mock_k8s = _make_mock_k8s_for_alert_tool(existing_rule=raw_prometheus_rules[0])
        mock_k8s.delete_custom_object.side_effect = KubernetesPermissionError("forbidden")
        tool = _register_delete_tool(mock_k8s, settings)

        with pytest.raises(ErrorResponse) as exc_info:
            await tool.fn(name="system-resource-alerts", namespace="nok-bng", ctx=mock_ctx)

        assert exc_info.value.error == "permission_denied"


class TestDeletePrometheusAlertRuleRegistration:
    """Tests for how `delete_prometheus_alert_rule` is registered."""

    def test_delete_tool_is_marked_destructive(self) -> None:
        """The delete tool tells the AI app that it removes data and is not repeatable.

        Before:
            The BNG tools are registered around the common fake.
        What to check:
            Read the tool hints of `delete_prometheus_alert_rule`.
        Expected result:
            `destructiveHint` is true, `readOnlyHint` is false and `idempotentHint` is false.
        """
        settings = Settings(k8s_namespace=TEST_NAMESPACE)
        tool = _register_delete_tool(_make_mock_k8s_for_alert_tool(), settings)

        assert tool.annotations is not None
        assert tool.annotations.destructiveHint is True
        assert tool.annotations.readOnlyHint is False
        assert tool.annotations.idempotentHint is False
