"""Async client for Prometheus Operator resources (monitoring.coreos.com/v1).

`PrometheusOperatorClient` wraps a `KubernetesClient` and uses only its
public generic methods (custom objects and CRDs); it never opens or closes
connections itself. The models live in `prometheus_operator_types.py`.

Rule authoring is supported for operator releases
`MIN_SUPPORTED_OPERATOR_VERSION` to `MAX_SUPPORTED_OPERATOR_VERSION`
(major, minor; patch ignored). The client only reports the installed version;
the policy decision is made by the MCP handlers. See
docs/feat/prometheus_rules.md, "Operator compatibility".
"""

from __future__ import annotations

import logging
from typing import Any

from pydantic import ValidationError

from mcp_controller.core.kubernetes_client import (
    CRDDescriptor,
    KubernetesClient,
    KubernetesFluxManagedError,
    KubernetesNotFoundError,
    KubernetesSchemaError,
    is_flux_managed,
)
from mcp_controller.core.prometheus_operator_types import Prometheus, PrometheusRule

logger = logging.getLogger(__name__)

PROMETHEUS_RULE = CRDDescriptor(
    group="monitoring.coreos.com",
    version="v1",
    plural="prometheusrules",
    kind="PrometheusRule",
)

PROMETHEUS = CRDDescriptor(
    group="monitoring.coreos.com",
    version="v1",
    plural="prometheuses",
    kind="Prometheus",
)

# Fully-qualified name of the PrometheusRule CustomResourceDefinition, used to
# fetch its live OpenAPI schema (for the `bng-add-alert-rule` prompt) and the
# operator version annotation.
PROMETHEUS_RULE_CRD_NAME = "prometheusrules.monitoring.coreos.com"

# Annotation the operator sets on every CRD it installs, e.g. "0.89.0".
PROMETHEUS_OPERATOR_VERSION_ANNOTATION = "operator.prometheus.io/version"

# Supported operator releases for rule authoring, as (major, minor); both
# inclusive. Raising the maximum requires the review in
# docs/feat/prometheus_rules.md, "Operator compatibility".
MIN_SUPPORTED_OPERATOR_VERSION: tuple[int, int] = (0, 89)
MAX_SUPPORTED_OPERATOR_VERSION: tuple[int, int] = (0, 94)

# API reference for an operator release; format with `major` and `minor`.
OPERATOR_API_REFERENCE_URL = (
    "https://github.com/prometheus-operator/prometheus-operator/blob/"
    "release-{major}.{minor}/Documentation/api-reference/api.md"
)


class PrometheusOperatorClient:
    """Typed access to prometheus-operator resources (monitoring.coreos.com/v1)."""

    def __init__(self, k8s: KubernetesClient) -> None:
        """
        Args:
            k8s: Kubernetes client used for every API call. Its lifecycle is
                owned by the caller.
        """
        self._k8s = k8s

    # List and get PrometheusRule CRDs
    # -------------------------------------------------------------------------------------------------

    async def list_prometheus_rules(
        self,
        *,
        namespace: str = "",
        label_selector: str | None = None,
    ) -> list[PrometheusRule]:
        """Return `PrometheusRule` CRs, defaulting to all namespaces.

        Unlike `KubernetesClient.list_network_device_targets`, the default
        scope here is cluster-wide (empty `namespace`) rather than the
        client's configured default namespace — alert rules are surfaced
        across the whole cluster unless a specific namespace is requested.

        Args:
            namespace:      Restrict to one namespace; empty string (default)
                             lists across all namespaces.
            label_selector: K8s label selector, e.g. `"role=alert-rules"`.

        Returns:
            List of `PrometheusRule` models.

        Raises:
            KubernetesBadRequestError: if `label_selector` is syntactically invalid.
            KubernetesSchemaError: if the response fails Pydantic validation.
        """
        items = await self._k8s.list_custom_objects(
            PROMETHEUS_RULE,
            namespace=namespace,
            label_selector=label_selector,
        )
        try:
            return [PrometheusRule.model_validate(item) for item in items]
        except ValidationError as exc:
            raise KubernetesSchemaError(f"Failed to validate PrometheusRule: {exc}") from exc

    async def get_prometheus_rule(
        self,
        name: str,
        *,
        namespace: str,
    ) -> PrometheusRule:
        """Return a single `PrometheusRule` CR by name.

        Args:
            name:      Object name.
            namespace: Namespace the object lives in.

        Returns:
            `PrometheusRule` resource.

        Raises:
            KubernetesNotFoundError: if the object does not exist.
            KubernetesSchemaError: if the response fails Pydantic validation.
        """
        raw = await self._k8s.get_custom_object(PROMETHEUS_RULE, name, namespace=namespace)
        try:
            return PrometheusRule.model_validate(raw)
        except ValidationError as exc:
            raise KubernetesSchemaError(f"Failed to validate PrometheusRule: {exc}") from exc

    async def dry_run_create_prometheus_rule(
        self,
        manifest: dict[str, Any],
        *,
        namespace: str,
    ) -> None:
        """Validate a `PrometheusRule` manifest via a dry-run create.

        See `KubernetesClient.dry_run_create_custom_object` for exact
        semantics — a `409` from an object that already exists under the same
        name is expected and ignored; existence and Flux ownership are checked
        separately by `apply_prometheus_rule`.

        Args:
            manifest:  Full `PrometheusRule` manifest.
            namespace: Namespace the object would be created in.

        Raises:
            KubernetesBadRequestError: if the manifest fails field validation.
            KubernetesPermissionError: on HTTP 403 (RBAC issue).
            KubernetesClientError: on any other API error.
        """
        await self._k8s.dry_run_create_custom_object(PROMETHEUS_RULE, manifest, namespace=namespace)

    async def apply_prometheus_rule(
        self,
        manifest: dict[str, Any],
        *,
        namespace: str,
    ) -> dict[str, Any]:
        """Create or replace a `PrometheusRule`, refusing a Flux-managed replace.

        If no object with the manifest's name exists in `namespace`, it is
        created directly. If one exists, it is deleted then recreated — the
        tool always sends a complete object, so replacing by recreate avoids
        server-side-apply merge semantics — unless the existing object
        carries Flux-managed labels, in which case the write is refused.

        Args:
            manifest:  Full `PrometheusRule` manifest, including `metadata.name`.
            namespace: Namespace to apply the object in.

        Returns:
            Raw response dict from the create call.

        Raises:
            KubernetesFluxManagedError: if the existing object is Flux-managed.
            KubernetesBadRequestError: if the manifest is rejected as malformed.
            KubernetesPermissionError: on HTTP 403 (RBAC issue).
            KubernetesClientError: on any other API error.
        """
        name = manifest.get("metadata", {}).get("name", "")

        try:
            existing = await self._k8s.get_custom_object(PROMETHEUS_RULE, name, namespace=namespace)
        except KubernetesNotFoundError:
            existing = None

        if existing is not None:
            existing_labels = existing.get("metadata", {}).get("labels") or {}
            if is_flux_managed(existing_labels):
                raise KubernetesFluxManagedError(
                    f"PrometheusRule '{namespace}/{name}' is managed by Flux "
                    f"(labels: {sorted(existing_labels)}) — refusing to overwrite it. "
                    "Update the source-controlled manifest instead."
                )
            await self._k8s.delete_custom_object(PROMETHEUS_RULE, name, namespace=namespace)

        return await self._k8s.create_custom_object(PROMETHEUS_RULE, manifest, namespace=namespace)

    async def delete_prometheus_rule(
        self,
        name: str,
        *,
        namespace: str,
    ) -> PrometheusRule:
        """Delete a whole `PrometheusRule`, refusing a Flux-managed one.

        The object is read first, so its Flux labels can be checked and the
        deleted content can be returned to the caller.

        Args:
            name:      Object name.
            namespace: Namespace the object lives in.

        Returns:
            The `PrometheusRule` as it was just before deletion.

        Raises:
            KubernetesFluxManagedError: if the object is Flux-managed.
            KubernetesNotFoundError: if the object does not exist.
            KubernetesSchemaError: if the stored object fails Pydantic validation.
            KubernetesPermissionError: on HTTP 403 (RBAC issue).
            KubernetesClientError: on any other API error.
        """
        rule = await self.get_prometheus_rule(name, namespace=namespace)

        labels = rule.metadata.labels if rule.metadata else None
        if is_flux_managed(labels):
            raise KubernetesFluxManagedError(
                f"PrometheusRule '{namespace}/{name}' is managed by Flux "
                f"(labels: {sorted(labels or {})}) — refusing to delete it. "
                "Remove it from the source-controlled manifests instead."
            )

        await self._k8s.delete_custom_object(PROMETHEUS_RULE, name, namespace=namespace)
        return rule

    # List Prometheus CRDs
    # -------------------------------------------------------------------------------------------------

    async def list_prometheuses(self, *, namespace: str = "") -> list[Prometheus]:
        """Return `Prometheus` CRs, defaulting to all namespaces.

        Used to determine which `PrometheusRule` labels/namespaces will
        actually be evaluated — see `spec.ruleSelector`,
        `spec.ruleNamespaceSelector`, and `spec.evaluationInterval` on
        the returned models.

        Args:
            namespace: Restrict to one namespace; empty string (default)
            lists across all namespaces.

        Returns:
            List of `Prometheus` models.

        Raises:
            KubernetesSchemaError: if the response fails Pydantic validation.
        """
        items = await self._k8s.list_custom_objects(PROMETHEUS, namespace=namespace)
        try:
            return [Prometheus.model_validate(item) for item in items]
        except ValidationError as exc:
            raise KubernetesSchemaError(f"Failed to validate Prometheus: {exc}") from exc

    # PrometheusRule CRD: schema and operator version
    # -------------------------------------------------------------------------------------------------

    async def _read_prometheus_rule_crd(self) -> dict[str, Any]:
        """Read the PrometheusRule CRD, naming the operator when it is missing.

        Returns:
            The CRD as a plain dict.

        Raises:
            KubernetesNotFoundError: if the CRD is not installed in the cluster.
            KubernetesClientError: on any other API error.
        """
        try:
            return await self._k8s.read_custom_resource_definition(PROMETHEUS_RULE_CRD_NAME)
        except KubernetesNotFoundError as exc:
            raise KubernetesNotFoundError(
                f"CustomResourceDefinition '{PROMETHEUS_RULE_CRD_NAME}' not found — "
                "is the prometheus-operator installed?"
            ) from exc

    async def get_prometheus_rule_crd_schema(self) -> dict[str, Any]:
        """Fetch the live `spec` OpenAPI schema of the PrometheusRule CRD.

        Reads the storage version's `openAPIV3Schema` from the API server so
        the `bng-add-alert-rule` prompt always reflects the currently
        installed prometheus-operator CRD version, rather than a vendored
        copy that can drift. Only the `spec` subtree is returned — `status`
        and `metadata` are not authored by this feature.

        Returns:
            The `spec` property schema as a plain dict.

        Raises:
            KubernetesNotFoundError: if the CRD is not installed in the cluster.
            KubernetesClientError: on any other API error.
        """
        raw = await self._read_prometheus_rule_crd()
        versions: list[dict[str, Any]] = raw.get("spec", {}).get("versions", [])
        version = next(
            (v for v in versions if v.get("storage")),
            versions[0] if versions else {},
        )
        schema: dict[str, Any] = version.get("schema", {}).get("openAPIV3Schema", {})
        spec_schema: dict[str, Any] = schema.get("properties", {}).get("spec", {})
        return spec_schema

    async def get_prometheus_operator_version(self) -> str | None:
        """Return the prometheus-operator version that installed the PrometheusRule CRD.

        Reads the `operator.prometheus.io/version` annotation as written
        (e.g. `"0.89.0"`). No parsing and no policy is applied here; the MCP
        handlers decide whether the version is supported.

        Returns:
            The annotation value, or `None` when the annotation is absent.

        Raises:
            KubernetesNotFoundError: if the CRD is not installed in the cluster.
            KubernetesClientError: on any other API error.
        """
        crd = await self._read_prometheus_rule_crd()
        annotations = crd.get("metadata", {}).get("annotations") or {}
        return annotations.get(PROMETHEUS_OPERATOR_VERSION_ANNOTATION)
