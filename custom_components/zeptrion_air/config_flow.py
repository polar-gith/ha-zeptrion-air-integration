"""Adds config flow for Zeptrion Air."""

from __future__ import annotations

import ipaddress
from typing import Any
from homeassistant.helpers.service_info.dhcp import DhcpServiceInfo
from homeassistant.helpers.service_info.zeroconf import ZeroconfServiceInfo

import voluptuous as vol
from homeassistant import config_entries, data_entry_flow
from homeassistant.core import callback 
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.aiohttp_client import async_create_clientsession
from homeassistant.helpers.selector import SelectSelector, SelectSelectorConfig, SelectSelectorMode

from .api import (
    ZeptrionAirApiClient,
    ZeptrionAirApiClientCommunicationError,
    ZeptrionAirApiClientError,
)

from .const import (
    DOMAIN,
    LOGGER,
    CONF_NAME,
    CONF_HOSTNAME,
    CONF_IP_ADDRESS,
    CONF_STEP_DURATION_MS,
    DEFAULT_STEP_DURATION_MS,
    CONF_AUTO_TRAVEL_TIMES,
    DEFAULT_AUTO_TRAVEL_TIMES,
    MIN_STEP_DURATION_MS,
    MAX_STEP_DURATION_MS,
    BLIND_TYPE_AUTO,
    BLIND_TYPES,
    DIMMER_FULL_TRAVEL_MS,
    MAX_DIM_TIME_MS,
    MIN_DIM_TIME_MS,
    dim_time_option_key,
    DEFAULT_TILT_DEAD_TIME_MS,
    blind_type_option_key,
    MAX_TILT_DEAD_TIME_MS,
    tilt_dead_option_key,
    tilt_option_key,
    travel_option_key,
)


class ZeptrionAirConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Config flow for Zeptrion Air."""

    VERSION: int = 1
    MINOR_VERSION: int = 4

    @staticmethod
    @callback
    def async_get_options_flow(
        config_entry: config_entries.ConfigEntry,
    ) -> config_entries.OptionsFlow: 
        """Get the options flow for this handler."""
        return ZeptrionAirOptionsFlowHandler()

    discovery_info: dict[str, Any]

    def __init__(self) -> None:
        """Initialize the Zeptrion Air config flow."""
        self.discovery_info = {} 

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> config_entries.ConfigFlowResult: 
        """Handle a flow initialized by the user."""
        errors: dict[str, str] = {}

        if user_input is not None:
            try:
                api: ZeptrionAirApiClient = ZeptrionAirApiClient(
                    hostname=user_input[CONF_HOSTNAME],
                    session=async_create_clientsession(self.hass),
                )
                device_info: dict[str, Any] = await api.async_get_device_identification()
                LOGGER.info("ZAPI (user flow): get_device_identification: %s", device_info)
                
                zrap_id_data: dict[str, Any] = device_info.get('id', {})
                serial_number: str | None = None
                if isinstance(zrap_id_data, dict):
                    serial_number = zrap_id_data.get('sn')

                if serial_number:
                    await self.async_set_unique_id(serial_number)
                    self._abort_if_unique_id_configured()
                else:
                    LOGGER.error("Could not determine serial number from device %s for user setup.", user_input[CONF_HOSTNAME])
                    errors["base"] = "unknown"
            except data_entry_flow.AbortFlow:
                raise  # e.g. already configured: abort, not "unknown error"
            except ZeptrionAirApiClientCommunicationError:
                errors["base"] = "cannot_connect"
            except ZeptrionAirApiClientError:
                errors["base"] = "unknown"
            except Exception:
                LOGGER.exception("Unexpected exception")
                errors["base"] = "unknown"
            
            if not errors:
                data_to_store: dict[str, str | int] = {
                    CONF_HOSTNAME: user_input[CONF_HOSTNAME],
                    CONF_STEP_DURATION_MS: user_input[CONF_STEP_DURATION_MS],
                }
                title: str = str(user_input[CONF_HOSTNAME]).replace(".local", "")

                return self.async_create_entry(title=title, data=data_to_store)

        DATA_SCHEMA: vol.Schema = vol.Schema(
            {
                vol.Required(CONF_HOSTNAME): str,
                vol.Optional(
                    CONF_STEP_DURATION_MS, 
                    default=DEFAULT_STEP_DURATION_MS
                ): vol.All(vol.Coerce(int), vol.Range(min=MIN_STEP_DURATION_MS, max=MAX_STEP_DURATION_MS)),
            }
        )

        return self.async_show_form(
            step_id="user", data_schema=DATA_SCHEMA, errors=errors
        )

    async def async_step_zeroconf(self, discovery_info: ZeroconfServiceInfo) -> config_entries.ConfigFlowResult:
        """Prepare configuration for a discovered Zeptrion Air device."""
        
        hostname: str = discovery_info.hostname[:-1] if discovery_info.hostname.endswith('.') else discovery_info.hostname
        if not hostname.lower().startswith("zapp-"):
            # _http._tcp is announced by many devices; the manifest filters by name,
            # this keeps anything else out.
            return self.async_abort(reason="not_zeptrion_device")
        
        # Host name "zapp-<serial>.local": the serial number is the unique ID;
        # without one, fall back to the host name.
        serial_from_hostname = hostname.split(".")[0].removeprefix("zapp-")
        unique_id_to_set: str = serial_from_hostname or hostname
        if not serial_from_hostname:
            LOGGER.warning("No serial number in host name '%s'; using the host name", hostname)

        self.discovery_info = {
            CONF_NAME: discovery_info.name, 
            CONF_HOSTNAME: hostname, 
            CONF_IP_ADDRESS: str(discovery_info.ip_address),
            'port': discovery_info.port,
            'properties': dict(discovery_info.properties)
        }
        
        await self.async_set_unique_id(unique_id_to_set)
        self._abort_if_unique_id_configured(
            updates={
                CONF_HOSTNAME: self.discovery_info[CONF_HOSTNAME],
                CONF_IP_ADDRESS: self.discovery_info[CONF_IP_ADDRESS],
            }
        )

        self.context.update(
            {
                "title_placeholders": {
                    CONF_NAME: self.discovery_info[CONF_HOSTNAME].replace('.local', ''),
                },
            }
        )
        return await self.async_step_confirm()

    def _serial_of_known_mac(self, macaddress: str) -> str | None:
        """Serial number of a configured zApp with this MAC address, if any."""
        mac = dr.format_mac(macaddress)
        for device in dr.async_get(self.hass).async_get_devices(
            connections={(dr.CONNECTION_NETWORK_MAC, mac)}
        ):
            for identifier_domain, identifier in device.identifiers:
                if identifier_domain == DOMAIN and "_ch" not in identifier:
                    return identifier
        return None

    async def async_step_dhcp(self, discovery_info: DhcpServiceInfo) -> config_entries.ConfigFlowResult:
        """Handle a zApp seen by DHCP (host name ``zapp-<serial>``).

        mDNS is unreliable on some zApps; DHCP also keeps the IP address of an
        already configured zApp up to date.
        """
        hostname: str = str(discovery_info.hostname).lower()
        ip_address: str = str(discovery_info.ip)
        serial = hostname.split(".")[0].removeprefix("zapp-")
        if not serial or serial == hostname:
            # A zApp already set up, found by its MAC address under another host
            # name (manifest: registered_devices): keep its IP address up to date.
            serial = self._serial_of_known_mac(discovery_info.macaddress) or ""
            if not serial:
                return self.async_abort(reason="not_zeptrion_device")
            await self.async_set_unique_id(serial)
            self._abort_if_unique_id_configured(updates={CONF_IP_ADDRESS: ip_address})
            return self.async_abort(reason="not_zeptrion_device")  # pragma: no cover - entry exists

        await self.async_set_unique_id(serial)
        updates: dict[str, Any] = {CONF_IP_ADDRESS: ip_address}
        existing = self.hass.config_entries.async_entry_for_domain_unique_id(DOMAIN, serial)
        if existing is not None and _looks_like_ip(str(existing.data.get(CONF_HOSTNAME, ""))):
            # Configured by IP address: follow the new address.
            updates[CONF_HOSTNAME] = ip_address
        self._abort_if_unique_id_configured(updates=updates)

        self.discovery_info = {
            CONF_NAME: f"zapp-{serial}",
            CONF_HOSTNAME: ip_address,
            CONF_IP_ADDRESS: ip_address,
        }
        self.context.update({"title_placeholders": {CONF_NAME: f"zapp-{serial}"}})
        return await self.async_step_confirm()

    async def async_step_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> config_entries.ConfigFlowResult: 
        """Confirm a discovery and allow setting step duration."""
        errors: dict[str, str] = {}

        if user_input is not None:
            try:
                api: ZeptrionAirApiClient = ZeptrionAirApiClient(
                    hostname=str(self.discovery_info[CONF_HOSTNAME]), 
                    session=async_create_clientsession(self.hass),
                )
                device_info_full: dict[str, Any] = await api.async_get_device_identification() 
                zrap_id_data: dict[str, Any] = device_info_full.get('id', {})
                serial_number: str | None = None
                if isinstance(zrap_id_data, dict):
                    serial_number = zrap_id_data.get('sn')

                if serial_number:
                    # Unique ID might have been set by hostname in zeroconf step.
                    # Update it to the more stable serial number.
                    await self.async_set_unique_id(serial_number, raise_on_progress=False)
                    # Now, abort if this serial number is already configured for another entry.
                    # Pass updates to ensure IP/hostname are updated if serial matches an existing entry.
                    self._abort_if_unique_id_configured(updates={
                        CONF_HOSTNAME: str(self.discovery_info[CONF_HOSTNAME]),
                        CONF_IP_ADDRESS: str(self.discovery_info[CONF_IP_ADDRESS]),
                    })
                else:
                    LOGGER.error("Could not determine serial number from discovered device %s for confirmation step.", self.discovery_info.get(CONF_HOSTNAME))
                    errors["base"] = "unknown"

            except ZeptrionAirApiClientCommunicationError:
                errors["base"] = "cannot_connect" 
            except ZeptrionAirApiClientError:
                errors["base"] = "unknown" 
            
            if not errors:
                data_to_store: dict[str, str | int] = {
                    CONF_HOSTNAME: str(self.discovery_info[CONF_HOSTNAME]),
                    CONF_IP_ADDRESS: str(self.discovery_info[CONF_IP_ADDRESS]), 
                    CONF_STEP_DURATION_MS: user_input[CONF_STEP_DURATION_MS],
                }
                return self.async_create_entry(
                    title=str(self.discovery_info.get(CONF_NAME) if _looks_like_ip(str(self.discovery_info[CONF_HOSTNAME])) else self.discovery_info[CONF_HOSTNAME]).replace('.local', ''),
                    data=data_to_store,
                )

        CONFIRM_SCHEMA: vol.Schema = vol.Schema(
            {
                vol.Optional(
                    CONF_STEP_DURATION_MS, 
                    default=DEFAULT_STEP_DURATION_MS
                ): vol.All(vol.Coerce(int), vol.Range(min=MIN_STEP_DURATION_MS, max=MAX_STEP_DURATION_MS)),
            }
        )

        return self.async_show_form(
            step_id="confirm",
            data_schema=CONFIRM_SCHEMA,
            description_placeholders={
                CONF_NAME: str(self.discovery_info.get(CONF_NAME, self.discovery_info.get(CONF_HOSTNAME))),
                CONF_HOSTNAME: self.discovery_info[CONF_HOSTNAME],
                CONF_IP_ADDRESS: self.discovery_info[CONF_IP_ADDRESS],
            },
            errors=errors,
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> config_entries.ConfigFlowResult:
        """Change the host name or IP address of a configured zApp."""
        entry = self._get_reconfigure_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            host = str(user_input[CONF_HOSTNAME]).strip()
            serial: str | None = None
            try:
                api = ZeptrionAirApiClient(
                    hostname=host, session=async_create_clientsession(self.hass)
                )
                ident = await api.async_get_device_identification()
                id_data = ident.get("id", {}) if isinstance(ident, dict) else {}
                serial = id_data.get("sn") if isinstance(id_data, dict) else None
                if not serial:
                    errors["base"] = "unknown"
            except ZeptrionAirApiClientCommunicationError:
                errors["base"] = "cannot_connect"
            except ZeptrionAirApiClientError:
                errors["base"] = "unknown"
            if not errors:
                await self.async_set_unique_id(str(serial))
                self._abort_if_unique_id_mismatch(reason="wrong_device")
                data = {**entry.data, CONF_HOSTNAME: host}
                if _looks_like_ip(host):
                    data[CONF_IP_ADDRESS] = host
                else:
                    # A stale IP address would still be tried first; discovery fills in the new one.
                    data.pop(CONF_IP_ADDRESS, None)
                return self.async_update_reload_and_abort(entry, data=data)

        schema = vol.Schema(
            {vol.Required(CONF_HOSTNAME, default=entry.data.get(CONF_HOSTNAME, "")): str}
        )
        return self.async_show_form(
            step_id="reconfigure",
            data_schema=schema,
            errors=errors,
            description_placeholders={"name": entry.title},
        )


def _looks_like_ip(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return False
    return True


# Options Flow Handler
class ZeptrionAirOptionsFlowHandler(config_entries.OptionsFlow):
    """Handle Zeptrion Air options."""

    # Home Assistant sets self.config_entry itself (read-only property in
    # current releases); assigning it in __init__ raises AttributeError.

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> config_entries.ConfigFlowResult: 
        """Manage the options."""
        errors: dict[str, str] = {}

        if user_input is not None:
            options: dict[str, Any] = dict(self.config_entry.options)
            options.update(user_input)
            return self.async_create_entry(title="", data=options)

        current_duration: int = self.config_entry.options.get(
            CONF_STEP_DURATION_MS,
            self.config_entry.data.get(CONF_STEP_DURATION_MS, DEFAULT_STEP_DURATION_MS)
        )

        options_schema: vol.Schema = vol.Schema(
            {
                vol.Optional(
                    CONF_STEP_DURATION_MS,
                    default=current_duration,
                ): vol.All(vol.Coerce(int), vol.Range(min=MIN_STEP_DURATION_MS, max=MAX_STEP_DURATION_MS)),
            }
        )

        # Travel times of the blind channels (seconds; 0 = unknown, no position)
        platform_data = self.hass.data.get(DOMAIN, {}).get(self.config_entry.entry_id, {})
        travel_fields: dict[Any, Any] = {}
        dim_fields: dict[Any, Any] = {}
        for channel in platform_data.get("identified_channels", []):
            if channel.get("device_type") == "light_dimmer":
                # full dim time of this dimmer (100 % to its minimum), ms
                dim_key = dim_time_option_key(int(channel["id"]))
                dim_current = self.config_entry.options.get(dim_key, DIMMER_FULL_TRAVEL_MS)
                dim_fields[vol.Optional(dim_key, default=int(dim_current))] = vol.All(
                    vol.Coerce(int), vol.Range(min=MIN_DIM_TIME_MS, max=MAX_DIM_TIME_MS)
                )
                continue
            if channel.get("device_type") != "cover":
                continue
            for direction in ("up", "down"):
                key = travel_option_key(direction, int(channel["id"]))
                current = self.config_entry.options.get(key, 0) or 0
                travel_fields[vol.Optional(key, default=float(current))] = vol.All(
                    vol.Coerce(float), vol.Range(min=0, max=300)
                )
            tilt_key = tilt_option_key(int(channel["id"]))
            tilt_current = self.config_entry.options.get(tilt_key, 0) or 0
            travel_fields[vol.Optional(tilt_key, default=float(tilt_current))] = vol.All(
                vol.Coerce(float), vol.Range(min=0, max=10)
            )
            type_key = blind_type_option_key(int(channel["id"]))
            type_current = self.config_entry.options.get(type_key, BLIND_TYPE_AUTO)
            if type_current not in BLIND_TYPES:
                type_current = BLIND_TYPE_AUTO
            travel_fields[vol.Optional(type_key, default=type_current)] = SelectSelector(
                SelectSelectorConfig(
                    options=list(BLIND_TYPES), translation_key="blind_type", mode=SelectSelectorMode.DROPDOWN
                )
            )
            dead_key = tilt_dead_option_key(int(channel["id"]))
            dead_current = self.config_entry.options.get(dead_key, DEFAULT_TILT_DEAD_TIME_MS)
            travel_fields[vol.Optional(dead_key, default=int(dead_current))] = vol.All(
                vol.Coerce(int), vol.Range(min=0, max=MAX_TILT_DEAD_TIME_MS)
            )
        if dim_fields:
            options_schema = options_schema.extend(dim_fields)
        if travel_fields:
            auto = bool(self.config_entry.options.get(CONF_AUTO_TRAVEL_TIMES, DEFAULT_AUTO_TRAVEL_TIMES))
            options_schema = options_schema.extend(
                {vol.Optional(CONF_AUTO_TRAVEL_TIMES, default=auto): bool, **travel_fields}
            )

        return self.async_show_form(
            step_id="init",
            data_schema=options_schema,
            errors=errors,
        )
