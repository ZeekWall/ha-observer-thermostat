"""Verify advertised intervals on real /status responses."""

import xml.etree.ElementTree as ET

import aiohttp
import pytest

from observer_thermostat.server import ObserverThermostatServer, ThermostatData
from sim import SERIAL


@pytest.mark.parametrize(
    ("options", "expected"),
    [
        (None, (86400, 86400, 86400)),
        ({"capture_to_file": False}, (86400, 86400, 86400)),
        ({"history_hours": 22}, (79200, 86400, 86400)),
        ({"history_hours": 1, "idu_faults_hours": 23, "odu_faults_hours": 21},
         (3600, 82800, 75600)),
        ({"history_hours": 0, "idu_faults_hours": 25, "odu_faults_hours": True},
         (86400, 86400, 86400)),
    ],
)
async def test_report_intervals(options, expected):
    server = ObserverThermostatServer(
        ThermostatData(SERIAL, "localhost"), 0, lambda: None, report_hours=options
    )
    await server.start()
    try:
        url = f"http://127.0.0.1:{server.bound_port}/systems/{SERIAL}/status"
        async with aiohttp.ClientSession() as client:
            async with client.post(url, data="<status><mode>heat</mode></status>") as response:
                assert response.status == 200
                root = ET.fromstring(await response.text())
        tags = ("historyPingRate", "iduFaultsPingRate", "oduFaultsPingRate")
        assert tuple(int(root.findtext(tag)) for tag in tags) == expected
        assert root.findtext("iduStatusPingRate") == "300"
        assert root.findtext("equipEventsPingRate") == "60"
        assert root.findtext("configHasChanges") == "off"
    finally:
        await server.stop()
