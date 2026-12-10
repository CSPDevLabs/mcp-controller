"""Tests for BNG MCP prompts (`bng-add-alert-rule`, `bng-get-alert-rules`).

Glossary
- Namespace: a named folder inside Kubernetes. Every object lives in one namespace.
- Labels: short `key: value` tags on an object, for example `role: alert-rules`.
- Rule definition (CRD): tells Kubernetes what an alert rule may contain.
  Full name: `prometheusrules.monitoring.coreos.com`.
- Field layout (schema): the part of the rule definition that lists all allowed fields.
- Version label (annotation): the tag `operator.prometheus.io/version` on the rule definition.
- Operator: the Prometheus Operator, a program in Kubernetes that passes alert rules to Prometheus.
- Operator version: three numbers, for example `0.92.1`. Only the first two (`0.92`) are checked.
- Prometheus object: the Kubernetes object for one Prometheus server.
- Rule-picking labels (`ruleSelector`): the labels a Prometheus object asks for in a rule.
- Example rule: `system-resource-alerts` in `nok-bng`, label `role: alert-rules`.
- Operator client (`PrometheusOperatorClient`): our code for alert rules and Prometheus objects.
- Version check: our function `require_supported_operator_version`. It allows only `0.89`-`0.94`.
- Prompt: a ready-made text with instructions for the AI. "Add alert rule" is
  `bng-add-alert-rule`; "Review alert rules" is `bng-get-alert-rules`.
- Resource (list of rules): data the AI can read, for example `bng://alerts/configured`.
- Settings: the controller's configuration. The default namespace here is `test-ns`.
- Error code: the short error name the AI receives, for example `kubernetes_unreachable`.
- Message channel to the AI (`ctx`): the way our code sends info and error messages to the AI.
- Fake (mock): a stand-in for a real part. It gives answers we choose and remembers its calls.
- Saved test data (fixture): example data loaded from files, for example the field layout.
"""

from unittest.mock import AsyncMock

import pytest

from mcp_controller.bng.prompts import (
    _extract_doc_links,
    _for_guidance,
    _format_prometheus_selector,
    register_bng_prompts,
)
from mcp_controller.config import Settings
from mcp_controller.core.kubernetes_client import KubernetesClientError
from mcp_controller.core.prometheus_operator_types import Prometheus
from mcp_controller.core.types import ErrorResponse

TEST_NAMESPACE = "test-ns"


def _make_mock_prom_op(
    *,
    crd_schema: dict | None = None,
    prometheuses: list[Prometheus] | None = None,
    operator_version: str | None = "0.89.0",
) -> AsyncMock:
    """Build a mock `PrometheusOperatorClient` for prompt tests."""
    mock = AsyncMock()
    mock.get_prometheus_rule_crd_schema = AsyncMock(return_value=crd_schema or {})
    mock.list_prometheuses = AsyncMock(return_value=prometheuses or [])
    mock.get_prometheus_operator_version = AsyncMock(return_value=operator_version)
    return mock


def _register_prompts(mock_prom_op: AsyncMock, settings: Settings):
    """Register BNG prompts around `mock_prom_op`, return the registered prompts."""
    from mcp.server.fastmcp import FastMCP

    mcp = FastMCP(name="test")
    register_bng_prompts(mcp, settings, AsyncMock(), mock_prom_op)
    return mcp._prompt_manager._prompts


# ---------------------------------------------------------------------------
# Helper unit tests
# ---------------------------------------------------------------------------


class TestExtractDocLinks:
    """Unit tests for `_extract_doc_links`."""

    def test_finds_urls_in_nested_descriptions(self) -> None:
        schema = {
            "description": "See https://prometheus.io/docs/prometheus/latest/querying/basics/",
            "properties": {
                "groups": {
                    "description": "https://github.com/prometheus-operator/prometheus-operator"
                }
            },
        }
        links = _extract_doc_links(schema)
        assert "https://prometheus.io/docs/prometheus/latest/querying/basics/" in links
        assert "https://github.com/prometheus-operator/prometheus-operator" in links

    def test_returns_empty_list_when_no_urls(self) -> None:
        assert _extract_doc_links({"description": "no links here"}) == []

    def test_deduplicates_and_sorts(self) -> None:
        schema = [
            {"description": "http://b.example.com"},
            {"description": "http://a.example.com"},
            {"description": "http://a.example.com"},
        ]
        assert _extract_doc_links(schema) == ["http://a.example.com", "http://b.example.com"]


class TestFormatPrometheusSelector:
    """Unit tests for `_format_prometheus_selector`."""

    def test_no_instance(self) -> None:
        text = _format_prometheus_selector(None)
        assert "No `Prometheus` instance found" in text

    def test_instance_with_no_rule_selector(self) -> None:
        prom = Prometheus.model_validate(
            {"metadata": {"name": "p", "namespace": "ns"}, "spec": {}}
        )
        text = _format_prometheus_selector(prom)
        assert "no `ruleSelector` set" in text
        assert "selects **no**" in text

    def test_instance_with_rule_selector_own_namespace_only(
        self, prometheuses: list[Prometheus]
    ) -> None:
        text = _format_prometheus_selector(prometheuses[0])
        assert "role=alert-rules" in text
        assert "restricted to its own namespace" in text
        assert "evaluationInterval=30s" in text
        assert "scrapeInterval=15s" in text


class TestForGuidance:
    """Unit tests for `_for_guidance`."""

    def test_no_instance(self) -> None:
        text = _for_guidance(None)
        assert "unknown" in text

    def test_reports_observed_interval(self, prometheuses: list[Prometheus]) -> None:
        text = _for_guidance(prometheuses[0])
        assert "30s" in text


# ---------------------------------------------------------------------------
# bng-add-alert-rule prompt tests
# ---------------------------------------------------------------------------


class TestBngAddAlertRulePrompt:
    """Tests for the `bng-add-alert-rule` prompt."""

    async def test_renders_schema_and_selector_facts(
        self,
        mock_ctx: AsyncMock,
        prometheus_rule_crd_schema: dict,
        prometheuses: list[Prometheus],
    ) -> None:
        """The "Add alert rule" prompt contains the goal and the facts from the cluster.

        Before:
            The fake returns the official field layout, the example Prometheus object and version
            `0.89.0`.
        What to check:
            The goal "alert on high memory".
        Expected result:
            One message containing the goal, `` `test-ns` ``, `role=alert-rules`, the example rule
            name `system-resource-alerts`, a documentation link (`prometheus.io/docs` or
            `github.com`) and `create_prometheus_alert_rule`; Prometheus objects were asked for in
            `test-ns`.

        Args:
            mock_ctx: Fake message channel to the AI (`ctx`).
            prometheus_rule_crd_schema: Saved official 0.89.0 field layout (the `spec` part).
            prometheuses: The example Prometheus object, as a model.
        """
        mock_prom_op = _make_mock_prom_op(
            crd_schema=prometheus_rule_crd_schema, prometheuses=prometheuses
        )
        settings = Settings(k8s_namespace=TEST_NAMESPACE)
        prompts = _register_prompts(mock_prom_op, settings)

        messages = await prompts["bng-add-alert-rule"].fn(
            objective="alert on high memory", ctx=mock_ctx
        )

        assert len(messages) == 1
        text = messages[0].content.text
        assert "alert on high memory" in text
        assert f"`{TEST_NAMESPACE}`" in text
        assert "role=alert-rules" in text
        assert "system-resource-alerts" in text  # worked example
        assert "prometheus.io/docs" in text or "github.com" in text
        assert "create_prometheus_alert_rule" in text
        mock_prom_op.list_prometheuses.assert_awaited_once_with(namespace=TEST_NAMESPACE)

    async def test_raises_kubernetes_unreachable_on_client_error(
        self, mock_ctx: AsyncMock
    ) -> None:
        """A Kubernetes error while reading the field layout is reported to the AI.

        Before:
            Reading the field layout fails with "connection refused".
        What to check:
            The goal "x".
        Expected result:
            `kubernetes_unreachable`.

        Args:
            mock_ctx: Fake message channel to the AI (`ctx`).
        """
        mock_prom_op = _make_mock_prom_op()
        mock_prom_op.get_prometheus_rule_crd_schema = AsyncMock(
            side_effect=KubernetesClientError("connection refused")
        )
        settings = Settings(k8s_namespace=TEST_NAMESPACE)
        prompts = _register_prompts(mock_prom_op, settings)

        with pytest.raises(ErrorResponse) as exc_info:
            await prompts["bng-add-alert-rule"].fn(objective="x", ctx=mock_ctx)

        assert exc_info.value.error == "kubernetes_unreachable"

    async def test_add_alert_rule_rejects_unsupported_operator(
        self, mock_ctx: AsyncMock
    ) -> None:
        """The "Add alert rule" prompt is refused when the operator version is not supported.

        Before:
            Operator version `0.95.0`.
        What to check:
            The AI asks for the "Add alert rule" prompt.
        Expected result:
            `unsupported_operator_version`; the field layout is never read.

        Args:
            mock_ctx: Fake message channel to the AI (`ctx`).
        """
        mock_prom_op = _make_mock_prom_op(operator_version="0.95.0")
        settings = Settings(k8s_namespace=TEST_NAMESPACE)
        prompts = _register_prompts(mock_prom_op, settings)

        with pytest.raises(ErrorResponse) as exc_info:
            await prompts["bng-add-alert-rule"].fn(objective="x", ctx=mock_ctx)

        assert exc_info.value.error == "unsupported_operator_version"
        mock_prom_op.get_prometheus_rule_crd_schema.assert_not_awaited()

    async def test_add_alert_rule_shows_version_and_api_reference(
        self,
        mock_ctx: AsyncMock,
        prometheus_rule_crd_schema: dict,
        prometheuses: list[Prometheus],
    ) -> None:
        """The "Add alert rule" prompt names the operator version and its documentation link.

        Before:
            Operator version `0.92.1`; the fake also returns the field layout and the example
            Prometheus object.
        What to check:
            The AI asks for the "Add alert rule" prompt.
        Expected result:
            The text contains `0.92.1` and the documentation link for `release-0.92`.

        Args:
            mock_ctx: Fake message channel to the AI (`ctx`).
            prometheus_rule_crd_schema: Saved official 0.89.0 field layout (the `spec` part).
            prometheuses: The example Prometheus object, as a model.
        """
        mock_prom_op = _make_mock_prom_op(
            crd_schema=prometheus_rule_crd_schema,
            prometheuses=prometheuses,
            operator_version="0.92.1",
        )
        settings = Settings(k8s_namespace=TEST_NAMESPACE)
        prompts = _register_prompts(mock_prom_op, settings)

        messages = await prompts["bng-add-alert-rule"].fn(
            objective="alert on high memory", ctx=mock_ctx
        )

        text = messages[0].content.text
        assert "0.92.1" in text
        assert "release-0.92" in text


# ---------------------------------------------------------------------------
# bng-get-alert-rules prompt tests
# ---------------------------------------------------------------------------


class TestBngGetAlertRulesPrompt:
    """Tests for the `bng-get-alert-rules` prompt."""

    async def test_renders_selector_facts_all_namespaces(
        self, mock_ctx: AsyncMock, prometheuses: list[Prometheus]
    ) -> None:
        """Without a namespace, the "Review alert rules" prompt covers all namespaces.

        Before:
            The fake returns the example Prometheus object.
        What to check:
            No namespace.
        Expected result:
            The text contains `bng://alerts/configured`, `role=alert-rules` and "all namespaces";
            Prometheus objects were asked for in `test-ns`.

        Args:
            mock_ctx: Fake message channel to the AI (`ctx`).
            prometheuses: The example Prometheus object, as a model.
        """
        mock_prom_op = _make_mock_prom_op(prometheuses=prometheuses)
        settings = Settings(k8s_namespace=TEST_NAMESPACE)
        prompts = _register_prompts(mock_prom_op, settings)

        messages = await prompts["bng-get-alert-rules"].fn(ctx=mock_ctx)

        text = messages[0].content.text
        assert "bng://alerts/configured" in text
        assert "role=alert-rules" in text
        assert "all namespaces" in text
        mock_prom_op.list_prometheuses.assert_awaited_once_with(namespace=TEST_NAMESPACE)

    async def test_scopes_to_namespace_when_given(
        self, mock_ctx: AsyncMock, prometheuses: list[Prometheus]
    ) -> None:
        """With a namespace, the "Review alert rules" prompt covers only that namespace.

        Before:
            The fake returns the example Prometheus object.
        What to check:
            Namespace `nok-bng`.
        Expected result:
            The text contains `bng://alerts/configured/nok-bng` and "namespace `nok-bng`".

        Args:
            mock_ctx: Fake message channel to the AI (`ctx`).
            prometheuses: The example Prometheus object, as a model.
        """
        mock_prom_op = _make_mock_prom_op(prometheuses=prometheuses)
        settings = Settings(k8s_namespace=TEST_NAMESPACE)
        prompts = _register_prompts(mock_prom_op, settings)

        messages = await prompts["bng-get-alert-rules"].fn(ctx=mock_ctx, namespace="nok-bng")

        text = messages[0].content.text
        assert "bng://alerts/configured/nok-bng" in text
        assert "namespace `nok-bng`" in text

    async def test_raises_kubernetes_unreachable_on_client_error(
        self, mock_ctx: AsyncMock
    ) -> None:
        """A Kubernetes error while listing Prometheus objects is reported to the AI.

        Before:
            Listing Prometheus objects fails with "connection refused".
        What to check:
            No namespace.
        Expected result:
            `kubernetes_unreachable`.

        Args:
            mock_ctx: Fake message channel to the AI (`ctx`).
        """
        mock_prom_op = _make_mock_prom_op()
        mock_prom_op.list_prometheuses = AsyncMock(
            side_effect=KubernetesClientError("connection refused")
        )
        settings = Settings(k8s_namespace=TEST_NAMESPACE)
        prompts = _register_prompts(mock_prom_op, settings)

        with pytest.raises(ErrorResponse) as exc_info:
            await prompts["bng-get-alert-rules"].fn(ctx=mock_ctx)

        assert exc_info.value.error == "kubernetes_unreachable"

    @pytest.mark.parametrize(
        "operator_version",
        ["0.85.0", "0.95.0", None],
        ids=["0.85.0", "0.95.0", "missing"],
    )
    async def test_get_alert_rules_prompt_not_gated(
        self,
        mock_ctx: AsyncMock,
        prometheuses: list[Prometheus],
        operator_version: str | None,
    ) -> None:
        """The "Review alert rules" prompt works with any operator version.

        Before:
            Operator version `0.85.0`, `0.95.0` or missing; the fake returns the example Prometheus
            object.
        What to check:
            The AI asks for the "Review alert rules" prompt.
        Expected result:
            The prompt text is built normally; the operator version is never asked for.

        Args:
            mock_ctx: Fake message channel to the AI (`ctx`).
            prometheuses: The example Prometheus object, as a model.
            operator_version: Operator version given by the fake; parametrized: `0.85.0`, `0.95.0`,
                or missing (`None`).
        """
        mock_prom_op = _make_mock_prom_op(
            prometheuses=prometheuses, operator_version=operator_version
        )
        settings = Settings(k8s_namespace=TEST_NAMESPACE)
        prompts = _register_prompts(mock_prom_op, settings)

        messages = await prompts["bng-get-alert-rules"].fn(ctx=mock_ctx)

        assert len(messages) == 1
        assert "bng://alerts/configured" in messages[0].content.text
        mock_prom_op.get_prometheus_operator_version.assert_not_awaited()
