"""Event entities for the Smartfront wall keys of one zApp.

``Wall keys``: one entity per zApp for all keys. Every key has its own event
types, ``key_<n>_press`` and ``key_<n>_release``; the event also carries the key
number, its function (channel key, Smartbutton) and, for channel keys, the
channel(s) and direction.

``Key <n>``: one entity per key with the standard button event types of Home
Assistant (``press_start``, ``press_end``, ``long_press_start``,
``long_press_end``, ``single_press``, ``multi_press``), so the triggers *Button
pressed* (also double to quadruple), *Button held* and *Button hold ended* of
Home Assistant 2026.12 work with the wall keys. The zApp only reports the key
going down and up; holding and counting presses is worked out here.

Key decoding follows diaznet/zeptrionair-api (MIT), docs/protocol.md section 6.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

from homeassistant.components.event import EventDeviceClass, EventEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers.event import async_call_later
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import (
    CONF_LEGACY_KEYS,
    DOMAIN,
    EVENT_PRESS,
    EVENT_RELEASE,
    SIGNAL_AVAILABILITY,
    SIGNAL_KEY_EVENT,
    SIGNAL_LEGACY_KEYS,
)
from .data import ZeptrionAirData
from .smartfront import KeyEvent, KeyFunction, legacy_keys

_LOGGER = logging.getLogger(__name__)

PARALLEL_UPDATES = 0


# Standard button event types (homeassistant.components.event.ButtonEventType;
# as strings, so older Home Assistant versions load this platform too)
PRESS_START = "press_start"
PRESS_END = "press_end"
LONG_PRESS_START = "long_press_start"
LONG_PRESS_END = "long_press_end"
SINGLE_PRESS = "single_press"
MULTI_PRESS = "multi_press"
ATTR_PRESS_COUNT = "press_count"
BUTTON_EVENT_TYPES = [PRESS_START, PRESS_END, LONG_PRESS_START, LONG_PRESS_END, SINGLE_PRESS, MULTI_PRESS]

# A key held this long counts as held (long press).
LONG_PRESS_S = 0.5
# After a short press, a next press within this time continues the count
# (double press ...); after it, the presses are reported as single or multi press.
# Measured on a 3340-2-B (01.08.28): the zApp swallows a second press that follows
# too quickly, so the presses it does report of a double press lie up to about
# 0.9 s apart (release to next press).
MULTI_PRESS_S = 1.0


def event_type(key: int, action: str) -> str:
    """Event type of one key and action, e.g. ``key_3_press``."""
    return f"key_{key}_{action}"


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the wall key event entity.

    With a Smartfront the keys come from ``btfu`` (/zapi/smartfront/id). Older
    button faces lack that endpoint; their keys are learnt from the event stream
    (first press) and kept in the config entry.
    """
    # Both prepared by async_setup_entry in __init__.py before the platforms are forwarded
    runtime_data: ZeptrionAirData = entry.runtime_data
    hub_serial: str = hass.data[DOMAIN][entry.entry_id]["hub_serial"]

    if runtime_data.smartfront:
        keys = [key for key in runtime_data.keys if key.kind != "unused"]
        if not keys:
            _LOGGER.debug("Smartfront of %s has no used keys", hub_serial)
            return
        async_add_entities(
            [ZeptrionAirKeysEvent(entry, hub_serial, keys)]
            + [ZeptrionAirKeyButtonEvent(entry, hub_serial, key) for key in keys]
        )
        return

    # Older button face (or none): keys learnt from key presses
    entity: ZeptrionAirKeysEvent | None = None
    buttons: dict[int, ZeptrionAirKeyButtonEvent] = {}
    known = int(entry.data.get(CONF_LEGACY_KEYS, 0))
    if known:
        entity = ZeptrionAirKeysEvent(entry, hub_serial, list(legacy_keys(known)), legacy=True)
        buttons = {key.key: ZeptrionAirKeyButtonEvent(entry, hub_serial, key) for key in legacy_keys(known)}
        async_add_entities([entity, *buttons.values()])

    @callback
    def _keys_learnt(count: int, first: KeyEvent) -> None:
        nonlocal entity
        keys = list(legacy_keys(count))
        new_buttons = [
            ZeptrionAirKeyButtonEvent(entry, hub_serial, key, pending=first if key.key == first.key else None)
            for key in keys
            if key.key not in buttons
        ]
        buttons.update({button.key: button for button in new_buttons})
        if entity is None:
            entity = ZeptrionAirKeysEvent(entry, hub_serial, keys, legacy=True, pending=first)
            async_add_entities([entity, *new_buttons])
        else:
            entity.set_keys(keys, pending=first)
            if new_buttons:
                async_add_entities(new_buttons)

    entry.async_on_unload(
        async_dispatcher_connect(hass, SIGNAL_LEGACY_KEYS.format(entry.entry_id), _keys_learnt)
    )


class ZeptrionAirKeysEvent(EventEntity):
    """All Smartfront keys of one zApp."""

    _attr_has_entity_name = True
    _attr_translation_key = "wall_keys"
    _attr_device_class = EventDeviceClass.BUTTON
    _attr_should_poll = False

    def __init__(
        self,
        entry: ConfigEntry,
        hub_serial: str,
        keys: list[KeyFunction],
        *,
        legacy: bool = False,
        pending: KeyEvent | None = None,
    ) -> None:
        self._entry = entry
        self._legacy = legacy
        self._pending = pending
        self._attr_unique_id = f"zapp_{hub_serial}_wall_keys"
        self._attr_device_info = DeviceInfo(identifiers={(DOMAIN, hub_serial)})
        self._apply_keys(keys)

    def _apply_keys(self, keys: list[KeyFunction]) -> None:
        self._keys = {key.key: key for key in keys}
        self._attr_event_types = [
            event_type(key.key, action)
            for key in keys
            for action in (EVENT_PRESS, EVENT_RELEASE)
        ]
        smartfront = self._entry.runtime_data.smartfront or {}
        self._attr_extra_state_attributes = {
            "smartfront_type": smartfront.get("type"),
            "btfu": smartfront.get("btfu"),
            # True: older button face without key functions (/zapi/smartfront/id)
            "keys_learnt": self._legacy,
            "keys": {str(key.key): key.as_attributes() for key in keys},
        }

    @callback
    def set_keys(self, keys: list[KeyFunction], pending: KeyEvent | None = None) -> None:
        """More keys learnt (older button face): extend the event types."""
        self._apply_keys(keys)
        if pending is not None:
            self._handle_key(pending)
        else:
            self.async_write_ha_state()

    @property
    def available(self) -> bool:
        runtime_data: ZeptrionAirData | None = self._entry.runtime_data
        return runtime_data is not None and runtime_data.available

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass, SIGNAL_KEY_EVENT.format(self._entry.entry_id), self._handle_key
            )
        )
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                SIGNAL_AVAILABILITY.format(self._entry.entry_id),
                self.async_write_ha_state,
            )
        )
        if self._pending is not None:
            pending, self._pending = self._pending, None
            self._handle_key(pending)

    @callback
    def _handle_key(self, event: KeyEvent) -> None:
        function = self._keys.get(event.key)
        if function is None:
            _LOGGER.debug("Ignoring event of unconfigured key %s (%s)", event.key, event.raw)
            return
        action = EVENT_PRESS if event.pressed else EVENT_RELEASE
        self._trigger_event(event_type(event.key, action), function.as_attributes())
        self.async_write_ha_state()


class ButtonGestures:
    """Works out the standard button event types from key down and key up.

    ``fire(event_type, data)`` is called for every event. Timers run on the
    Home Assistant event loop (``async_call_later``).
    """

    def __init__(self, hass: HomeAssistant, fire: Callable[[str, dict[str, Any]], None]) -> None:
        self._hass = hass
        self._fire = fire
        self._pressed = False
        self._held = False
        self._count = 0  # short presses in the current series
        self._long_cancel: CALLBACK_TYPE | None = None
        self._series_cancel: CALLBACK_TYPE | None = None

    @callback
    def press(self) -> None:
        """The key went down."""
        if self._pressed:
            # the release of the previous press was not reported: start over
            self._reset()
        self._cancel_series()
        self._pressed = True
        self._held = False
        self._fire(PRESS_START, {})
        self._long_cancel = async_call_later(self._hass, LONG_PRESS_S, self._long_press)

    @callback
    def release(self) -> None:
        """The key went up (also when its press was not reported)."""
        self._cancel_long()
        if self._held:
            self._fire(LONG_PRESS_END, {})
            self._reset()
            return
        self._pressed = False
        self._fire(PRESS_END, {})
        self._count += 1
        self._series_cancel = async_call_later(self._hass, MULTI_PRESS_S, self._series_end)

    @callback
    def _long_press(self, _now: Any) -> None:
        self._long_cancel = None
        if not self._pressed:
            return
        # a hold ends a series of short presses without reporting it
        self._count = 0
        self._held = True
        self._fire(LONG_PRESS_START, {})

    @callback
    def _series_end(self, _now: Any) -> None:
        self._series_cancel = None
        count, self._count = self._count, 0
        if count == 1:
            self._fire(SINGLE_PRESS, {})
        elif count > 1:
            self._fire(MULTI_PRESS, {ATTR_PRESS_COUNT: count})

    def _cancel_long(self) -> None:
        if self._long_cancel is not None:
            self._long_cancel()
            self._long_cancel = None

    def _cancel_series(self) -> None:
        if self._series_cancel is not None:
            self._series_cancel()
            self._series_cancel = None

    @callback
    def cancel(self) -> None:
        """Stop the timers (entity removed)."""
        self._reset()

    def _reset(self) -> None:
        self._cancel_long()
        self._cancel_series()
        self._pressed = False
        self._held = False
        self._count = 0


class ZeptrionAirKeyButtonEvent(EventEntity):
    """One Smartfront key with the standard button event types."""

    _attr_has_entity_name = True
    _attr_translation_key = "key"
    _attr_device_class = EventDeviceClass.BUTTON
    _attr_should_poll = False
    _attr_event_types = BUTTON_EVENT_TYPES

    def __init__(
        self,
        entry: ConfigEntry,
        hub_serial: str,
        function: KeyFunction,
        *,
        pending: KeyEvent | None = None,
    ) -> None:
        self._entry = entry
        self._function = function
        self._pending = pending
        self.key = function.key
        self._attr_unique_id = f"zapp_{hub_serial}_key_{function.key}"
        self._attr_translation_placeholders = {"key": str(function.key)}
        self._attr_device_info = DeviceInfo(identifiers={(DOMAIN, hub_serial)})
        self._attr_extra_state_attributes = function.as_attributes()
        self._gestures: ButtonGestures | None = None

    @property
    def available(self) -> bool:
        runtime_data: ZeptrionAirData | None = self._entry.runtime_data
        return runtime_data is not None and runtime_data.available

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self._gestures = ButtonGestures(self.hass, self._fire)
        self.async_on_remove(self._gestures.cancel)
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass, SIGNAL_KEY_EVENT.format(self._entry.entry_id), self._handle_key
            )
        )
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                SIGNAL_AVAILABILITY.format(self._entry.entry_id),
                self.async_write_ha_state,
            )
        )
        if self._pending is not None:
            pending, self._pending = self._pending, None
            self._handle_key(pending)

    @callback
    def _handle_key(self, event: KeyEvent) -> None:
        if event.key != self.key or self._gestures is None:
            return
        if event.pressed:
            self._gestures.press()
        else:
            self._gestures.release()

    @callback
    def _fire(self, event_type: str, data: dict[str, Any]) -> None:
        self._trigger_event(event_type, data or None)
        self.async_write_ha_state()
