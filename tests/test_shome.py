from datetime import timedelta

import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.exceptions import HomeAssistantError
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_fire_time_changed

from custom_components.shome_wallpad import api as shome
from custom_components.shome_wallpad.const import DOMAIN

from .conftest import PASSWORD

DATA = {"user_id": "u", "password_hash": shome.hash_password(PASSWORD)}


async def setup(hass, **options):
    entry = MockConfigEntry(domain=DOMAIN, unique_id="u", data=DATA, options=options)
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


def by_name(hass, domain, name):
    return next(s for s in hass.states.async_all(domain) if name in s.attributes["friendly_name"])


async def call(hass, domain, service, entity, **data):
    await hass.services.async_call(
        domain, service, {"entity_id": entity.entity_id, **data}, blocking=True
    )


async def test_flow_never_stores_plain_password(hass, cloud):
    flow = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
    done = await hass.config_entries.flow.async_configure(
        flow["flow_id"], {"user_id": "u", "password": PASSWORD}
    )
    await hass.async_block_till_done()
    assert done["type"] == "create_entry"
    assert PASSWORD not in str(done["data"])


@pytest.mark.parametrize(
    ("reply", "error"), [({"result": 3}, "invalid_auth"), ({"result": 2}, "locked")]
)
async def test_flow_errors(hass, cloud, reply, error):
    cloud.login_reply = reply
    flow = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
    for _ in range(2):
        flow = await hass.config_entries.flow.async_configure(
            flow["flow_id"], {"user_id": "u", "password": PASSWORD}
        )
        assert flow["errors"] == {"base": error}
    # A locked account must not be tried again.
    assert cloud.logins == (1 if error == "locked" else 2)


async def test_legacy_devices_and_control(hass, cloud):
    entry = await setup(hass)
    assert entry.state is ConfigEntryState.LOADED
    assert len(hass.states.async_all("light")) == 2
    assert not hass.states.async_all("button")  # Door is opt-in.
    assert entry.runtime_data.data.unsupported == ["MOTION (TD00000078)"]

    light = by_name(hass, "light", "조명11")
    assert light.state == "off"
    await call(hass, "light", "turn_on", light)
    assert hass.states.get(light.entity_id).state == "on"

    heat = by_name(hass, "climate", "방")
    assert (heat.state, heat.attributes["current_temperature"], heat.attributes["temperature"]) == ("heat", 24, 22)
    await call(hass, "climate", "set_temperature", heat, temperature=25)
    await call(hass, "climate", "turn_off", heat)
    heat = hass.states.get(heat.entity_id)
    assert (heat.state, heat.attributes["temperature"]) == ("off", 25)

    await call(hass, "switch", "turn_off", by_name(hass, "switch", "콘센트"))
    assert cloud.commands == [
        ("light/L1/11/on-off", "ON"),
        ("heater/H1/1/temperature", "25"),
        ("heater/H1/1/on-off", "OFF"),
        ("smartConcent/O1/off", None),
    ]
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_door_button_when_enabled(hass, cloud):
    await setup(hass, enable_door=True)
    await call(hass, "button", "press", by_name(hass, "button", "현관문"))
    assert cloud.commands == [("doorlocks/D1/open-mode", None)]


async def test_ignored_command_returns_to_real_state(hass, cloud, monkeypatch):
    entry = await setup(hass)
    light = by_name(hass, "light", "조명11")
    await call(hass, "light", "turn_on", light)
    cloud.light["11"] = 0  # The panel did not follow the command.
    key = next(k for k in entry.runtime_data._pending)
    entry.runtime_data._pending[key] = (0, {"on": True})
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=9))
    await hass.async_block_till_done(wait_background_tasks=True)
    await entry.runtime_data.async_refresh()
    assert hass.states.get(light.entity_id).state == "off"


async def test_expired_token_logs_in_once(hass, cloud):
    entry = await setup(hass)
    cloud.token = "revoked"
    entry.runtime_data.api._last_login -= 120
    await entry.runtime_data.async_refresh()
    assert entry.runtime_data.last_update_success
    assert cloud.logins == 2


async def test_server_failure(hass, cloud):
    entry = await setup(hass)
    light = by_name(hass, "light", "조명11")
    cloud.down = True
    with pytest.raises(HomeAssistantError):
        await call(hass, "light", "turn_on", light)
    await entry.runtime_data.async_refresh()
    assert hass.states.get(light.entity_id).state == "unavailable"
    cloud.down = False
    await entry.runtime_data.async_refresh()
    assert hass.states.get(light.entity_id).state == "off"


@pytest.mark.parametrize("mhps", [True])
async def test_mhps(hass, cloud):
    cloud.forbidden = {"aircon"}
    entry = await setup(hass)
    assert cloud.logins == 1
    light = by_name(hass, "light", "거실 천장")
    await call(hass, "light", "turn_on", light)
    heat = hass.states.async_all("climate")[0]
    await call(hass, "climate", "turn_off", heat)
    await call(hass, "climate", "set_temperature", heat, temperature=20)
    assert cloud.commands == [
        ("light/01/power/1", None),
        ("boiler/bl/01/power/0/1", None),  # Hot water stays on.
        ("boiler/bl/01/one_function/heatingdesireroom/20", None),
    ]
    await entry.runtime_data.async_refresh()
    assert entry.runtime_data.last_update_success
    assert entry.runtime_data.data.unsupported == ["vf"]


async def test_options(hass, cloud):
    entry = await setup(hass)
    flow = await hass.config_entries.options.async_init(entry.entry_id)
    await hass.config_entries.options.async_configure(
        flow["flow_id"], {"scan_interval": 60, "enable_door": True}
    )
    await hass.async_block_till_done()
    assert hass.states.async_all("button")
    assert entry.runtime_data.update_interval == timedelta(seconds=60)


@pytest.mark.parametrize("mhps", [True])
async def test_entrance_switch_keeps_valves(hass, cloud):
    await setup(hass)
    switch = hass.states.async_all("switch")[0]
    assert switch.state == "on"
    await call(hass, "switch", "turn_off", switch)
    assert hass.states.get(switch.entity_id).state == "off"
    assert cloud.commands == [("outswitch/01/power/0/0/1", None)]
    cloud.entrance["gv01"] = "?"
    with pytest.raises(HomeAssistantError):
        await call(hass, "switch", "turn_on", switch)
    assert len(cloud.commands) == 1


@pytest.mark.parametrize("mhps", [True])
async def test_every_device_type_is_found(hass, cloud):
    cloud.empty_once = {"light", "boiler/bl"}  # Found again by the retry.
    entry = await setup(hass)
    names = {device.name for device in entry.runtime_data.data.devices.values()}
    assert names == {"거실 천장", "거실 난방", "현관 일괄 조명"}
    assert entry.runtime_data.data.failed == []


@pytest.mark.parametrize("mhps", [True])
async def test_works_without_inventory(hass, cloud):
    cloud.things = []
    cloud.forbidden = {"aircon"}
    entry = await setup(hass)
    assert len(entry.runtime_data.data.devices) == 3
    assert cloud.logins == 1


async def test_switching_everything_at_once_does_not_overlap(hass, cloud):
    entry = await setup(hass)
    lights = [state.entity_id for state in hass.states.async_all("light")]
    refresh = hass.async_create_task(entry.runtime_data.async_refresh())
    await hass.services.async_call("light", "turn_off", {"entity_id": lights}, blocking=True)
    await refresh
    assert len(cloud.commands) == 2
    assert cloud.max_busy == 1
