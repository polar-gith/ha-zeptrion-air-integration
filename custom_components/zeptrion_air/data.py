"""Custom types for zeptrion_air."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Callable
from homeassistant.config_entries import ConfigEntry

if TYPE_CHECKING:
    from homeassistant.loader import Integration

    from .api import ZeptrionAirApiClient
    from .leds import SmartfrontLeds
    from .coordinator import ZeptrionAirDataUpdateCoordinator
    from .smartfront import KeyFunction
    from .websocket_listener import ZeptrionAirWebsocketListener

@dataclass
class ZeptrionAirData:
    """Data for the ZeptrionAir integration."""

    client: ZeptrionAirApiClient
    coordinator: ZeptrionAirDataUpdateCoordinator
    integration: Integration
    websocket_listener: "ZeptrionAirWebsocketListener | None" = None
    websocket_watchdog_cancel_callback: Callable[[], None] | None = None
    # Smartfront (None if the zApp has no Smartfront fitted)
    smartfront: dict[str, Any] | None = None
    keys: tuple[KeyFunction, ...] = ()
    leds: "SmartfrontLeds | None" = None
    # True while a Smartbutton waits to be programmed (its press runs no programme)
    smartbutton_programming: bool = False
    # Event stream state: entities become unavailable only after the grace period
    available: bool = True
    stream_down: bool = False
    stream_down_since: float | None = None
    short_outages: int = 0
    long_outages: int = 0
    unavailable_cancel_callback: Callable[[], None] | None = None
    # options without the travel times (to tell a travel time update from a real change)
    base_options: dict[str, Any] | None = None

@dataclass
class ZeptrionAirConfigEntry(ConfigEntry):
    """Typed ConfigEntry for Zeptrion Air."""
    runtime_data: ZeptrionAirData | None = None

