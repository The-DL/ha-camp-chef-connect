"""Config flow and runtime tests against the fake cloud."""

from __future__ import annotations

import asyncio
from unittest.mock import patch

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from homeassistant import config_entries
from homeassistant.components.climate import HVACMode
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.setup import async_setup_component
from homeassistant.util.unit_system import US_CUSTOMARY_SYSTEM

from custom_components.camp_chef_connect.const import DOMAIN

from .conftest import PIN, TOKEN

CLIMATE = "climate.woodwind"
GRILL = "custom_components.camp_chef_connect.grill"
CONNECTION = "custom_components.camp_chef_connect.connection"


async def _wait_for_write(hass: HomeAssistant, cloud, count: int) -> bytes:
    for _ in range(50):
        if len(cloud.grill.writes) >= count:
            await asyncio.sleep(0.05)  # let the read-back of MODE land
            await hass.async_block_till_done()
            return cloud.grill.writes[count - 1]
        await asyncio.sleep(0.02)
    raise AssertionError(f"expected {count} writes, got {cloud.grill.writes}")


async def _setup(hass: HomeAssistant, options: dict | None = None) -> MockConfigEntry:
    hass.config.units = US_CUSTOMARY_SYSTEM
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="user-1",
        data={"email": "me@example.com", "token": TOKEN},
        options={"read_only": False} if options is None else options,
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def test_config_flow(hass: HomeAssistant, cloud) -> None:
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"email": " Me@Example.com "}
    )
    assert result["step_id"] == "pin"

    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"pin": "000000"})
    assert result["errors"] == {"base": "invalid_pin"}

    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"pin": PIN})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "me@example.com"
    assert result["data"] == {"email": "me@example.com", "token": TOKEN}
    assert result["result"].unique_id == "user-1"


async def test_entities_reflect_grill(hass: HomeAssistant, cloud) -> None:
    entry = await _setup(hass)
    assert entry.state is ConfigEntryState.LOADED

    climate = hass.states.get(CLIMATE)
    assert climate.state == HVACMode.HEAT
    assert climate.attributes["current_temperature"] == 221
    assert climate.attributes["temperature"] == 225
    assert climate.attributes["min_temp"] == 160
    assert climate.attributes["max_temp"] == 500
    assert hass.states.get("sensor.woodwind_chamber_temperature").state == "221"
    assert hass.states.get("sensor.woodwind_probe_1").state == "145"
    assert hass.states.get("sensor.woodwind_probe_2").state == "unknown"
    assert hass.states.get("sensor.woodwind_probe_4") is not None
    assert hass.states.get("sensor.woodwind_pellet_level").state == "70"
    assert hass.states.get("sensor.woodwind_mode").state == "run"
    assert hass.states.get("number.woodwind_smoke_level").state == "3"
    assert hass.states.get("binary_sensor.woodwind_connected").state == "on"
    assert hass.states.get("binary_sensor.woodwind_fault").state == "off"

    open_msg = cloud.ws_open_messages[0]
    assert open_msg["path"] == "/client-socket/grill-1"
    assert open_msg["queryParams"] == {"jwt": [TOKEN]}


async def test_set_temperature_and_smoke(hass: HomeAssistant, cloud) -> None:
    await _setup(hass)

    await hass.services.async_call(
        "climate", "set_temperature", {"entity_id": CLIMATE, "temperature": 250}, blocking=True
    )
    assert await _wait_for_write(hass, cloud, 1) == bytes([1, 2, 0x11, 0x00, 0xFA, 0x03, 0x00])

    await hass.services.async_call(
        "number",
        "set_value",
        {"entity_id": "number.woodwind_smoke_level", "value": 7},
        blocking=True,
    )
    assert await _wait_for_write(hass, cloud, 2) == bytes([1, 2, 0x11, 0x00, 0xFA, 0x07, 0x00])
    assert hass.states.get(CLIMATE).attributes["temperature"] == 250


async def test_shutdown_but_no_remote_ignition(hass: HomeAssistant, cloud) -> None:
    await _setup(hass)

    await hass.services.async_call(
        "climate", "set_hvac_mode", {"entity_id": CLIMATE, "hvac_mode": "off"}, blocking=True
    )
    assert await _wait_for_write(hass, cloud, 1) == bytes([1, 2, 0])
    assert hass.states.get(CLIMATE).state == HVACMode.OFF
    assert hass.states.get("number.woodwind_smoke_level").state == "unavailable"
    assert hass.states.get("sensor.woodwind_smoke_level").state == "unknown"

    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            "climate", "set_hvac_mode", {"entity_id": CLIMATE, "hvac_mode": "heat"}, blocking=True
        )
    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            "climate", "set_temperature", {"entity_id": CLIMATE, "temperature": 250}, blocking=True
        )
    assert cloud.grill.writes == [bytes([1, 2, 0])]


async def test_socket_auth_failure_starts_reauth(hass: HomeAssistant, cloud) -> None:
    cloud.reject_socket_auth = True
    entry = await _setup(hass)
    await hass.async_block_till_done()
    flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert [f["context"]["source"] for f in flows] == ["reauth"]
    assert entry.state is ConfigEntryState.LOADED


async def test_rejected_token_fails_setup_with_reauth(hass: HomeAssistant, cloud) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN, unique_id="user-1", data={"email": "me@example.com", "token": "bad"}
    )
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.SETUP_ERROR
    flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert flows and flows[0]["context"]["source"] == "reauth"


async def test_never_touches_cloud_cook_goal(hass: HomeAssistant, cloud) -> None:
    await _setup(hass)
    await hass.services.async_call(
        "climate", "set_temperature", {"entity_id": CLIMATE, "temperature": 250}, blocking=True
    )
    await _wait_for_write(hass, cloud, 1)
    assert cloud.grill_patches == []


async def _set_temp(hass: HomeAssistant, temperature: int) -> None:
    await hass.services.async_call(
        "climate",
        "set_temperature",
        {"entity_id": CLIMATE, "temperature": temperature},
        blocking=True,
    )


async def _turn_off(hass: HomeAssistant) -> None:
    await hass.services.async_call("climate", "turn_off", {"entity_id": CLIMATE}, blocking=True)


@pytest.fixture
def quick():
    """Shorten how long the grill gets to answer."""
    with (
        patch(f"{GRILL}.READ_TIMEOUT", 0.3),
        patch(f"{GRILL}.CONFIRM_TIMEOUT", 0.3),
        patch(f"{GRILL}.CONFIRM_RETRY", 0.05),
    ):
        yield


async def test_unconfirmed_temperature_is_shown_then_reverted(
    hass: HomeAssistant, cloud, quick
) -> None:
    await _setup(hass)
    cloud.grill.silent_after_write = True
    task = asyncio.create_task(_set_temp(hass, 240))
    # Not _until(): it would wait for the whole call, and so miss this.
    async with asyncio.timeout(5):
        while hass.states.get(CLIMATE).attributes["temperature"] != 240:
            await asyncio.sleep(0.01)
    with pytest.raises(HomeAssistantError, match="did not confirm"):
        await task
    assert hass.states.get(CLIMATE).attributes["temperature"] == 225


@pytest.mark.parametrize("mode", [b"\x00", b"\x01\x05", b"\x05"])
async def test_missed_mode_change_cannot_light_grill(
    hass: HomeAssistant, cloud, quick, mode: bytes
) -> None:
    """HA still shows it running, but it was shut off at the controller."""
    await _setup(hass)
    cloud.grill.values[1] = mode
    assert hass.states.get(CLIMATE).state == HVACMode.HEAT
    with pytest.raises(HomeAssistantError):
        await _set_temp(hass, 250)
    assert cloud.grill.writes == []
    assert hass.states.get(CLIMATE).state != HVACMode.HEAT


async def test_smoke_change_cannot_light_grill(hass: HomeAssistant, cloud, quick) -> None:
    await _setup(hass)
    cloud.grill.values[1] = b"\x00"
    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            "number",
            "set_value",
            {"entity_id": "number.woodwind_smoke_level", "value": 7},
            blocking=True,
        )
    assert cloud.grill.writes == []


async def test_no_write_when_grill_does_not_answer(hass: HomeAssistant, cloud, quick) -> None:
    await _setup(hass)
    cloud.grill.silent = True
    with pytest.raises(HomeAssistantError, match="nothing was changed"):
        await _set_temp(hass, 250)
    assert cloud.grill.writes == []


async def test_unknown_mode_is_not_shown_as_running_or_off(hass: HomeAssistant, cloud) -> None:
    await _setup(hass)
    await cloud.push([bytes([1, 4, 5])])
    await _until(hass, lambda: hass.states.get(CLIMATE).state == "unknown")


async def test_off_works_when_ha_wrongly_thinks_it_is_off(
    hass: HomeAssistant, cloud, quick
) -> None:
    await _setup(hass)
    await cloud.push([bytes([1, 4, 0])])
    await _until(hass, lambda: hass.states.get(CLIMATE).state == HVACMode.OFF)
    await _turn_off(hass)  # the grill itself still reports RUN
    assert cloud.grill.writes == [bytes([1, 2, 0])]
    assert cloud.grill.values[1] == b"\x00"


async def test_off_does_not_interrupt_cooldown(hass: HomeAssistant, cloud, quick) -> None:
    await _setup(hass)
    cloud.grill.values[1] = b"\x01\x05"
    await _turn_off(hass)
    assert cloud.grill.writes == []


async def test_lost_shutdown_is_retried(hass: HomeAssistant, cloud, quick) -> None:
    await _setup(hass)
    cloud.grill.ignore_writes = 1
    await _turn_off(hass)
    assert cloud.grill.writes == [bytes([1, 2, 0])] * 2
    assert hass.states.get(CLIMATE).state == HVACMode.OFF


async def test_failed_shutdown_raises_and_still_shows_lit(
    hass: HomeAssistant, cloud, quick
) -> None:
    await _setup(hass)
    cloud.grill.ignore_writes = 99
    with pytest.raises(HomeAssistantError, match="may still be lit"):
        await _turn_off(hass)
    assert hass.states.get(CLIMATE).state == HVACMode.HEAT


async def test_temperature_change_cannot_undo_shutdown(hass: HomeAssistant, cloud, quick) -> None:
    await _setup(hass)
    results = await asyncio.gather(
        _set_temp(hass, 250), _turn_off(hass), _set_temp(hass, 260), return_exceptions=True
    )
    assert results[1] is None
    assert isinstance(results[2], HomeAssistantError)
    assert cloud.grill.values[1] == b"\x00"
    assert cloud.grill.writes[-1] == bytes([1, 2, 0])


async def test_silent_grill_goes_unavailable_and_recovers(hass: HomeAssistant, cloud) -> None:
    """No offline announcement and the socket stays up: only polling notices."""
    with (
        patch(f"{CONNECTION}.POLL_INTERVAL", 0.1),
        patch(f"{CONNECTION}.STALE_AFTER", 0.5),
        patch(f"{CONNECTION}.RECONNECT_MIN", 0.1),
    ):
        await _setup(hass)
        await asyncio.sleep(1)
        await hass.async_block_till_done()
        assert hass.states.get(CLIMATE).state == HVACMode.HEAT  # polling keeps it fresh
        opens = len(cloud.ws_open_messages)

        cloud.grill.silent = True
        await _until(hass, lambda: hass.states.get(CLIMATE).state == "unavailable", timeout=2)
        assert hass.states.get("binary_sensor.woodwind_connected").state == "off"
        await _until(hass, lambda: len(cloud.ws_open_messages) == opens + 1)
        await asyncio.sleep(1)
        assert len(cloud.ws_open_messages) == opens + 1  # reconnects once, not in a loop

        cloud.grill.silent = False
        await _until(hass, lambda: hass.states.get(CLIMATE).state == HVACMode.HEAT)


async def test_offline_announcement_and_return(hass: HomeAssistant, cloud) -> None:
    await _setup(hass)
    assert hass.states.get(CLIMATE).state == HVACMode.HEAT

    await cloud.set_online(False)
    await _until(hass, lambda: hass.states.get(CLIMATE).state == "unavailable")
    assert hass.states.get("binary_sensor.woodwind_connected").state == "off"

    cloud.reads.clear()
    cloud.grill.values[6] = (180).to_bytes(2, "big")
    await cloud.set_online(True)
    # Coming back triggers a full re-read without waiting for the next poll.
    await _until(hass, lambda: hass.states.get(CLIMATE).state == HVACMode.HEAT)
    assert 2 in cloud.reads  # model is re-read too
    assert hass.states.get(CLIMATE).attributes["current_temperature"] == 180


async def test_brief_socket_drop_stays_available(hass: HomeAssistant, cloud) -> None:
    await _setup(hass)
    opens = len(cloud.ws_open_messages)
    await cloud.drop_sockets()
    await hass.async_block_till_done()
    assert hass.states.get(CLIMATE).state == HVACMode.HEAT
    assert hass.states.get("binary_sensor.woodwind_connected").state == "on"
    await _until(hass, lambda: len(cloud.ws_open_messages) > opens, timeout=10)


async def test_setup_with_grill_offline(hass: HomeAssistant, cloud) -> None:
    cloud.grill.online = False
    loop = asyncio.get_running_loop()
    started = loop.time()
    await _setup(hass)
    # No 15 s wait for a model report that will not come.
    assert loop.time() - started < 5
    await hass.async_block_till_done()
    assert hass.states.get(CLIMATE).state == "unavailable"
    assert hass.states.get("binary_sensor.woodwind_connected").state == "off"
    assert hass.states.get("sensor.woodwind_probe_4") is not None  # model from the cloud

    await _until(hass, lambda: cloud.live is not None)
    await cloud.set_online(True)
    await _until(hass, lambda: hass.states.get(CLIMATE).state == HVACMode.HEAT)


async def _until(hass: HomeAssistant, predicate, timeout: float = 5) -> None:
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout
    while not predicate():
        if loop.time() > end:
            raise AssertionError("condition not met in time")
        await asyncio.sleep(0.02)
        await hass.async_block_till_done()


async def test_read_only_by_default(hass: HomeAssistant, cloud) -> None:
    with patch(f"{CONNECTION}.POLL_INTERVAL", 0.05):
        entry = await _setup(hass, options={})
        await asyncio.sleep(0.5)  # setup and many polls
    assert hass.states.async_entity_ids("climate") == []
    assert hass.states.async_entity_ids("number") == []
    assert hass.states.get("sensor.woodwind_chamber_temperature").state == "221"
    assert hass.states.get("sensor.woodwind_set_temperature").state == "225"
    assert hass.states.get("sensor.woodwind_smoke_level").state == "3"
    # Even code that bypasses the entities cannot write.
    grill = entry.runtime_data.grills[0]
    with pytest.raises(HomeAssistantError, match="read-only"):
        await grill.async_set_run(250, 3)
    with pytest.raises(HomeAssistantError, match="read-only"):
        await grill.async_shutdown()
    assert cloud.grill.writes == []
    assert cloud.grill_patches == []


async def test_read_only_can_be_switched(hass: HomeAssistant, cloud) -> None:
    entry = await _setup(hass, options={})
    for read_only, state in ((False, HVACMode.HEAT), (True, "unavailable")):
        result = await hass.config_entries.options.async_init(entry.entry_id)
        await hass.config_entries.options.async_configure(
            result["flow_id"], {"read_only": read_only}
        )
        await hass.async_block_till_done()
        assert entry.state is ConfigEntryState.LOADED
        assert hass.states.get(CLIMATE).state == state
    assert cloud.grill.writes == []


async def test_forms_reach_the_frontend(hass: HomeAssistant, cloud, hass_client) -> None:
    """The forms must survive the JSON conversion the browser depends on."""
    entry = await _setup(hass, options={})
    assert await async_setup_component(hass, "config", {})
    client = await hass_client()
    for url, handler, fields in (
        ("/api/config/config_entries/flow", DOMAIN, ["email"]),
        ("/api/config/config_entries/options/flow", entry.entry_id, ["read_only", "model_name"]),
    ):
        resp = await client.post(url, json={"handler": handler})
        assert resp.status == 200
        assert [f["name"] for f in (await resp.json())["data_schema"]] == fields


async def test_model_name(hass: HomeAssistant, cloud) -> None:
    entry = await _setup(hass, options={})
    registry = dr.async_get(hass)

    def model() -> tuple[str | None, str | None]:
        [device] = dr.async_entries_for_config_entry(registry, entry.entry_id)
        return device.model, device.model_id

    code = entry.runtime_data.grills[0].model
    assert model() == (code, None)
    for typed, expected in (
        ({"model_name": " Woodwind 36 "}, ("Woodwind 36", code)),
        ({}, (code, None)),
    ):
        result = await hass.config_entries.options.async_init(entry.entry_id)
        await hass.config_entries.options.async_configure(
            result["flow_id"], {"read_only": True, **typed}
        )
        await hass.async_block_till_done()
        assert model() == expected
