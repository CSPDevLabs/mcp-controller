"""Tests for KubernetesClient schema validation error handling.

Glossary
- Kubernetes: the system that runs our programs and stores their settings as objects.
- Namespace: a named folder inside Kubernetes. Every object lives in one namespace. These tests
  use the names `nok-bng` and `ghost` (`ghost` does not exist).
- Object: one item stored in Kubernetes, for example one alert rule. Each object has a name,
  a namespace, labels and a content part.
- Labels: short `key: value` tags on an object, for example `role: alert-rules`. Other programs
  use labels to find objects.
- Rule definition (CRD): a description that tells Kubernetes what an alert-rule object may
  contain. Its full name is `prometheusrules.monitoring.coreos.com`.
- Version label (annotation): a tag on the rule definition, `operator.prometheus.io/version`.
  Its value is the version of the operator that installed the definition, for example `0.89.0`.
- Flux: a program that keeps some objects in Kubernetes equal to a copy stored in Git (a file
  store with history). If we change such an object, Flux undoes our change. We call these
  objects "managed by Flux". They carry a label that starts with `kustomize.toolkit.fluxcd.io/`.
- Alert rule (`PrometheusRule`): a Kubernetes object that holds groups of rules for Prometheus.
- Manifest: the text of an object, written in YAML (a simple text format with keys, values and
  indentation).
- Kubernetes client (`KubernetesClient`): our general code that talks to Kubernetes. It knows
  nothing special about alert rules.
- Trial run (dry-run): we send the rule to Kubernetes with "check only, do not save".
  Kubernetes reports mistakes; nothing is stored.
- Fake (mock): a stand-in for a real part. It gives answers we choose and remembers how it was
  called. Kubernetes itself is always faked, so no real cluster is needed.
- Wrong-shape error (`KubernetesSchemaError`): our error when data from Kubernetes does not
  have the expected structure.
"""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from kubernetes_asyncio.client.rest import ApiException
from pydantic import ValidationError

from mcp_controller.core.kubernetes_client import (
    KubernetesBadRequestError,
    KubernetesClient,
    KubernetesClientError,
    KubernetesNamespaceNotFoundError,
    KubernetesNotFoundError,
    KubernetesPermissionError,
    KubernetesSchemaError,
    is_flux_managed,
)
from mcp_controller.core.prometheus_operator_client import PROMETHEUS_RULE


# A spec.address that is not a string — triggers Pydantic ValidationError.
MALFORMED_DEVICE_ITEM = {"spec": {"address": [], "hostname": "x"}}
MALFORMED_HOST_ITEM = {"spec": {"address": [], "hostname": "x"}}


@pytest.fixture
def k8s():
    return KubernetesClient(namespace="test")


class TestSchemaErrorOnList:
    """list_* methods must wrap ValidationError in KubernetesSchemaError."""

    async def test_list_network_device_targets(self, k8s: KubernetesClient) -> None:
        with patch.object(
            k8s, "list_custom_objects", new_callable=AsyncMock, return_value=[MALFORMED_DEVICE_ITEM]
        ):
            with pytest.raises(KubernetesSchemaError) as exc_info:
                await k8s.list_network_device_targets()

            assert isinstance(exc_info.value.__cause__, ValidationError)
            assert isinstance(exc_info.value, KubernetesClientError)

    async def test_list_network_host_targets(self, k8s: KubernetesClient) -> None:
        with patch.object(
            k8s, "list_custom_objects", new_callable=AsyncMock, return_value=[MALFORMED_HOST_ITEM]
        ):
            with pytest.raises(KubernetesSchemaError) as exc_info:
                await k8s.list_network_host_targets()

            assert isinstance(exc_info.value.__cause__, ValidationError)
            assert isinstance(exc_info.value, KubernetesClientError)


class TestSchemaErrorOnGet:
    """get_* methods must wrap ValidationError in KubernetesSchemaError."""

    async def test_get_network_device_target(self, k8s: KubernetesClient) -> None:
        with patch.object(
            k8s,
            "get_custom_object",
            new_callable=AsyncMock,
            return_value=MALFORMED_DEVICE_ITEM,
        ):
            with pytest.raises(KubernetesSchemaError) as exc_info:
                await k8s.get_network_device_target("bng1")

            assert isinstance(exc_info.value.__cause__, ValidationError)
            assert isinstance(exc_info.value, KubernetesClientError)

    async def test_get_network_host_target(self, k8s: KubernetesClient) -> None:
        with patch.object(
            k8s,
            "get_custom_object",
            new_callable=AsyncMock,
            return_value=MALFORMED_HOST_ITEM,
        ):
            with pytest.raises(KubernetesSchemaError) as exc_info:
                await k8s.get_network_host_target("host1")

            assert isinstance(exc_info.value.__cause__, ValidationError)
            assert isinstance(exc_info.value, KubernetesClientError)


class TestCheckNamespaceExists:
    """Tests for `check_namespace_exists`."""

    async def test_raises_on_404(self, k8s: KubernetesClient) -> None:
        """Should raise `KubernetesNamespaceNotFoundError` for missing namespace."""
        mock_core = AsyncMock()
        mock_core.read_namespace = AsyncMock(
            side_effect=ApiException(status=404, reason="Not Found")
        )
        k8s._core_v1 = mock_core
        k8s._custom_objects = AsyncMock()  # skip _ensure_connected

        with pytest.raises(KubernetesNamespaceNotFoundError):
            await k8s.check_namespace_exists("ghost")

    async def test_raises_permission_error_on_403(self, k8s: KubernetesClient) -> None:
        """Should raise `KubernetesPermissionError` for RBAC denial."""
        mock_core = AsyncMock()
        mock_core.read_namespace = AsyncMock(
            side_effect=ApiException(status=403, reason="Forbidden")
        )
        k8s._core_v1 = mock_core
        k8s._custom_objects = AsyncMock()

        with pytest.raises(KubernetesPermissionError):
            await k8s.check_namespace_exists("secret-ns")

    async def test_passes_for_existing_namespace(self, k8s: KubernetesClient) -> None:
        """Should not raise when the namespace exists."""
        mock_core = AsyncMock()
        mock_core.read_namespace = AsyncMock(return_value={"metadata": {"name": "nok"}})
        k8s._core_v1 = mock_core
        k8s._custom_objects = AsyncMock()

        await k8s.check_namespace_exists("nok")  # should not raise


# ---------------------------------------------------------------------------
# is_flux_managed()
# ---------------------------------------------------------------------------


class TestIsFluxManaged:
    """Unit tests for the `is_flux_managed` helper."""

    def test_none_labels(self) -> None:
        assert is_flux_managed(None) is False

    def test_empty_labels(self) -> None:
        assert is_flux_managed({}) is False

    def test_no_flux_labels(self) -> None:
        assert is_flux_managed({"role": "alert-rules"}) is False

    def test_flux_name_label(self) -> None:
        labels = {"kustomize.toolkit.fluxcd.io/name": "prometheus-rules"}
        assert is_flux_managed(labels) is True

    def test_flux_namespace_label(self) -> None:
        labels = {
            "role": "alert-rules",
            "kustomize.toolkit.fluxcd.io/namespace": "flux-system",
        }
        assert is_flux_managed(labels) is True


# ---------------------------------------------------------------------------
# dry_run_create_custom_object: HTTP 400 mapping
# ---------------------------------------------------------------------------


class TestDryRunCreateCustomObjectBadRequest:
    """HTTP 400 from a dry-run create maps to `KubernetesBadRequestError`."""

    async def test_raises_bad_request_on_invalid_manifest(self, k8s: KubernetesClient) -> None:
        """A refused trial run gives a bad-request error with the explanation from Kubernetes.

        Before:
            The connection to Kubernetes answers "400 Bad Request" with the explanation "...cannot
            unmarshal string into Go value of type v1.Time".
        What to check:
            The Kubernetes client makes a trial run of an alert rule named `x` in `nok-bng`.
        Expected result:
            A bad-request error whose text starts with "PrometheusRule manifest is invalid:" and
            contains "cannot unmarshal string".

        Args:
            k8s: Real Kubernetes client; its connection to Kubernetes is replaced by a fake.
        """
        api_exc = ApiException(status=400, reason="Bad Request")
        api_exc.body = (
            '{"kind":"Status","apiVersion":"v1","status":"Failure",'
            '"message":"PrometheusRule in version \\"v1\\" cannot be handled as a '
            'PrometheusRule: json: cannot unmarshal string into Go value of type '
            'v1.Time","code":400}'
        )
        mock_api = AsyncMock()
        mock_api.create_namespaced_custom_object = AsyncMock(side_effect=api_exc)
        k8s._custom_objects = mock_api

        with pytest.raises(KubernetesBadRequestError, match="cannot unmarshal string") as exc_info:
            await k8s.dry_run_create_custom_object(
                PROMETHEUS_RULE, {"metadata": {"name": "x"}}, namespace="nok-bng"
            )

        assert str(exc_info.value).startswith("PrometheusRule manifest is invalid:")

    async def test_raises_bad_request_falls_back_to_reason_without_body(
        self, k8s: KubernetesClient
    ) -> None:
        """Without an explanation from Kubernetes, the error uses the short HTTP reason.

        Before:
            The connection to Kubernetes answers "400 Bad Request" with no explanation text.
        What to check:
            The Kubernetes client makes a trial run of an alert rule named `x` in `nok-bng`.
        Expected result:
            A bad-request error that contains "Bad Request".

        Args:
            k8s: Real Kubernetes client; its connection to Kubernetes is replaced by a fake.
        """
        mock_api = AsyncMock()
        mock_api.create_namespaced_custom_object = AsyncMock(
            side_effect=ApiException(status=400, reason="Bad Request")
        )
        k8s._custom_objects = mock_api

        with pytest.raises(KubernetesBadRequestError, match="Bad Request"):
            await k8s.dry_run_create_custom_object(
                PROMETHEUS_RULE, {"metadata": {"name": "x"}}, namespace="nok-bng"
            )


# ---------------------------------------------------------------------------
# read_custom_resource_definition
# ---------------------------------------------------------------------------


class TestReadCustomResourceDefinition:
    """Tests for the generic `read_custom_resource_definition`."""

    CRD_NAME = "prometheusrules.monitoring.coreos.com"

    def _prime_connected(self, k8s: KubernetesClient, read: AsyncMock) -> MagicMock:
        """Bypass `_ensure_connected` by pre-populating the lazy-init slots."""
        k8s._custom_objects = AsyncMock()  # marks the client as "connected"
        mock_apiextensions = AsyncMock()
        mock_apiextensions.read_custom_resource_definition = read
        k8s._apiextensions = mock_apiextensions
        mock_api_client = MagicMock()
        k8s._api_client = mock_api_client
        return mock_api_client

    async def test_returns_sanitized_crd_dict(self, k8s: KubernetesClient) -> None:
        """The rule definition is read by its full name and comes back as plain data.

        Before:
            The connection to Kubernetes is replaced by a fake that returns a definition object; the
            converter (the part that turns it into plain data) returns data with version label
            `0.89.0`.
        What to check:
            Read the definition `prometheusrules.monitoring.coreos.com` by name.
        Expected result:
            The plain data comes back unchanged; Kubernetes was asked with exactly this name; the
            converter was used once, on that object.

        Args:
            k8s: Real Kubernetes client; its connection to Kubernetes is replaced by a fake.
        """
        crd_object = object()
        raw_crd = {
            "metadata": {
                "name": self.CRD_NAME,
                "annotations": {"operator.prometheus.io/version": "0.89.0"},
            }
        }
        read = AsyncMock(return_value=crd_object)
        api_client = self._prime_connected(k8s, read)
        api_client.sanitize_for_serialization = MagicMock(return_value=raw_crd)

        result = await k8s.read_custom_resource_definition(self.CRD_NAME)

        assert result == raw_crd
        read.assert_awaited_once_with(name=self.CRD_NAME)
        api_client.sanitize_for_serialization.assert_called_once_with(crd_object)

    async def test_raises_not_found_on_404(self, k8s: KubernetesClient) -> None:
        """A missing rule definition gives a "not found" error with the definition name.

        Before:
            The connection to Kubernetes is replaced by a fake that answers "404 Not Found".
        What to check:
            Read the definition `prometheusrules.monitoring.coreos.com` by name.
        Expected result:
            A "not found" error whose text contains the definition name.

        Args:
            k8s: Real Kubernetes client; its connection to Kubernetes is replaced by a fake.
        """
        read = AsyncMock(side_effect=ApiException(status=404, reason="Not Found"))
        self._prime_connected(k8s, read)

        with pytest.raises(KubernetesNotFoundError, match=self.CRD_NAME):
            await k8s.read_custom_resource_definition(self.CRD_NAME)

    async def test_raises_client_error_on_other_status(self, k8s: KubernetesClient) -> None:
        """Any other HTTP error gives a general error with the HTTP status.

        Before:
            The connection to Kubernetes is replaced by a fake that answers "500 Internal Server
            Error".
        What to check:
            Read the definition `prometheusrules.monitoring.coreos.com` by name.
        Expected result:
            A general error containing "HTTP 500"; it is not a "not found" error.

        Args:
            k8s: Real Kubernetes client; its connection to Kubernetes is replaced by a fake.
        """
        read = AsyncMock(
            side_effect=ApiException(status=500, reason="Internal Server Error")
        )
        self._prime_connected(k8s, read)

        with pytest.raises(KubernetesClientError, match="HTTP 500") as exc_info:
            await k8s.read_custom_resource_definition(self.CRD_NAME)

        assert not isinstance(exc_info.value, KubernetesNotFoundError)
