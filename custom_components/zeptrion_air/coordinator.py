"""DataUpdateCoordinator for zeptrion_air."""

from __future__ import annotations

from datetime import timedelta
from typing import TYPE_CHECKING, Any

from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from homeassistant.helpers import update_coordinator as _update_coordinator

# Home Assistant 2026.12+ logs an unreachable device once at info level instead
# of as error; older versions only know UpdateFailed.
UpdateFailedUnreachable: type[UpdateFailed] = getattr(
    _update_coordinator, "UpdateFailedUnreachable", UpdateFailed
)

from .api import (
    ZeptrionAirApiClientCommunicationError,
    ZeptrionAirApiClientError,
)
from .const import DOMAIN, LOGGER

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant
    
    from .api import ZeptrionAirApiClient
    from .data import ZeptrionAirConfigEntry


# https://developers.home-assistant.io/docs/integration_fetching_data#coordinated-single-api-poll-for-data-for-all-entities
class ZeptrionAirDataUpdateCoordinator(DataUpdateCoordinator):
    """Class to manage fetching data from the API."""

    config_entry: ZeptrionAirConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        client: ZeptrionAirApiClient,
    ) -> None:
        """Initialize."""
        self.client = client
        super().__init__(
            hass=hass,
            logger=LOGGER,
            name=DOMAIN,
            update_interval=timedelta(minutes=1),
        )

    async def _async_update_data(self) -> dict[str, Any]:
        """Update data via library, including device identification and RSSI."""
        if self.config_entry.runtime_data is None:
            LOGGER.error("Coordinator: Cannot update data, runtime_data is not available. Integration might not have been set up correctly or has been unloaded.")
            raise UpdateFailed("runtime_data not available")
        if self.client is None:
            LOGGER.error("Coordinator: Cannot update data, API client is not available. Integration might not have been set up correctly.")
            raise UpdateFailed("API client not available")
        try:
            # Fetch device identification data
            data: dict[str, Any] = await self.client.async_get_device_identification()
            
            # Fetch RSSI data
            # async_get_rssi is expected to return int | None
            # It will raise ZeptrionAirApiClientCommunicationError on communication issues,
            # or return None on parsing issues/other non-communication API errors.
            # A zApp whose /zrap/rssi answers HTTP 500 (seen on firmware 2018)
            # must not make the other diagnostic sensors unavailable.
            try:
                rssi_value: int | None = await self.client.async_get_rssi()
            except ZeptrionAirApiClientError as err:
                LOGGER.debug("Coordinator: RSSI not readable: %s", err)
                rssi_value = None
            
            # Add RSSI to the data dictionary
            # Storing None if RSSI could not be fetched/parsed, allows entities to handle it.
            data['rssi_dbm'] = rssi_value

            # Smartfront sensors (temperature, light, humidity) if a Smartfront is fitted
            if self.config_entry.runtime_data.smartfront:
                try:
                    data['smartfront_sensors'] = await self.client.async_get_smartfront_sensors()
                except ZeptrionAirApiClientError as err:
                    LOGGER.debug("Coordinator: Smartfront sensors not readable: %s", err)
                    data['smartfront_sensors'] = None

            LOGGER.debug("Coordinator data update: %s", data)
            return data
        except ZeptrionAirApiClientCommunicationError as exception:
            # not reachable (switched off, Wi-Fi, name lookup): logged once at info level
            raise UpdateFailedUnreachable(f"Error communicating with API: {exception}") from exception
        except ZeptrionAirApiClientError as exception:
            raise UpdateFailed(f"Error communicating with API: {exception}") from exception
