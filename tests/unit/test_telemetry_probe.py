import socket
import time

import pytest

from replay.obs import setup
from replay.obs.setup import collector_reachable, setup_telemetry


def _closed_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def test_open_port_is_reachable() -> None:
    with socket.socket() as server:
        server.bind(("127.0.0.1", 0))
        server.listen()
        port = server.getsockname()[1]

        assert collector_reachable(f"http://127.0.0.1:{port}")


def test_closed_port_is_not_reachable() -> None:
    assert not collector_reachable(f"http://127.0.0.1:{_closed_port()}")


def test_telemetry_stays_off_without_a_collector(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(setup, "_enabled", False)
    monkeypatch.setenv(
        "OTEL_EXPORTER_OTLP_ENDPOINT", f"http://127.0.0.1:{_closed_port()}"
    )
    started = time.perf_counter()

    assert setup_telemetry("test") is False

    assert time.perf_counter() - started < 3
    assert "Telemetry is off" in caplog.text
