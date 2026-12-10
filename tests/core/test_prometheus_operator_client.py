"""Tests for `PrometheusOperatorClient` (PrometheusRule / Prometheus CRDs).

Glossary
- Kubernetes: the system that runs our programs and stores their settings as objects.
- Namespace: a named folder inside Kubernetes. Every object lives in one namespace. These tests
  use `nok-bng`.
- Object: one item stored in Kubernetes, for example one alert rule. Each object has a name,
  a namespace, labels and a content part.
- Labels: short `key: value` tags on an object, for example `role: alert-rules`. Other programs
  use labels to find objects.
- Rule definition (CRD): a description that tells Kubernetes what an alert-rule object may
  contain. Its full name is `prometheusrules.monitoring.coreos.com`.
- Field layout (schema): the part of the rule definition that lists all allowed fields and
  their types.
- Version label (annotation): a tag on the rule definition, `operator.prometheus.io/version`.
  Its value is the version of the operator that installed the definition, for example `0.89.0`.
- Operator (Prometheus Operator): a program inside Kubernetes. It reads alert-rule objects and
  passes them to the Prometheus server.
- Prometheus object: the Kubernetes object that describes one Prometheus server. It says which
  alert rules this server picks up.
- Rule-picking labels (`ruleSelector`): the labels a Prometheus object asks for. A rule is used
  only if it has these labels, for example `role: alert-rules`.
- Flux: a program that keeps some objects in Kubernetes equal to a copy stored in Git (a file
  store with history). If we change such an object, Flux undoes our change. We call these
  objects "managed by Flux". They carry a label that starts with `kustomize.toolkit.fluxcd.io/`.
- Alert rule (`PrometheusRule`): a Kubernetes object that holds groups of rules for Prometheus.
- Manifest: the text of an object, written in YAML (a simple text format with keys, values and
  indentation).
- Kubernetes client (`KubernetesClient`): our general code that talks to Kubernetes. It knows
  nothing special about alert rules.
- Operator client (`PrometheusOperatorClient`): our new code for alert rules and Prometheus
  objects. It uses the Kubernetes client to do the actual work.
- Trial run (dry-run): we send the rule to Kubernetes with "check only, do not save".
  Kubernetes reports mistakes; nothing is stored.
- Fake (mock): a stand-in for a real part. It gives answers we choose and remembers how it was
  called. Kubernetes itself is always faked, so no real cluster is needed.
- Saved test data (fixture): files with example data that tests load: the two example rules
  (`system-resource-alerts`, not managed by Flux; `network-baseline-alerts`, managed by Flux;
  both in `nok-bng` with `role: alert-rules`), one example Prometheus object (picks
  `role: alert-rules`, only from its own namespace), and the official 0.89.0 field layout.
- Wrong-shape error (`KubernetesSchemaError`): our error when data from Kubernetes does not
  have the expected structure.
- "Managed by Flux" error (`KubernetesFluxManagedError`): our error when we refuse to change or
  delete an object that Flux manages.
- "Not found" error (`KubernetesNotFoundError`): our error when the object does not exist.
"""

from unittest.mock import AsyncMock, patch

import pytest
from pydantic import ValidationError

from mcp_controller.core.kubernetes_client import (
    KubernetesClient,
    KubernetesFluxManagedError,
    KubernetesNotFoundError,
    KubernetesSchemaError,
)
from mcp_controller.core.prometheus_operator_client import (
    PROMETHEUS_RULE,
    PROMETHEUS_RULE_CRD_NAME,
    PrometheusOperatorClient,
)
from mcp_controller.core.prometheus_operator_types import Prometheus, PrometheusRule


@pytest.fixture
def k8s() -> KubernetesClient:
    return KubernetesClient(namespace="test")


@pytest.fixture
def prom_op(k8s: KubernetesClient) -> PrometheusOperatorClient:
    return PrometheusOperatorClient(k8s)


# ---------------------------------------------------------------------------
# PrometheusRule / Prometheus list & get
# ---------------------------------------------------------------------------


class TestListAndGetPrometheusRules:
    """Tests for `list_prometheus_rules` / `get_prometheus_rule`."""

    async def test_list_prometheus_rules(
        self,
        k8s: KubernetesClient,
        prom_op: PrometheusOperatorClient,
        raw_prometheus_rules: list[dict],
    ) -> None:
        """The operator client lists the alert rules of one namespace.

        Before:
            The Kubernetes client's list function is faked to return the two example rules.
        What to check:
            The operator client lists the rules of namespace `nok-bng`.
        Expected result:
            The list function is called once with the alert-rule type, namespace `nok-bng` and no
            label filter; two rule objects come back; the first is `system-resource-alerts`.

        Args:
            k8s: Real Kubernetes client; the test fakes its methods with `patch.object`.
            prom_op: Operator client under test, built on `k8s`.
            raw_prometheus_rules: The two example rules, as raw data from Kubernetes.
        """
        with patch.object(
            k8s,
            "list_custom_objects",
            new_callable=AsyncMock,
            return_value=raw_prometheus_rules,
        ) as mock_list:
            result = await prom_op.list_prometheus_rules(namespace="nok-bng")

        mock_list.assert_awaited_once_with(
            PROMETHEUS_RULE, namespace="nok-bng", label_selector=None
        )
        assert len(result) == 2
        assert all(isinstance(r, PrometheusRule) for r in result)
        assert result[0].metadata.name == "system-resource-alerts"

    async def test_list_prometheus_rules_defaults_to_all_namespaces(
        self, k8s: KubernetesClient, prom_op: PrometheusOperatorClient
    ) -> None:
        """Without a namespace, the operator client lists the rules of all namespaces.

        Before:
            The list function returns an empty list.
        What to check:
            List rules without a namespace.
        Expected result:
            The list function is called with an empty namespace, which means "all namespaces".

        Args:
            k8s: Real Kubernetes client; the test fakes its methods with `patch.object`.
            prom_op: Operator client under test, built on `k8s`.
        """
        with patch.object(
            k8s, "list_custom_objects", new_callable=AsyncMock, return_value=[]
        ) as mock_list:
            await prom_op.list_prometheus_rules()

        mock_list.assert_awaited_once_with(PROMETHEUS_RULE, namespace="", label_selector=None)

    async def test_list_prometheus_rules_schema_error(
        self, k8s: KubernetesClient, prom_op: PrometheusOperatorClient
    ) -> None:
        """A rule with a wrong structure gives a wrong-shape error.

        Before:
            The list function returns one rule whose `groups` is the text `"not-a-list"`.
        What to check:
            List rules.
        Expected result:
            A wrong-shape error, no crash.

        Args:
            k8s: Real Kubernetes client; the test fakes its methods with `patch.object`.
            prom_op: Operator client under test, built on `k8s`.
        """
        with patch.object(
            k8s,
            "list_custom_objects",
            new_callable=AsyncMock,
            return_value=[{"spec": {"groups": "not-a-list"}}],
        ):
            with pytest.raises(KubernetesSchemaError) as exc_info:
                await prom_op.list_prometheus_rules()
            assert isinstance(exc_info.value.__cause__, ValidationError)

    async def test_get_prometheus_rule(
        self,
        k8s: KubernetesClient,
        prom_op: PrometheusOperatorClient,
        raw_prometheus_rules: list[dict],
    ) -> None:
        """The operator client reads one alert rule by its name.

        Before:
            "get one object" returns the first example rule.
        What to check:
            Read rule `system-resource-alerts` in `nok-bng`.
        Expected result:
            A rule object named `system-resource-alerts` comes back.

        Args:
            k8s: Real Kubernetes client; the test fakes its methods with `patch.object`.
            prom_op: Operator client under test, built on `k8s`.
            raw_prometheus_rules: The two example rules, as raw data from Kubernetes.
        """
        with patch.object(
            k8s,
            "get_custom_object",
            new_callable=AsyncMock,
            return_value=raw_prometheus_rules[0],
        ):
            result = await prom_op.get_prometheus_rule(
                "system-resource-alerts", namespace="nok-bng"
            )

        assert isinstance(result, PrometheusRule)
        assert result.metadata.name == "system-resource-alerts"


class TestListPrometheuses:
    """Tests for `list_prometheuses`."""

    async def test_list_prometheuses(
        self,
        k8s: KubernetesClient,
        prom_op: PrometheusOperatorClient,
        raw_prometheuses: list[dict],
    ) -> None:
        """The operator client lists Prometheus objects with their rule-picking labels.

        Before:
            The list function returns the example Prometheus object.
        What to check:
            List Prometheus objects.
        Expected result:
            One object comes back; its rule-picking labels are `role: alert-rules`.

        Args:
            k8s: Real Kubernetes client; the test fakes its methods with `patch.object`.
            prom_op: Operator client under test, built on `k8s`.
            raw_prometheuses: The example Prometheus object, as raw data from Kubernetes.
        """
        with patch.object(
            k8s, "list_custom_objects", new_callable=AsyncMock, return_value=raw_prometheuses
        ):
            result = await prom_op.list_prometheuses()

        assert len(result) == 1
        assert isinstance(result[0], Prometheus)
        assert result[0].spec.rule_selector.match_labels == {"role": "alert-rules"}

    async def test_list_prometheuses_schema_error(
        self, k8s: KubernetesClient, prom_op: PrometheusOperatorClient
    ) -> None:
        """A Prometheus object with a wrong structure gives a wrong-shape error.

        Before:
            The list function returns a Prometheus object whose rule-picking labels are the text
            `"not-an-object"`.
        What to check:
            List Prometheus objects.
        Expected result:
            A wrong-shape error.

        Args:
            k8s: Real Kubernetes client; the test fakes its methods with `patch.object`.
            prom_op: Operator client under test, built on `k8s`.
        """
        with patch.object(
            k8s,
            "list_custom_objects",
            new_callable=AsyncMock,
            return_value=[{"spec": {"ruleSelector": "not-an-object"}}],
        ):
            with pytest.raises(KubernetesSchemaError):
                await prom_op.list_prometheuses()


# ---------------------------------------------------------------------------
# dry_run_create_prometheus_rule / apply_prometheus_rule
# ---------------------------------------------------------------------------


class TestDryRunCreatePrometheusRule:
    """Tests for `dry_run_create_prometheus_rule`."""

    async def test_delegates_to_dry_run_create_custom_object(
        self, k8s: KubernetesClient, prom_op: PrometheusOperatorClient
    ) -> None:
        """The operator client passes a trial run to the Kubernetes client unchanged.

        Before:
            The Kubernetes client's trial-run function is faked.
        What to check:
            The operator client makes a trial run of `{metadata: {name: x}}` in `nok-bng`.
        Expected result:
            The Kubernetes client's trial run is called once with the alert-rule type, the same
            manifest unchanged, and `nok-bng`.

        Args:
            k8s: Real Kubernetes client; the test fakes its methods with `patch.object`.
            prom_op: Operator client under test, built on `k8s`.
        """
        manifest = {"metadata": {"name": "x"}}
        with patch.object(
            k8s, "dry_run_create_custom_object", new_callable=AsyncMock
        ) as mock_dry_run:
            await prom_op.dry_run_create_prometheus_rule(manifest, namespace="nok-bng")

        mock_dry_run.assert_awaited_once_with(PROMETHEUS_RULE, manifest, namespace="nok-bng")


class TestApplyPrometheusRule:
    """Tests for `apply_prometheus_rule` — create, replace, and Flux refusal."""

    def _manifest(self, name: str = "system-resource-alerts") -> dict:
        return {"metadata": {"name": name, "namespace": "nok-bng"}, "spec": {"groups": []}}

    async def test_creates_when_object_does_not_exist(
        self, k8s: KubernetesClient, prom_op: PrometheusOperatorClient
    ) -> None:
        """A rule that does not exist yet is created, nothing is deleted.

        Before:
            "get one object" answers "not found"; "create" answers `{ok: true}`.
        What to check:
            Write the rule `system-resource-alerts` (empty group list) into `nok-bng`.
        Expected result:
            "create" is called once with the manifest; "delete" is not called; `{ok: true}` comes
            back.

        Args:
            k8s: Real Kubernetes client; the test fakes its methods with `patch.object`.
            prom_op: Operator client under test, built on `k8s`.
        """
        manifest = self._manifest()
        with (
            patch.object(
                k8s,
                "get_custom_object",
                new_callable=AsyncMock,
                side_effect=KubernetesNotFoundError("not found"),
            ),
            patch.object(k8s, "delete_custom_object", new_callable=AsyncMock) as mock_delete,
            patch.object(
                k8s, "create_custom_object", new_callable=AsyncMock, return_value={"ok": True}
            ) as mock_create,
        ):
            result = await prom_op.apply_prometheus_rule(manifest, namespace="nok-bng")

        mock_delete.assert_not_awaited()
        mock_create.assert_awaited_once_with(PROMETHEUS_RULE, manifest, namespace="nok-bng")
        assert result == {"ok": True}

    async def test_replaces_existing_non_flux_object(
        self, k8s: KubernetesClient, prom_op: PrometheusOperatorClient
    ) -> None:
        """An existing rule not managed by Flux is deleted, then created again.

        Before:
            "get one object" returns an existing rule with label `role: x`.
        What to check:
            Write the rule `system-resource-alerts` into `nok-bng`.
        Expected result:
            "delete" is called once for `system-resource-alerts` in `nok-bng`, then "create" once
            with the manifest.

        Args:
            k8s: Real Kubernetes client; the test fakes its methods with `patch.object`.
            prom_op: Operator client under test, built on `k8s`.
        """
        manifest = self._manifest()
        existing = {"metadata": {"name": "system-resource-alerts", "labels": {"role": "x"}}}
        with (
            patch.object(k8s, "get_custom_object", new_callable=AsyncMock, return_value=existing),
            patch.object(k8s, "delete_custom_object", new_callable=AsyncMock) as mock_delete,
            patch.object(
                k8s, "create_custom_object", new_callable=AsyncMock, return_value={"ok": True}
            ) as mock_create,
        ):
            await prom_op.apply_prometheus_rule(manifest, namespace="nok-bng")

        mock_delete.assert_awaited_once_with(
            PROMETHEUS_RULE, "system-resource-alerts", namespace="nok-bng"
        )
        mock_create.assert_awaited_once_with(PROMETHEUS_RULE, manifest, namespace="nok-bng")

    async def test_refuses_to_replace_flux_managed_object(
        self, k8s: KubernetesClient, prom_op: PrometheusOperatorClient
    ) -> None:
        """An existing rule managed by Flux is not replaced.

        Before:
            "get one object" returns an existing rule with label `kustomize.toolkit.fluxcd.io/name:
            prometheus-rules`.
        What to check:
            Write the rule `system-resource-alerts` into `nok-bng`.
        Expected result:
            A "managed by Flux" error; neither "delete" nor "create" is called.

        Args:
            k8s: Real Kubernetes client; the test fakes its methods with `patch.object`.
            prom_op: Operator client under test, built on `k8s`.
        """
        manifest = self._manifest()
        existing = {
            "metadata": {
                "name": "system-resource-alerts",
                "labels": {"kustomize.toolkit.fluxcd.io/name": "prometheus-rules"},
            }
        }
        with (
            patch.object(k8s, "get_custom_object", new_callable=AsyncMock, return_value=existing),
            patch.object(k8s, "delete_custom_object", new_callable=AsyncMock) as mock_delete,
            patch.object(k8s, "create_custom_object", new_callable=AsyncMock) as mock_create,
        ):
            with pytest.raises(KubernetesFluxManagedError):
                await prom_op.apply_prometheus_rule(manifest, namespace="nok-bng")

        mock_delete.assert_not_awaited()
        mock_create.assert_not_awaited()


# ---------------------------------------------------------------------------
# delete_prometheus_rule
# ---------------------------------------------------------------------------


class TestDeletePrometheusRule:
    """Tests for `delete_prometheus_rule` — delete, Flux refusal, and read errors."""

    async def test_deletes_non_flux_rule(
        self,
        k8s: KubernetesClient,
        prom_op: PrometheusOperatorClient,
        raw_prometheus_rules: list[dict],
    ) -> None:
        """A rule not managed by Flux is deleted and returned.

        Before:
            "get one object" returns the example rule `system-resource-alerts`; "delete" is faked.
        What to check:
            Delete `system-resource-alerts` in `nok-bng`.
        Expected result:
            "delete" is called once with the alert-rule type, `system-resource-alerts` and
            `nok-bng`; a rule object named `system-resource-alerts` comes back.

        Args:
            k8s: Real Kubernetes client; the test fakes its methods with `patch.object`.
            prom_op: Operator client under test, built on `k8s`.
            raw_prometheus_rules: The two example rules, as raw data from Kubernetes.
        """
        with (
            patch.object(
                k8s,
                "get_custom_object",
                new_callable=AsyncMock,
                return_value=raw_prometheus_rules[0],
            ),
            patch.object(k8s, "delete_custom_object", new_callable=AsyncMock) as mock_delete,
        ):
            result = await prom_op.delete_prometheus_rule(
                "system-resource-alerts", namespace="nok-bng"
            )

        mock_delete.assert_awaited_once_with(
            PROMETHEUS_RULE, "system-resource-alerts", namespace="nok-bng"
        )
        assert isinstance(result, PrometheusRule)
        assert result.metadata.name == "system-resource-alerts"

    async def test_refuses_flux_managed_rule(
        self,
        k8s: KubernetesClient,
        prom_op: PrometheusOperatorClient,
        raw_prometheus_rules: list[dict],
    ) -> None:
        """A rule managed by Flux is not deleted.

        Before:
            "get one object" returns the example rule `network-baseline-alerts`, which is managed
            by Flux.
        What to check:
            Delete `network-baseline-alerts` in `nok-bng`.
        Expected result:
            A "managed by Flux" error whose text names the rule; "delete" is not called.

        Args:
            k8s: Real Kubernetes client; the test fakes its methods with `patch.object`.
            prom_op: Operator client under test, built on `k8s`.
            raw_prometheus_rules: The two example rules, as raw data from Kubernetes.
        """
        with (
            patch.object(
                k8s,
                "get_custom_object",
                new_callable=AsyncMock,
                return_value=raw_prometheus_rules[1],
            ),
            patch.object(k8s, "delete_custom_object", new_callable=AsyncMock) as mock_delete,
        ):
            with pytest.raises(KubernetesFluxManagedError, match="network-baseline-alerts"):
                await prom_op.delete_prometheus_rule("network-baseline-alerts", namespace="nok-bng")

        mock_delete.assert_not_awaited()

    async def test_missing_rule_raises_not_found(
        self, k8s: KubernetesClient, prom_op: PrometheusOperatorClient
    ) -> None:
        """A rule that does not exist gives a "not found" error.

        Before:
            "get one object" answers "not found".
        What to check:
            Delete `ghost-rule` in `nok-bng`.
        Expected result:
            A "not found" error; "delete" is not called.

        Args:
            k8s: Real Kubernetes client; the test fakes its methods with `patch.object`.
            prom_op: Operator client under test, built on `k8s`.
        """
        with (
            patch.object(
                k8s,
                "get_custom_object",
                new_callable=AsyncMock,
                side_effect=KubernetesNotFoundError("not found"),
            ),
            patch.object(k8s, "delete_custom_object", new_callable=AsyncMock) as mock_delete,
        ):
            with pytest.raises(KubernetesNotFoundError):
                await prom_op.delete_prometheus_rule("ghost-rule", namespace="nok-bng")

        mock_delete.assert_not_awaited()

    async def test_malformed_rule_raises_schema_error(
        self, k8s: KubernetesClient, prom_op: PrometheusOperatorClient
    ) -> None:
        """A stored rule with a wrong structure gives a wrong-shape error and is not deleted.

        Before:
            "get one object" returns a rule whose `groups` is the text `"not-a-list"`.
        What to check:
            Delete `broken-rule` in `nok-bng`.
        Expected result:
            A wrong-shape error; "delete" is not called.

        Args:
            k8s: Real Kubernetes client; the test fakes its methods with `patch.object`.
            prom_op: Operator client under test, built on `k8s`.
        """
        with (
            patch.object(
                k8s,
                "get_custom_object",
                new_callable=AsyncMock,
                return_value={"spec": {"groups": "not-a-list"}},
            ),
            patch.object(k8s, "delete_custom_object", new_callable=AsyncMock) as mock_delete,
        ):
            with pytest.raises(KubernetesSchemaError):
                await prom_op.delete_prometheus_rule("broken-rule", namespace="nok-bng")

        mock_delete.assert_not_awaited()


# ---------------------------------------------------------------------------
# get_prometheus_rule_crd_schema
# ---------------------------------------------------------------------------


class TestGetPrometheusRuleCrdSchema:
    """Tests for `get_prometheus_rule_crd_schema`."""

    async def test_returns_spec_subtree_of_storage_version(
        self,
        k8s: KubernetesClient,
        prom_op: PrometheusOperatorClient,
        prometheus_rule_crd_schema: dict,
    ) -> None:
        """The operator client returns only the field layout of the active version.

        Before:
            "read rule definition" returns a definition with two versions: `v1beta1` (not active,
            empty layout) and `v1` (active, with the official field layout).
        What to check:
            Ask for the field layout.
        Expected result:
            `prometheusrules.monitoring.coreos.com` is read once; exactly the `v1` field layout
            comes back.

        Args:
            k8s: Real Kubernetes client; the test fakes its methods with `patch.object`.
            prom_op: Operator client under test, built on `k8s`.
            prometheus_rule_crd_schema: Saved official 0.89.0 field layout (the `spec` part).
        """
        raw_crd = {
            "spec": {
                "versions": [
                    {"name": "v1beta1", "storage": False, "schema": {"openAPIV3Schema": {}}},
                    {
                        "name": "v1",
                        "storage": True,
                        "schema": {
                            "openAPIV3Schema": {"properties": {"spec": prometheus_rule_crd_schema}}
                        },
                    },
                ]
            }
        }
        with patch.object(
            k8s, "read_custom_resource_definition", new_callable=AsyncMock, return_value=raw_crd
        ) as mock_read:
            result = await prom_op.get_prometheus_rule_crd_schema()

        mock_read.assert_awaited_once_with(PROMETHEUS_RULE_CRD_NAME)
        assert result == prometheus_rule_crd_schema

    async def test_raises_not_found_when_crd_missing(
        self, k8s: KubernetesClient, prom_op: PrometheusOperatorClient
    ) -> None:
        """A missing rule definition gives a "not found" error with a hint.

        Before:
            "read rule definition" answers "not found".
        What to check:
            Ask for the field layout.
        Expected result:
            A "not found" error containing "is the prometheus-operator installed?".

        Args:
            k8s: Real Kubernetes client; the test fakes its methods with `patch.object`.
            prom_op: Operator client under test, built on `k8s`.
        """
        with patch.object(
            k8s,
            "read_custom_resource_definition",
            new_callable=AsyncMock,
            side_effect=KubernetesNotFoundError("not found"),
        ):
            with pytest.raises(
                KubernetesNotFoundError, match="is the prometheus-operator installed"
            ):
                await prom_op.get_prometheus_rule_crd_schema()


# ---------------------------------------------------------------------------
# get_prometheus_operator_version
# ---------------------------------------------------------------------------


class TestGetPrometheusOperatorVersion:
    """Tests for `get_prometheus_operator_version`."""

    async def test_returns_annotation_value(
        self, k8s: KubernetesClient, prom_op: PrometheusOperatorClient
    ) -> None:
        """The operator version is the value of the version label, exactly as written.

        Before:
            The Kubernetes client's "read rule definition" function is faked; the definition has
            version label `0.89.0`.
        What to check:
            Ask for the operator version.
        Expected result:
            Exactly `0.89.0` comes back; `prometheusrules.monitoring.coreos.com` was read once.

        Args:
            k8s: Real Kubernetes client; the test fakes its methods with `patch.object`.
            prom_op: Operator client under test, built on `k8s`.
        """
        crd = {"metadata": {"annotations": {"operator.prometheus.io/version": "0.89.0"}}}
        with patch.object(
            k8s, "read_custom_resource_definition", new_callable=AsyncMock, return_value=crd
        ) as mock_read:
            result = await prom_op.get_prometheus_operator_version()

        mock_read.assert_awaited_once_with("prometheusrules.monitoring.coreos.com")
        assert result == "0.89.0"

    @pytest.mark.parametrize(
        "metadata",
        [
            {},
            {"annotations": None},
            {"annotations": {"controller-gen.kubebuilder.io/version": "v0.19.0"}},
        ],
        ids=["no-annotations-key", "annotations-null", "version-key-absent"],
    )
    async def test_returns_none_when_annotation_missing(
        self, k8s: KubernetesClient, prom_op: PrometheusOperatorClient, metadata: dict
    ) -> None:
        """Without a version label, the operator version is "nothing" (`None`).

        Before:
            "read rule definition" is faked (3 runs): the definition has no labels section; or the
            labels section is empty (`null`); or it has only another label,
            `controller-gen.kubebuilder.io/version: v0.19.0`.
        What to check:
            Ask for the operator version.
        Expected result:
            "nothing" (`None`) comes back, no error.

        Args:
            k8s: Real Kubernetes client; the test fakes its methods with `patch.object`.
            prom_op: Operator client under test, built on `k8s`.
            metadata: Header of the faked rule definition; parametrized: no labels section, an empty
                labels section (`null`), or only another label.
        """
        with patch.object(
            k8s,
            "read_custom_resource_definition",
            new_callable=AsyncMock,
            return_value={"metadata": metadata},
        ):
            result = await prom_op.get_prometheus_operator_version()

        assert result is None

    async def test_not_found_says_operator_not_installed(
        self, k8s: KubernetesClient, prom_op: PrometheusOperatorClient
    ) -> None:
        """A missing rule definition gives a "not found" error that says the operator is missing.

        Before:
            The Kubernetes client's "read rule definition" function is faked to answer "not found".
        What to check:
            Ask for the operator version.
        Expected result:
            A "not found" error containing "is the prometheus-operator installed?".

        Args:
            k8s: Real Kubernetes client; the test fakes its methods with `patch.object`.
            prom_op: Operator client under test, built on `k8s`.
        """
        with patch.object(
            k8s,
            "read_custom_resource_definition",
            new_callable=AsyncMock,
            side_effect=KubernetesNotFoundError("not found"),
        ):
            with pytest.raises(
                KubernetesNotFoundError, match="is the prometheus-operator installed"
            ):
                await prom_op.get_prometheus_operator_version()
