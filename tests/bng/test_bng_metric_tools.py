"""Tests for BNG metric tools (CPU usage, memory usage, generic device metric).

Glossary:
    - Device metric: a metric name in `device_metrics` of the `bng://metrics/available`
      resource, i.e. telemetry scraped from a network device.
    - Allow-list: the list of names a value must come from to be accepted; here,
      `device_metrics`.
    - Series: one time series in a Prometheus answer, identified by its labels
      (for example one series per card or port).
    - `mock_prom`: a fake `PrometheusClient`; its `query_range` and `label_values`
      return fixed data instead of calling a real Prometheus.
    - `label_values`: the Prometheus call that lists all metric names; it backs the
      `bng://metrics/available` resource.
    - `MetricResult`: the parsed Prometheus answer, a list of series with samples.
    - `ErrorResponse`: the structured error a tool raises; `error` holds the category.
"""

import json
import re
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest

from mcp_controller.bng.common import compute_series_stats
from mcp_controller.bng.resources import register_bng_resources
from mcp_controller.bng.tools import register_bng_tools
from mcp_controller.config import Settings
from mcp_controller.core.prometheus_client import (
    PrometheusClient,
    PrometheusClientError,
    PrometheusHTTPError,
)
from mcp_controller.core.types import ErrorResponse, MetricResult, MetricSample, MetricSeries

FIXTURES_DIR = Path(__file__).resolve().parent.parent / "fixtures"
PROM_FIXTURES = FIXTURES_DIR / "prometheus"

# A label matcher whose value is a bare number instead of a quoted string —
# PromQL requires a string literal, so this is always a parse error.
UNQUOTED_MATCHER = re.compile(r"[{,]\s*\w+\s*=~?\s*[^\"'\s]")

TEST_NAMESPACE = "test-ns"


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _bypass_device_verification():
    """Bypass K8s device verification — metric tool tests focus on Prometheus behaviour."""
    with patch("mcp_controller.bng.common.verify_device_target", new_callable=AsyncMock):
        yield


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _parse_prom_fixture(path: Path) -> MetricResult:
    """Parse a Prometheus fixture JSON file into a `MetricResult`."""
    body = json.loads(path.read_text())
    data = body["data"]
    series_list = []
    for item in data["result"]:
        labels = dict(item.get("metric", {}))
        samples = [
            MetricSample(timestamp=float(v[0]), value=float(v[1]))
            for v in item.get("values", [])
        ]
        series_list.append(MetricSeries(labels=labels, samples=samples))
    return MetricResult(
        query="fixture",
        result_type=data["resultType"],
        series=series_list,
    )


def _make_mock_prom(return_value: MetricResult | None) -> AsyncMock:
    """Build a mock `PrometheusClient` returning a fixed query_range result."""
    mock = AsyncMock(spec=PrometheusClient)
    mock.query_range = AsyncMock(return_value=return_value)
    return mock


def _register_and_get_tool(tool_name: str, mock_prom: AsyncMock):
    """Register BNG tools with a mocked Prometheus client and return the named tool.

    Args:
        tool_name: Name of the tool to retrieve.
        mock_prom: Mock `PrometheusClient` instance.

    Returns:
        The tool function object.
    """
    from mcp.server.fastmcp import FastMCP

    settings = Settings(k8s_namespace=TEST_NAMESPACE)
    mcp = FastMCP(name="test")
    register_bng_tools(mcp, settings, AsyncMock(), mock_prom, AsyncMock())
    return mcp._tool_manager._tools[tool_name]


# ---------------------------------------------------------------------------
# CPU usage tool tests
# ---------------------------------------------------------------------------


class TestBngDeviceCpuUsage:
    """Tests for the `bng_device_cpu_usage` tool."""

    async def test_returns_cpu_usage_with_summary_stats(
        self, mock_ctx: AsyncMock
    ) -> None:
        fixture = _parse_prom_fixture(PROM_FIXTURES / "cpu_usage_range.json")
        mock_prom = _make_mock_prom(fixture)
        tool = _register_and_get_tool("bng_device_cpu_usage", mock_prom)

        result = await tool.fn(
            network_device_target="bng-01", interval="5m", step="1m", ctx=mock_ctx
        )

        data = result.model_dump(mode="json")
        assert data["device"] == f"{TEST_NAMESPACE}/bng-01"
        assert data["interval"] == "5m"
        assert data["step"] == "1m"
        assert data["sample_count"] == 5
        assert data["avg_cpu_usage"] == pytest.approx(15.0)
        assert data["min_cpu_usage"] == pytest.approx(10.0)
        assert data["max_cpu_usage"] == pytest.approx(20.0)
        assert data["result"] is not None

    async def test_returns_null_stats_on_empty_result(
        self, mock_ctx: AsyncMock
    ) -> None:
        fixture = _parse_prom_fixture(PROM_FIXTURES / "empty_range.json")
        mock_prom = _make_mock_prom(fixture)
        tool = _register_and_get_tool("bng_device_cpu_usage", mock_prom)

        result = await tool.fn(
            network_device_target="bng-01", interval="5m", step="1m", ctx=mock_ctx
        )

        data = result.model_dump(mode="json")
        assert data["sample_count"] == 0
        assert data["avg_cpu_usage"] is None
        assert data["min_cpu_usage"] is None
        assert data["max_cpu_usage"] is None

    async def test_raises_error_on_invalid_interval(
        self, mock_ctx: AsyncMock
    ) -> None:
        mock_prom = _make_mock_prom(None)
        tool = _register_and_get_tool("bng_device_cpu_usage", mock_prom)

        with pytest.raises(ErrorResponse) as exc_info:
            await tool.fn(network_device_target="bng-01", interval="5xyz", step="1m", ctx=mock_ctx)

        assert exc_info.value.error == "invalid_interval"
        mock_prom.query_range.assert_not_awaited()

    async def test_raises_error_on_invalid_step(
        self, mock_ctx: AsyncMock
    ) -> None:
        mock_prom = _make_mock_prom(None)
        tool = _register_and_get_tool("bng_device_cpu_usage", mock_prom)

        with pytest.raises(ErrorResponse) as exc_info:
            await tool.fn(network_device_target="bng-01", interval="5m", step="bad", ctx=mock_ctx)

        assert exc_info.value.error == "invalid_step"
        mock_prom.query_range.assert_not_awaited()

    async def test_raises_error_on_prometheus_failure(
        self, mock_ctx: AsyncMock
    ) -> None:
        mock_prom = _make_mock_prom(None)
        mock_prom.query_range = AsyncMock(
            side_effect=PrometheusClientError("connection refused")
        )
        tool = _register_and_get_tool("bng_device_cpu_usage", mock_prom)

        with pytest.raises(ErrorResponse) as exc_info:
            await tool.fn(network_device_target="bng-01", interval="5m", step="1m", ctx=mock_ctx)

        assert exc_info.value.error == "prometheus_error"
        assert "connection refused" in exc_info.value.detail

    async def test_rejected_promql_is_reported_as_invalid_query(
        self, mock_ctx: AsyncMock
    ) -> None:
        """A 400 is caller-fixable, so it must not hide behind `prometheus_error`."""
        mock_prom = _make_mock_prom(None)
        mock_prom.query_range = AsyncMock(
            side_effect=PrometheusHTTPError(
                "Prometheus range query returned HTTP 400 (bad_data): "
                'invalid parameter "query": 1:73: parse error',
                status_code=400,
                error_type="bad_data",
            )
        )
        tool = _register_and_get_tool("bng_device_cpu_usage", mock_prom)

        with pytest.raises(ErrorResponse) as exc_info:
            await tool.fn(network_device_target="bng-01", interval="5m", step="1m", ctx=mock_ctx)

        assert exc_info.value.error == "invalid_query"
        assert "parse error" in exc_info.value.detail
        # The offending expression is echoed back so the caller can correct it.
        assert "state_system_cpu_summary_usage_cpu_usage" in exc_info.value.detail

    async def test_all_emitted_promql_quotes_label_matcher_values(
        self, mock_ctx: AsyncMock
    ) -> None:
        """Every query the tool builds — including the quantile ones — must parse.

        An unquoted matcher value such as `cpu_sample_period=60` is a PromQL
        parse error and made Prometheus reject the quantile queries with 400.
        """
        fixture = _parse_prom_fixture(PROM_FIXTURES / "cpu_usage_range.json")
        mock_prom = _make_mock_prom(fixture)
        tool = _register_and_get_tool("bng_device_cpu_usage", mock_prom)

        await tool.fn(network_device_target="bng-01", interval="5m", step="1m", ctx=mock_ctx)

        queries = [call.args[0] for call in mock_prom.query_range.call_args_list]
        assert len(queries) == 4  # one range query + three quantiles
        for promql in queries:
            assert 'cpu_sample_period="60"' in promql
            assert not UNQUOTED_MATCHER.search(promql), promql

    async def test_normalizes_human_friendly_step(
        self, mock_ctx: AsyncMock
    ) -> None:
        fixture = _parse_prom_fixture(PROM_FIXTURES / "cpu_usage_range.json")
        mock_prom = _make_mock_prom(fixture)
        tool = _register_and_get_tool("bng_device_cpu_usage", mock_prom)

        await tool.fn(network_device_target="bng-01", interval="5min", step="30sec", ctx=mock_ctx)

        call_kwargs = mock_prom.query_range.call_args.kwargs
        assert call_kwargs["step"] == "30s"


# ---------------------------------------------------------------------------
# Memory usage tool tests
# ---------------------------------------------------------------------------


class TestBngDeviceMemoryUsage:
    """Tests for the `bng_device_memory_usage` tool."""

    async def test_returns_memory_usage_with_summary_stats(
        self, mock_ctx: AsyncMock
    ) -> None:
        fixture = _parse_prom_fixture(PROM_FIXTURES / "memory_usage_range.json")
        mock_prom = _make_mock_prom(fixture)
        tool = _register_and_get_tool("bng_device_memory_usage", mock_prom)

        result = await tool.fn(
            network_device_target="bng-01", interval="5m", step="1m", ctx=mock_ctx
        )

        data = result.model_dump(mode="json")
        assert data["device"] == f"{TEST_NAMESPACE}/bng-01"
        assert data["interval"] == "5m"
        assert data["step"] == "1m"
        assert data["sample_count"] == 5
        assert data["avg_memory_usage_pct"] == pytest.approx(46.52)
        assert data["min_memory_usage_pct"] == pytest.approx(43.1)
        assert data["max_memory_usage_pct"] == pytest.approx(50.0)
        assert data["result"] is not None

    async def test_returns_null_stats_on_empty_result(
        self, mock_ctx: AsyncMock
    ) -> None:
        fixture = _parse_prom_fixture(PROM_FIXTURES / "empty_range.json")
        mock_prom = _make_mock_prom(fixture)
        tool = _register_and_get_tool("bng_device_memory_usage", mock_prom)

        result = await tool.fn(
            network_device_target="bng-01", interval="5m", step="1m", ctx=mock_ctx
        )

        data = result.model_dump(mode="json")
        assert data["sample_count"] == 0
        assert data["avg_memory_usage_pct"] is None
        assert data["min_memory_usage_pct"] is None
        assert data["max_memory_usage_pct"] is None

    async def test_raises_error_on_invalid_interval(
        self, mock_ctx: AsyncMock
    ) -> None:
        mock_prom = _make_mock_prom(None)
        tool = _register_and_get_tool("bng_device_memory_usage", mock_prom)

        with pytest.raises(ErrorResponse) as exc_info:
            await tool.fn(network_device_target="bng-01", interval="5xyz", step="1m", ctx=mock_ctx)

        assert exc_info.value.error == "invalid_interval"
        mock_prom.query_range.assert_not_awaited()

    async def test_raises_error_on_invalid_step(
        self, mock_ctx: AsyncMock
    ) -> None:
        mock_prom = _make_mock_prom(None)
        tool = _register_and_get_tool("bng_device_memory_usage", mock_prom)

        with pytest.raises(ErrorResponse) as exc_info:
            await tool.fn(network_device_target="bng-01", interval="5m", step="bad", ctx=mock_ctx)

        assert exc_info.value.error == "invalid_step"
        mock_prom.query_range.assert_not_awaited()

    async def test_raises_error_on_prometheus_failure(
        self, mock_ctx: AsyncMock
    ) -> None:
        mock_prom = _make_mock_prom(None)
        mock_prom.query_range = AsyncMock(
            side_effect=PrometheusClientError("timeout")
        )
        tool = _register_and_get_tool("bng_device_memory_usage", mock_prom)

        with pytest.raises(ErrorResponse) as exc_info:
            await tool.fn(network_device_target="bng-01", interval="5m", step="1m", ctx=mock_ctx)

        assert exc_info.value.error == "prometheus_error"
        assert "timeout" in exc_info.value.detail

    async def test_normalizes_human_friendly_step(
        self, mock_ctx: AsyncMock
    ) -> None:
        fixture = _parse_prom_fixture(PROM_FIXTURES / "memory_usage_range.json")
        mock_prom = _make_mock_prom(fixture)
        tool = _register_and_get_tool("bng_device_memory_usage", mock_prom)

        await tool.fn(network_device_target="bng-01", interval="2hours", step="5min", ctx=mock_ctx)

        call_kwargs = mock_prom.query_range.call_args.kwargs
        assert call_kwargs["step"] == "5m"

    async def test_promql_contains_both_metrics(
        self, mock_ctx: AsyncMock
    ) -> None:
        fixture = _parse_prom_fixture(PROM_FIXTURES / "memory_usage_range.json")
        mock_prom = _make_mock_prom(fixture)
        tool = _register_and_get_tool("bng_device_memory_usage", mock_prom)

        await tool.fn(network_device_target="bng-01", interval="5m", step="1m", ctx=mock_ctx)

        promql = mock_prom.query_range.call_args.args[0]
        assert "state_system_memory_pools_summary_total_in_use" in promql
        assert "state_system_memory_pools_summary_available_memory" in promql
        assert f'source="{TEST_NAMESPACE}/bng-01"' in promql


# ---------------------------------------------------------------------------
# Generic device metric tool tests
# ---------------------------------------------------------------------------

DEVICE_METRIC = "state_card_fp_resource_usage_egress_queues_allocated"
KNOWN_METRIC_NAMES = [DEVICE_METRIC, "state_system_cpu_summary_usage_cpu_usage", "up", "ALERTS"]


def _series(labels: dict[str, str], values: list[float]) -> MetricSeries:
    """Build a `MetricSeries` with one sample per value, 60 s apart."""
    return MetricSeries(
        labels=labels,
        samples=[MetricSample(timestamp=1000.0 + 60 * i, value=v) for i, v in enumerate(values)],
    )


def _register_metric_tool(mock_prom: AsyncMock):
    """Register BNG resources and tools on one server and return `bng_get_device_metric`.

    Resources are registered too, so the tool reads the real
    `bng://metrics/available` handler, which calls `mock_prom.label_values`.

    Args:
        mock_prom: Mock `PrometheusClient` instance.

    Returns:
        The `bng_get_device_metric` tool object.
    """
    from mcp.server.fastmcp import FastMCP

    settings = Settings(k8s_namespace=TEST_NAMESPACE)
    mcp = FastMCP(name="test")
    register_bng_resources(mcp, settings, AsyncMock(), mock_prom, AsyncMock())
    register_bng_tools(mcp, settings, AsyncMock(), mock_prom, AsyncMock())
    return mcp._tool_manager._tools["bng_get_device_metric"]


class TestBngGetDeviceMetric:
    """Tests for the `bng_get_device_metric` tool."""

    async def test_returns_per_series_stats(self, mock_ctx: AsyncMock) -> None:
        """A known device metric returns one stats entry per series.

        Before:
            `label_values` returns a list that includes the device metric.
            `query_range` returns 2 series: `card="1"` with samples 10, 20, 30 and
            `card="2"` with samples 5, 5.
        What to check:
            Call the tool with `network_device_target="bng-01"`, the device metric,
            `interval="5m"` and `step="1m"`.
        Expected result:
            `device` is `test-ns/bng-01` and `metric` is echoed back. `series_count` is 2.
            Series 1 has count 3, avg 20, min 10, max 30, last 30. Series 2 has count 2,
            avg 5, last 5. `query_range` was called once, with PromQL
            `<metric>{source="test-ns/bng-01"}`.

        Args:
            mock_ctx: Mock MCP request context.
        """
        matrix = MetricResult(
            query="fixture",
            result_type="matrix",
            series=[_series({"card": "1"}, [10, 20, 30]), _series({"card": "2"}, [5, 5])],
        )
        mock_prom = _make_mock_prom(matrix)
        mock_prom.label_values = AsyncMock(return_value=KNOWN_METRIC_NAMES)
        tool = _register_metric_tool(mock_prom)

        result = await tool.fn(
            network_device_target="bng-01",
            metric=DEVICE_METRIC,
            interval="5m",
            step="1m",
            ctx=mock_ctx,
        )

        assert result.device == f"{TEST_NAMESPACE}/bng-01"
        assert result.metric == DEVICE_METRIC
        assert result.series_count == 2
        first, second = result.series
        assert first.labels == {"card": "1"}
        assert (first.sample_count, first.min, first.max, first.last) == (3, 10, 30, 30)
        assert first.avg == pytest.approx(20.0)
        assert second.labels == {"card": "2"}
        assert (second.sample_count, second.last) == (2, 5)
        assert second.avg == pytest.approx(5.0)
        mock_prom.query_range.assert_awaited_once()
        promql = mock_prom.query_range.call_args.args[0]
        assert promql == f'{DEVICE_METRIC}{{source="{TEST_NAMESPACE}/bng-01"}}'

    async def test_empty_result_returns_no_series(self, mock_ctx: AsyncMock) -> None:
        """An empty Prometheus answer gives no series but still returns the raw result.

        Before:
            The metric is known, and `query_range` returns an empty matrix
            (fixture `empty_range.json`).
        What to check:
            A normal call for `bng-01`.
        Expected result:
            `series_count` is 0, `series` is `[]`, and `result` is not `None`.

        Args:
            mock_ctx: Mock MCP request context.
        """
        mock_prom = _make_mock_prom(_parse_prom_fixture(PROM_FIXTURES / "empty_range.json"))
        mock_prom.label_values = AsyncMock(return_value=KNOWN_METRIC_NAMES)
        tool = _register_metric_tool(mock_prom)

        result = await tool.fn(
            network_device_target="bng-01",
            metric=DEVICE_METRIC,
            interval="5m",
            step="1m",
            ctx=mock_ctx,
        )

        assert result.series_count == 0
        assert result.series == []
        assert result.result is not None

    @pytest.mark.parametrize("metric", ["no_such_metric", "up", "ALERTS", ""])
    async def test_rejects_metric_not_in_device_metrics(
        self, mock_ctx: AsyncMock, metric: str
    ) -> None:
        """A name outside `device_metrics` is rejected before any query runs.

        Before:
            `label_values` returns `["state_system_cpu_summary_usage_cpu_usage", "up",
            "ALERTS"]`, so only the CPU metric is a device metric.
        What to check:
            A call with each parametrized value as `metric`.
        Expected result:
            `ErrorResponse` with `error == "unknown_metric"`, a detail that contains
            `bng://metrics/available`, and `query_range` never awaited.

        Args:
            mock_ctx: Mock MCP request context.
            metric: Rejected name: unknown (`"no_such_metric"`), scrape housekeeping
                (`"up"`), rule-generated (`"ALERTS"`), or empty (`""`).
        """
        mock_prom = _make_mock_prom(None)
        mock_prom.label_values = AsyncMock(
            return_value=["state_system_cpu_summary_usage_cpu_usage", "up", "ALERTS"]
        )
        tool = _register_metric_tool(mock_prom)

        with pytest.raises(ErrorResponse) as exc_info:
            await tool.fn(
                network_device_target="bng-01",
                metric=metric,
                interval="5m",
                step="1m",
                ctx=mock_ctx,
            )

        assert exc_info.value.error == "unknown_metric"
        assert "bng://metrics/available" in exc_info.value.detail
        mock_prom.query_range.assert_not_awaited()

    async def test_metrics_resource_failure_maps_to_prometheus_error(
        self, mock_ctx: AsyncMock
    ) -> None:
        """A failure while reading `bng://metrics/available` is reported as `prometheus_error`.

        Before:
            `label_values` raises `PrometheusClientError`.
        What to check:
            A normal call for `bng-01` with the device metric.
        Expected result:
            `ErrorResponse` with `error == "prometheus_error"`, and `query_range`
            never awaited.

        Args:
            mock_ctx: Mock MCP request context.
        """
        mock_prom = _make_mock_prom(None)
        mock_prom.label_values = AsyncMock(side_effect=PrometheusClientError("unreachable"))
        tool = _register_metric_tool(mock_prom)

        with pytest.raises(ErrorResponse) as exc_info:
            await tool.fn(
                network_device_target="bng-01",
                metric=DEVICE_METRIC,
                interval="5m",
                step="1m",
                ctx=mock_ctx,
            )

        assert exc_info.value.error == "prometheus_error"
        mock_prom.query_range.assert_not_awaited()

    async def test_invalid_interval_rejected_before_query(self, mock_ctx: AsyncMock) -> None:
        """An unparseable interval is rejected before any query runs.

        Before:
            The metric is known.
        What to check:
            A call with `interval="abc"`.
        Expected result:
            `ErrorResponse` with `error == "invalid_interval"`, and `query_range`
            never awaited.

        Args:
            mock_ctx: Mock MCP request context.
        """
        mock_prom = _make_mock_prom(None)
        mock_prom.label_values = AsyncMock(return_value=KNOWN_METRIC_NAMES)
        tool = _register_metric_tool(mock_prom)

        with pytest.raises(ErrorResponse) as exc_info:
            await tool.fn(
                network_device_target="bng-01",
                metric=DEVICE_METRIC,
                interval="abc",
                step="1m",
                ctx=mock_ctx,
            )

        assert exc_info.value.error == "invalid_interval"
        mock_prom.query_range.assert_not_awaited()


class TestComputeSeriesStats:
    """Tests for the `compute_series_stats` helper."""

    def test_stats_per_series_keep_labels(self) -> None:
        """Each series gets its own stats entry, in order, with its own labels.

        Before:
            A `MetricResult` with 2 series: `port="1/1/1"` with samples 1, 3, 2 and
            `port="1/1/2"` with samples 7, 9.
        What to check:
            Call `compute_series_stats(result)`.
        Expected result:
            2 entries in the same order as the series. Entry 1: labels `port="1/1/1"`,
            count 3, avg 2, min 1, max 3, last 2. Entry 2: labels `port="1/1/2"`,
            count 2, avg 8, min 7, max 9, last 9.
        """
        result = MetricResult(
            query="q",
            result_type="matrix",
            series=[_series({"port": "1/1/1"}, [1, 3, 2]), _series({"port": "1/1/2"}, [7, 9])],
        )

        stats = compute_series_stats(result)

        assert [s.labels for s in stats] == [{"port": "1/1/1"}, {"port": "1/1/2"}]
        assert (stats[0].sample_count, stats[0].min, stats[0].max, stats[0].last) == (3, 1, 3, 2)
        assert stats[0].avg == pytest.approx(2.0)
        assert (stats[1].sample_count, stats[1].min, stats[1].max, stats[1].last) == (2, 7, 9, 9)
        assert stats[1].avg == pytest.approx(8.0)

    def test_series_without_samples_has_null_stats(self) -> None:
        """A series with no samples keeps its labels and has no stats.

        Before:
            A `MetricResult` with one series that has labels (`port="1/1/1"`) but
            no samples.
        What to check:
            Call `compute_series_stats(result)`.
        Expected result:
            One entry with `sample_count == 0` and `avg`, `min`, `max`, `last` all `None`.
        """
        result = MetricResult(
            query="q", result_type="matrix", series=[_series({"port": "1/1/1"}, [])]
        )

        stats = compute_series_stats(result)

        assert len(stats) == 1
        assert stats[0].labels == {"port": "1/1/1"}
        assert stats[0].sample_count == 0
        assert (stats[0].avg, stats[0].min, stats[0].max, stats[0].last) == (
            None,
            None,
            None,
            None,
        )
