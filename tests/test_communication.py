"""Communication diagnostics use full check-ins, independent of capture deduplication."""

import datetime
from unittest.mock import AsyncMock, Mock

from observer_thermostat import server as server_mod
from observer_thermostat.capture import CaptureLog
from observer_thermostat.server import ObserverThermostatServer, ThermostatData
from sim import SERIAL


async def test_reset_before_body_is_counted_without_dispatch_or_capture(caplog):
    data = ThermostatData(SERIAL, "localhost")
    capture = CaptureLog(SERIAL)
    server = ObserverThermostatServer(data, 0, Mock(), capture=capture)
    handler = AsyncMock()
    system = f"/systems/{SERIAL}"
    for path in (f"{system}/status", f"{system}/status", system, f"{system}/unknown"):
        request = Mock(method="POST", path=path)
        request.text = AsyncMock(side_effect=ConnectionResetError("Connection lost"))
        response = await server._capture_middleware(request, handler)
        assert response.status == 400

    handler.assert_not_awaited()
    assert not caplog.records
    assert not capture.entries()
    assert data.last_communication is None
    stats = server.communication_diagnostics()
    assert stats["incomplete_posts"] == {"status": 2, "system": 1, "other": 1}
    assert stats["last_reset"]
    assert SERIAL not in str(stats)


def test_first_status_after_restart_does_not_count_downtime_as_a_gap():
    previous = ThermostatData(SERIAL, "localhost")
    previous.last_communication = server_mod._now() - datetime.timedelta(hours=1)
    restored = ThermostatData(SERIAL, "localhost")
    restored.load_store(previous.to_store())
    server = ObserverThermostatServer(restored, 0, Mock())
    server._handle_status({"mode": "heat"})
    assert server.communication_diagnostics()["completed_status_gaps"] == 0


async def test_status_gap_preserves_report_times_even_after_next_upload(monkeypatch):
    now = datetime.datetime(2026, 1, 1, tzinfo=datetime.timezone.utc)
    monkeypatch.setattr(server_mod, "_now", lambda: now)
    server = ObserverThermostatServer(ThermostatData(SERIAL, "localhost"), 0, Mock())

    async def post(endpoint):
        request = Mock(path=f"/systems/{SERIAL}/{endpoint}", remote="localhost")
        request.text = AsyncMock(return_value=f"<{endpoint}><mode>heat</mode></{endpoint}>")
        return await server._handle_post(request)

    await post("status")
    assert server.communication_diagnostics()["completed_status_gaps"] == 0
    expected = {}
    for endpoint in ("history", "idu_faults", "odu_faults"):
        now += datetime.timedelta(seconds=5)
        await post(endpoint)
        expected[endpoint] = now.isoformat()
    now += datetime.timedelta(minutes=31)
    await post("status")
    await post("history")
    await post("status")
    stats = server.communication_diagnostics()
    assert stats["completed_status_gaps"] == 1
    assert stats["last_status_gap"]["seconds"] == 1875
    assert stats["last_status_gap"]["reports"] == expected
    assert stats["last_reports"]["history"] == now.isoformat()
