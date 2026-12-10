"""Tests for the prometheus-operator version check (`require_supported_operator_version`).

Glossary
- Operator: the Prometheus Operator, a program in Kubernetes that passes alert rules to Prometheus.
- Operator version: three numbers, for example `0.92.1`. Only the first two (`0.92`) are checked.
- Rule definition (CRD): tells Kubernetes what an alert rule may contain.
  Full name: `prometheusrules.monitoring.coreos.com`.
- Version label (annotation): the tag `operator.prometheus.io/version` on the rule definition.
  Its value is the operator version, for example `0.89.0`.
- Version check: our function `require_supported_operator_version`. It allows only `0.89`-`0.94`.
- Operator client (`PrometheusOperatorClient`): our code that reads alert rules and the version.
- Fake (mock): a stand-in for a real part. It gives answers we choose and remembers its calls.
- Message channel to the AI (`ctx`): the way our code sends info and error messages to the AI.
- Error code: the short error name the AI receives, for example `unsupported_operator_version`.
"""

from unittest.mock import AsyncMock

import pytest

from mcp_controller.bng.common import require_supported_operator_version
from mcp_controller.core.kubernetes_client import KubernetesNotFoundError
from mcp_controller.core.prometheus_operator_client import PrometheusOperatorClient
from mcp_controller.core.types import ErrorResponse


def _make_mock_prom_op(operator_version: str | None) -> AsyncMock:
    """Build a mock `PrometheusOperatorClient` that reports `operator_version`."""
    prom_op = AsyncMock(spec=PrometheusOperatorClient)
    prom_op.get_prometheus_operator_version.return_value = operator_version
    return prom_op


class TestRequireSupportedOperatorVersion:
    """Tests for `require_supported_operator_version`."""

    @pytest.mark.parametrize(
        "version",
        ["0.89.0", "0.89.3", "0.92.1", "0.94.2", "0.94.99", "v0.94.0-rc.1"],
        ids=lambda v: v,
    )
    async def test_accepts_supported_versions(self, mock_ctx: AsyncMock, version: str) -> None:
        """A version from 0.89 to 0.94 is accepted.

        Before:
            The fake operator client gives a supported operator version.
        What to check:
            Run the version check.
        Expected result:
            The same version text comes back; no error message is sent to the AI.

        Args:
            mock_ctx: Fake message channel to the AI (`ctx`).
            version: Allowed version; parametrized: `0.89.0`, `0.89.3`, `0.92.1`, `0.94.2`,
                `0.94.99`, `v0.94.0-rc.1`.
        """
        prom_op = _make_mock_prom_op(version)

        result = await require_supported_operator_version(prom_op, mock_ctx)

        assert result == version
        mock_ctx.error.assert_not_awaited()

    @pytest.mark.parametrize(
        "version",
        ["0.88.9", "0.95.0", "1.0.0"],
        ids=lambda v: v,
    )
    async def test_rejects_out_of_range_versions(self, mock_ctx: AsyncMock, version: str) -> None:
        """A version below 0.89 or above 0.94 is refused.

        Before:
            The fake operator client gives an operator version outside 0.89 to 0.94.
        What to check:
            Run the version check.
        Expected result:
            Error code `unsupported_operator_version`; the text names the installed version and
            "0.89.x to 0.94.x".

        Args:
            mock_ctx: Fake message channel to the AI (`ctx`).
            version: Version outside the range; parametrized: `0.88.9`, `0.95.0`, `1.0.0`.
        """
        prom_op = _make_mock_prom_op(version)

        with pytest.raises(ErrorResponse) as exc_info:
            await require_supported_operator_version(prom_op, mock_ctx)

        assert exc_info.value.error == "unsupported_operator_version"
        assert version in exc_info.value.detail
        assert "0.89.x to 0.94.x" in exc_info.value.detail

    async def test_rejects_missing_annotation(self, mock_ctx: AsyncMock) -> None:
        """A rule definition without the version label is refused.

        Before:
            The fake operator client answers "nothing" (`None`, no version label).
        What to check:
            Run the version check.
        Expected result:
            `unsupported_operator_version`; the text names the version label and the rule
            definition.

        Args:
            mock_ctx: Fake message channel to the AI (`ctx`).
        """
        prom_op = _make_mock_prom_op(None)

        with pytest.raises(ErrorResponse) as exc_info:
            await require_supported_operator_version(prom_op, mock_ctx)

        assert exc_info.value.error == "unsupported_operator_version"
        assert "operator.prometheus.io/version" in exc_info.value.detail
        assert "prometheusrules.monitoring.coreos.com" in exc_info.value.detail

    @pytest.mark.parametrize(
        "version",
        ["", "latest", "0.x"],
        ids=["empty", "latest", "0.x"],
    )
    async def test_rejects_unparseable_version(self, mock_ctx: AsyncMock, version: str) -> None:
        """A version label that is not a version number is refused.

        Before:
            The fake operator client gives a version text that is not a version number.
        What to check:
            Run the version check.
        Expected result:
            `unsupported_operator_version`, no crash.

        Args:
            mock_ctx: Fake message channel to the AI (`ctx`).
            version: Text that is not a version; parametrized: empty text, `latest`, `0.x`.
        """
        prom_op = _make_mock_prom_op(version)

        with pytest.raises(ErrorResponse) as exc_info:
            await require_supported_operator_version(prom_op, mock_ctx)

        assert exc_info.value.error == "unsupported_operator_version"

    async def test_maps_kubernetes_errors(self, mock_ctx: AsyncMock) -> None:
        """A Kubernetes error while reading the version keeps its own error code.

        Before:
            The fake operator client fails with "not found" (rule definition missing).
        What to check:
            Run the version check.
        Expected result:
            Error code `not_found`, not `unsupported_operator_version`.

        Args:
            mock_ctx: Fake message channel to the AI (`ctx`).
        """
        prom_op = AsyncMock(spec=PrometheusOperatorClient)
        prom_op.get_prometheus_operator_version.side_effect = KubernetesNotFoundError(
            "CustomResourceDefinition prometheusrules.monitoring.coreos.com not found"
        )

        with pytest.raises(ErrorResponse) as exc_info:
            await require_supported_operator_version(prom_op, mock_ctx)

        assert exc_info.value.error == "not_found"
