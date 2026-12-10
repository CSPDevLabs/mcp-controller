"""Tests for the Prometheus Operator models compared with the official PrometheusRule CRD.

Glossary
- Rule definition (CRD): a description that tells Kubernetes what an alert-rule object may
  contain. Its full name is `prometheusrules.monitoring.coreos.com`.
- Field layout (schema): the part of the rule definition that lists all allowed fields and
  their types.
- Alert rule (`PrometheusRule`): a Kubernetes object that holds groups of rules for Prometheus.
- Rule group: a named list of rules inside an alert rule, for example `system-usage`.
- Single rule: one condition inside a group. An alerting rule has `alert` (its name), `expr`
  (the condition), `for` (how long the condition must last), `labels` and `annotations` (text
  for people).
- Recording rule: a rule that uses `record` instead of `alert`. It saves a calculation instead
  of sending an alarm.
- Model: our program's own small description of an alert rule, used to read and check rules
  inside our program.
- Saved test data (fixture): files with example data that tests load; here, the official 0.89.0
  field layout.
"""

from pydantic import BaseModel

from mcp_controller.core.prometheus_operator_types import (
    PrometheusRule,
    PrometheusRuleGroup,
    PrometheusRuleGroupRule,
)


def _model_field_names(model: type[BaseModel]) -> set[str]:
    return {info.alias or name for name, info in model.model_fields.items()}


def _assert_same_fields(crd_fields: set[str], model_fields: set[str]) -> None:
    missing = sorted(crd_fields - model_fields)
    extra = sorted(model_fields - crd_fields)
    assert not missing and not extra, f"missing from model: {missing}; extra in model: {extra}"


def test_rule_group_fields_match_crd(prometheus_rule_crd_schema: dict) -> None:
    """The rule-group fields of our model are the same as in the official field layout.

    Before:
        The saved official 0.89.0 field layout and our model `PrometheusRuleGroup`; nothing is
        faked.
    What to check:
        Compare the rule-group field names of the official layout with the field names (aliases) of
        our model, in both directions.
    Expected result:
        Both lists are the same (`interval`, `labels`, `limit`, `name`, `partial_response_strategy`,
        `query_offset`, `rules`); if they differ, the failure message lists the missing and the
        extra fields.

    Args:
        prometheus_rule_crd_schema: Saved official 0.89.0 field layout (the `spec` part).
    """
    group_schema = prometheus_rule_crd_schema["properties"]["groups"]["items"]

    _assert_same_fields(set(group_schema["properties"]), _model_field_names(PrometheusRuleGroup))


def test_rule_fields_match_crd(prometheus_rule_crd_schema: dict) -> None:
    """The single-rule fields of our model are the same as in the official field layout.

    Before:
        The saved official 0.89.0 field layout and our model `PrometheusRuleGroupRule`; nothing is
        faked.
    What to check:
        Compare the single-rule field names of the official layout with the field names (aliases) of
        our model, in both directions.
    Expected result:
        Both lists are the same (`alert`, `annotations`, `expr`, `for`, `keep_firing_for`, `labels`,
        `record`); if they differ, the failure message lists the missing and the extra fields.

    Args:
        prometheus_rule_crd_schema: Saved official 0.89.0 field layout (the `spec` part).
    """
    group_schema = prometheus_rule_crd_schema["properties"]["groups"]["items"]
    rule_schema = group_schema["properties"]["rules"]["items"]

    _assert_same_fields(set(rule_schema["properties"]), _model_field_names(PrometheusRuleGroupRule))


def test_unknown_fields_survive_round_trip() -> None:
    """Fields our model does not know are kept when the model reads and writes an alert rule.

    Before:
        Nothing.
    What to check:
        An alert rule with an extra rule field our model does not know (`foo: bar`) and a `status`
        section; our model reads it, then turns it back into data (by field alias).
    Expected result:
        `foo: bar` and `status` are still there, unchanged.
    """
    status = {"conditions": [{"type": "Available", "status": "True"}]}
    raw = {
        "apiVersion": "monitoring.coreos.com/v1",
        "kind": "PrometheusRule",
        "metadata": {"name": "system-resource-alerts", "namespace": "nok-bng"},
        "spec": {
            "groups": [
                {
                    "name": "system-usage",
                    "rules": [{"alert": "HighCpuUsage", "expr": "cpu > 12", "foo": "bar"}],
                }
            ]
        },
        "status": status,
    }

    dumped = PrometheusRule.model_validate(raw).model_dump(
        mode="json", by_alias=True, exclude_none=True
    )

    assert dumped["spec"]["groups"][0]["rules"][0]["foo"] == "bar"
    assert dumped["status"] == status
