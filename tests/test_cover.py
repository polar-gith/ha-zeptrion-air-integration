"""Blind direction, position, travel times, scenes and calibration against the simulated zApp."""

from __future__ import annotations

import asyncio
from unittest.mock import patch

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.zeptrion_air.const import CONF_HOSTNAME, DOMAIN


async def _wait_for(predicate, timeout: float = 5.0) -> None:
    async with asyncio.timeout(timeout):
        while not predicate():
            await asyncio.sleep(0.02)


async def _setup(hass: HomeAssistant, device, host: str, options: dict | None = None) -> MockConfigEntry:
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=f"zapp-{device.serial}",
        unique_id=device.serial,
        data={CONF_HOSTNAME: host},
        options=options or {},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    await _wait_for(lambda: entry.runtime_data.websocket_listener.connected)
    return entry


def _eid(hass: HomeAssistant, domain: str, unique_id: str) -> str:
    entity_id = er.async_get(hass).async_get_entity_id(domain, DOMAIN, unique_id)
    assert entity_id
    return entity_id


async def _value(hass, device, clock, at: float, value: int, channel: int = 1) -> None:
    clock.now = at
    await device.push({"eid1": {"ch": channel, "val": value}})
    await asyncio.sleep(0.05)
    await hass.async_block_till_done()


async def _key(hass, device, clock, at: float, key: int) -> None:
    clock.now = at
    await device.press(key, release_after=0.01)
    await asyncio.sleep(0.05)
    await hass.async_block_till_done()


async def test_direction_from_wall_key_and_full_run(hass: HomeAssistant, fake_zapp, clock) -> None:
    device, host = fake_zapp
    entry = await _setup(hass, device, host)
    cover = _eid(hass, "cover", f"zapp_{device.serial}_ch1")

    await _key(hass, device, clock, 1000.0, 6)  # key 6 = ch1 down
    await _value(hass, device, clock, 1000.2, 100)
    assert hass.states.get(cover).state == "closing"

    await _value(hass, device, clock, 1060.2, 0)  # relay timer
    state = hass.states.get(cover)
    assert state.state == "closed"
    assert state.attributes["end_stop"] == "bottom"

    # scene: direction unknown, end stop forgotten
    await _value(hass, device, clock, 1100.0, 100)
    await _value(hass, device, clock, 1160.0, 0)
    assert hass.states.get(cover).attributes["end_stop"] is None

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_position_and_set_position(hass: HomeAssistant, fake_zapp, clock) -> None:
    device, host = fake_zapp
    entry = await _setup(
        hass, device, host, {"travel_up_ch1": 50.0, "travel_down_ch1": 40.0}
    )
    cover = _eid(hass, "cover", f"zapp_{device.serial}_ch1")

    clock.now = 2000.0
    await hass.services.async_call("cover", "open_cover", {"entity_id": cover}, blocking=True)
    await _value(hass, device, clock, 2000.1, 100)
    await _value(hass, device, clock, 2060.1, 0)
    state = hass.states.get(cover)
    assert state.state == "open"
    assert state.attributes["current_position"] == 100

    clock.now = 2100.0
    await hass.services.async_call(
        "cover", "set_cover_position", {"entity_id": cover, "position": 50}, blocking=True
    )
    assert device.commands[-1] == (1, "move_close_20000")
    await _value(hass, device, clock, 2100.1, 100)
    await _value(hass, device, clock, 2120.1, 0)  # timed command ends by itself
    # a timed move is not stopped by hand, so it counts as a full run? No: it must
    # end at the estimate, not at the end stop.
    assert hass.states.get(cover).attributes["current_position"] == 50

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_old_learning_switches_are_removed(hass: HomeAssistant, fake_zapp, clock) -> None:
    """The learning mode switches of older versions disappear on setup."""
    device, host = fake_zapp
    entry = MockConfigEntry(
        domain=DOMAIN, title=f"zapp-{device.serial}", unique_id=device.serial, data={CONF_HOSTNAME: host}
    )
    entry.add_to_hass(hass)
    registry = er.async_get(hass)
    old = registry.async_get_or_create(
        "switch", DOMAIN, f"zapp_{device.serial}_blind_learning", config_entry=entry
    )
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert registry.async_get(old.entity_id) is None
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_reversing_with_opposite_key_keeps_direction(hass: HomeAssistant, fake_zapp, clock) -> None:
    """Seen on a real zApp: key up while moving down -> 0, then 100 for the up run."""
    device, host = fake_zapp
    entry = await _setup(hass, device, host)
    cover = _eid(hass, "cover", f"zapp_{device.serial}_ch1")

    await _key(hass, device, clock, 7000.0, 6)
    await _value(hass, device, clock, 7000.2, 100)
    await _key(hass, device, clock, 7059.0, 5)  # reverse
    await _value(hass, device, clock, 7059.2, 0)
    await _value(hass, device, clock, 7059.4, 100)
    assert hass.states.get(cover).state == "opening"
    await _value(hass, device, clock, 7120.0, 0)  # ends by itself
    assert hass.states.get(cover).attributes["end_stop"] == "top"

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_travel_times_taken_over_from_full_runs(hass: HomeAssistant, fake_zapp, clock) -> None:
    device, host = fake_zapp
    entry = await _setup(hass, device, host)
    cover = _eid(hass, "cover", f"zapp_{device.serial}_ch1")
    runtime = entry.runtime_data

    # full run down (start unknown): end stop bottom, no sample yet
    await _key(hass, device, clock, 8000.0, 6)
    await _value(hass, device, clock, 8000.2, 100)
    await _value(hass, device, clock, 8059.2, 0)
    assert "travel_down_ch1" not in entry.options
    # full run up from the bottom, ended by the zApp: travel time up taken over
    await _key(hass, device, clock, 8100.0, 5)
    await _value(hass, device, clock, 8100.2, 100)
    await _value(hass, device, clock, 8161.2, 0)
    await hass.async_block_till_done()
    assert entry.options["travel_up_ch1"] == 61.0
    # and down
    await _key(hass, device, clock, 8200.0, 6)
    await _value(hass, device, clock, 8200.2, 100)
    await _value(hass, device, clock, 8259.3, 0)
    await hass.async_block_till_done()
    assert entry.options["travel_down_ch1"] == 59.1

    # taken over live, without reloading the hub
    assert entry.runtime_data is runtime
    state = hass.states.get(cover)
    assert state.attributes["travel_time_up"] == 61.0
    assert state.attributes["current_position"] == 0

    # a single deviating run does not change a known value
    await _key(hass, device, clock, 8300.0, 5)
    await _value(hass, device, clock, 8300.2, 100)
    await _value(hass, device, clock, 8363.2, 0)
    await hass.async_block_till_done()
    assert entry.options["travel_up_ch1"] == 61.0

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_tilt_time_option(hass: HomeAssistant, fake_zapp, clock) -> None:
    device, host = fake_zapp
    entry = await _setup(
        hass, device, host,
        {"travel_up_ch1": 61.0, "travel_down_ch1": 59.0, "tilt_time_ch1": 1.2},
    )
    cover = _eid(hass, "cover", f"zapp_{device.serial}_ch1")

    # full run down: closed, slats closed
    await _key(hass, device, clock, 9000.0, 6)
    await _value(hass, device, clock, 9000.2, 100)
    await _value(hass, device, clock, 9059.2, 0)
    state = hass.states.get(cover)
    assert state.attributes["current_position"] == 0
    assert state.attributes["current_tilt_position"] == 0

    assert state.attributes["tilt_dead_time"] == 0.35  # default 350 ms

    # tilt button: one step (default step duration 250 ms) up, within the dead time
    clock.now = 9090.0
    await hass.services.async_call("cover", "open_cover_tilt", {"entity_id": cover}, blocking=True)
    assert device.commands[-1] == (1, "move_open_250")
    await _value(hass, device, clock, 9090.1, 100)
    await _value(hass, device, clock, 9090.35, 0)
    state = hass.states.get(cover)
    assert state.attributes["current_tilt_position"] == 0
    assert state.attributes["current_position"] == 0 and state.attributes["end_stop"] == "bottom"

    # a 600 ms step: 250 ms after the dead time, opening runs from 0.35 to 1.2 s = about 29 %
    clock.now = 9092.0
    await hass.services.async_call(DOMAIN, "blind_up_step", {"entity_id": cover, "duration": 600}, blocking=True)
    await _value(hass, device, clock, 9092.1, 100)
    await _value(hass, device, clock, 9092.7, 0)
    state = hass.states.get(cover)
    assert state.attributes["current_tilt_position"] == 29  # 29.4
    assert state.attributes["current_position"] == 0 and state.attributes["end_stop"] == "bottom"

    # step back down, then open the slats fully: tilt position 100
    clock.now = 9095.0
    await hass.services.async_call("cover", "close_cover_tilt", {"entity_id": cover}, blocking=True)
    assert device.commands[-1] == (1, "move_close_250")
    await _value(hass, device, clock, 9095.1, 100)
    await _value(hass, device, clock, 9095.35, 0)
    assert hass.states.get(cover).attributes["current_tilt_position"] == 9  # 8.6
    clock.now = 9100.0
    await hass.services.async_call(
        "cover", "set_cover_tilt_position", {"entity_id": cover, "tilt_position": 100}, blocking=True
    )
    # closing had no dead time (250 ms down from 29.4 % over 1.2 s = 8.6 %);
    # opening from partly open: no dead time, the remaining share of 0.85 s
    assert device.commands[-1] == (1, f"move_open_{int(round((100 - 8.6) / 100 * 0.85 * 1000))}")
    await _value(hass, device, clock, 9100.1, 100)
    await _value(hass, device, clock, 9101.4, 0)
    state = hass.states.get(cover)
    assert state.attributes["current_tilt_position"] == 100
    assert state.attributes["current_position"] == 0

    # set position 50: no slat turn needed any more
    clock.now = 9200.0
    await hass.services.async_call(
        "cover", "set_cover_position", {"entity_id": cover, "position": 50}, blocking=True
    )
    assert device.commands[-1] == (1, f"move_open_{round(0.5 * (61.0 - 1.2) * 1000)}")

    # dead time set to 0 in the options: a 250 ms step turns the slats right away
    hass.config_entries.async_update_entry(entry, options={**entry.options, "tilt_dead_time_ch1": 0})
    await hass.async_block_till_done()
    assert hass.states.get(cover).attributes["tilt_dead_time"] == 0.0

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_missed_stop_is_recovered(hass: HomeAssistant, fake_zapp, clock) -> None:
    from datetime import timedelta

    from homeassistant.util import dt as dt_util
    from pytest_homeassistant_custom_component.common import async_fire_time_changed

    device, host = fake_zapp
    entry = await _setup(hass, device, host, {"travel_up_ch1": 61.0, "travel_down_ch1": 59.0})
    cover = _eid(hass, "cover", f"zapp_{device.serial}_ch1")

    await _key(hass, device, clock, 10000.0, 5)
    await _value(hass, device, clock, 10000.2, 100)
    assert hass.states.get(cover).state == "opening"
    # the "0" never arrives; the channel stands
    device.values[1] = 0
    clock.now = 10080.0
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=80))
    await hass.async_block_till_done()
    await _wait_for(lambda: hass.states.get(cover).state != "opening")
    assert hass.states.get(cover).state == "open"

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_renamed_blind_is_re_added_with_services(hass: HomeAssistant, fake_zapp, clock) -> None:
    """Renaming the entity_id re-adds the entity outside platform setup."""
    device, host = fake_zapp
    entry = await _setup(hass, device, host, {"travel_up_ch1": 61.0, "travel_down_ch1": 59.0})
    old = _eid(hass, "cover", f"zapp_{device.serial}_ch1")
    er.async_get(hass).async_update_entity(old, new_entity_id="cover.renamed_blind")
    await hass.async_block_till_done()
    assert hass.states.get("cover.renamed_blind") is not None

    await hass.services.async_call(
        DOMAIN, "blind_recall_s1", {"entity_id": "cover.renamed_blind"}, blocking=True
    )
    assert device.commands[-1][1] == "recall_s1"

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_store_scene_by_action_and_button(hass: HomeAssistant, fake_zapp, clock) -> None:
    """S1-S4 can be stored from HA; a moving blind is refused."""
    from homeassistant.exceptions import HomeAssistantError

    device, host = fake_zapp
    entry = await _setup(hass, device, host, {"travel_up_ch1": 61.0, "travel_down_ch1": 59.0})
    cover = _eid(hass, "cover", f"zapp_{device.serial}_ch1")
    button = _eid(hass, "button", f"zapp_{device.serial}_ch1_blind_store_s2")
    assert er.async_get(hass).async_get(button).entity_category == "config"

    # position unknown: stored right away, like holding the scene key
    await hass.services.async_call(
        DOMAIN, "blind_store_scene", {"entity_id": cover, "scene": 4}, blocking=True
    )
    assert device.commands[-1] == (1, "store_s4")
    # coming from the top: stored right away
    await _key(hass, device, clock, 900.0, 5)
    await _value(hass, device, clock, 900.1, 100)
    await _value(hass, device, clock, 961.2, 0)
    await hass.services.async_call(
        DOMAIN, "blind_store_scene", {"entity_id": cover, "scene": 3}, blocking=True
    )
    assert device.commands[-1] == (1, "store_s3")

    await hass.services.async_call("button", "press", {"entity_id": button}, blocking=True)
    assert device.commands[-1] == (1, "store_s2")

    # while the blind moves nothing is stored
    await _key(hass, device, clock, 1000.0, 5)
    await _value(hass, device, clock, 1000.1, 100)
    sent = len(device.commands)
    with pytest.raises(HomeAssistantError):
        await hass.services.async_call("button", "press", {"entity_id": button}, blocking=True)
    assert len(device.commands) == sent

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def _run_after_command(hass, device, clock, command: str, start: float, seconds: float) -> None:
    """Wait for the command, then simulate a run that the zApp ends by itself."""
    await _wait_for(lambda: device.commands and device.commands[-1] == (1, command))
    device.commands.append((0, "seen"))  # marker, so the next wait sees a new command
    await _value(hass, device, clock, start, 100)
    await _value(hass, device, clock, start + seconds, 0)


async def test_calibration_run_measures_travel_times(hass: HomeAssistant, fake_zapp, clock) -> None:
    device, host = fake_zapp
    entry = await _setup(hass, device, host, {"travel_up_ch1": 50.0, "travel_down_ch1": 50.0})
    cover = _eid(hass, "cover", f"zapp_{device.serial}_ch1")
    button = _eid(hass, "button", f"zapp_{device.serial}_ch1_blind_calibrate")
    assert er.async_get(hass).async_get(button).entity_category == "config"

    # known position 40 % before calibrating
    await _key(hass, device, clock, 9000.0, 6)
    await _value(hass, device, clock, 9000.1, 100)
    await _value(hass, device, clock, 9050.1, 0)  # bottom
    await hass.services.async_call("cover", "set_cover_position", {"entity_id": cover, "position": 40}, blocking=True)
    await _value(hass, device, clock, 9060.0, 100)
    await _value(hass, device, clock, 9080.0, 0)
    assert hass.states.get(cover).attributes["current_position"] == 40

    clock.now = 9100.0
    await hass.services.async_call("button", "press", {"entity_id": button}, blocking=True)
    await _run_after_command(hass, device, clock, "open", 9100.5, 30.0)
    await _wait_for(lambda: hass.states.get(cover).attributes.get("calibration", "").startswith("2/3"))
    await _run_after_command(hass, device, clock, "close", 9131.0, 59.2)
    await _run_after_command(hass, device, clock, "open", 9191.0, 61.4)
    await hass.async_block_till_done()

    assert entry.options["travel_down_ch1"] == 59.2
    assert entry.options["travel_up_ch1"] == 61.4
    # back to 40 %: a timed move down of 60 % of 59.2 s does not fit a timed command
    assert hass.states.get(cover).attributes["calibration"] == "back to 40 %"
    await _wait_for(lambda: device.commands[-1][1] == "close")
    from datetime import timedelta

    from homeassistant.util import dt as dt_util
    from pytest_homeassistant_custom_component.common import async_fire_time_changed

    await _value(hass, device, clock, 9253.0, 100)
    clock.now = 9253.0 + 0.6 * 59.2
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=60))  # stop timer
    await _wait_for(lambda: device.commands[-1][1] == "stop")
    await _value(hass, device, clock, 9253.0 + 0.6 * 59.2, 0)
    await _wait_for(lambda: "calibration" not in hass.states.get(cover).attributes)
    assert hass.states.get(cover).attributes["current_position"] == 40
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_calibration_returns_to_closed_with_tilt(hass: HomeAssistant, fake_zapp, clock) -> None:
    """A blind closed before calibrating runs down again and the slats get their tilt back."""
    device, host = fake_zapp
    entry = await _setup(
        hass, device, host,
        {"travel_up_ch1": 61.0, "travel_down_ch1": 59.0, "tilt_time_ch1": 1.2},
    )
    cover = _eid(hass, "cover", f"zapp_{device.serial}_ch1")

    # closed, slats turned to about 25 %
    await _key(hass, device, clock, 9000.0, 6)
    await _value(hass, device, clock, 9000.1, 100)
    await _value(hass, device, clock, 9059.1, 0)
    await hass.services.async_call(
        "cover", "set_cover_tilt_position", {"entity_id": cover, "tilt_position": 25}, blocking=True
    )
    tilt_25 = f"move_open_{int(round((0.35 + 0.25 * 0.85) * 1000))}"  # dead time + 25 % of 0.85 s
    assert device.commands[-1] == (1, tilt_25)
    await _value(hass, device, clock, 9070.0, 100)
    await _value(hass, device, clock, 9070.5625, 0)
    state = hass.states.get(cover)
    assert state.attributes["current_position"] == 0
    assert state.attributes["current_tilt_position"] == 25

    clock.now = 9100.0
    await hass.services.async_call(DOMAIN, "blind_calibrate", {"entity_id": cover}, blocking=True)
    await _run_after_command(hass, device, clock, "open", 9100.5, 61.0)
    await _run_after_command(hass, device, clock, "close", 9162.0, 59.2)
    await _run_after_command(hass, device, clock, "open", 9222.0, 61.4)
    # back down to the bottom, then the slats
    await _wait_for(lambda: hass.states.get(cover).attributes.get("calibration") == "back to 0 %")
    await _run_after_command(hass, device, clock, "close", 9284.0, 59.2)
    await _wait_for(lambda: device.commands[-1] == (1, tilt_25))
    await _value(hass, device, clock, 9344.0, 100)
    await _value(hass, device, clock, 9344.5625, 0)
    await _wait_for(lambda: "calibration" not in hass.states.get(cover).attributes)

    assert entry.options["travel_down_ch1"] == 59.2
    assert entry.options["travel_up_ch1"] == 61.4
    state = hass.states.get(cover)
    assert state.state == "closed"
    assert state.attributes["current_position"] == 0
    assert state.attributes["current_tilt_position"] == 25
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_calibration_keeps_times_when_return_fails(hass: HomeAssistant, fake_zapp, clock) -> None:
    """The travel times are stored even if the way back to the old position does not end."""
    device, host = fake_zapp
    entry = await _setup(hass, device, host, {"travel_up_ch1": 50.0, "travel_down_ch1": 50.0})
    cover = _eid(hass, "cover", f"zapp_{device.serial}_ch1")

    await _key(hass, device, clock, 9000.0, 6)
    await _value(hass, device, clock, 9000.1, 100)
    await _value(hass, device, clock, 9050.1, 0)  # closed
    clock.now = 9100.0
    await hass.services.async_call(DOMAIN, "blind_calibrate", {"entity_id": cover}, blocking=True)
    await _run_after_command(hass, device, clock, "open", 9100.5, 50.0)
    await _run_after_command(hass, device, clock, "close", 9151.0, 59.2)
    # the measuring runs already wait; the way back down gets a short timeout and no end
    with patch("custom_components.zeptrion_air.cover.CALIBRATION_RUN_TIMEOUT_S", 0.2):
        await _run_after_command(hass, device, clock, "open", 9211.0, 61.4)
        await _wait_for(lambda: device.commands[-1] == (1, "close"))
        await _wait_for(lambda: "calibration" not in hass.states.get(cover).attributes)
    await hass.async_block_till_done()

    assert entry.options["travel_down_ch1"] == 59.2
    assert entry.options["travel_up_ch1"] == 61.4
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_calibration_aborted_when_stopped(hass: HomeAssistant, fake_zapp, clock) -> None:
    device, host = fake_zapp
    entry = await _setup(hass, device, host, {"travel_up_ch1": 50.0, "travel_down_ch1": 50.0})
    cover = _eid(hass, "cover", f"zapp_{device.serial}_ch1")

    clock.now = 9100.0
    await hass.services.async_call(DOMAIN, "blind_calibrate", {"entity_id": cover}, blocking=True)
    await _run_after_command(hass, device, clock, "open", 9100.5, 30.0)
    await _wait_for(lambda: device.commands[-1] == (1, "close"))
    await _value(hass, device, clock, 9131.0, 100)
    await hass.services.async_call("cover", "stop_cover", {"entity_id": cover}, blocking=True)
    await _value(hass, device, clock, 9140.0, 0)
    await hass.async_block_till_done()

    assert entry.options["travel_down_ch1"] == 50.0
    assert "calibration" not in hass.states.get(cover).attributes
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_calibration_from_the_top_when_the_zapp_ignores_open(hass: HomeAssistant, fake_zapp, clock) -> None:
    """At the top a zApp may ignore "open" (no motor start): that is the reference."""
    device, host = fake_zapp
    entry = await _setup(hass, device, host, {"travel_up_ch1": 50.0, "travel_down_ch1": 50.0})
    cover = _eid(hass, "cover", f"zapp_{device.serial}_ch1")
    with patch("custom_components.zeptrion_air.cover.CALIBRATION_START_TIMEOUT_S", 0.3):
        clock.now = 9100.0
        await hass.services.async_call(DOMAIN, "blind_calibrate", {"entity_id": cover}, blocking=True)
        await _wait_for(lambda: device.commands and device.commands[-1] == (1, "open"))
        # no run: after the start timeout the down run is commanded
        await _run_after_command(hass, device, clock, "close", 9101.0, 59.0)
        await _run_after_command(hass, device, clock, "open", 9161.0, 61.0)
        await hass.async_block_till_done()
    assert entry.options["travel_down_ch1"] == 59.0
    assert entry.options["travel_up_ch1"] == 61.0
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_scene_from_middle_with_bottom_reference(hass: HomeAssistant, fake_zapp, clock) -> None:
    """A scene: the zApp runs down to the bottom end stop, then up for the stored time."""
    device, host = fake_zapp
    entry = await _setup(hass, device, host, {"travel_up_ch1": 31.5, "travel_down_ch1": 31.0})
    cover = _eid(hass, "cover", f"zapp_{device.serial}_ch1")

    # known position 70 %: from the bottom 70 % of 31.5 s up
    await _key(hass, device, clock, 1000.0, 6)
    await _value(hass, device, clock, 1000.1, 100)
    await _value(hass, device, clock, 1031.1, 0)
    await hass.services.async_call("cover", "set_cover_position", {"entity_id": cover, "position": 70}, blocking=True)
    await _value(hass, device, clock, 1040.0, 100)
    await _value(hass, device, clock, 1040.0 + 0.7 * 31.5, 0)
    assert hass.states.get(cover).attributes["current_position"] == 70

    # recall S1 (stored: 19.1 s up from the bottom)
    clock.now = 1100.0
    await hass.services.async_call(DOMAIN, "blind_recall_s1", {"entity_id": cover}, blocking=True)
    await _value(hass, device, clock, 1100.3, 100)
    await _value(hass, device, clock, 1123.6, 0)  # zApp ends at the bottom (stored from there)
    assert hass.states.get(cover).attributes["current_position"] == 0
    await _value(hass, device, clock, 1124.1, 100)  # right away up
    assert hass.states.get(cover).state == "opening"
    await _value(hass, device, clock, 1143.2, 0)
    state = hass.states.get(cover)
    assert state.state == "open"
    assert 57 <= state.attributes["current_position"] <= 61

    # from the bottom only the run up follows
    clock.now = 1149.9
    await hass.services.async_call("cover", "close_cover", {"entity_id": cover}, blocking=True)
    await _value(hass, device, clock, 1150.0, 100)
    await _value(hass, device, clock, 1170.0, 0)
    assert hass.states.get(cover).attributes["current_position"] == 0
    clock.now = 1200.0
    await hass.services.async_call(DOMAIN, "blind_recall_s1", {"entity_id": cover}, blocking=True)
    await _value(hass, device, clock, 1200.3, 100)
    assert hass.states.get(cover).state == "opening"
    await _value(hass, device, clock, 1219.4, 0)
    assert 57 <= hass.states.get(cover).attributes["current_position"] <= 61

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_scene_stopped_by_hand_keeps_estimate(hass: HomeAssistant, fake_zapp, clock) -> None:
    device, host = fake_zapp
    entry = await _setup(hass, device, host, {"travel_up_ch1": 31.5, "travel_down_ch1": 31.0})
    cover = _eid(hass, "cover", f"zapp_{device.serial}_ch1")
    await _key(hass, device, clock, 1000.0, 5)
    await _value(hass, device, clock, 1000.1, 100)
    await _value(hass, device, clock, 1031.6, 0)  # top
    clock.now = 1100.0
    await hass.services.async_call(DOMAIN, "blind_recall_s1", {"entity_id": cover}, blocking=True)
    await _value(hass, device, clock, 1100.3, 100)
    clock.now = 1110.0
    await hass.services.async_call("cover", "stop_cover", {"entity_id": cover}, blocking=True)
    await _value(hass, device, clock, 1110.3, 0)
    position = hass.states.get(cover).attributes["current_position"]
    assert 60 <= position <= 75  # ~10 s down from the top, not snapped to the bottom
    assert hass.states.get(cover).attributes["last_run"]["stopped_by_hand"] is True
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_scene_from_middle_with_top_reference(hass: HomeAssistant, fake_zapp, clock) -> None:
    """A scene stored coming from the top: up to the top first, then down (slats closed)."""
    device, host = fake_zapp
    entry = await _setup(hass, device, host, {"travel_up_ch1": 31.5, "travel_down_ch1": 31.0, "tilt_time_ch1": 1.2})
    cover = _eid(hass, "cover", f"zapp_{device.serial}_ch1")
    await _key(hass, device, clock, 1000.0, 6)
    await _value(hass, device, clock, 1000.1, 100)
    await _value(hass, device, clock, 1031.1, 0)
    await hass.services.async_call("cover", "set_cover_position", {"entity_id": cover, "position": 70}, blocking=True)
    await _value(hass, device, clock, 1040.0, 100)
    await _value(hass, device, clock, 1040.0 + 1.2 + 0.7 * 30.3, 0)
    assert hass.states.get(cover).attributes["current_position"] == 70

    clock.now = 1100.0
    await hass.services.async_call(DOMAIN, "blind_recall_s2", {"entity_id": cover}, blocking=True)
    await _value(hass, device, clock, 1100.3, 100)
    await _value(hass, device, clock, 1100.3 + 0.3 * 30.3, 0)  # up to the top
    assert hass.states.get(cover).attributes["end_stop"] == "top"
    assert hass.states.get(cover).attributes["last_run"]["stopped_by_hand"] is False  # the zApp ended it
    await _value(hass, device, clock, 1110.0, 100)  # right away down
    assert hass.states.get(cover).state == "closing"
    await _value(hass, device, clock, 1110.0 + 15.5, 0)
    state = hass.states.get(cover)
    assert 48 <= state.attributes["current_position"] <= 54
    assert state.attributes["current_tilt_position"] == 0

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_wall_key_release_stops_the_run(hass: HomeAssistant, fake_zapp, clock) -> None:
    """Hold-to-move: the run ends with the key release and is not an end stop."""
    device, host = fake_zapp
    entry = await _setup(hass, device, host, {"travel_up_ch1": 31.5, "travel_down_ch1": 31.0})
    cover = _eid(hass, "cover", f"zapp_{device.serial}_ch1")
    await _key(hass, device, clock, 1000.0, 5)
    await _value(hass, device, clock, 1000.1, 100)
    await _value(hass, device, clock, 1032.0, 0)  # top, ended by the zApp
    assert hass.states.get(cover).attributes["end_stop"] == "top"

    # hold the down key for 7.9 s: the motor runs until the release
    clock.now = 1100.0
    bta = ["."] * 9
    bta[6 - 1] = "P"
    await device.push({"eid2": {"bta": "".join(bta)}})
    await asyncio.sleep(0.05)
    await _value(hass, device, clock, 1100.4, 100)
    clock.now = 1107.9
    await device.push({"eid2": {"bta": "........."}})
    await asyncio.sleep(0.05)
    await _value(hass, device, clock, 1108.0, 0)
    state = hass.states.get(cover)
    assert state.attributes["end_stop"] is None
    assert 70 <= state.attributes["current_position"] <= 80

    # a short tap only turns the slats: no jump to the end stop
    clock.now = 1200.0
    bta = ["."] * 9
    bta[5 - 1] = "P"
    await device.push({"eid2": {"bta": "".join(bta)}})
    await asyncio.sleep(0.05)
    await _value(hass, device, clock, 1200.4, 100)
    clock.now = 1200.6
    await device.push({"eid2": {"bta": "........."}})
    await asyncio.sleep(0.05)
    await _value(hass, device, clock, 1200.7, 0)
    assert hass.states.get(cover).attributes["end_stop"] is None

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_store_scene_coming_from_the_bottom(hass: HomeAssistant, fake_zapp, clock) -> None:
    """Stored right away, nothing moves; a notification says the replay ends upwards."""
    from homeassistant.components import persistent_notification

    device, host = fake_zapp
    entry = await _setup(hass, device, host, {"travel_up_ch1": 31.5, "travel_down_ch1": 31.0})
    cover = _eid(hass, "cover", f"zapp_{device.serial}_ch1")
    await _key(hass, device, clock, 1000.0, 6)
    await _value(hass, device, clock, 1000.1, 100)
    await _value(hass, device, clock, 1031.1, 0)  # bottom
    clock.now = 1040.0
    await hass.services.async_call("cover", "set_cover_position", {"entity_id": cover, "position": 40}, blocking=True)
    await _value(hass, device, clock, 1040.1, 100)
    await _value(hass, device, clock, 1040.1 + 0.4 * 31.5, 0)
    assert hass.states.get(cover).attributes["current_position"] == 40

    sent = len(device.commands)
    clock.now = 1100.0
    await hass.services.async_call(DOMAIN, "blind_store_scene", {"entity_id": cover, "scene": 1}, blocking=True)
    assert device.commands[sent:] == [(1, "store_s1")]
    assert hass.states.get(cover).attributes["current_position"] == 40
    notes = persistent_notification._async_get_or_create_notifications(hass)
    assert any("coming from the bottom" in note["message"] for note in notes.values())

    # at the bottom itself (slats only) no notification
    persistent_notification.async_dismiss(hass, f"zeptrion_air_scene_{entry.entry_id}_1")
    await _key(hass, device, clock, 1200.0, 6)
    await _value(hass, device, clock, 1200.1, 100)
    await _value(hass, device, clock, 1231.1, 0)
    await hass.services.async_call(DOMAIN, "blind_store_scene", {"entity_id": cover, "scene": 2}, blocking=True)
    assert device.commands[-1] == (1, "store_s2")
    notes = persistent_notification._async_get_or_create_notifications(hass)
    assert not any("coming from the bottom" in note["message"] for note in notes.values())

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_unknown_run_from_middle_told_by_duration(hass: HomeAssistant, fake_zapp, clock) -> None:
    """A scene or open/close from another zApp's Smartbutton: no hint, direction from the duration."""
    device, host = fake_zapp
    entry = await _setup(hass, device, host, {"travel_up_ch1": 31.5, "travel_down_ch1": 31.0})
    cover = _eid(hass, "cover", f"zapp_{device.serial}_ch1")
    await _key(hass, device, clock, 1000.0, 6)
    await _value(hass, device, clock, 1000.1, 100)
    await _value(hass, device, clock, 1031.1, 0)
    clock.now = 1040.0
    await hass.services.async_call("cover", "set_cover_position", {"entity_id": cover, "position": 70}, blocking=True)
    await _value(hass, device, clock, 1040.1, 100)
    await _value(hass, device, clock, 1040.1 + 0.7 * 31.5, 0)

    # scene stored from the top, triggered elsewhere: up 9.5 s, then down 15.5 s
    await _value(hass, device, clock, 1100.0, 100)
    await _value(hass, device, clock, 1109.5, 0)
    assert hass.states.get(cover).attributes["current_position"] == 100
    await _value(hass, device, clock, 1110.0, 100)
    await _value(hass, device, clock, 1125.5, 0)
    assert 48 <= hass.states.get(cover).attributes["current_position"] <= 52

    # a run of unknown direction that ends at neither end: position unknown
    await _value(hass, device, clock, 1200.0, 100)
    await _value(hass, device, clock, 1205.0, 0)
    assert hass.states.get(cover).attributes.get("current_position") is None

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_blind_step_actions(hass: HomeAssistant, fake_zapp, clock) -> None:
    """blind_up_step / blind_down_step (heldchen/ha-zeptrion-air) use the step duration."""
    device, host = fake_zapp
    await _setup(hass, device, host, {"step_duration_ms": 600})
    cover = _eid(hass, "cover", f"zapp_{device.serial}_ch1")

    clock.now = 500.0
    await hass.services.async_call(DOMAIN, "blind_up_step", {"entity_id": cover}, blocking=True)
    assert device.commands[-1] == (1, "move_open_600")
    await _value(hass, device, clock, 500.1, 100)
    await _value(hass, device, clock, 500.7, 0)

    clock.now = 510.0
    await hass.services.async_call(DOMAIN, "blind_down_step", {"entity_id": cover}, blocking=True)
    assert device.commands[-1] == (1, "move_close_600")
    await _value(hass, device, clock, 510.1, 100)
    await _value(hass, device, clock, 510.7, 0)


async def test_blind_step_actions_homersdroid_names_and_duration(hass: HomeAssistant, fake_zapp, clock) -> None:
    """blind_step_up / blind_step_down (HomersDroid fork) and the optional duration in ms."""
    import voluptuous as vol

    device, host = fake_zapp
    await _setup(hass, device, host, {"step_duration_ms": 600})
    cover = _eid(hass, "cover", f"zapp_{device.serial}_ch1")
    calls = (
        ("blind_step_up", {}, "move_open_600"),
        ("blind_step_down", {"duration": 1200}, "move_close_1200"),
        ("blind_up_step", {"duration": "300"}, "move_open_300"),
        ("blind_down_step", {}, "move_close_600"),
    )
    for n, (service, data, command) in enumerate(calls):
        clock.now = 600.0 + n * 10
        await hass.services.async_call(DOMAIN, service, {"entity_id": cover, **data}, blocking=True)
        assert device.commands[-1] == (1, command), service
        await _value(hass, device, clock, clock.now + 0.1, 100)
        await _value(hass, device, clock, clock.now + 0.5, 0)
    for duration in (50, 40000):
        with pytest.raises(vol.Invalid):
            await hass.services.async_call(
                DOMAIN, "blind_step_up", {"entity_id": cover, "duration": duration}, blocking=True
            )


async def test_run_started_by(hass: HomeAssistant, fake_zapp, clock) -> None:
    """last_run.started_by: home_assistant, wall_key (Smartfront) or other (older faces, scenes elsewhere)."""
    device, host = fake_zapp
    await _setup(hass, device, host)
    cover = _eid(hass, "cover", f"zapp_{device.serial}_ch1")

    # Home Assistant command
    clock.now = 100.0
    await hass.services.async_call("cover", "close_cover", {"entity_id": cover}, blocking=True)
    await _value(hass, device, clock, 100.3, 100)
    assert hass.states.get(cover).attributes["started_by"] == "home_assistant"
    await _value(hass, device, clock, 160.0, 0)
    assert hass.states.get(cover).attributes["last_run"]["started_by"] == "home_assistant"

    # Smartfront key
    await _key(hass, device, clock, 200.0, 5)  # key 5 = ch1 up
    await _value(hass, device, clock, 200.2, 100)
    await _value(hass, device, clock, 205.0, 0)
    assert hass.states.get(cover).attributes["last_run"]["started_by"] == "wall_key"

    # No command, no key event: older button face, Smartbutton, other zApp
    await _value(hass, device, clock, 300.0, 100)
    await _value(hass, device, clock, 306.0, 0)
    assert hass.states.get(cover).attributes["last_run"]["started_by"] == "other"

    # A command long before does not count
    clock.now = 400.0
    await hass.services.async_call("cover", "stop_cover", {"entity_id": cover}, blocking=True)
    await _value(hass, device, clock, 420.0, 100)
    await _value(hass, device, clock, 425.0, 0)
    assert hass.states.get(cover).attributes["last_run"]["started_by"] == "other"


async def test_scene_stored_from_home_assistant_shows_its_values(hass: HomeAssistant, fake_zapp, clock) -> None:
    """A scene stored from HA ends, when recalled from HA, at what the zApp replays."""
    from datetime import timedelta

    from homeassistant.util import dt as dt_util
    from pytest_homeassistant_custom_component.common import async_fire_time_changed

    device, host = fake_zapp
    entry = await _setup(
        hass, device, host, {"travel_up_ch1": 61.0, "travel_down_ch1": 59.0, "tilt_time_ch1": 1.2}
    )
    cover = _eid(hass, "cover", f"zapp_{device.serial}_ch1")

    # at the bottom, slats tilted up 600 ms: stored as S1 with that tilt
    await _key(hass, device, clock, 1000.0, 6)
    await _value(hass, device, clock, 1000.1, 100)
    await _value(hass, device, clock, 1059.1, 0)
    clock.now = 1070.0
    await hass.services.async_call(DOMAIN, "blind_up_step", {"entity_id": cover, "duration": 600}, blocking=True)
    await _value(hass, device, clock, 1070.1, 100)
    await _value(hass, device, clock, 1070.9, 0)  # reported late: the commanded 0.6 s count
    assert hass.states.get(cover).attributes["current_tilt_position"] == 29
    await hass.services.async_call(DOMAIN, "blind_store_scene", {"entity_id": cover, "scene": 1}, blocking=True)
    assert hass.states.get(cover).attributes["scene_s1"] == {"position": 0.0, "tilt": 29.4, "end_stop": "bottom"}

    # slats opened further, then S1 recalled: the zApp closes, then tilts up again
    clock.now = 1080.0
    await hass.services.async_call("cover", "set_cover_tilt_position", {"entity_id": cover, "tilt_position": 100}, blocking=True)
    await _value(hass, device, clock, 1080.1, 100)
    await _value(hass, device, clock, 1080.8, 0)
    clock.now = 1090.0
    await hass.services.async_call(DOMAIN, "blind_recall_s1", {"entity_id": cover}, blocking=True)
    await _value(hass, device, clock, 1090.1, 100)
    await _value(hass, device, clock, 1091.4, 0)
    await _value(hass, device, clock, 1091.6, 100)
    await _value(hass, device, clock, 1092.2, 0)
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=3))
    await hass.async_block_till_done()
    state = hass.states.get(cover)
    assert state.attributes["current_position"] == 0
    assert state.attributes["current_tilt_position"] == 29
    assert state.attributes["end_stop"] == "bottom"

    # coming from the top to 50 %: the replay ends with a run down, slats closed
    await _key(hass, device, clock, 1100.0, 5)
    await _value(hass, device, clock, 1100.1, 100)
    await _value(hass, device, clock, 1161.2, 0)
    clock.now = 1170.0
    await hass.services.async_call("cover", "set_cover_position", {"entity_id": cover, "position": 50}, blocking=True)
    await _value(hass, device, clock, 1170.1, 100)
    await _value(hass, device, clock, 1170.1 + 1.2 + 0.5 * (59.0 - 1.2), 0)
    clock.now = 1200.0
    await hass.services.async_call(DOMAIN, "blind_up_step", {"entity_id": cover, "duration": 500}, blocking=True)
    await _value(hass, device, clock, 1200.1, 100)
    await _value(hass, device, clock, 1200.6, 0)
    assert hass.states.get(cover).attributes["current_tilt_position"] > 0
    await hass.services.async_call(DOMAIN, "blind_store_scene", {"entity_id": cover, "scene": 4}, blocking=True)
    assert hass.states.get(cover).attributes["scene_s4"]["tilt"] == 0.0

    # recalled while the blind already stands there: nothing moves, the values apply
    clock.now = 1210.0
    await hass.services.async_call(DOMAIN, "blind_recall_s4", {"entity_id": cover}, blocking=True)
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=6))
    await hass.async_block_till_done()
    assert hass.states.get(cover).attributes["current_tilt_position"] == 0

    # a command in between cancels the pending scene values
    clock.now = 1220.0
    await hass.services.async_call(DOMAIN, "blind_recall_s1", {"entity_id": cover}, blocking=True)
    await hass.services.async_call("cover", "stop_cover", {"entity_id": cover}, blocking=True)
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=12))
    await hass.async_block_till_done()
    assert hass.states.get(cover).attributes["current_tilt_position"] == 0

    # recalled while the motor still runs: the stop of that run is no scene end
    clock.now = 1230.0
    await hass.services.async_call("cover", "set_cover_position", {"entity_id": cover, "position": 60}, blocking=True)
    await _value(hass, device, clock, 1230.1, 100)
    clock.now = 1232.0
    await hass.services.async_call(DOMAIN, "blind_recall_s1", {"entity_id": cover}, blocking=True)
    await _value(hass, device, clock, 1233.0, 0)
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=20))
    await hass.async_block_till_done()
    state = hass.states.get(cover)
    assert state.attributes["current_position"] > 40
    assert state.attributes["end_stop"] is None

    # position unknown: nothing to remember
    await _value(hass, device, clock, 1300.0, 100)
    await _value(hass, device, clock, 1305.0, 0)
    await hass.services.async_call(DOMAIN, "blind_store_scene", {"entity_id": cover, "scene": 4}, blocking=True)
    assert "scene_s4" not in hass.states.get(cover).attributes

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


def test_scene_values_from_restored_attributes() -> None:
    from custom_components.zeptrion_air.cover import _scene_values

    assert _scene_values({"position": 0, "tilt": 9.4, "end_stop": "bottom"}) == {
        "position": 0.0, "tilt": 9.4, "end_stop": "bottom"
    }
    assert _scene_values({"position": 46, "tilt": None, "end_stop": "x"}) == {
        "position": 46.0, "tilt": None, "end_stop": None
    }
    assert _scene_values({"tilt": 3}) is None
    assert _scene_values("nonsense") is None


async def _program(hass: HomeAssistant, device, hub_id: str, key: int, data: dict) -> None:
    """Program the Smartbutton ``key`` with ``data`` (actions and/or requests)."""
    device.smartbutton_press.clear()
    await hass.services.async_call(
        DOMAIN, "program_smartbutton", {"device_id": hub_id, "wait": 10, **data}, blocking=True
    )
    await _wait_for(lambda: device.smartbutton_programming)
    count = len(device.smartbutton_programmes)
    await device.press(key, release_after=0.01)  # blinking: this press runs no programme
    device.smartbutton_press.set()
    await _wait_for(lambda: len(device.smartbutton_programmes) > count and not device.smartbutton_programming)
    await asyncio.sleep(0.05)
    await hass.async_block_till_done()


async def test_smartbutton_programmed_from_home_assistant_is_followed(hass: HomeAssistant, fake_zapp, clock) -> None:
    """A Smartbutton programmed from HA is followed like a command of its own."""
    from datetime import timedelta

    from homeassistant.helpers import device_registry as dr
    from homeassistant.util import dt as dt_util
    from pytest_homeassistant_custom_component.common import async_fire_time_changed

    device, host = fake_zapp
    entry = await _setup(
        hass, device, host, {"travel_up_ch1": 61.0, "travel_down_ch1": 59.0, "tilt_time_ch1": 1.2}
    )
    hub = dr.async_get(hass).async_get_device_by_identifier((DOMAIN, device.serial), entry.entry_id)
    cover = _eid(hass, "cover", f"zapp_{device.serial}_ch1")
    uid = f"zapp_{device.serial}_ch1"

    # keys 3 and 4 are Smartbuttons on the fake front
    await _program(hass, device, hub.id, 3, {"actions": [{"entity_id": cover, "command": "move_close_5000"}]})
    await _program(
        hass, device, hub.id, 4,
        {"actions": [{"entity_id": cover, "command": "recall_s1"}],
         "requests": [{"req": "GET", "loc": "192.0.2.5", "pth": "/x"}]},
    )
    assert entry.data["smartbuttons"] == {
        "3": [{"unique_id": uid, "command": "move_close_5000"}],
        "4": [{"unique_id": uid, "command": "recall_s1"}],
    }
    assert "last_run" not in hass.states.get(cover).attributes  # the presses while programming moved nothing

    # from the top, the Smartbutton runs 5 s down: started by it, commanded time counts
    await _key(hass, device, clock, 1000.0, 5)
    await _value(hass, device, clock, 1000.1, 100)
    await _value(hass, device, clock, 1061.1, 0)
    await _key(hass, device, clock, 1100.0, 3)
    await _value(hass, device, clock, 1100.1, 100)
    await _value(hass, device, clock, 1105.4, 0)  # reported late
    state = hass.states.get(cover)
    assert state.attributes["last_run"]["started_by"] == "smartbutton"
    assert state.attributes["current_position"] == round(100 - (5.0 - 1.2) / (59.0 - 1.2) * 100)
    assert state.attributes["current_tilt_position"] == 0

    # S1 stored from HA at the bottom with slats tilted, recalled by the Smartbutton
    clock.now = 1110.0
    await hass.services.async_call("cover", "close_cover", {"entity_id": cover}, blocking=True)
    await _value(hass, device, clock, 1110.1, 100)
    await _value(hass, device, clock, 1170.0, 0)
    clock.now = 1180.0
    await hass.services.async_call(DOMAIN, "blind_up_step", {"entity_id": cover, "duration": 600}, blocking=True)
    await _value(hass, device, clock, 1180.1, 100)
    await _value(hass, device, clock, 1180.7, 0)
    await hass.services.async_call(DOMAIN, "blind_store_scene", {"entity_id": cover, "scene": 1}, blocking=True)
    clock.now = 1190.0
    await hass.services.async_call("cover", "set_cover_tilt_position", {"entity_id": cover, "tilt_position": 100}, blocking=True)
    await _value(hass, device, clock, 1190.1, 100)
    await _value(hass, device, clock, 1190.8, 0)
    await _key(hass, device, clock, 1200.0, 4)
    await _value(hass, device, clock, 1200.1, 100)
    await _value(hass, device, clock, 1201.4, 0)
    await _value(hass, device, clock, 1201.6, 100)
    await _value(hass, device, clock, 1202.2, 0)
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=3))
    await hass.async_block_till_done()
    state = hass.states.get(cover)
    assert state.attributes["current_tilt_position"] == 29
    assert state.attributes["last_run"]["started_by"] == "smartbutton"

    # reprogrammed with raw requests only: nothing left to follow on that key
    await _program(hass, device, hub.id, 3, {"requests": [{"req": "GET", "loc": "192.0.2.5", "pth": "/y"}]})
    assert entry.data["smartbuttons"] == {"4": [{"unique_id": uid, "command": "recall_s1"}]}

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_smartbutton_remembered_without_programming(hass: HomeAssistant, fake_zapp, clock) -> None:
    """A programme entered by hand (nothing blinks) is followed like a programmed one."""
    from homeassistant.exceptions import ServiceValidationError
    from homeassistant.helpers import device_registry as dr

    device, host = fake_zapp
    entry = await _setup(hass, device, host, {"travel_up_ch1": 61.0, "travel_down_ch1": 59.0})
    hub = dr.async_get(hass).async_get_device_by_identifier((DOMAIN, device.serial), entry.entry_id)
    cover = _eid(hass, "cover", f"zapp_{device.serial}_ch1")

    await hass.services.async_call(
        DOMAIN, "remember_smartbutton",
        {"device_id": hub.id, "key": 3, "actions": [{"entity_id": cover, "command": "move_close_5000"}]},
        blocking=True,
    )
    await hass.async_block_till_done()
    assert entry.data["smartbuttons"] == {"3": [{"unique_id": f"zapp_{device.serial}_ch1", "command": "move_close_5000"}]}
    assert not device.smartbutton_programmes  # the zApp was not touched

    await _key(hass, device, clock, 1000.0, 5)  # from the top
    await _value(hass, device, clock, 1000.1, 100)
    await _value(hass, device, clock, 1061.1, 0)
    await _key(hass, device, clock, 1100.0, 3)
    await _value(hass, device, clock, 1100.1, 100)
    await _value(hass, device, clock, 1105.2, 0)
    assert hass.states.get(cover).attributes["last_run"]["started_by"] == "smartbutton"
    assert hass.states.get(cover).attributes["last_run"]["stopped_by_hand"] is False  # timed, ended by the zApp

    # a key that is no Smartbutton is refused; without commands the entry is forgotten
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            DOMAIN, "remember_smartbutton", {"device_id": hub.id, "key": 1}, blocking=True
        )
    await hass.services.async_call(DOMAIN, "remember_smartbutton", {"device_id": hub.id, "key": 3}, blocking=True)
    await hass.async_block_till_done()
    assert entry.data["smartbuttons"] == {}


@pytest.mark.parametrize(
    ("options", "device_class", "tilt"),
    [
        ({}, "shutter", True),  # auto without slat time: as before
        ({"tilt_time_ch1": 1.2}, "blind", True),  # auto with slat time: venetian blind
        ({"blind_type_ch1": "venetian"}, "blind", True),
        ({"blind_type_ch1": "roller", "tilt_time_ch1": 1.2}, "shutter", False),
        ({"blind_type_ch1": "awning", "tilt_time_ch1": 1.2}, "awning", False),
    ],
)
async def test_blind_type(hass: HomeAssistant, fake_zapp, clock, options, device_class, tilt) -> None:
    """The blind type sets the device class (drawing) and whether there are slat actions."""
    from homeassistant.components.cover import CoverEntityFeature

    device, host = fake_zapp
    entry = await _setup(hass, device, host, {"travel_up_ch1": 31.5, "travel_down_ch1": 31.0, **options})
    cover = _eid(hass, "cover", f"zapp_{device.serial}_ch1")
    await _key(hass, device, clock, 1000.0, 5)
    await _value(hass, device, clock, 1000.1, 100)
    await _value(hass, device, clock, 1031.6, 0)  # top
    state = hass.states.get(cover)
    assert state.attributes["device_class"] == device_class
    features = CoverEntityFeature(state.attributes["supported_features"])
    assert bool(features & CoverEntityFeature.OPEN_TILT) is tilt
    assert bool(features & CoverEntityFeature.SET_POSITION)
    assert ("current_tilt_position" in state.attributes) is (tilt and "tilt_time_ch1" in options)
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_awning_channel_is_an_awning(hass: HomeAssistant, fake_zapp, clock) -> None:
    """A channel set up as awning in the zApp (category 6) is an awning without slats."""
    from homeassistant.components.cover import CoverEntityFeature

    device, host = fake_zapp
    device.channels[1]["cat"] = "6"
    entry = await _setup(hass, device, host, {"travel_up_ch1": 31.5, "travel_down_ch1": 31.0, "tilt_time_ch1": 1.2})
    cover = _eid(hass, "cover", f"zapp_{device.serial}_ch1")
    state = hass.states.get(cover)
    assert state.attributes["device_class"] == "awning"
    assert not CoverEntityFeature(state.attributes["supported_features"]) & CoverEntityFeature.OPEN_TILT
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
