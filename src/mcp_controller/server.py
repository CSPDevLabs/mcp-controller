"""MCP Server factory for BNG controller."""

from importlib.metadata import version as pkg_version
import logging

from mcp.server.fastmcp import FastMCP

from mcp_controller.bng.prompts import register_bng_prompts
from mcp_controller.bng.resources import register_bng_resources
from mcp_controller.bng.tools import register_bng_tools
from mcp_controller.config import Settings
from mcp_controller.bng.completions import register_bng_completions

# Importing clients
from mcp_controller.core.kubernetes_client import KubernetesClient
from mcp_controller.core.prometheus_client import PrometheusClient
from mcp_controller.core.prometheus_operator_client import PrometheusOperatorClient

logger = logging.getLogger("mcp_controller")


def create_server(settings: Settings) -> FastMCP:
    """Create and configure the MCP server with BNG resources."""
    mcp = FastMCP(
        name="bng-mcp-controller",
        instructions=(
            "Nokia BNG Observability MCP Controller. "
            "Provides metrics, logs, health assessment, and engineering SME context "
            "for Nokia SROS Broadband Network Gateway operations. "
            "Start by calling the `read_bng_manifest` tool or the `bng-overview` "
            "prompt to discover available capabilities."
        ),
        host=settings.host,
        port=settings.port,
        log_level=settings.log_level,
    )
    # FastMCP v1 doesn't forward `version`; without this, serverInfo.version reports the mcp SDK's
    # version.
    mcp._mcp_server.version = pkg_version("mcp-controller")

    if settings.mock:
        logger.warning("MOCK MODE: serving pre-recorded responses from tests/mocks/data/")
    elif settings.mock_data_record:
        logger.warning("MOCK DATA RECORDING: recording handler responses to tests/mocks/data/")

    # Initialize Kubernetes and Prometheus clients for the instance,
    # in v2 SDK we will move this into lifespan.
    # TODO: with move to SDKv2 move clients creation to lifespan.
    k8s = KubernetesClient(namespace=settings.k8s_namespace)
    prom_op = PrometheusOperatorClient(k8s)
    prom = PrometheusClient(
        base_url=settings.prometheus_url,
        verify=not settings.tls_skip_verify,
    )

    register_bng_resources(mcp, settings, k8s, prom, prom_op)
    register_bng_tools(mcp, settings, k8s, prom, prom_op)
    register_bng_prompts(mcp, settings, k8s, prom_op)
    register_bng_completions(mcp, settings, k8s)

    logger.info(
        "BNG MCP controller configured on %s:%d",
        settings.host,
        settings.port,
    )
    return mcp
