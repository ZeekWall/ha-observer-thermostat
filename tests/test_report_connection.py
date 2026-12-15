"""Exercise the report acknowledgement over a persistent HTTP/1.1 socket."""

import asyncio
from itertools import permutations
from urllib.parse import urlencode

import aiohttp
import pytest

from observer_thermostat.server import ObserverThermostatServer, ThermostatData
from sim import SERIAL

REPORTS = {
    "history": "<history><odu><coolhours>23</coolhours></odu></history>",
    "idu_faults": "<idu_faults><faults><fault><code>12</code></fault></faults></idu_faults>",
    "odu_faults": "<odu_faults><faults><fault><code>68</code></fault></faults></odu_faults>",
}


async def post(reader, writer, endpoint):
    payload = urlencode({"data": REPORTS[endpoint]}).encode()
    writer.write(
        (f"POST /systems/{SERIAL}/{endpoint} HTTP/1.1\r\n"
         "Host: localhost\r\nConnection: keep-alive\r\n"
         "Content-Type: application/x-www-form-urlencoded\r\n"
         f"Content-Length: {len(payload)}\r\n\r\n").encode() + payload
    )
    await writer.drain()
    headers = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 2)
    assert headers.startswith(b"HTTP/1.1 200 ")
    assert b"content-length: 0\r\n" in headers.lower()
    return b"connection: close\r\n" in headers.lower()


@pytest.mark.parametrize("order", list(permutations(REPORTS)))
async def test_complete_report_group_closes_after_ack_then_accepts_poll(order):
    data = ThermostatData(SERIAL, "localhost")
    server = ObserverThermostatServer(data, 0, lambda: None, close_after_reports=True)
    await server.start()
    try:
        reader, writer = await asyncio.open_connection("127.0.0.1", server.bound_port)
        try:
            for i, endpoint in enumerate(order):
                assert await post(reader, writer, endpoint) == (i == 2)
            assert await asyncio.wait_for(reader.read(1), 2) == b""
        finally:
            writer.close()
            await writer.wait_closed()

        assert data.history["odu"]["coolhours"] == "23"
        assert all(data.raw_last[key] == xml for key, xml in REPORTS.items())
        assert data.last_communication is None
        assert server.communication_diagnostics()["last_report_group"]["next_status_seconds"] is None
        async with aiohttp.ClientSession() as client:
            url = f"http://127.0.0.1:{server.bound_port}/systems/{SERIAL}/status"
            async with client.post(url, data="<status><mode>heat</mode></status>") as response:
                assert "<configHasChanges>off" in await response.text()
        assert data.is_online
        group = server.communication_diagnostics()["last_report_group"]
        assert group["last_endpoint"] == order[-1]
        assert group["close_requested"]
        assert group["next_status_seconds"] >= 0
    finally:
        await server.stop()


async def test_default_keeps_connection_open_even_after_all_reports():
    server = ObserverThermostatServer(ThermostatData(SERIAL, "localhost"), 0, lambda: None)
    await server.start()
    try:
        reader, writer = await asyncio.open_connection("127.0.0.1", server.bound_port)
        try:
            for endpoint in (*REPORTS, "history"):
                assert not await post(reader, writer, endpoint)
            assert not server.communication_diagnostics()["last_report_group"]["close_requested"]
        finally:
            writer.close()
            await writer.wait_closed()
    finally:
        await server.stop()


def test_duplicates_and_stale_reports_do_not_close_a_connection(monkeypatch):
    from observer_thermostat import server as server_mod

    now = 0
    monkeypatch.setattr(server_mod.time, "monotonic", lambda: now)
    server = ObserverThermostatServer(
        ThermostatData(SERIAL, "localhost"), 0, lambda: None, close_after_reports=True
    )
    for endpoint in ("history", "idu_faults", "idu_faults"):
        assert server._ack_report(endpoint).keep_alive is not False
    now = 301
    assert server._ack_report("odu_faults").keep_alive is not False
    assert server.communication_diagnostics()["last_report_group"] is None
    assert server._ack_report("history").keep_alive is not False
    assert server._ack_report("idu_faults").keep_alive is False
    assert server._ack_report("idu_faults").keep_alive is not False
    now += 4
    server._handle_status({"mode": "heat"})
    now += 10
    server._handle_status({"mode": "heat"})
    assert server.communication_diagnostics()["last_report_group"]["next_status_seconds"] == 4
