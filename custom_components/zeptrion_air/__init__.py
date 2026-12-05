"""
Custom integration to integrate Zeptrion Air devices with Home Assistant.

For more details about this integration, please refer to
https://github.com/polar-gith/ha-zeptrion-air-integration
"""

from __future__ import annotations

import time
from typing import TYPE_CHECKING, Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers import device_registry
from homeassistant.helpers.event import async_call_later, async_track_time_interval
from datetime import timedelta

from .api import (
    ZeptrionAirApiClient,
    ZeptrionAirApiClientError,
    ZeptrionAirApiClientCommunicationError,
)
from .coordinator import ZeptrionAirDataUpdateCoordinator
from .data import ZeptrionAirData
from homeassistant.helpers import config_validation as cv

from .services import async_setup_services
from .areas import suggested_area_for_channel, suggested_area_for_hub
from .leds import SmartfrontLeds
from .smartfront import KeyEvent, parse_btfu
from .websocket_listener import ZeptrionAirWebsocketListener

from .frontend import async_setup_frontend

from .const import (
    CONF_HOSTNAME,
    CONF_IP_ADDRESS,
    DOMAIN,
    LOGGER,
    OBSOLETE_OPTIONS,
    PLATFORMS as ZEPTRION_PLATFORMS,
    SIGNAL_AVAILABILITY,
    SIGNAL_KEY_EVENT,
    SIGNAL_SMARTBUTTON_COMMAND,
    CONF_SMARTBUTTONS,
    SIGNAL_LEGACY_KEYS,
    CONF_LEGACY_KEYS,
    MAX_LEGACY_KEYS,
    SIGNAL_TRAVEL_TIMES,
    UNAVAILABLE_GRACE_S,
    is_travel_option,
    ZEPTRION_AIR_WEBSOCKET_MESSAGE,
)

if TYPE_CHECKING:
    pass

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


async def async_setup(hass: HomeAssistant, config: dict[str, Any]) -> bool:
    """Register the integration-wide actions."""
    async_setup_services(hass)
    return True


async def async_migrate_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Migrate old config entries.

    1.1 -> 1.2: drop options that no longer exist (``light_polling``).
    1.2 -> 1.3: enable the Smartfront LEDs that 2026.11.16 created disabled.
    1.3 -> 1.4: remove the Restart buttons (the zApp ignores the reboot command).
    """
    if entry.version > 1:
        return False  # downgrade from a future version
    if entry.version == 1 and entry.minor_version < 2:
        options = {k: v for k, v in entry.options.items() if k not in OBSOLETE_OPTIONS}
        hass.config_entries.async_update_entry(entry, options=options, minor_version=2)
        LOGGER.debug("Migrated %s to 1.2 (removed obsolete options)", entry.title)
    if entry.version == 1 and entry.minor_version < 3:
        # 1.3: the Smartfront LEDs are shown by default (were disabled in 2026.11.16)
        registry = er.async_get(hass)
        for reg in er.async_entries_for_config_entry(registry, entry.entry_id):
            if "_led_" in reg.unique_id and reg.disabled_by is er.RegistryEntryDisabler.INTEGRATION:
                registry.async_update_entity(reg.entity_id, disabled_by=None)
        hass.config_entries.async_update_entry(entry, minor_version=3)
    if entry.version == 1 and entry.minor_version < 4:
        # 1.4: the zApp ignores /zrap/sys reboot (firmware 01.08.28, tested); the
        # Restart buttons of 2026.11.16 are replaced by Reconnect.
        registry = er.async_get(hass)
        for reg in er.async_entries_for_config_entry(registry, entry.entry_id):
            if reg.unique_id.endswith("_restart"):
                registry.async_remove(reg.entity_id)
        hass.config_entries.async_update_entry(entry, minor_version=4)
    return True


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
) -> bool:
    """Set up the Zeptrion Air Hub from a config entry."""

    hostname: str = entry.data[CONF_HOSTNAME] 
    api_client: ZeptrionAirApiClient = ZeptrionAirApiClient(
        hostname=hostname,
        session=async_get_clientsession(hass),
        # The address zeroconf last announced: reachable without mDNS lookup
        ip_address=entry.data.get(CONF_IP_ADDRESS),
    )

    coordinator: ZeptrionAirDataUpdateCoordinator = ZeptrionAirDataUpdateCoordinator(hass=hass, client=api_client)
    entry.runtime_data = ZeptrionAirData(client=api_client, coordinator=coordinator)
    coordinator.config_entry = entry  # type: ignore[assignment]  # ZeptrionAirConfigEntry is the same entry, typed

    try:
        # We need to perform an initial data fetch to get device_id for setup
        # This is a one-time fetch; subsequent updates are handled by the coordinator's schedule
        device_data_api = await api_client.async_get_device_identification() # Use api_client directly for initial fetch

        if not device_data_api:
            LOGGER.error("Failed to fetch initial device identification data for %s using api_client.", hostname)
            entry.runtime_data = None
            return False
        device_data_api = await _identify_this_zapp(hass, api_client, entry, device_data_api)

        # Fetch initial RSSI - supplemental, non-critical for setup to proceed
        rssi_value = None
        try:
            rssi_value = await api_client.async_get_rssi()
            LOGGER.debug("Successfully fetched initial RSSI for %s: %s", hostname, rssi_value)
        except ZeptrionAirApiClientError as e:
            # e.g. HTTP 500 on firmware from 2018; the coordinator reads it again later
            LOGGER.debug("Initial RSSI fetch failed for %s: %s", hostname, e)
        except Exception as e:
            LOGGER.error("Unexpected error during initial RSSI fetch for %s: %s. Will rely on coordinator updates.", hostname, e)
        device_data_api['rssi_dbm'] = rssi_value
        
        # Store the initially fetched data (now including RSSI) in the coordinator
        if coordinator.data is None:
            coordinator.data = device_data_api.copy()

        # Fetch channel descriptions directly, this is a one-off setup task
        channel_des_data: dict[str, Any] = await api_client.async_get_channel_descriptions()
        LOGGER.debug("Full /zrap/chdes response for %s: %s", hostname, channel_des_data)

    except (ZeptrionAirApiClientCommunicationError, ZeptrionAirApiClientError) as e:
        # Let Home Assistant retry the setup later (device offline or busy at start).
        entry.runtime_data = None
        raise ConfigEntryNotReady(translation_domain=DOMAIN, translation_key="setup_not_reachable", translation_placeholders={"host": hostname, "error": str(e)}) from e
    except Exception as e:
        LOGGER.error("Unexpected error setting up Zeptrion Air device %s: %s", hostname, e)
        entry.runtime_data = None
        return False

    zrap_id_data: dict[str, Any] = device_data_api.get('id', {})
    if not zrap_id_data:
        LOGGER.error("Failed to get valid device identification from %s (empty 'id' field)", hostname)
        return False

    serial_number_maybe: str | None = zrap_id_data.get('sn')
    if not serial_number_maybe: 
        LOGGER.error("Could not determine serial number for %s from API. Cannot set up device.", hostname)
        return False
    serial_number: str = serial_number_maybe
        
    if entry.unique_id and entry.unique_id != serial_number:
        LOGGER.warning(
            "Config entry's unique ID ('%s') does not match the device's current serial number ('%s') obtained from the API. The integration will use the API-provided serial number ('%s') for device registration and identification. This might occur if the device hardware was changed or for older configurations.", entry.unique_id, serial_number, serial_number
        )

    model: str = zrap_id_data.get('type', 'Zeptrion Air Device')
    hub_name: str = entry.title or hostname.replace('.local', '') 

    hub_device_info_identifiers: set[tuple[str, str]] = {(DOMAIN, serial_number)}
    hub_device_info_connections: set[tuple[str, str]] = {(device_registry.CONNECTION_UPNP, hostname)}
    hub_device_info_sw_version: str | None = zrap_id_data.get('sw')

    hub_device_info: dict[str, Any] = {
        "identifiers": hub_device_info_identifiers,
        "name": hub_name, # str
        "manufacturer": "Feller AG", # str
        "model": model, # str
        "connections": hub_device_info_connections,
        "sw_version": hub_device_info_sw_version,
        "hw_version": zrap_id_data.get('hw'),
        "serial_number": serial_number,
    }
    
    LOGGER.debug("Constructed hub_device_info for %s: %s", serial_number, hub_device_info)


    runtime_data: ZeptrionAirData = entry.runtime_data
    # Weak Wi-Fi repair notices of 2026.11.16 are no longer raised: clear old ones.
    ir.async_delete_issue(hass, DOMAIN, f"weak_wifi_{entry.unique_id or entry.entry_id}")
    runtime_data.base_options = {
        k: v for k, v in entry.options.items() if not is_travel_option(k)
    }

    # Smartfront (wall keys and sensors) is optional; 404 means none is fitted.
    try:
        runtime_data.smartfront = await api_client.async_get_smartfront_info()
    except ZeptrionAirApiClientError as e:
        LOGGER.info("[%s] Could not read Smartfront information: %s", hostname, e)
        runtime_data.smartfront = None
    if runtime_data.smartfront:
        runtime_data.keys = parse_btfu(runtime_data.smartfront.get("btfu"))
        LOGGER.debug("[%s] Smartfront %s, keys: %s", hostname, runtime_data.smartfront, runtime_data.keys)
        try:
            sensors = await api_client.async_get_smartfront_sensors()
        except ZeptrionAirApiClientError as e:
            LOGGER.debug("[%s] Could not read Smartfront sensors: %s", hostname, e)
            sensors = None
        if coordinator.data is not None:
            coordinator.data["smartfront_sensors"] = sensors
        led_keys = [k.key for k in runtime_data.keys if k.kind != "unused"]
        if led_keys:
            runtime_data.leds = SmartfrontLeds(hass, entry.entry_id, api_client, led_keys)
            await runtime_data.leds.async_load()

    identified_channels: list[dict[str, Any]] = []
    
    chdes_root: dict[str, Any] = channel_des_data.get('chdes', {}) 
    LOGGER.debug("Extracted 'chdes' data for %s: %s", hub_name, chdes_root)

    raw_channels_from_chdes: list[dict[str, Any]] = []
    if chdes_root:
        raw_channels_data: list[dict[str, Any]] | dict[str, Any] | None = chdes_root.get('ch')
        if isinstance(raw_channels_data, list):
            raw_channels_from_chdes = raw_channels_data
        elif isinstance(raw_channels_data, dict):
            raw_channels_from_chdes = [raw_channels_data] 
        elif raw_channels_data is None: # Handle {'chdes': {'ch1': ..., 'ch2': ...}}
            for key, value_dict in chdes_root.items():
                if key.startswith('ch') and isinstance(value_dict, dict):
                    value_dict_copy = value_dict.copy() 
                    if 'id' not in value_dict_copy and '@id' not in value_dict_copy : 
                         value_dict_copy['id_from_key'] = key[2:] 
                    raw_channels_from_chdes.append(value_dict_copy)
    
    LOGGER.debug("Raw channels list from /zrap/chdes for %s: %s", hub_name, raw_channels_from_chdes)

    for channel_data in raw_channels_from_chdes: # channel_data is dict[str, Any]
        channel_id_str: str | None = channel_data.get('@id', channel_data.get('id', channel_data.get('id_from_key')))
        cat_str: str | None = channel_data.get('cat', channel_data.get('@cat')) 
        name: str | None = channel_data.get('name')
        friendly_name: str | None = channel_data.get('group') 
        icon: str | None = channel_data.get('icon')
        
        channel_name: str | None = friendly_name or name 

        if channel_id_str is None or cat_str is None:
            LOGGER.debug("Ignoring channel, missing id or cat: ID='%s', Cat='%s', Data='%s'", channel_id_str, cat_str, channel_data)
            continue

        try:
            channel_id_int: int = int(channel_id_str)
            cat_int: int = int(cat_str)
        except ValueError:
            LOGGER.warning("Could not parse channel ID '%s' or category '%s' to int. Skipping.", channel_id_str, cat_str)
            continue
        
        # channel_info: dict[str, int | str | None]
        # More specific: {"id": int, "cat": int, "name": str|None, "icon": str|None, 
        #                "api_group": str|None, "api_name": str|None, "device_type": str, "entity_base_name": str}
        channel_info: dict[str, Any] = {
            "id": channel_id_int,
            "cat": cat_int,
            "name": channel_name, 
            "icon": icon,
            "api_group": friendly_name, 
            "api_name": name,           
        }

        resolved_entity_name: str
        if friendly_name and friendly_name.strip():
            if name and name.strip():
                # resolved_entity_name = f"{hub_name} {friendly_name.strip()} - {name.strip()}"
                resolved_entity_name = f"{friendly_name.strip()} - {name.strip()}"
            else:
                # resolved_entity_name = f"{hub_name} {friendly_name.strip()}"
                resolved_entity_name = f"{friendly_name.strip()}"
        elif name and name.strip():
            # resolved_entity_name = f"{hub_name} {name.strip()}"
            resolved_entity_name = f"{name.strip()}"
        else:
            # resolved_entity_name = f"{hub_name} Channel {channel_id_int}"
            resolved_entity_name = f"Channel {channel_id_int}"
        
        channel_info["entity_base_name"] = resolved_entity_name
        LOGGER.debug("Constructed entity_base_name for ch %s: '%s' from api_group: '%s', api_name: '%s'", channel_id_int, resolved_entity_name, friendly_name, name)

        device_type_str: str = ""
        if cat_int == 1: 
            device_type_str = "light_switch"
        elif cat_int == 3: 
            device_type_str = "light_dimmer"
        elif cat_int == 5 or cat_int == 6: 
            device_type_str = "cover"
        
        if device_type_str:
            channel_info["device_type"] = device_type_str
            identified_channels.append(channel_info)
            LOGGER.debug("Identified usable channel for %s: %s", hub_name, channel_info)
        else:
            LOGGER.debug("Ignoring channel id %s with cat '%s' (name: '%s') for %s as it's not a recognized device type.", channel_id_int, cat_int, channel_name, hub_name)
            continue 

    LOGGER.info("Final identified usable channels for %s: %s", hub_name, identified_channels)

    # The room ("group") stored in the zApp is suggested as area. Home Assistant
    # only uses it when a device is created, so existing areas are never changed.
    hub_area = suggested_area_for_hub(identified_channels)
    registry: device_registry.DeviceRegistry = device_registry.async_get(hass)
    # The MAC address lets DHCP find the zApp again under another host name
    # (manifest: registered_devices), which keeps its IP address up to date.
    try:
        if mac := await api_client.async_get_mac():
            hub_device_info["connections"] = {
                *hub_device_info["connections"],
                (device_registry.CONNECTION_NETWORK_MAC, mac),
            }
    except ZeptrionAirApiClientError as err:
        LOGGER.debug("MAC address of %s not readable: %s", hostname, err)
    hub_device = registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        **hub_device_info,
        **({"suggested_area": hub_area} if hub_area else {}),  # type: ignore[arg-type]
    )
    # Channel devices are created here (before the platforms), so the room of
    # each channel reaches Home Assistant while the device is new.
    for channel in identified_channels:
        if area := suggested_area_for_channel(channel):
            registry.async_get_or_create(
                config_entry_id=entry.entry_id,
                identifiers={(DOMAIN, f"{serial_number}_ch{channel['id']}")},
                name=channel.get("entity_base_name"),
                manufacturer="Feller AG",
                via_device_id=hub_device.id,
                suggested_area=area,
            )

    platform_setup_data: dict[str, Any] = {
        "hub_device_info": hub_device_info, 
        "identified_channels": identified_channels, 
        "entry_title": hub_name, 
        "hub_serial": serial_number, 
        "coordinator": coordinator
    }
    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = platform_setup_data
    
    # Set up frontend components
    
    await async_setup_frontend(hass, entry)
    
    # Wrapping up the setup

    LOGGER.debug("Forwarding setup to platforms: %s", ZEPTRION_PLATFORMS)
    LOGGER.debug("Attempting to forward entry setups for %s.", entry.entry_id)
    # The learning mode switches were replaced by the calibration run (2026.11.14)
    entity_registry = er.async_get(hass)
    for registry_entry in er.async_entries_for_config_entry(entity_registry, entry.entry_id):
        if registry_entry.domain == "switch":
            entity_registry.async_remove(registry_entry.entity_id)

    await hass.config_entries.async_forward_entry_setups(entry, ZEPTRION_PLATFORMS)
    LOGGER.debug("Successfully forwarded entry setups for %s.", entry.entry_id)
    
    entry.async_on_unload(entry.add_update_listener(async_reload_entry))

    _async_start_event_stream(hass, entry, api_client, serial_number)
    
    LOGGER.info("Zeptrion Air integration setup successfully completed for %s.", entry.title)
    return True


async def async_unload_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
) -> bool:
    """Handle removal of an entry."""
    # Stop the event stream, its watchdog and a pending unavailability timer
    if entry.runtime_data and isinstance(entry.runtime_data, ZeptrionAirData):
        runtime_data = entry.runtime_data
        if runtime_data.websocket_watchdog_cancel_callback:
            runtime_data.websocket_watchdog_cancel_callback()
            runtime_data.websocket_watchdog_cancel_callback = None
        if runtime_data.unavailable_cancel_callback:
            runtime_data.unavailable_cancel_callback()
            runtime_data.unavailable_cancel_callback = None
        if runtime_data.websocket_listener:
            await runtime_data.websocket_listener.stop()
            runtime_data.websocket_listener = None

    unload_ok: bool = await hass.config_entries.async_unload_platforms(entry, ZEPTRION_PLATFORMS)
    if unload_ok:
        if DOMAIN in hass.data and entry.entry_id in hass.data[DOMAIN]:
            hass.data[DOMAIN].pop(entry.entry_id)
        # Ensure runtime_data is cleared, especially if it was ZeptrionAirData
        if hasattr(entry, 'runtime_data') and entry.runtime_data is not None:
            if isinstance(entry.runtime_data, ZeptrionAirData):
                LOGGER.debug("[%s] Clearing ZeptrionAirData from entry.runtime_data.", entry.data.get(CONF_HOSTNAME, 'Unknown Host'))
            else:
                LOGGER.debug("[%s] Clearing non-ZeptrionAirData from entry.runtime_data.", entry.data.get(CONF_HOSTNAME, 'Unknown Host'))
            entry.runtime_data = None 
    return unload_ok


async def _identify_this_zapp(
    hass: HomeAssistant, api_client: ZeptrionAirApiClient, entry: ConfigEntry, ident: dict[str, Any]
) -> dict[str, Any]:
    """Make sure the stored IP address still reaches this zApp, not another one.

    The router may have given the old IP address to another zApp. Then the
    serial number differs and the host name is asked instead; if that fails,
    setup is retried later rather than steering the wrong device.
    """
    id_data = ident.get("id")
    serial = id_data.get("sn") if isinstance(id_data, dict) else None
    if (
        not entry.unique_id
        or not serial
        or serial == entry.unique_id
        or api_client.address == api_client.hostname
    ):
        return ident
    if not api_client.drop_current_address(
        f"the IP address now belongs to another zApp, serial number {serial}"
    ):
        return ident
    # Forget it in the entry too: Smartbutton requests to this zApp must not
    # go there either. Discovery stores the new address. (The update listener
    # is not registered yet, so this does not reload.)
    hass.config_entries.async_update_entry(
        entry, data={k: v for k, v in entry.data.items() if k != CONF_IP_ADDRESS}
    )
    return await api_client.async_get_device_identification()


async def async_reload_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
) -> None:
    """Options changed: blind travel times are taken over live, anything else reloads."""
    runtime_data = entry.runtime_data
    current = {k: v for k, v in entry.options.items() if not is_travel_option(k)}
    if isinstance(runtime_data, ZeptrionAirData) and runtime_data.base_options == current:
        async_dispatcher_send(hass, SIGNAL_TRAVEL_TIMES.format(entry.entry_id))
        return
    await async_unload_entry(hass, entry)
    await async_setup_entry(hass, entry)



def _async_start_event_stream(
    hass: HomeAssistant,
    entry: ConfigEntry,
    api_client: ZeptrionAirApiClient,
    serial_number: str,
) -> None:
    """Start the WebSocket event stream of one zApp and its watchdog."""
    runtime_data: ZeptrionAirData = entry.runtime_data
    hostname = api_client.hostname
    hub_unique_id = entry.unique_id or serial_number

    @callback
    def _on_channel_update(channel: int, value: int, snapshot: bool) -> None:
        # Same event as before (entities and possibly user automations listen to it);
        # "snapshot" marks values read after a (re)connect rather than pushed live.
        hass.bus.async_fire(
            ZEPTRION_AIR_WEBSOCKET_MESSAGE,
            {
                "ip": hostname,
                "status_time": time.time(),
                "raw_message": {"eid1": {"ch": channel, "val": value}},
                "type": "value_update",
                "channel": channel,
                "value": value,
                "source": "eid1",
                "snapshot": snapshot,
                "hub_unique_id": hub_unique_id,
            },
        )

    @callback
    def _on_key_event(event: KeyEvent) -> None:
        if runtime_data.smartfront is None and event.pressed:
            # Older button face without /zapi/smartfront/id: learn the keys from
            # the event stream (bta has one character per key).
            count = min(len(event.raw), MAX_LEGACY_KEYS)
            known = int(entry.data.get(CONF_LEGACY_KEYS, 0))
            if count > known:
                LOGGER.info(
                    "[%s] Key presses without Smartfront key functions: %s keys", hostname, count
                )
                hass.config_entries.async_update_entry(
                    entry, data={**entry.data, CONF_LEGACY_KEYS: count}
                )
                async_dispatcher_send(hass, SIGNAL_LEGACY_KEYS.format(entry.entry_id), count, event)
                return  # the event entity fires this first press once it is added
        async_dispatcher_send(hass, SIGNAL_KEY_EVENT.format(entry.entry_id), event)
        if (
            event.pressed
            and event.function is not None
            and event.function.kind == "smartbutton"
            and not runtime_data.smartbutton_programming
        ):
            # A programme set from Home Assistant: tell its targets what comes.
            programme = entry.data.get(CONF_SMARTBUTTONS, {}).get(str(event.key), [])
            for action in programme:
                async_dispatcher_send(
                    hass, SIGNAL_SMARTBUTTON_COMMAND.format(action["unique_id"]), action["command"]
                )

    @callback
    def _mark_unavailable(_now: Any) -> None:
        runtime_data.unavailable_cancel_callback = None
        if runtime_data.stream_down and runtime_data.available:
            runtime_data.available = False
            LOGGER.warning(
                "[%s] No connection for %.0f s, entities unavailable until it is back: %s",
                hostname,
                UNAVAILABLE_GRACE_S,
                runtime_data.websocket_listener.last_error if runtime_data.websocket_listener else "-",
            )
            async_dispatcher_send(hass, SIGNAL_AVAILABILITY.format(entry.entry_id))

    @callback
    def _on_connection(connected: bool, error: str | None) -> None:
        if connected:
            if runtime_data.unavailable_cancel_callback:
                runtime_data.unavailable_cancel_callback()
                runtime_data.unavailable_cancel_callback = None
            if runtime_data.stream_down:
                down_for = time.time() - (runtime_data.stream_down_since or time.time())
                if runtime_data.available:
                    runtime_data.short_outages += 1
                    LOGGER.debug("[%s] Event stream back after %.1f s", hostname, down_for)
                else:
                    runtime_data.long_outages += 1
                    LOGGER.info("[%s] Connection back after %.0f s", hostname, down_for)
            runtime_data.stream_down = False
            runtime_data.stream_down_since = None
            if not runtime_data.available:
                runtime_data.available = True
                async_dispatcher_send(hass, SIGNAL_AVAILABILITY.format(entry.entry_id))
            return

        if not runtime_data.stream_down:
            LOGGER.debug("[%s] Event stream lost: %s", hostname, error)
            runtime_data.stream_down = True
            runtime_data.stream_down_since = time.time()
        if runtime_data.available and runtime_data.unavailable_cancel_callback is None:
            runtime_data.unavailable_cancel_callback = async_call_later(
                hass, UNAVAILABLE_GRACE_S, _mark_unavailable
            )

    listener = ZeptrionAirWebsocketListener(
        api_client,
        on_channel_update=_on_channel_update,
        on_key_event=_on_key_event,
        on_connection=_on_connection,
        keys=runtime_data.keys,
        create_task=lambda coro: entry.async_create_background_task(
            hass, coro, name=f"{DOMAIN} event stream {hostname}"
        ),
    )
    runtime_data.websocket_listener = listener
    hass.async_create_task(listener.start())

    async def _async_watchdog(_now: Any = None) -> None:
        """Restart the listener task should it ever have ended."""
        if runtime_data.websocket_listener and not runtime_data.websocket_listener.is_alive():
            LOGGER.warning("[%s] Event stream task not running, restarting it", hostname)
            await runtime_data.websocket_listener.start()

    runtime_data.websocket_watchdog_cancel_callback = async_track_time_interval(
        hass, _async_watchdog, timedelta(minutes=5)
    )
