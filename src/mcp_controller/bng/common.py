"""Shared helpers for BNG MCP resources and tools."""

import json
import logging
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import NoReturn

from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.exceptions import ResourceError
from mcp.server.fastmcp.server import Context

from mcp_controller.bng.types import MetricsAvailable, QueryWindow, SeriesStats, TargetSummary
from mcp_controller.core.k8s_types import NetworkDeviceTarget, NetworkHostTarget
from mcp_controller.core.prometheus_operator_types import Prometheus, PrometheusRule
from mcp_controller.core.types import ErrorResponse, MetricResult
from mcp_controller.core.kubernetes_client import (
    KubernetesBadRequestError,
    KubernetesClientError,
    KubernetesNamespaceNotFoundError,
    KubernetesNotFoundError,
    KubernetesPermissionError,
    KubernetesSchemaError,
)
from mcp_controller.core.prometheus_client import (
    PrometheusClient,
    PrometheusClientError,
    PrometheusHTTPError,
)
from mcp_controller.core.prometheus_operator_client import (
    MAX_SUPPORTED_OPERATOR_VERSION,
    MIN_SUPPORTED_OPERATOR_VERSION,
    PROMETHEUS_OPERATOR_VERSION_ANNOTATION,
    PROMETHEUS_RULE_CRD_NAME,
    PrometheusOperatorClient,
)

logger = logging.getLogger(__name__)


async def _raise_resource_error(
    uri: str,
    exc: KubernetesClientError | PrometheusClientError | NotImplementedError,
    ctx: Context | None = None,
) -> NoReturn:
    """Classify a K8s or Prometheus error and raise a `ResourceError`.

    Resource-facing counterpart of `_raise_k8s_error`: logs the error,
    optionally notifies the MCP client, and raises `ResourceError` so
    FastMCP surfaces it as a proper resource read failure rather than
    returning an error payload as content.

    Args:
        uri: The resource URI that failed (for context in the message).
        exc: The caught `KubernetesClientError` (or subclass), a
            `PrometheusClientError` (or subclass), or a `NotImplementedError`
            for capabilities not yet available.
        ctx: Optional MCP request context for client-visible error messages.

    Raises:
        ResourceError: always raised with a structured JSON error message.
    """
    if isinstance(exc, NotImplementedError):
        category = "not_implemented"
    elif isinstance(exc, KubernetesBadRequestError):
        category = "bad_request"
    elif isinstance(exc, KubernetesNamespaceNotFoundError):
        category = "namespace_not_found"
    elif isinstance(exc, KubernetesNotFoundError):
        category = "not_found"
    elif isinstance(exc, KubernetesPermissionError):
        category = "permission_denied"
    elif isinstance(exc, KubernetesSchemaError):
        category = "schema_validation"
    elif isinstance(exc, PrometheusHTTPError) and exc.status_code == 400:
        category = "invalid_query"
    elif isinstance(exc, PrometheusClientError):
        category = "prometheus_error"
    else:
        category = "api_error"

    detail = str(exc)
    logger.error("%s: %s (%s)", uri, detail, category)
    if ctx is not None:
        await ctx.error(f"{uri}: {detail}")

    raise ResourceError(
        ErrorResponse(error=category, detail=detail, uri=uri).model_dump_json(
            exclude_none=True, indent=2
        )
    ) from exc


async def _raise_k8s_error(
    uri: str,
    exc: KubernetesClientError | NotImplementedError,
    ctx: Context | None = None,
) -> NoReturn:
    """Classify a K8s error and raise a structured `ErrorResponse`.

    Tool-facing counterpart of `_raise_resource_error`: logs the error,
    optionally notifies the MCP client, and raises an `ErrorResponse`
    exception.  FastMCP catches the exception and produces a
    ``CallToolResult(isError=True)`` automatically.

    Args:
        uri: The resource URI that failed (for context in the message).
        exc: The caught `KubernetesClientError` (or subclass), or a
            `NotImplementedError` for capabilities not yet available.
        ctx: Optional MCP request context for client-visible error messages.

    Raises:
        ErrorResponse: always raised with `error`, `detail`, and `uri` fields.
    """
    if isinstance(exc, NotImplementedError):
        category = "not_implemented"
    elif isinstance(exc, KubernetesBadRequestError):
        category = "bad_request"
    elif isinstance(exc, KubernetesNamespaceNotFoundError):
        category = "namespace_not_found"
    elif isinstance(exc, KubernetesNotFoundError):
        category = "not_found"
    elif isinstance(exc, KubernetesPermissionError):
        category = "permission_denied"
    elif isinstance(exc, KubernetesSchemaError):
        category = "schema_validation"
    else:
        category = "api_error"

    detail = str(exc)
    logger.error("%s: %s (%s)", uri, detail, category)
    if ctx is not None:
        await ctx.error(f"{uri}: {detail}")

    raise ErrorResponse(error=category, detail=detail, uri=uri) from exc


# Prometheus Operator version gate for rule authoring.
# -------------------------------------------------------------------------------------------------

# Leading `v` optional; patch and any suffix (`.2`, `-rc.1`) are ignored.
_OPERATOR_VERSION_RE = re.compile(r"^v?(\d+)\.(\d+)(?:[.\-+].*)?$")


def parse_operator_version(version: str) -> tuple[int, int] | None:
    """Parse a prometheus-operator version string into `(major, minor)`.

    Args:
        version: Annotation value, e.g. `"0.89.0"`, `"v0.94.0-rc.1"`.

    Returns:
        `(major, minor)`, or `None` when the string is not a version.
    """
    match = _OPERATOR_VERSION_RE.match(version.strip())
    if match is None:
        return None
    return int(match.group(1)), int(match.group(2))


async def require_supported_operator_version(
    prom_op: PrometheusOperatorClient, ctx: Context
) -> str:
    """Return the installed prometheus-operator version if rule authoring supports it.

    Reads the `operator.prometheus.io/version` annotation from the
    PrometheusRule CRD and compares its major.minor against
    `MIN_SUPPORTED_OPERATOR_VERSION` and `MAX_SUPPORTED_OPERATOR_VERSION`
    (both inclusive). A missing or unparseable annotation is refused.

    Args:
        prom_op: Prometheus Operator client.
        ctx:     MCP request context for client-visible error messages.

    Returns:
        The annotation value as written, e.g. `"0.89.0"`.

    Raises:
        ErrorResponse: `unsupported_operator_version` when the version is
            outside the supported range, missing, or unparseable; or the
            `_raise_k8s_error` category when the CRD cannot be read.
    """
    uri = PROMETHEUS_RULE_CRD_NAME
    try:
        version = await prom_op.get_prometheus_operator_version()
    except KubernetesClientError as exc:
        await _raise_k8s_error(uri, exc, ctx)

    lo_major, lo_minor = MIN_SUPPORTED_OPERATOR_VERSION
    hi_major, hi_minor = MAX_SUPPORTED_OPERATOR_VERSION
    supported = f"rule authoring supports {lo_major}.{lo_minor}.x to {hi_major}.{hi_minor}.x"

    if version is None:
        detail = (
            f"annotation {PROMETHEUS_OPERATOR_VERSION_ANNOTATION} missing on "
            f"{PROMETHEUS_RULE_CRD_NAME}; {supported}"
        )
    else:
        parsed = parse_operator_version(version)
        if parsed is None:
            detail = (
                f"annotation {PROMETHEUS_OPERATOR_VERSION_ANNOTATION}={version!r} on "
                f"{PROMETHEUS_RULE_CRD_NAME} is not a version; {supported}"
            )
        elif MIN_SUPPORTED_OPERATOR_VERSION <= parsed <= MAX_SUPPORTED_OPERATOR_VERSION:
            return version
        else:
            detail = f"prometheus-operator {version} is installed; {supported}"

    logger.error("%s: unsupported_operator_version — %s", uri, detail)
    await ctx.error(f"{uri}: {detail}")
    raise ErrorResponse(error="unsupported_operator_version", detail=detail)


# Mapping from duration suffix to `timedelta` keyword argument.
_DURATION_UNITS: dict[str, str] = {
    "s": "seconds",
    "sec": "seconds",
    "second": "seconds",
    "seconds": "seconds",
    "m": "minutes",
    "min": "minutes",
    "minute": "minutes",
    "minutes": "minutes",
    "h": "hours",
    "hr": "hours",
    "hour": "hours",
    "hours": "hours",
    "d": "days",
    "day": "days",
    "days": "days",
    "w": "weeks",
    "wk": "weeks",
    "week": "weeks",
    "weeks": "weeks",
}

# Canonical Prometheus suffix for each alias.
# Prometheus accepts only: s, m, h, d, w, y.
_PROMETHEUS_SUFFIX: dict[str, str] = {
    "s": "s",
    "sec": "s",
    "second": "s",
    "seconds": "s",
    "m": "m",
    "min": "m",
    "minute": "m",
    "minutes": "m",
    "h": "h",
    "hr": "h",
    "hour": "h",
    "hours": "h",
    "d": "d",
    "day": "d",
    "days": "d",
    "w": "w",
    "wk": "w",
    "week": "w",
    "weeks": "w",
}


def parse_duration(value: str) -> tuple[timedelta, str]:
    """Parse a Prometheus-style or human-friendly duration into a `timedelta`.

    Accepts shorthand (`"5m"`, `"1h"`, `"30s"`) and human-friendly forms
    (`"5min"`, `"2hours"`, `"7days"`, `"1week"`).  Case-insensitive.
    Fractional values are supported (e.g. `"1.5h"`).

    The second element of the returned tuple is the value normalized to
    a Prometheus-compatible duration string (e.g. `"30sec"` becomes
    `"30s"`, `"2hours"` becomes `"2h"`).

    Args:
        value: Duration string to parse.

    Returns:
        A `(timedelta, prometheus_duration)` tuple.

    Raises:
        ValueError: If the string cannot be parsed (missing number or
            unknown unit suffix).
    """
    normalized = value.strip().lower()
    i = 0
    while i < len(normalized) and (normalized[i].isdigit() or normalized[i] == "."):
        i += 1
    num_str = normalized[:i]
    unit = normalized[i:]
    if not num_str or unit not in _DURATION_UNITS:
        raise ValueError(f"Cannot parse duration '{value}': unknown unit '{unit}'")
    delta = timedelta(**{_DURATION_UNITS[unit]: float(num_str)})
    prom_str = f"{num_str}{_PROMETHEUS_SUFFIX[unit]}"
    return delta, prom_str


def parse_start_time(value: str) -> datetime:
    """Parse and validate an ISO 8601 start-time string.

    The value must be a valid ISO 8601 datetime that is timezone-aware
    and not in the future.

    Args:
        value: ISO 8601 datetime string, e.g. `"2026-04-07T12:00:00+00:00"`.

    Returns:
        A timezone-aware `datetime` in UTC.

    Raises:
        ValueError: If the string is not valid ISO 8601, is naive
            (missing timezone), or represents a future timestamp.
    """
    try:
        dt = datetime.fromisoformat(value)
    except (ValueError, TypeError) as exc:
        raise ValueError(f"Cannot parse start_time '{value}': {exc}") from exc

    if dt.tzinfo is None:
        raise ValueError(
            f"start_time '{value}' must include a timezone offset (e.g. '+00:00' or 'Z')"
        )

    dt_utc = dt.astimezone(timezone.utc)
    if dt_utc > datetime.now(tz=timezone.utc):
        raise ValueError(f"start_time '{value}' is in the future")

    return dt_utc


def resolve_query_window(
    interval: str,
    step: str,
    device: str,
    start_time: str = "",
) -> QueryWindow:
    """Resolve interval, step, and optional start_time into a `QueryWindow`.

    Parses Prometheus-style duration strings and computes the query
    time range, raising a typed `ErrorResponse` on any parse failure.

    Args:
        interval: Lookback window duration (e.g. `"1h"`, `"30m"`).
        step: Query resolution step (e.g. `"1m"`, `"15s"`).
        device: Device identifier used in error context.
        start_time: Optional ISO 8601 start time. When empty the
            window ends at `now`.

    Returns:
        `QueryWindow` with `prom_interval`, `prom_step`,
        `start_dt`, and `end_dt`.

    Raises:
        ErrorResponse: on invalid `interval`, `step`, or `start_time`.
    """
    try:
        delta, prom_interval = parse_duration(interval)
    except ValueError as exc:
        raise ErrorResponse(
            error="invalid_interval",
            detail=f"Cannot parse interval '{interval}'",
            device=device,
            interval=interval,
        ) from exc

    try:
        _, prom_step = parse_duration(step)
    except ValueError as exc:
        raise ErrorResponse(
            error="invalid_step",
            detail=f"Cannot parse step '{step}'",
            device=device,
            interval=interval,
        ) from exc

    if start_time:
        try:
            start_dt = parse_start_time(start_time)
        except ValueError as exc:
            raise ErrorResponse(
                error="invalid_start_time",
                detail=f"Cannot parse start_time '{start_time}'",
                device=device,
                interval=interval,
            ) from exc
        end_dt = start_dt + delta
    else:
        end_dt = datetime.now(tz=timezone.utc)
        start_dt = end_dt - delta

    return QueryWindow(
        prom_interval=prom_interval,
        prom_step=prom_step,
        start_dt=start_dt,
        end_dt=end_dt,
    )


def resolve_device_source(device: str, default_namespace: str) -> str:
    """Normalize a device identifier into a Prometheus `source` label value.

    gNMIc targets use `namespace/name` as the source label (e.g.
    `"nok-bng/clab-sros-bngt-bng1"`).  Callers may supply either form:

    - ``"clab-sros-bngt-bng1"`` → ``"nok-bng/clab-sros-bngt-bng1"``
      (default namespace prepended)
    - ``"nok-bng/clab-sros-bngt-bng1"`` → returned unchanged

    Args:
        device: Device name, with or without a namespace prefix.
        default_namespace: Namespace to prepend when `device` has none.

    Returns:
        Fully qualified ``namespace/name`` string.
    """
    if "/" in device:
        return device
    return f"{default_namespace}/{device}"


async def verify_device_target(device_source: str, mcp: FastMCP) -> None:
    """Verify that a device exists by reading the ``bng://targets/devices`` resource.

    Reads the static ``bng://targets/devices`` resource via the MCP server
    and checks that a target with the expected name and namespace is present.
    The static resource lists all ``NetworkDeviceTarget`` CRs in the
    controller's default namespace, which is the expected scope for device
    metric queries.

    Args:
        device_source: Fully qualified ``namespace/name`` string
            (output of `resolve_device_source`).
        mcp: The FastMCP server instance used to read registered resources.

    Raises:
        KubernetesNotFoundError: if the device is not found, or if the
            returned ``ObjectMeta.namespace`` does not match the expected
            namespace.
        KubernetesClientError: on any K8s backend error reported by
            the resource handler.
    """
    namespace, name = device_source.split("/", 1)

    try:
        results = await mcp.read_resource("bng://targets/devices")
    except ResourceError as exc:
        raise KubernetesClientError(str(exc)) from exc

    content_parts = [r.content for r in results if isinstance(r.content, str)]
    content = "\n".join(content_parts)

    if not content:
        raise KubernetesNotFoundError(
            f"NetworkDeviceTarget '{name}' not found in namespace '{namespace}'"
        )

    data = json.loads(content)

    for target in data:
        meta = target.get("metadata", {})
        if meta.get("name") == name and meta.get("namespace") == namespace:
            return

    raise KubernetesNotFoundError(
        f"NetworkDeviceTarget '{name}' not found in namespace '{namespace}'"
    )


async def prepare_device(device: str, k8s_namespace: str, mcp: FastMCP, ctx: Context) -> str:
    """Resolve and verify a device identifier.

    Normalizes `device` to a fully-qualified `namespace/name` source label,
    logs when the name is adjusted, and verifies the device exists in the
    registered targets.

    Args:
        device: Device name, with or without a namespace prefix.
        k8s_namespace: Default namespace used when `device` has none.
        mcp: The FastMCP server instance used to verify the target.
        ctx: MCP request context for client-visible progress messages.

    Returns:
        Fully qualified `namespace/name` source label string.

    Raises:
        ErrorResponse: if the device is not found in the registered targets.
    """
    resolved = resolve_device_source(device, k8s_namespace)
    if resolved != device:
        logger.info("Device name resolved: %r -> %r", device, resolved)
        await ctx.info(f"Device name resolved: {device!r} → {resolved!r}")
    try:
        await verify_device_target(resolved, mcp)
    except KubernetesClientError as exc:
        raise ErrorResponse(
            error="device_not_found",
            detail=str(exc),
            device=resolved,
        ) from exc
    return resolved


async def verify_device_metric(metric: str, mcp: FastMCP) -> None:
    """Verify that a metric name is listed by the ``bng://metrics/available`` resource.

    Only names in ``device_metrics`` are accepted: rule-generated series
    (``ALERTS``) and scrape housekeeping (``up``, ``scrape_*``) are not device
    telemetry. A name from this allow-list is also a valid PromQL identifier,
    so it can be placed in a query without further escaping.

    Args:
        metric: Metric name supplied by the caller.
        mcp: The FastMCP server instance used to read registered resources.

    Raises:
        ErrorResponse: with `error="unknown_metric"` when the name is not in
            ``device_metrics``, or `error="prometheus_error"` when the
            resource cannot be read.
    """
    try:
        results = await mcp.read_resource("bng://metrics/available")
    except ResourceError as exc:
        raise ErrorResponse(
            error="prometheus_error",
            detail=f"Cannot read bng://metrics/available: {exc}",
        ) from exc

    content = "\n".join(r.content for r in results if isinstance(r.content, str))
    available = MetricsAvailable.model_validate_json(content)

    if metric not in available.device_metrics:
        raise ErrorResponse(
            error="unknown_metric",
            detail=(
                f"Metric {metric!r} is not a device metric. "
                "Read bng://metrics/available and pick a name from device_metrics."
            ),
        )


@dataclass(frozen=True, slots=True)
class SampleStats:
    """Summary statistics computed over metric sample values.

    All fields are `None` when the input series contains no samples.
    """

    count: int
    avg: float | None
    min: float | None
    max: float | None


def compute_sample_stats(result: MetricResult) -> SampleStats:
    """Compute count, average, min, and max over all samples in a `MetricResult`.

    Args:
        result: Prometheus range-query result containing zero or more series.

    Returns:
        `SampleStats` with aggregated statistics.  All stat fields are
        `None` when the result contains no samples.
    """
    values: list[float] = [sample.value for series in result.series for sample in series.samples]
    if not values:
        return SampleStats(count=0, avg=None, min=None, max=None)
    return SampleStats(
        count=len(values),
        avg=sum(values) / len(values),
        min=min(values),
        max=max(values),
    )


def compute_series_stats(result: MetricResult) -> list[SeriesStats]:
    """Compute count, average, min, max, and last value for each series in a `MetricResult`.

    Args:
        result: Prometheus range-query result containing zero or more series.

    Returns:
        One `SeriesStats` per series, in the same order as `result.series`.
        Stat fields are `None` for a series with no samples.
    """
    stats: list[SeriesStats] = []
    for series in result.series:
        values = [sample.value for sample in series.samples]
        if not values:
            stats.append(SeriesStats(labels=series.labels))
            continue
        stats.append(
            SeriesStats(
                labels=series.labels,
                sample_count=len(values),
                avg=sum(values) / len(values),
                min=min(values),
                max=max(values),
                last=values[-1],
            )
        )
    return stats


def _target_summary(target: NetworkDeviceTarget | NetworkHostTarget) -> TargetSummary:
    """Extract a flat summary from a device or host target CR.

    Args:
        target: A validated `NetworkDeviceTarget` or `NetworkHostTarget`.

    Returns:
        A `TargetSummary` with `name`, `address`, `hostname`, `kind`,
        `namespace`.
    """
    return TargetSummary(
        name=target.metadata.name if target.metadata else None,
        address=target.spec.address if target.spec else None,
        hostname=target.spec.hostname if target.spec else None,
        kind=target.kind,
        namespace=target.metadata.namespace if target.metadata else None,
    )


def _serialize_targets(targets: list[NetworkDeviceTarget] | list[NetworkHostTarget]) -> str:
    """Serialize a list of target CRs to JSON using Pydantic's `model_dump`.

    Args:
        targets: List of validated target models.

    Returns:
        Pretty-printed JSON string.
    """
    return json.dumps(
        [t.model_dump(mode="json", by_alias=True) for t in targets],
        indent=2,
    )


def _serialize_prometheus_rules(rules: list[PrometheusRule]) -> str:
    """Serialize a list of `PrometheusRule` CRs to JSON using Pydantic's `model_dump`.

    Args:
        rules: List of validated `PrometheusRule` models.

    Returns:
        Pretty-printed JSON string.
    """
    return json.dumps(
        [r.model_dump(mode="json", by_alias=True, exclude_none=True) for r in rules],
        indent=2,
    )


# Metric-name classification for the `bng://metrics/available` resource.
# -------------------------------------------------------------------------------------------------

_SCRAPE_META_EXACT = frozenset({"up"})
_SCRAPE_META_PREFIX = "scrape_"
_RULE_GENERATED_PREFIX = "ALERTS"


def classify_metric_names(names: list[str]) -> MetricsAvailable:
    """Split Prometheus `__name__` label values into device/rule/scrape-meta buckets.

    Args:
        names: All metric names returned by `PrometheusClient.label_values()`.

    Returns:
        `MetricsAvailable` with device telemetry separated from rule-generated
        series (`ALERTS`, `ALERTS_FOR_STATE`) and scrape housekeeping metrics
        (`up`, `scrape_*`), so the LLM does not mistake either for a signal.
    """
    device: list[str] = []
    rule_generated: list[str] = []
    scrape_meta: list[str] = []
    for name in names:
        if name in _SCRAPE_META_EXACT or name.startswith(_SCRAPE_META_PREFIX):
            scrape_meta.append(name)
        elif name.startswith(_RULE_GENERATED_PREFIX):
            rule_generated.append(name)
        else:
            device.append(name)
    return MetricsAvailable(
        device_metrics=device,
        rule_generated_metrics=rule_generated,
        scrape_meta_metrics=scrape_meta,
        total_count=len(names),
    )


# PrometheusRule selection matching for the create-alert-rule tool.
# -------------------------------------------------------------------------------------------------


def rule_matches_any_prometheus(
    rule_labels: dict[str, str],
    rule_namespace: str,
    prometheuses: list[Prometheus],
) -> bool:
    """Return whether any `Prometheus` instance would select and evaluate this rule.

    Mirrors prometheus-operator's `ruleSelector` semantics: an instance with
    no `ruleSelector` (or an empty `matchLabels`) selects no `PrometheusRule`
    objects at all. When `ruleNamespaceSelector` is unset, the operator
    restricts selection to the `Prometheus` object's own namespace; when it
    is set, this check cannot evaluate arbitrary namespace label selectors
    without extra API calls, so it conservatively treats the namespace as
    unconstrained (a possible match) rather than reporting a false negative.

    Args:
        rule_labels:    `metadata.labels` of the `PrometheusRule` being applied.
        rule_namespace: `metadata.namespace` of the `PrometheusRule` being applied.
        prometheuses:   All `Prometheus` CRs in the cluster.

    Returns:
        `True` if at least one instance would select this rule.
    """
    for prom in prometheuses:
        spec = prom.spec
        if spec is None or spec.rule_selector is None or not spec.rule_selector.match_labels:
            continue
        required = spec.rule_selector.match_labels
        if not all(rule_labels.get(k) == v for k, v in required.items()):
            continue
        if spec.rule_namespace_selector is None:
            prom_namespace = prom.metadata.namespace if prom.metadata else None
            if prom_namespace and prom_namespace != rule_namespace:
                continue
        return True
    return False


def _promql_error_detail(exc: PrometheusClientError, promql: str) -> tuple[str, str]:
    """Classify a Prometheus failure and build a self-correctable detail string.

    A `400` from Prometheus means the request itself was malformed —
    almost always the PromQL expression — and is fixable by the caller,
    unlike a connection or timeout failure. It is therefore reported under
    a distinct `invalid_query` category with the offending expression
    echoed back, so an LLM driving the tool can see what it actually sent
    and correct it rather than retrying the same broken query.

    Args:
        exc:    The caught Prometheus client exception.
        promql: The PromQL expression that was sent.

    Returns:
        Tuple of `(error_category, detail)`.
    """
    if isinstance(exc, PrometheusHTTPError) and exc.status_code == 400:
        return "invalid_query", f"{exc}; query={promql}"
    return "prometheus_error", str(exc)


async def execute_instant_query(
    prom: PrometheusClient,
    promql: str,
    device: str,
    tool_name: str,
) -> MetricResult:
    """Execute a Prometheus instant query and handle expected errors.

    Args:
        prom: The Prometheus client instance.
        promql: The PromQL query string.
        device: Device name for error context.
        tool_name: Tool name for logging context.

    Returns:
        A `MetricResult` with `result_type="vector"`.

    Raises:
        ErrorResponse: with `error="invalid_query"` when Prometheus rejects
            the expression (HTTP 400), `error="prometheus_error"` on any
            other client failure, or `error="unexpected_result_type"` when
            the response is not a vector.
    """
    try:
        result = await prom.query(promql)
    except PrometheusClientError as exc:
        category, detail = _promql_error_detail(exc, promql)
        logger.error("%s failed (%s): %s", tool_name, category, detail)
        raise ErrorResponse(
            error=category,
            detail=detail,
            device=device,
        ) from exc

    if not isinstance(result, MetricResult):
        logger.error(
            "%s: expected MetricResult, got %s",
            tool_name,
            type(result).__name__,
        )
        raise ErrorResponse(
            error="unexpected_result_type",
            detail=f"Expected vector result, got {type(result).__name__}",
            device=device,
        )

    return result


async def execute_range_query(
    prom: PrometheusClient,
    promql: str,
    start: str,
    end: str,
    step: str,
    device: str,
    interval: str,
    tool_name: str,
) -> MetricResult:
    """Execute a Prometheus range query and handle expected errors.

    Args:
        prom: The Prometheus client instance.
        promql: The PromQL query string.
        start: Query start time (ISO 8601).
        end: Query end time (ISO 8601).
        step: Query resolution step (e.g. "15s").
        device: Device name for error context.
        interval: Original interval string for error context.
        tool_name: Tool name for logging context.

    Returns:
        A `MetricResult` on success.

    Raises:
        ErrorResponse: with `error="invalid_query"` when Prometheus rejects
            the expression (HTTP 400), `error="prometheus_error"` on any
            other client failure, or `error="unexpected_result_type"` when
            the response is not a matrix.
    """
    try:
        result = await prom.query_range(
            promql,
            start=start,
            end=end,
            step=step,
        )
    except PrometheusClientError as exc:
        category, detail = _promql_error_detail(exc, promql)
        logger.error("%s failed (%s): %s", tool_name, category, detail)
        raise ErrorResponse(
            error=category,
            detail=detail,
            device=device,
            interval=interval,
        ) from exc

    if not isinstance(result, MetricResult):
        logger.error(
            "%s: expected MetricResult, got %s",
            tool_name,
            type(result).__name__,
        )
        raise ErrorResponse(
            error="unexpected_result_type",
            detail=f"Expected matrix result, got {type(result).__name__}",
            device=device,
            interval=interval,
        )

    return result
