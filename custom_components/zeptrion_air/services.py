"""Integration-wide actions: program a Smartbutton, write names back to the zApp."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import re
from typing import Any

import voluptuous as vol
from homeassistant.components import persistent_notification
from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.core import HomeAssistant, ServiceCall, callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.dispatcher import async_dispatcher_connect, async_dispatcher_send
from homeassistant.helpers.service import async_extract_entity_ids

from .api import (
    CHDES_TEXT_BYTES,
    ZeptrionAirApiClientError,
    ZeptrionAirApiClientNotFoundError,
    compact_smartbutton_requests,
    truncate_utf8,
)
from .const import (
    CONF_HOSTNAME,
    CONF_IP_ADDRESS,
    CONF_SMARTBUTTONS,
    DOMAIN,
    SIGNAL_KEY_EVENT,
    SERVICE_PROGRAM_SMARTBUTTON,
    SERVICE_REMEMBER_SMARTBUTTON,
    SERVICE_WRITE_NAME,
    SIGNAL_CHANNEL_DESCRIPTOR,
)
from .smartfront import KeyEvent

_LOGGER = logging.getLogger(__name__)

# Commands a Smartbutton may send to a channel (Feller API 3.6.3, without delete_s)
_PLAIN_COMMANDS = {
    "on", "off", "toggle", "stop", "open", "close", "dim_up", "dim_down",
    "move_open", "move_close", "recall_s1", "recall_s2", "recall_s3", "recall_s4",
}
_TIMED_COMMAND = re.compile(r"(move_open|move_close|dim_up|dim_down|dim)_(\d{3,5})")
_CHANNEL_UID = re.compile(r"zapp_(\d+)_ch(\d)(?:_light)?$")
_REQUEST_KEYS = ("req", "loc", "pth", "typ", "hdr", "prt", "bdy")
# The key press may reach Home Assistant shortly after prgn answers.
KEY_REPORT_WAIT_S = 2.0


def valid_command(value: Any) -> str:
    """A channel command, timed commands within 100-32000 ms."""
    command = str(value).strip()
    if command in _PLAIN_COMMANDS:
        return command
    match = _TIMED_COMMAND.fullmatch(command)
    if match and 100 <= int(match.group(2)) <= 32000:
        return command
    raise vol.Invalid(f"unknown command {command!r}")


PROGRAM_SCHEMA = vol.All(
    vol.Schema(
        {
            vol.Required("device_id"): cv.string,
            vol.Optional("actions"): vol.All(
                cv.ensure_list,
                [vol.Schema({vol.Required("entity_id"): cv.entity_id, vol.Required("command"): valid_command})],
            ),
            vol.Optional("requests"): vol.All(
                cv.ensure_list,
                [vol.Schema({vol.Optional(k): cv.string for k in _REQUEST_KEYS})],
            ),
            vol.Optional("wait", default=60): vol.All(vol.Coerce(int), vol.Range(min=10, max=120)),
        }
    ),
    cv.has_at_least_one_key("actions", "requests"),
)


REMEMBER_SCHEMA = vol.Schema(
    {
        vol.Required("device_id"): cv.string,
        vol.Required("key"): vol.All(vol.Coerce(int), vol.Range(min=1, max=8)),
        vol.Optional("actions", default=list): vol.All(
            cv.ensure_list,
            [vol.Schema({vol.Required("entity_id"): cv.entity_id, vol.Required("command"): valid_command})],
        ),
    }
)


def _loaded_entry(hass: HomeAssistant, entry_id: str) -> ConfigEntry | None:
    entry = hass.config_entries.async_get_entry(entry_id)
    if entry is None or entry.domain != DOMAIN or entry.state is not ConfigEntryState.LOADED:
        return None
    return entry


def _entry_of_device(hass: HomeAssistant, device_id: str) -> ConfigEntry:
    device = dr.async_get(hass).async_get(device_id)
    if device is None:
        raise ServiceValidationError(translation_domain=DOMAIN, translation_key="device_not_found", translation_placeholders={"device_id": device_id})
    # A device belongs to one config entry (config_entry_id since Home Assistant
    # 2026.7; the set config_entries is deprecated and goes in 2027.10).
    entry_id = getattr(device, "config_entry_id", None)
    entry_ids = [entry_id] if entry_id else list(device.config_entries)
    for entry_id in entry_ids:
        if (entry := _loaded_entry(hass, entry_id)) is not None:
            return entry
    raise ServiceValidationError(translation_domain=DOMAIN, translation_key="not_a_loaded_zapp", translation_placeholders={"device": str(device.name_by_user or device.name)})


def _host_of(entry: ConfigEntry) -> str:
    """Address another zApp is reached at: the IP address when known."""
    return str(entry.data.get(CONF_IP_ADDRESS) or entry.data.get(CONF_HOSTNAME))


def _unique_id_of(hass: HomeAssistant, entity_id: str) -> str:
    reg_entry = er.async_get(hass).async_get(entity_id)
    return reg_entry.unique_id if reg_entry is not None else entity_id


def _request_for_action(hass: HomeAssistant, entity_id: str, command: str) -> dict[str, str]:
    reg_entry = er.async_get(hass).async_get(entity_id)
    if reg_entry is None or reg_entry.platform != DOMAIN or not reg_entry.config_entry_id:
        raise ServiceValidationError(translation_domain=DOMAIN, translation_key="not_a_zeptrion_entity", translation_placeholders={"entity_id": entity_id})
    match = _CHANNEL_UID.fullmatch(reg_entry.unique_id)
    target = _loaded_entry(hass, reg_entry.config_entry_id)
    if match is None or target is None:
        raise ServiceValidationError(translation_domain=DOMAIN, translation_key="not_a_zeptrion_entity", translation_placeholders={"entity_id": entity_id})
    return {
        "req": "POST",
        "loc": _host_of(target),
        "pth": f"/zrap/chctrl/ch{match.group(2)}",
        "typ": "application/x-www-form-urlencoded",
        "bdy": f"cmd={command}",
    }


async def _async_program_smartbutton(hass: HomeAssistant, call: ServiceCall) -> None:
    entry = _entry_of_device(hass, call.data["device_id"])
    runtime = entry.runtime_data
    if not runtime.smartfront or not any(k.kind == "smartbutton" for k in runtime.keys):
        raise ServiceValidationError(translation_domain=DOMAIN, translation_key="no_smartbutton", translation_placeholders={"zapp": entry.title})
    requests: list[dict[str, str]] = [
        _request_for_action(hass, a["entity_id"], a["command"]) for a in call.data.get("actions", [])
    ]
    # What Home Assistant remembers for the pressed key (raw requests it cannot follow)
    remembered = [
        {"unique_id": _unique_id_of(hass, a["entity_id"]), "command": a["command"]}
        for a in call.data.get("actions", [])
    ]
    requests += [dict(r) for r in call.data.get("requests", [])]
    try:
        compact_smartbutton_requests(requests)  # size check before anything blinks
    except ValueError as err:
        raise ServiceValidationError(translation_domain=DOMAIN, translation_key="smartbutton_invalid", translation_placeholders={"error": str(err)}) from err
    wait = int(call.data["wait"])
    notification_id = f"{DOMAIN}_smartbutton_{entry.entry_id}"
    persistent_notification.async_create(
        hass,
        f"Press the Smartbutton to program on **{entry.title}** within {wait} s "
        f"(the Smartbuttons blink). Its previous programme is replaced.",
        title="Zeptrion Air: program Smartbutton",
        notification_id=notification_id,
    )

    async def _run() -> None:
        key_pressed = asyncio.Event()
        keys: list[int] = []
        success = False

        @callback
        def _on_key(event: KeyEvent) -> None:
            if event.pressed and event.function is not None and event.function.kind == "smartbutton":
                keys.append(event.key)
                key_pressed.set()

        unsubscribe = async_dispatcher_connect(hass, SIGNAL_KEY_EVENT.format(entry.entry_id), _on_key)
        runtime.smartbutton_programming = True
        try:
            pressed = await runtime.client.async_smartbutton_program(requests, wait_s=wait)
            if pressed and not keys:
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(key_pressed.wait(), KEY_REPORT_WAIT_S)
        except ZeptrionAirApiClientNotFoundError:
            message = f"{entry.title}: this Smartfront cannot be programmed from Home Assistant."
        except (ZeptrionAirApiClientError, ValueError) as err:
            message = f"{entry.title}: programming failed: {err}"
        else:
            if not pressed:
                message = f"{entry.title}: no Smartbutton was pressed within {wait} s; nothing changed."
            elif keys:
                _remember_programme(hass, entry, keys[0], remembered)
                success = True
                message = (
                    f"{entry.title}: Smartbutton {keys[0]} programmed with {len(requests)} request(s)."
                )
            else:
                message = (
                    f"{entry.title}: Smartbutton programmed with {len(requests)} request(s). "
                    "The zApp did not report which one, so Home Assistant does not know its programme."
                )
        finally:
            unsubscribe()
            runtime.smartbutton_programming = False
        _LOGGER.info(message)
        if success:
            # Programmed and remembered: nothing to act on, so no notification stays behind.
            persistent_notification.async_dismiss(hass, notification_id)
            return
        persistent_notification.async_create(
            hass, message, title="Zeptrion Air: program Smartbutton", notification_id=notification_id
        )

    entry.async_create_background_task(hass, _run(), f"{DOMAIN} program smartbutton")


def _remember_programme(
    hass: HomeAssistant, entry: ConfigEntry, key: int, actions: list[dict[str, str]]
) -> None:
    """Keep what a Smartbutton sends, so its press is followed like a command."""
    programmes = dict(entry.data.get(CONF_SMARTBUTTONS, {}))
    if actions:
        programmes[str(key)] = actions
    else:
        programmes.pop(str(key), None)  # only raw requests: nothing to follow
    hass.config_entries.async_update_entry(entry, data={**entry.data, CONF_SMARTBUTTONS: programmes})


async def _async_remember_smartbutton(hass: HomeAssistant, call: ServiceCall) -> None:
    """Enter what a Smartbutton already sends, without programming it (nothing blinks)."""
    entry = _entry_of_device(hass, call.data["device_id"])
    key = call.data["key"]
    if not any(k.kind == "smartbutton" and k.key == key for k in entry.runtime_data.keys):
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="not_a_smartbutton",
            translation_placeholders={"zapp": entry.title, "key": str(key)},
        )
    remembered = [
        {"unique_id": _unique_id_of(hass, a["entity_id"]), "command": a["command"]}
        for a in call.data["actions"]
    ]
    _remember_programme(hass, entry, key, remembered)


def async_setup_services(hass: HomeAssistant) -> None:
    """Register the integration-wide actions (once, from async_setup)."""
    if hass.services.has_service(DOMAIN, SERVICE_PROGRAM_SMARTBUTTON):
        return

    async def program(call: ServiceCall) -> None:
        await _async_program_smartbutton(hass, call)

    hass.services.async_register(DOMAIN, SERVICE_PROGRAM_SMARTBUTTON, program, schema=PROGRAM_SCHEMA)

    async def remember(call: ServiceCall) -> None:
        await _async_remember_smartbutton(hass, call)

    hass.services.async_register(DOMAIN, SERVICE_REMEMBER_SMARTBUTTON, remember, schema=REMEMBER_SCHEMA)

    async def write_name(call: ServiceCall) -> None:
        # One integration-wide action for blinds and lights: an entity service
        # registered by both platforms would be replaced by the later one.
        entity_ids = await async_extract_entity_ids(call)
        components = hass.data.get("entity_components", {})
        found = 0
        for entity_id in sorted(entity_ids):
            component = components.get(entity_id.split(".", 1)[0])
            entity = component.get_entity(entity_id) if component else None
            if entity is None or getattr(entity, "platform", None) is None or entity.platform.platform_name != DOMAIN:
                continue
            await entity.async_write_name_to_zapp(call.data.get("name"), call.data.get("group"))
            found += 1
        if not found:
            raise ServiceValidationError(translation_domain=DOMAIN, translation_key="nothing_selected")

    hass.services.async_register(
        DOMAIN, SERVICE_WRITE_NAME, write_name, schema=cv.make_entity_service_schema(WRITE_NAME_SCHEMA)
    )


WRITE_NAME_SCHEMA = {
    vol.Optional("name"): cv.string,
    vol.Optional("group"): cv.string,
}


async def async_write_name_to_zapp(entity: Any, channel: int, name: str | None, group: str | None) -> None:
    """Write the channel name (and group = room) shown in Home Assistant into the zApp.

    Defaults: the device name as shown in Home Assistant, and its area as group.
    Both are cut to 32 bytes (UTF-8), the limit of the zApp.
    """
    hass: HomeAssistant = entity.hass
    reg_entry = er.async_get(hass).async_get(entity.entity_id)
    device = (
        dr.async_get(hass).async_get(reg_entry.device_id)
        if reg_entry is not None and reg_entry.device_id
        else None
    )
    if name is None:
        name = (device.name_by_user or device.name) if device else getattr(entity, "_display_name", None)
    if group is None and device is not None and device.area_id:
        area = ar.async_get(hass).async_get_area(device.area_id)
        group = area.name if area else None
    if not name:
        raise ServiceValidationError(translation_domain=DOMAIN, translation_key="no_name")
    name = truncate_utf8(str(name), CHDES_TEXT_BYTES)
    group = truncate_utf8(str(group), CHDES_TEXT_BYTES) if group else None
    try:
        await entity.config_entry.runtime_data.client.async_set_channel_descriptor(
            channel, name=name, group=group
        )
    except ZeptrionAirApiClientError as err:
        raise HomeAssistantError(translation_domain=DOMAIN, translation_key="write_name_failed", translation_placeholders={"entity": str(getattr(entity, "_display_name", entity.entity_id)), "error": str(err)}) from err
    async_dispatcher_send(
        hass, SIGNAL_CHANNEL_DESCRIPTOR.format(entity.config_entry.entry_id), channel, name, group
    )
