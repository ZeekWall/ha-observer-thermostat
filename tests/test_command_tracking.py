"""Commands must not be lost or falsely confirmed (behaviour of the real unit's acks)."""

import xml.etree.ElementTree as ET

import pytest
import pytest_asyncio
from observer_thermostat.server import ObserverThermostatServer, ThermostatData
from sim import SERIAL, FakeThermostat


@pytest_asyncio.fixture
async def env():
    data = ThermostatData(SERIAL, "127.0.0.1:8080")
    srv = ObserverThermostatServer(data, 0, lambda: None)
    await srv.start()
    tstat = FakeThermostat(srv.bound_port)
    await tstat.poll()
    await tstat.post_echo()
    yield data, tstat
    await tstat.close()
    await srv.stop()


async def fetch_config(tstat) -> ET.Element:
    """The thermostat has read /config but not applied or acknowledged it yet."""
    async with tstat.session.get(f"{tstat.base}/systems/{SERIAL}/config") as resp:
        return ET.fromstring(await resp.text())


@pytest.mark.parametrize("key,first,back", [("mode", "off", "heat"), ("fan", "low", "auto")])
async def test_reversing_a_change_in_flight_is_still_sent(env, key, first, back):
    data, tstat = env
    data.set_field(key, first)
    in_flight = await fetch_config(tstat)
    data.set_field(key, back)  # the thermostat still reports the old value
    assert data.effective(key) == back

    tstat._apply(in_flight)  # the first change now takes effect
    await tstat.post_notification(["op_mode" if key == "mode" else "continuous_fan"])
    assert await tstat.poll() is True
    await tstat.poll()
    assert (tstat.mode_setting if key == "mode" else tstat.status[key]) == back
    assert data.effective(key) == back
    assert data.desired == {}


async def test_reversal_is_sent_even_if_status_still_shows_the_old_value(env):
    data, tstat = env
    data.set_mode("off")
    in_flight = await fetch_config(tstat)
    data.set_mode("heat")
    assert await tstat.poll() is True  # stale status says heat; must not count as confirmation
    assert tstat.last_config.findtext("mode") == "heat"
    assert in_flight.findtext("mode") == "off"
    await tstat.poll()
    assert data.desired == {}


async def test_undoing_a_change_before_it_is_sent_needs_no_push(env):
    data, tstat = env
    data.set_mode("off")
    data.set_mode("heat")
    assert data.desired == {}
    assert await tstat.poll() is False


async def test_fan_ack_does_not_confirm_a_rejected_mode(env):
    data, tstat = env
    tstat.reject.add("mode")
    data.set_mode("off")
    data.set_fan_mode("low")
    await tstat.poll()  # acknowledges only continuous_fan
    assert tstat.mode_setting == "heat"
    assert "mode" in data.desired
    assert data.observed("mode") == "heat"


@pytest.mark.parametrize("ids", [["op_mode"], ["zone_hold"], ["zone_schedule"], ["continuous_fan"]])
async def test_known_acks_do_not_confirm_backlight(env, ids):
    data, tstat = env
    data.set_blight(80)
    await fetch_config(tstat)
    await tstat.post_notification(ids)
    assert "blight" in data.desired
    await tstat.post_notification([*ids, "some_setting"])
    assert "blight" not in data.desired


async def test_turning_back_on_restores_auto_not_the_resolved_mode(env):
    data, tstat = env
    data.set_mode("auto")
    await tstat.poll()
    await tstat.poll()
    assert tstat.status["mode"] == "cool"  # /status shows the resolved mode
    assert data.last_on_mode == "auto"
    data.set_mode("off")
    await tstat.poll()
    await tstat.poll()
    assert data.last_on_mode == "auto"


async def test_auto_set_on_the_wall_is_remembered(env):
    data, tstat = env
    tstat.set_mode_setting("auto")
    await tstat.post_echo()
    await tstat.poll()
    assert data.last_on_mode == "auto"


async def test_template_without_echo_leaves_the_screen_lock_alone():
    data = ThermostatData(SERIAL, "x")
    srv = ObserverThermostatServer(data, 0, lambda: None)
    data.set_mode("cool")
    config = ET.fromstring(srv._config_xml())
    assert config.findtext("mode") == "cool"
    assert config.find("scrLockoutCode") is None
    assert config.find("scrLockout") is None
    data.set_scr_lockout(True)
    config = ET.fromstring(srv._config_xml())
    assert config.findtext("scrLockout") == "on"
    assert config.find("scrLockoutCode") is None
