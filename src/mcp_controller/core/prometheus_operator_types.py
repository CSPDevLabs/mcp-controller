"""Pydantic models for Prometheus Operator CRDs (monitoring.coreos.com/v1).

Hand-written, unlike `k8s_types.py` (which `scripts/gen_k8s_types.py`
regenerates):

    PrometheusRule   prometheusrules.monitoring.coreos.com
    Prometheus       prometheuses.monitoring.coreos.com

These models are a minimal view — only the fields the Prometheus Alert Rules
feature reads or writes. Fields they don't declare are kept (`extra="allow"`)
so that a read followed by `model_dump` returns the object unchanged. The live
CRD on the API server, not these models, decides whether a manifest is valid.
See docs/feat/prometheus_rules.md.
"""

from __future__ import annotations

from typing import Annotated

from pydantic import ConfigDict, Field

from mcp_controller.core._k8s_base import _K8sModel
from mcp_controller.core.k8s_types import ObjectMeta


class _PromOperatorModel(_K8sModel):
    """Base for Prometheus Operator models: keeps undeclared fields.

    `_K8sModel` drops undeclared fields (`extra="ignore"`); here they are kept
    in `model_extra` and written back out by `model_dump`, so fields added by
    newer operator releases survive a round trip.
    """

    model_config = ConfigDict(extra="allow")


class LabelSelector(_PromOperatorModel):
    """Standard Kubernetes `LabelSelector` (subset: `matchLabels` only).

    `matchExpressions` is intentionally omitted — the lab `Prometheus` CRs
    observed so far only use `matchLabels`, and evaluating full
    `matchExpressions` semantics is out of scope for this feature.
    """

    match_labels: Annotated[dict[str, str] | None, Field(alias="matchLabels")] = None


class PrometheusRuleGroupRule(_PromOperatorModel):
    """A single alerting or recording rule within a `PrometheusRule` group."""

    alert: str | None = None
    record: str | None = None
    expr: str | int
    for_: Annotated[str | None, Field(alias="for")] = None
    keep_firing_for: Annotated[str | None, Field(alias="keep_firing_for")] = None
    labels: dict[str, str] | None = None
    annotations: dict[str, str] | None = None


class PrometheusRuleGroup(_PromOperatorModel):
    """A named group of sequentially evaluated rules."""

    name: str
    interval: str | None = None
    limit: int | None = None
    partial_response_strategy: Annotated[str | None, Field(alias="partial_response_strategy")] = (
        None
    )
    query_offset: Annotated[str | None, Field(alias="query_offset")] = None
    labels: dict[str, str] | None = None
    rules: list[PrometheusRuleGroupRule] = Field(default_factory=list)


class PrometheusRuleSpec(_PromOperatorModel):
    """`spec` of a `PrometheusRule` — the rule file content."""

    groups: list[PrometheusRuleGroup] = Field(default_factory=list)


class PrometheusRule(_PromOperatorModel):
    """Prometheus Operator `PrometheusRule` (monitoring.coreos.com/v1).

    Declares alerting and recording rules evaluated by a `Prometheus` or
    `ThanosRuler` instance whose `ruleSelector` matches this object's labels.
    """

    api_version: Annotated[str | None, Field(alias="apiVersion")] = "monitoring.coreos.com/v1"
    kind: str | None = "PrometheusRule"
    metadata: ObjectMeta | None = None
    spec: PrometheusRuleSpec | None = None


class PrometheusSpec(_PromOperatorModel):
    """Subset of `Prometheus` spec fields needed to determine rule selection."""

    rule_selector: Annotated[LabelSelector | None, Field(alias="ruleSelector")] = None
    rule_namespace_selector: Annotated[
        LabelSelector | None, Field(alias="ruleNamespaceSelector")
    ] = None
    evaluation_interval: Annotated[str | None, Field(alias="evaluationInterval")] = None
    scrape_interval: Annotated[str | None, Field(alias="scrapeInterval")] = None


class Prometheus(_PromOperatorModel):
    """Prometheus Operator `Prometheus` (monitoring.coreos.com/v1) — minimal projection.

    Only carries the fields needed to determine which `PrometheusRule`
    objects this instance will evaluate: `ruleSelector`,
    `ruleNamespaceSelector`, and the evaluation/scrape intervals.
    """

    api_version: Annotated[str | None, Field(alias="apiVersion")] = "monitoring.coreos.com/v1"
    kind: str | None = "Prometheus"
    metadata: ObjectMeta | None = None
    spec: PrometheusSpec | None = None
