"""Tests for the mcp-controller startup command (`main`).

Glossary
- Flag (`--alerts-write-enabled`): a command-line switch. When it is present, alert writes are on.
- Alert writes (`alerts_write_enabled`): the setting that allows creating and deleting alert rules.
  It stays off unless the flag is given.
- Settings: the configuration object built when the program starts.
- Host (`--host`): the address the server binds to. Without the flag this is `0.0.0.0`.
- Port (`--port`): the port the server binds to. Without the flag this is `8088`.
- Color switch (`--log-color`): turns colored log output on. Without it, color stays off.
- Mock mode (`--mock`): serve responses that were recorded earlier.
- Record mode (`--mock-data-record`): save responses while the server runs.
  Mock mode and record mode cannot be turned on together.
- Config file (`--config`): a YAML file whose values fill Settings.
"""

import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from mcp_controller.config import Settings


def _settings_from_main(monkeypatch: pytest.MonkeyPatch, argv: list[str]) -> Settings:
    """Run `main` with `argv` and return the settings passed to server startup.

    Logging setup and server startup are fakes. `main` must return 0, and the fake server must be
    asked to run once on the streamable HTTP transport.
    """
    from mcp_controller.__main__ import main

    monkeypatch.setattr(sys, "argv", argv)
    server = MagicMock()
    with (
        patch("mcp_controller.__main__.setup_logging"),
        patch("mcp_controller.__main__.create_server", return_value=server) as create_server,
    ):
        assert main() == 0

    server.run.assert_called_once_with(transport="streamable-http")
    settings = create_server.call_args.args[0]
    assert isinstance(settings, Settings)
    return settings


def test_main_help_flag() -> None:
    """`--help` prints usage and exits with code 0.

    Before:
        The program is started with only the `--help` argument.
    What to check:
        Run `main`.
    Expected result:
        The program exits with code 0.
    """
    from mcp_controller.__main__ import main

    with patch.object(sys, "argv", ["mcp-controller", "--help"]):
        with pytest.raises(SystemExit) as exc_info:
            main()
        assert exc_info.value.code == 0


@pytest.mark.parametrize(
    ("argv", "alerts_write_enabled"),
    [
        (["mcp-controller"], False),
        (["mcp-controller", "--alerts-write-enabled"], True),
    ],
    ids=["flag-absent", "flag-present"],
)
def test_main_alerts_write_enabled_flag(
    monkeypatch: pytest.MonkeyPatch,
    argv: list[str],
    alerts_write_enabled: bool,
) -> None:
    """The alerts-write flag turns alert writes on, and they stay off without it.

    Before:
        `MCP_ALERTS_WRITE_ENABLED` is unset, so only the command line can turn alert writes on.
        Server startup is a fake that records the settings it receives.
    What to check:
        Run `main` with `--alerts-write-enabled`, and again without that flag.
    Expected result:
        With the flag, `alerts_write_enabled` is true. Without the flag, it is false.
        The program returns 0.

    Args:
        monkeypatch: Pytest helper that sets `sys.argv` and clears the environment for this test.
        argv: Command line. Parametrized: `["mcp-controller"]` and
            `["mcp-controller", "--alerts-write-enabled"]`.
        alerts_write_enabled: Expected setting. Parametrized: `False`, `True`.
    """
    monkeypatch.delenv("MCP_ALERTS_WRITE_ENABLED", raising=False)

    settings = _settings_from_main(monkeypatch, argv)

    assert settings.alerts_write_enabled is alerts_write_enabled


@pytest.mark.parametrize(
    ("argv", "host", "port"),
    [
        (["mcp-controller"], "0.0.0.0", 8088),
        (["mcp-controller", "--host", "127.1.1.1", "--port", "9999"], "127.1.1.1", 9999),
    ],
    ids=["host-port-absent", "host-port-present"],
)
def test_main_host_port_args(
    monkeypatch: pytest.MonkeyPatch,
    argv: list[str],
    host: str,
    port: int,
) -> None:
    """`--host` and `--port` set the bind address and port.

    Before:
        `MCP_HOST` and `MCP_PORT` are unset. Server startup is a fake.
    What to check:
        Run `main` with `--host` and `--port`, and again without them.
    Expected result:
        With the flags, the settings use the given host and port. Without them, the host is
        `0.0.0.0` and the port is `8088`.

    Args:
        monkeypatch: Pytest helper that sets `sys.argv` and clears the environment for this test.
        argv: Command line. Parametrized: `["mcp-controller"]` and
            `["mcp-controller", "--host", "127.1.1.1", "--port", "9999"]`.
        host: Expected bind address. Parametrized: `0.0.0.0`, `127.1.1.1`.
        port: Expected bind port. Parametrized: `8088`, `9999`.
    """
    monkeypatch.delenv("MCP_HOST", raising=False)
    monkeypatch.delenv("MCP_PORT", raising=False)

    settings = _settings_from_main(monkeypatch, argv)

    assert settings.host == host
    assert settings.port == port


@pytest.mark.parametrize(
    ("argv", "log_color"),
    [
        (["mcp-controller"], False),
        (["mcp-controller", "--log-color"], True),
    ],
    ids=["color-off", "color-on"],
)
def test_main_log_color_flag(
    monkeypatch: pytest.MonkeyPatch,
    argv: list[str],
    log_color: bool,
) -> None:
    """`--log-color` turns colored logs on, and color stays off without it.

    Before:
        `MCP_LOG_COLOR` is unset. Server startup is a fake.
    What to check:
        Run `main` with `--log-color`, and again without that flag.
    Expected result:
        With the flag, `log_color` is true. Without the flag, it is false.

    Args:
        monkeypatch: Pytest helper that sets `sys.argv` and clears the environment for this test.
        argv: Command line. Parametrized: `["mcp-controller"]` and
            `["mcp-controller", "--log-color"]`.
        log_color: Expected setting. Parametrized: `False`, `True`.
    """
    monkeypatch.delenv("MCP_LOG_COLOR", raising=False)

    settings = _settings_from_main(monkeypatch, argv)

    assert settings.log_color is log_color


@pytest.mark.parametrize(
    ("argv", "mock", "mock_data_record"),
    [
        (["mcp-controller"], False, False),
        (["mcp-controller", "--mock"], True, False),
        (["mcp-controller", "--mock-data-record"], False, True),
    ],
    ids=["flags-absent", "mock", "mock-data-record"],
)
def test_main_mock_flags(
    monkeypatch: pytest.MonkeyPatch,
    argv: list[str],
    mock: bool,
    mock_data_record: bool,
) -> None:
    """`--mock` and `--mock-data-record` each turn on their own mode.

    Before:
        `MCP_MOCK` and `MCP_MOCK_DATA_RECORD` are unset. Server startup is a fake.
    What to check:
        Run `main` with `--mock`, with `--mock-data-record`, and with neither flag.
    Expected result:
        `--mock` sets `mock` true and leaves record mode off. `--mock-data-record` sets
        `mock_data_record` true and leaves mock mode off. With neither flag, both are false.

    Args:
        monkeypatch: Pytest helper that sets `sys.argv` and clears the environment for this test.
        argv: Command line. Parametrized: `["mcp-controller"]`, `["mcp-controller", "--mock"]`,
            and `["mcp-controller", "--mock-data-record"]`.
        mock: Expected mock mode. Parametrized: `False`, `True`, `False`.
        mock_data_record: Expected record mode. Parametrized: `False`, `False`, `True`.
    """
    monkeypatch.delenv("MCP_MOCK", raising=False)
    monkeypatch.delenv("MCP_MOCK_DATA_RECORD", raising=False)

    settings = _settings_from_main(monkeypatch, argv)

    assert settings.mock is mock
    assert settings.mock_data_record is mock_data_record


def test_main_mock_flags_are_mutually_exclusive(monkeypatch: pytest.MonkeyPatch) -> None:
    """`--mock` and `--mock-data-record` together are rejected.

    Before:
        Server startup is a fake.
    What to check:
        Run `main` with both `--mock` and `--mock-data-record`.
    Expected result:
        The program exits with code 2. Logging setup and server startup are not called.

    Args:
        monkeypatch: Pytest helper that sets `sys.argv` for this test.
    """
    from mcp_controller.__main__ import main

    monkeypatch.setattr(
        sys,
        "argv",
        ["mcp-controller", "--mock", "--mock-data-record"],
    )
    with (
        patch("mcp_controller.__main__.setup_logging") as setup_logging,
        patch("mcp_controller.__main__.create_server") as create_server,
    ):
        with pytest.raises(SystemExit) as exc_info:
            main()

    assert exc_info.value.code == 2
    setup_logging.assert_not_called()
    create_server.assert_not_called()


def test_main_config_flag(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """`--config` loads settings from the given YAML file.

    Before:
        A YAML file sets `prometheus_url` and `port`. `MCP_PROMETHEUS_URL` and `MCP_PORT` are
        unset. Server startup is a fake.
    What to check:
        Run `main` with `--config` pointing at that file.
    Expected result:
        `prometheus_url` is `http://yaml-prom:9090` and `port` is `7000`.

    Args:
        monkeypatch: Pytest helper that sets `sys.argv` and clears the environment for this test.
        tmp_path: Directory created by Pytest for this test. The YAML file is written here.
    """
    config_path = tmp_path / "config.yaml"
    config_path.write_text("prometheus_url: http://yaml-prom:9090\nport: 7000\n")
    monkeypatch.delenv("MCP_PROMETHEUS_URL", raising=False)
    monkeypatch.delenv("MCP_PORT", raising=False)

    settings = _settings_from_main(monkeypatch, ["mcp-controller", "--config", str(config_path)])

    assert settings.prometheus_url == "http://yaml-prom:9090"
    assert settings.port == 7000
