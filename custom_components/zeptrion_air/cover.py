"""Cover platform for Zeptrion Air."""
from __future__ import annotations

import asyncio
import logging
import re
import time
from collections.abc import Awaitable, Callable
from datetime import timedelta
from typing import Any, cast

from homeassistant.helpers.device_registry import DeviceInfo

import voluptuous as vol
from homeassistant.components.cover import (
    ATTR_CURRENT_POSITION,
    ATTR_CURRENT_TILT_POSITION,
    ATTR_POSITION,
    ATTR_TILT_POSITION,
    CoverDeviceClass,
    CoverEntity,
    CoverEntityFeature,
)
from homeassistant.components import persistent_notification
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, Event, callback
from homeassistant.helpers.event import async_call_later, async_track_time_interval
from homeassistant.helpers.restore_state import RestoreEntity
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_platform
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .api import ZeptrionAirApiClientCommunicationError, ZeptrionAirApiClientError
from .const import (
    DOMAIN,
    SERVICE_BLIND_RECALL_S1,
    SERVICE_BLIND_RECALL_S2,
    SERVICE_BLIND_RECALL_S3,
    SERVICE_BLIND_RECALL_S4,
    SERVICE_BLIND_STORE_SCENE,
    SERVICE_BLIND_CALIBRATE,
    SERVICE_BLIND_UP_STEP,
    SERVICE_BLIND_STEP_UP,
    SERVICE_BLIND_STEP_DOWN,
    MIN_STEP_DURATION_MS,
    MAX_STEP_DURATION_MS,
    SERVICE_BLIND_DOWN_STEP,
    CONF_STEP_DURATION_MS,
    DEFAULT_STEP_DURATION_MS,
    SIGNAL_AVAILABILITY,
    SIGNAL_KEY_EVENT,
    SIGNAL_SMARTBUTTON_COMMAND,
    SIGNAL_TRAVEL_TIMES,
    ZEPTRION_AIR_WEBSOCKET_MESSAGE,
    CONF_AUTO_TRAVEL_TIMES,
    DEFAULT_AUTO_TRAVEL_TIMES,
    BLIND_TYPE_AUTO,
    BLIND_TYPE_AWNING,
    BLIND_TYPE_ROLLER,
    CHANNEL_CATEGORY_AWNING,
    BLIND_TYPE_VENETIAN,
    DEFAULT_TILT_DEAD_TIME_MS,
    blind_type_option_key,
    tilt_dead_option_key,
    tilt_option_key,
    travel_option_key,
)
from .areas import suggested_area_for_channel
from .services import async_write_name_to_zapp as _write_name
from .cover_motion import CoverMotion, Run, TravelTimes, TravelTimeSamples
from .learning import async_store_travel_times

AUTO_SAMPLES_KEPT = 5
from .smartfront import Direction, KeyEvent

# Timed commands move_open_<ms> / move_close_<ms> accept 100-32000 ms.
MAX_TIMED_MOVE_MS = 32000
# Safety net for a missed "motor stopped": re-read the channel after the
# longest travel time (or this default) plus a margin.
MOVING_CHECK_DEFAULT_S = 120.0
MOVING_CHECK_MARGIN_S = 15.0

_LOGGER = logging.getLogger(__name__)

# State comes pushed over the WebSocket; commands are limited per zApp by the API client.
PARALLEL_UPDATES = 0

# A command or key press counts as the start of a run that begins within this time.
SOURCE_HINT_S = 5.0
# Scene recalled from Home Assistant: the stored values apply this long after
# the last run ended (the zApp runs to its reference end stop, then back), or
# after SCENE_NO_START_S when nothing moves at all.
SCENE_SETTLE_S = 2.0
_TIMED_MOVE = re.compile(r"(move_open|move_close)_(\d{3,5})")
SCENE_NO_START_S = 4.0
# Store from the bottom: hint only from this height up (below, the slats
# themselves are the point of the scene).
STORE_HINT_MIN_POSITION = 5.0
# Calibration: a run to an end stop that ends before this share of the expected
# time stopped early (zApp relay timer), the blind is not at the end stop.
EARLY_STOP_FRACTION = 0.7

async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> bool:
    """Set up Zeptrion Air cover entities from a config entry."""
    # Prepared by async_setup_entry in __init__.py before the platforms are forwarded
    platform_data: dict[str, Any] = hass.data[DOMAIN][entry.entry_id]

    _LOGGER.debug("Received platform_data: %s", platform_data)

    main_hub_device_info: dict[str, Any] = platform_data.get("hub_device_info", {})
    identified_channels_list: list[dict[str, Any]] = platform_data.get("identified_channels", [])

    hub_serial_for_blinds: str = platform_data["hub_serial"]

    # The hub device itself is registered in __init__.py before platform setup
    # is forwarded, so we can resolve its registry device_id here and link
    # child entities via the modern `via_device_id` field instead of the
    # deprecated `via_device` identifiers-tuple field.
    dev_reg = dr.async_get(hass)
    hub_device_entry = dev_reg.async_get_device_by_identifier(
        (DOMAIN, hub_serial_for_blinds), entry.entry_id
    )
    hub_device_id: str | None = hub_device_entry.id if hub_device_entry else None

    new_entities: list[ZeptrionAirBlind] = []

    panel_type_mapping: dict[int, str] = {
        5: "Blinds",
        6: "Markise"
    }

    if identified_channels_list:
        for channel_info_dict in identified_channels_list:
            channel_id_maybe: int | None = channel_info_dict.get('id')
            channel_cat_maybe: int | None = channel_info_dict.get('cat')
            device_type: str | None = channel_info_dict.get('device_type')

            if channel_id_maybe is None or channel_cat_maybe is None or device_type != "cover":
                if device_type != "cover" and channel_id_maybe is not None:
                     _LOGGER.debug("Skipping channel %s (Cat: %s). Not a cover device_type ('%s').",
                                   channel_id_maybe, channel_cat_maybe, device_type)
                else:
                     _LOGGER.warning("Skipping channel due to missing id, cat or not being a cover: %s",
                                     channel_info_dict)
                continue

            channel_id: int = channel_id_maybe
            channel_cat: int = channel_cat_maybe

            entity_base_name: str | None = channel_info_dict.get("entity_base_name")
            desired_name: str = entity_base_name if entity_base_name is not None else f"Channel {channel_id}"

            entity_base_slug = desired_name.lower().replace(' ', '_').replace('-', '_').replace('.', '_').replace(':', '_')
            entity_base_slug = '_'.join(filter(None, entity_base_slug.split('_')))

            _LOGGER.debug("Channel %s (Cat: %s). Type is cover. Using Name: '%s'. Entity base slug: '%s'. Creating entity.",
                          channel_id, channel_cat, desired_name, entity_base_slug)

            hub_manufacturer: str = main_hub_device_info.get("manufacturer", "Feller AG")
            hub_sw_version: str | None = main_hub_device_info.get("sw_version")

            blind_device_info: dict[str, Any] = {
                "identifiers": {(DOMAIN, f"{hub_serial_for_blinds}_ch{channel_id}")},
                "name": desired_name,
                "via_device_id": hub_device_id,
                "manufacturer": hub_manufacturer,
                "sw_version": hub_sw_version,
            }
            if area := suggested_area_for_channel(channel_info_dict):
                blind_device_info["suggested_area"] = area
            panel_type_string: str = panel_type_mapping.get(channel_cat, "Unknown Panel")
            blind_device_info["model"] = f"Zeptrion Air Channel {channel_id} - {panel_type_string}"

            new_entities.append(
                ZeptrionAirBlind(
                    config_entry=entry,
                    device_info_for_blind_entity=blind_device_info,
                    channel_id=channel_id,
                    hub_serial=hub_serial_for_blinds,
                    category=channel_cat,
                    entity_base_slug=entity_base_slug
                )
            )

    if new_entities:
        for entity in new_entities:
            _LOGGER.debug("Preparing to add cover entity: Name: %s, Unique ID: %s",
                          entity.name, entity.unique_id)
        _LOGGER.info("Adding %s ZeptrionAirBlind cover entities.", len(new_entities))
        async_add_entities(new_entities)
    else:
        _LOGGER.info("No Zeptrion Air cover entities to add.")

    # Entity services are registered once per platform during setup. Doing it in
    # async_added_to_hass fails when an entity is re-added outside platform
    # setup (e.g. after an entity_id rename): "Cannot get non-set current platform".
    platform = entity_platform.async_get_current_platform()
    platform.async_register_entity_service(SERVICE_BLIND_CALIBRATE, {}, "async_blind_calibrate")
    # One step up/down: names of heldchen/ha-zeptrion-air and of the HomersDroid
    # fork; optional duration in ms, otherwise the option "step duration".
    step_schema = {
        vol.Optional("duration"): vol.All(
            vol.Coerce(int), vol.Range(min=MIN_STEP_DURATION_MS, max=MAX_STEP_DURATION_MS)
        )
    }
    for service, method in (
        (SERVICE_BLIND_UP_STEP, "async_blind_up_step"),
        (SERVICE_BLIND_STEP_UP, "async_blind_up_step"),
        (SERVICE_BLIND_DOWN_STEP, "async_blind_down_step"),
        (SERVICE_BLIND_STEP_DOWN, "async_blind_down_step"),
    ):
        platform.async_register_entity_service(service, step_schema, method)
    platform.async_register_entity_service(
        SERVICE_BLIND_STORE_SCENE,
        {vol.Required("scene"): vol.All(vol.Coerce(int), vol.Range(min=1, max=4))},
        "async_blind_store_scene",
    )
    for service in (
        SERVICE_BLIND_RECALL_S1,
        SERVICE_BLIND_RECALL_S2,
        SERVICE_BLIND_RECALL_S3,
        SERVICE_BLIND_RECALL_S4,
    ):
        platform.async_register_entity_service(service, {}, f"async_{service}")

    return True


class ZeptrionAirBlind(CoverEntity, RestoreEntity):
    """Representation of a Zeptrion Air Blind.

    Direction comes from Home Assistant commands and Smartfront wall keys; with
    travel times configured (options, full runs or the calibration run) the position
    is estimated and "set position" is supported. See cover_motion.py.
    """

    _attr_should_poll = False

    def __init__(
        self,
        config_entry: ConfigEntry,
        device_info_for_blind_entity: dict[str, Any],
        channel_id: int,
        hub_serial: str,
        entity_base_slug: str,
        category: int | None = None,
    ) -> None:
        """Initialize the Zeptrion Air blind."""
        self.config_entry: ConfigEntry = config_entry
        self._channel_id: int = channel_id
        self._category = category  # 6: set up as awning in the zApp

        self._attr_device_info = cast(DeviceInfo, device_info_for_blind_entity)

        name_val = device_info_for_blind_entity.get("name")
        # The entity takes the name of its channel device (has_entity_name, name None):
        # same text as before, follows renames of the device.
        self._channel_name: str = str(name_val) if name_val is not None else f"Channel {channel_id}"
        self._attr_has_entity_name = True
        self._attr_name = None
        self._attr_unique_id = f"zapp_{hub_serial}_ch{self._channel_id}"
        options = config_entry.options
        self._travel = TravelTimes(
            up=_positive(options.get(travel_option_key("up", channel_id))),
            down=_positive(options.get(travel_option_key("down", channel_id))),
        )
        self._motion = CoverMotion(
            self._travel, tilt_time=self._tilt_time_option(), tilt_dead_time=self._tilt_dead_time_option()
        )
        self._tick_cancel: CALLBACK_TYPE | None = None
        self._moving_check_cancel: CALLBACK_TYPE | None = None
        self._stop_timer_cancel: CALLBACK_TYPE | None = None
        self._last_run: dict[str, Any] | None = None
        # Who started the current run: home_assistant, wall_key (Smartfront key) or other
        self._source_hint: tuple[str, float] | None = None
        self._started_by: str | None = None
        self._run_waiter: asyncio.Future[Run] | None = None
        self._start_waiter: asyncio.Future[None] | None = None
        self._calibration: str | None = None
        self._calibration_task: asyncio.Task[None] | None = None

        self._auto_samples: dict[str, list[float]] = {}
        # Scenes stored from Home Assistant: position, slats and end stop at that
        # moment. A recall from Home Assistant ends with exactly these values.
        self._scenes: dict[int, dict[str, Any]] = {}
        self._pending_scene: tuple[int, float] | None = None  # (scene, valid until)
        self._scene_apply_cancel: CALLBACK_TYPE | None = None
        self._attr_supported_features = self._features()
        self._attr_device_class = self._device_class()

    def _blind_type(self) -> str:
        """venetian, roller, awning, or auto.

        auto: awning for a channel set up as awning in the zApp, venetian blind
        with a slat tilt time, otherwise as before (shutter with slat steps).
        """
        value = self.config_entry.options.get(blind_type_option_key(self._channel_id), BLIND_TYPE_AUTO)
        if value in (BLIND_TYPE_VENETIAN, BLIND_TYPE_ROLLER, BLIND_TYPE_AWNING):
            return str(value)
        if self._category == CHANNEL_CATEGORY_AWNING:
            return BLIND_TYPE_AWNING
        return BLIND_TYPE_AUTO

    def _device_class(self) -> CoverDeviceClass:
        # blind: slats that tilt (drawn as a venetian blind); shutter: roller shutter
        blind_type = self._blind_type()
        if blind_type == BLIND_TYPE_AWNING:
            return CoverDeviceClass.AWNING
        if blind_type == BLIND_TYPE_VENETIAN or (blind_type == BLIND_TYPE_AUTO and self._motion.tilt_time):
            return CoverDeviceClass.BLIND
        return CoverDeviceClass.SHUTTER

    def _features(self) -> CoverEntityFeature:
        features = CoverEntityFeature.OPEN | CoverEntityFeature.CLOSE | CoverEntityFeature.STOP
        if self._blind_type() in (BLIND_TYPE_ROLLER, BLIND_TYPE_AWNING):
            # no slats: no tilt actions, no slat position
            if self._travel.complete:
                features |= CoverEntityFeature.SET_POSITION
            return features
        features |= CoverEntityFeature.OPEN_TILT | CoverEntityFeature.CLOSE_TILT
        if self._travel.complete:
            features |= CoverEntityFeature.SET_POSITION
        if self._motion.tilt_time:
            features |= CoverEntityFeature.SET_TILT_POSITION
        return features

    def _tilt_time_option(self) -> float | None:
        if self._blind_type() in (BLIND_TYPE_ROLLER, BLIND_TYPE_AWNING):
            return None  # no slats
        return _positive(self.config_entry.options.get(tilt_option_key(self._channel_id)))

    def _tilt_dead_time_option(self) -> float:
        """Slat dead time in seconds (option in ms)."""
        value = self.config_entry.options.get(tilt_dead_option_key(self._channel_id), DEFAULT_TILT_DEAD_TIME_MS)
        try:
            return max(0.0, float(value) / 1000)
        except (TypeError, ValueError):
            return DEFAULT_TILT_DEAD_TIME_MS / 1000

    # ------------------------------------------------------------- state

    @property
    def available(self) -> bool:
        """Unavailable only after the event stream has been down for the grace period."""
        runtime_data = self.config_entry.runtime_data
        return runtime_data is not None and getattr(runtime_data, "available", True)

    @property
    def is_opening(self) -> bool:
        return self._motion.moving and self._motion.direction == "up" and not self._at_end_now()

    @property
    def is_closing(self) -> bool:
        return self._motion.moving and self._motion.direction == "down" and not self._at_end_now()

    @property
    def current_cover_tilt_position(self) -> int | None:
        tilt = self._motion.current_tilt(time.monotonic())
        return None if tilt is None else int(round(tilt))

    @property
    def current_cover_position(self) -> int | None:
        if not self._travel.complete:
            return None
        position = self._motion.current_position(time.monotonic())
        return None if position is None else int(round(position))

    @property
    def is_closed(self) -> bool | None:
        """Closed only when known: after a full run down (or an estimate of 0 %)."""
        if self._motion.moving:
            return None
        if self._motion.end_stop == "bottom":
            return True
        if self._motion.end_stop == "top":
            return False
        if self._travel.complete and self._motion.position is not None:
            return self._motion.position <= 0
        return None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        attributes: dict[str, Any] = {
            "travel_time_up": self._travel.up,
            "travel_time_down": self._travel.down,
            "end_stop": self._motion.end_stop,
        }
        if self._motion.tilt_time:
            attributes["tilt_time"] = self._motion.tilt_time
            attributes["tilt_dead_time"] = self._motion.tilt_dead_time
        if self._motion.moving and self._started_by:
            attributes["started_by"] = self._started_by
        if self._last_run:
            attributes["last_run"] = self._last_run
        if self._calibration:
            attributes["calibration"] = self._calibration
        for scene, values in sorted(self._scenes.items()):
            attributes[f"scene_s{scene}"] = values
        return attributes

    @property
    def _display_name(self) -> str:
        """Name as shown in Home Assistant (follows renames in the UI)."""
        state = self.hass.states.get(self.entity_id) if self.hass and self.entity_id else None
        return state.name if state is not None else self._channel_name

    def _at_end_now(self) -> bool:
        return self._motion.reached_end(time.monotonic())

    # ---------------------------------------------------------- lifecycle

    async def async_added_to_hass(self) -> None:
        """Handle entity which will be added."""
        await super().async_added_to_hass()

        last_state = await self.async_get_last_state()
        if last_state is not None:
            position = last_state.attributes.get(ATTR_CURRENT_POSITION)
            end_stop = last_state.attributes.get("end_stop")
            if self._travel.complete and isinstance(position, (int, float)):
                self._motion.position = float(position)
            if end_stop in ("top", "bottom"):
                self._motion.end_stop = end_stop
                self._motion.last_end_stop = end_stop
                self._motion.position = 100.0 if end_stop == "top" else 0.0
            tilt = last_state.attributes.get(ATTR_CURRENT_TILT_POSITION)
            if self._motion.tilt_time and isinstance(tilt, (int, float)):
                self._motion.tilt = float(tilt)
            self._motion.tilt_from_end_stop()
            for scene in range(1, 5):
                stored = _scene_values(last_state.attributes.get(f"scene_s{scene}"))
                if stored is not None:
                    self._scenes[scene] = stored

        self.async_on_remove(
            self.hass.bus.async_listen(
                ZEPTRION_AIR_WEBSOCKET_MESSAGE, self.async_handle_websocket_message
            )
        )
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                SIGNAL_AVAILABILITY.format(self.config_entry.entry_id),
                self.async_write_ha_state,
            )
        )
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                SIGNAL_KEY_EVENT.format(self.config_entry.entry_id),
                self._handle_key_event,
            )
        )
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                SIGNAL_TRAVEL_TIMES.format(self.config_entry.entry_id),
                self._reload_travel_times,
            )
        )
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                SIGNAL_SMARTBUTTON_COMMAND.format(self.unique_id),
                self._handle_smartbutton_command,
            )
        )
        self.async_on_remove(self._cancel_timers)


    @callback
    def _cancel_timers(self) -> None:
        if self._moving_check_cancel:
            self._moving_check_cancel()
            self._moving_check_cancel = None
        if self._tick_cancel:
            self._tick_cancel()
            self._tick_cancel = None
        if self._stop_timer_cancel:
            self._stop_timer_cancel()
            self._stop_timer_cancel = None
        self._cancel_scene_apply()

    # ------------------------------------------------------------ commands

    @callback
    def _mark_source(self, source: str) -> None:
        """Remember who is about to start a run (matched with the next start)."""
        self._source_hint = (source, time.monotonic())
        if source != "scene":
            self._clear_pending_scene()

    async def _send(self, label: str, coro_factory: Callable[[], Awaitable[Any]]) -> None:
        self._mark_source("home_assistant")
        try:
            await coro_factory()
        except (ZeptrionAirApiClientCommunicationError, ZeptrionAirApiClientError) as e:
            _LOGGER.error("API error while %s blind %s (Channel %s): %s", label, self._channel_name, self._channel_id, e)
            raise HomeAssistantError(translation_domain=DOMAIN, translation_key="blind_command_failed", translation_placeholders={"entity": self._display_name, "error": str(e)}) from e

    async def async_open_cover(self, **kwargs: Any) -> None:
        """Open the cover."""
        now = time.monotonic()
        self._motion.stop_requested(now)  # reversing: the current run does not reach the end
        self._motion.hint("up", now)
        client = self.config_entry.runtime_data.client
        await self._send("opening", lambda: client.async_channel_open(self._channel_id))

    async def async_close_cover(self, **kwargs: Any) -> None:
        """Close the cover."""
        now = time.monotonic()
        self._motion.stop_requested(now)  # reversing: the current run does not reach the end
        self._motion.hint("down", now)
        client = self.config_entry.runtime_data.client
        await self._send("closing", lambda: client.async_channel_close(self._channel_id))

    async def async_stop_cover(self, **kwargs: Any) -> None:
        """Stop the cover movement."""
        self._motion.stop_requested(time.monotonic())
        client = self.config_entry.runtime_data.client
        await self._send("stopping", lambda: client.async_channel_stop(self._channel_id))

    async def async_set_cover_position(self, **kwargs: Any) -> None:
        """Move to a position (needs travel times and a known position)."""
        target = float(kwargs[ATTR_POSITION])
        if target >= 100:
            await self.async_open_cover()
            return
        if target <= 0:
            await self.async_close_cover()
            return
        plan = self._motion.seconds_for(target)
        if plan is None:
            if self._motion.position is None:
                raise HomeAssistantError(translation_domain=DOMAIN, translation_key="blind_position_unknown", translation_placeholders={"entity": self._display_name})
            return
        direction, seconds = plan
        milliseconds = int(round(seconds * 1000))
        client = self.config_entry.runtime_data.client
        timed = milliseconds <= MAX_TIMED_MOVE_MS
        self._motion.hint(
            direction, time.monotonic(), timed=timed,
            seconds=max(100, milliseconds) / 1000 if timed else None,
        )
        if timed:
            command = client.async_channel_move_open if direction == "up" else client.async_channel_move_close
            await self._send("positioning", lambda: command(self._channel_id, max(100, milliseconds)))
            return
        # Longer than a timed command allows: start, then stop from here.
        start = client.async_channel_open if direction == "up" else client.async_channel_close
        await self._send("positioning", lambda: start(self._channel_id))

        @callback
        def _stop(_now: Any) -> None:
            self._stop_timer_cancel = None
            self.hass.async_create_task(self.async_stop_cover())

        if self._stop_timer_cancel:
            self._stop_timer_cancel()
        self._stop_timer_cancel = async_call_later(self.hass, seconds, _stop)

    async def async_open_cover_tilt(self, **kwargs: Any) -> None:
        """Turn the slats one step up (option "step duration").

        Full open/close of the slats: set_cover_tilt_position.
        """
        await self.async_blind_up_step()

    async def async_close_cover_tilt(self, **kwargs: Any) -> None:
        """Turn the slats one step down (option "step duration").

        Full open/close of the slats: set_cover_tilt_position.
        """
        await self.async_blind_down_step()

    async def async_blind_up_step(self, duration: int | None = None) -> None:
        """Actions blind_up_step / blind_step_up: one step up (duration in ms or the option)."""
        step_ms = duration or self._step_duration_ms()
        self._motion.hint("up", time.monotonic(), timed=True, seconds=step_ms / 1000)
        client = self.config_entry.runtime_data.client
        await self._send("tilting open", lambda: client.async_channel_move_open(self._channel_id, time_ms=step_ms))

    async def async_blind_down_step(self, duration: int | None = None) -> None:
        """Actions blind_down_step / blind_step_down: one step down (duration in ms or the option)."""
        step_ms = duration or self._step_duration_ms()
        self._motion.hint("down", time.monotonic(), timed=True, seconds=step_ms / 1000)
        client = self.config_entry.runtime_data.client
        await self._send("tilting close", lambda: client.async_channel_move_close(self._channel_id, time_ms=step_ms))

    async def async_set_cover_tilt_position(self, **kwargs: Any) -> None:
        """Turn the slats to a tilt position (needs a tilt time)."""
        plan = self._motion.seconds_for_tilt(float(kwargs[ATTR_TILT_POSITION]))
        if plan is None:
            return
        direction, seconds = plan
        milliseconds = max(100, min(MAX_TIMED_MOVE_MS, int(round(seconds * 1000))))
        self._motion.hint(direction, time.monotonic(), timed=True, seconds=milliseconds / 1000)
        client = self.config_entry.runtime_data.client
        command = client.async_channel_move_open if direction == "up" else client.async_channel_move_close
        await self._send("tilting", lambda: command(self._channel_id, milliseconds))

    def _step_duration_ms(self) -> int:
        return int(
            self.config_entry.options.get(
                CONF_STEP_DURATION_MS,
                self.config_entry.data.get(CONF_STEP_DURATION_MS, DEFAULT_STEP_DURATION_MS),
            )
        )

    # ------------------------------------------------------------- events

    @callback
    def _handle_key_event(self, event: KeyEvent) -> None:
        """A Smartfront key of this zApp was pressed."""
        function = event.function
        if function is None or function.kind != "channel":
            return
        if self._channel_id not in function.channels:
            return
        now = time.monotonic()
        if not event.pressed:
            # On blinds set to hold-to-move (or a short tap turning the slats)
            # the release stops the motor; a run ending right after it was
            # stopped by hand, not at the end stop.
            self._motion.key_released(now)
            return
        if self._motion.moving:
            # A key press while the motor runs ends the current run. With the
            # opposite key the zApp may start the other direction right away
            # (seen on 01.08.28): keep the key's direction as hint for that start.
            self._motion.stop_requested(now)
        self._motion.hint(function.direction, now)
        self._mark_source("wall_key")

    async def async_handle_websocket_message(self, event: Event) -> None:
        """Handle channel values of this blind (100 = motor runs, 0 = stands)."""
        message_data = event.data
        if message_data.get("channel") != self._channel_id or message_data.get("source") != "eid1":
            return
        if message_data.get("hub_unique_id") != self.config_entry.unique_id:
            return

        value = message_data.get("value")
        now = time.monotonic()

        if message_data.get("snapshot"):
            # Read after a (re)connect: only use it to end a movement whose stop was missed.
            if value == 0 and self._motion.moving:
                self._motion.stop_requested(now)  # duration unknown: do not snap to an end
                self._finish_run(self._motion.on_value(0, now))
            return

        if value == 100:
            if not self._motion.moving:
                hint = self._source_hint
                if hint is not None and now - hint[1] <= SOURCE_HINT_S:
                    self._started_by = hint[0]
                elif self._pending_scene is None:
                    self._started_by = "other"
                # else: the run back of a recalled scene, started by the same
                self._source_hint = None
            self._motion.on_value(100, now)
            self._cancel_scene_apply()
            if self._start_waiter is not None and not self._start_waiter.done():
                self._start_waiter.set_result(None)
            if self._motion.direction is None:
                _LOGGER.debug("Blind %s moves, direction unknown (scene or other device)", self._channel_name)
            self._start_tick()
            self._arm_moving_check()
        elif value == 0:
            self._finish_run(self._motion.on_value(0, now))
            self._schedule_scene_apply(SCENE_SETTLE_S)
        else:
            _LOGGER.debug("Blind %s: ignoring value %s", self._channel_name, value)
            return
        self.async_write_ha_state()

    @callback
    def _finish_run(self, run: Run | None) -> None:
        self._stop_tick()
        if run is None:
            return
        if self._run_waiter is not None and not self._run_waiter.done():
            self._run_waiter.set_result(run)
            if self._calibration is not None:
                # calibration runs set the travel times themselves
                self._last_run = {
                    "direction": run.direction,
                    "duration": round(run.duration, 1),
                    "stopped_by_hand": run.by_hand,
                    "started_by": self._started_by,
                }
                self.async_write_ha_state()
                return
        self._last_run = {
            "direction": run.direction,
            "duration": round(run.duration, 1),
            "stopped_by_hand": run.by_hand,
            "started_by": self._started_by,
        }
        if run.is_auto_sample and run.direction is not None and self._auto_travel_times():
            self._auto_learn(run.direction, run.duration)
        self.async_write_ha_state()

    # ------------------------------------------------- automatic travel times

    def _auto_travel_times(self) -> bool:
        return bool(
            self.config_entry.options.get(CONF_AUTO_TRAVEL_TIMES, DEFAULT_AUTO_TRAVEL_TIMES)
        )

    @callback
    def _auto_learn(self, direction: str, duration: float) -> None:
        """Take over the travel time the zApp ran a full run with.

        The first full run sets an unknown travel time; a known one is only
        changed when two of the last runs agree within 1 s and differ from it
        by more than 0.5 s.
        """
        samples = self._auto_samples.setdefault(direction, [])
        samples.append(round(duration, 2))
        del samples[:-AUTO_SAMPLES_KEPT]
        current = self._travel.for_direction(direction)  # type: ignore[arg-type]
        value: float | None
        if current is None:
            value = round(duration, 1)
        else:
            pool = TravelTimeSamples()
            (pool.up if direction == "up" else pool.down).extend(samples)
            value = pool.result(direction)  # type: ignore[arg-type]
            if value is None or abs(value - current) <= 0.5:
                return
        assert value is not None
        _LOGGER.info(
            "Blind %s: travel time %s learned from the zApp: %.1f s (was %s)",
            self._channel_name, direction, value, current,
        )
        async_store_travel_times(
            self.hass,
            self.config_entry,
            {travel_option_key(direction, self._channel_id): value},
        )

    @callback
    def _reload_travel_times(self) -> None:
        options = self.config_entry.options
        self._travel = TravelTimes(
            up=_positive(options.get(travel_option_key("up", self._channel_id))),
            down=_positive(options.get(travel_option_key("down", self._channel_id))),
        )
        self._motion.travel = self._travel
        self._motion.tilt_dead_time = self._tilt_dead_time_option()
        tilt_time = self._tilt_time_option()
        if tilt_time != self._motion.tilt_time:
            self._motion.tilt_time = tilt_time
            self._motion.tilt = None
            self._motion.tilt_from_end_stop()
        self._attr_supported_features = self._features()
        self._attr_device_class = self._device_class()
        self.async_write_ha_state()

    # ------------------------------------------------- live position updates

    @callback
    def _start_tick(self) -> None:
        if not self._travel.complete or self._tick_cancel is not None:
            return
        self._tick_cancel = async_track_time_interval(
            self.hass, self._tick, timedelta(seconds=1)
        )

    @callback
    def _stop_tick(self) -> None:
        if self._tick_cancel:
            self._tick_cancel()
            self._tick_cancel = None
        if self._moving_check_cancel:
            self._moving_check_cancel()
            self._moving_check_cancel = None

    # ------------------------------------- safety net for a missed "stopped"

    @callback
    def _arm_moving_check(self, delay: float | None = None) -> None:
        """Re-read the channel if no "motor stopped" arrives in the expected time.

        A run never lasts longer than the relay timer (about the travel time);
        if the 0 was missed (lost frame, two values in one burst), the blind
        would otherwise show "opening"/"closing" until its next movement.
        """
        if self._moving_check_cancel:
            self._moving_check_cancel()
        if delay is None:
            longest = max(
                [t for t in (self._travel.up, self._travel.down) if t] or [MOVING_CHECK_DEFAULT_S]
            )
            delay = longest + MOVING_CHECK_MARGIN_S
        self._moving_check_cancel = async_call_later(self.hass, delay, self._moving_check)

    @callback
    def _moving_check(self, _now: Any) -> None:
        self._moving_check_cancel = None
        if self._motion.moving:
            self.hass.async_create_task(self._async_moving_check())

    async def _async_moving_check(self) -> None:
        client = self.config_entry.runtime_data.client if self.config_entry.runtime_data else None
        value = None
        if client is not None:
            try:
                data = await client.async_get_channel_scan_info(self._channel_id)
                value = int(data["chscan"][f"ch{self._channel_id}"]["val"])
            except (ZeptrionAirApiClientError, KeyError, TypeError, ValueError) as err:
                _LOGGER.debug("Blind %s: channel check failed: %s", self._channel_name, err)
        if not self._motion.moving:
            return
        if value == 0:
            _LOGGER.debug("Blind %s: missed the stop, the channel stands; ending the run", self._channel_name)
            self._finish_run(self._motion.on_value(0, time.monotonic()))
            return
        self._arm_moving_check(MOVING_CHECK_MARGIN_S)

    @callback
    def _tick(self, _now: Any) -> None:
        if not self._motion.moving:
            self._stop_tick()
        self.async_write_ha_state()

    async def async_write_name_to_zapp(self, name: str | None = None, group: str | None = None) -> None:
        """Write the name (and room) shown in Home Assistant into the zApp."""
        await _write_name(self, self._channel_id, name, group)

    async def async_blind_calibrate(self) -> None:
        """Start a calibration run: up, down, up, then back to the previous position.

        The two full runs from one end stop to the other measure the travel times
        (the zApp stops the motor at the end stop), which are stored for this blind.
        """
        if self._calibration_task is not None and not self._calibration_task.done():
            raise HomeAssistantError(translation_domain=DOMAIN, translation_key="calibration_running", translation_placeholders={"entity": self._display_name})
        if self._motion.moving:
            raise HomeAssistantError(translation_domain=DOMAIN, translation_key="blind_moving_calibrate", translation_placeholders={"entity": self._display_name})
        self._calibration_task = self.config_entry.async_create_background_task(
            self.hass, self._async_calibrate(), name=f"zeptrion_air calibrate {self.entity_id}"
        )

    async def _async_calibration_run(self, direction: str, step: str, *, reference: bool = False) -> Run | None:
        """Run fully in one direction and return the finished run.

        ``reference``: the first run to the top. A zApp that already stands at
        the top ignores the command (the motor does not start); that counts as
        being at the reference and returns None.
        """
        self._calibration = step
        self.async_write_ha_state()
        expected = self._motion.expected_run_seconds(direction)  # type: ignore[arg-type]
        self._run_waiter = self.hass.loop.create_future()
        self._start_waiter = self.hass.loop.create_future()
        try:
            if direction == "up":
                await self.async_open_cover()
            else:
                await self.async_close_cover()
            try:
                async with asyncio.timeout(CALIBRATION_START_TIMEOUT_S):
                    await self._start_waiter
            except TimeoutError as err:
                if reference:
                    _LOGGER.debug("%s: no motor start, already at the top", self._channel_name)
                    self._motion.mark_end_stop("top")
                    return None
                raise _CalibrationAborted(
                    f"the motor did not start {direction} within {CALIBRATION_START_TIMEOUT_S} s"
                ) from err
            async with asyncio.timeout(CALIBRATION_RUN_TIMEOUT_S):
                run = await self._run_waiter
        except TimeoutError as err:
            raise _CalibrationAborted(f"no end of the {direction} run within {CALIBRATION_RUN_TIMEOUT_S} s") from err
        finally:
            self._run_waiter = None
            self._start_waiter = None
        if run.direction != direction or run.stopped_by_hand:
            raise _CalibrationAborted(f"the {direction} run was stopped or reversed")
        if expected is not None and run.duration < EARLY_STOP_FRACTION * expected:
            # The zApp switched the motor off long before the blind could reach
            # the end stop: it is somewhere in between, not at the end.
            self._motion.forget_position()
            self.async_write_ha_state()
            raise _CalibrationAborted(
                f"the motor stopped after {run.duration:.1f} s, about {expected:.0f} s were expected "
                f"to reach the {'top' if direction == 'up' else 'bottom'}; the position is now unknown"
            )
        return run

    async def _async_wait_for_run(self, command: Callable[[], Awaitable[None]]) -> None:
        """Send a move command and wait until the zApp reports the end of the run."""
        self._run_waiter = self.hass.loop.create_future()
        try:
            await command()
            async with asyncio.timeout(CALIBRATION_RUN_TIMEOUT_S):
                await self._run_waiter
        except TimeoutError as err:
            raise _CalibrationAborted(f"no end of the run within {CALIBRATION_RUN_TIMEOUT_S} s") from err
        finally:
            self._run_waiter = None

    async def _async_return_after_calibration(
        self, position: float | None, tilt: float | None
    ) -> str:
        """Bring the blind (now at the top) back to where it stood before calibrating.

        Returns the text for the notification; empty if the blind stays at the top.
        """
        if position is None or position >= 99.5:
            target = 100
        elif position <= 0.5:
            target = 0
        else:
            target = round(position)
        if target < 100:
            self._calibration = f"back to {target} %"
            self.async_write_ha_state()
            if target == 0:
                await self._async_wait_for_run(self.async_close_cover)
            else:
                await self._async_wait_for_run(
                    lambda: self.async_set_cover_position(position=target)
                )
        text = f" Back to {target} %." if target < 100 else ""
        if tilt is None or self._motion.tilt_time is None:
            return text
        tilt_target = round(tilt)
        if self._motion.seconds_for_tilt(tilt_target) is None or (
            self._motion.tilt is not None and abs(self._motion.tilt - tilt_target) < 1
        ):
            return text
        self._calibration = f"slats back to {tilt_target} %"
        self.async_write_ha_state()
        await self._async_wait_for_run(
            lambda: self.async_set_cover_tilt_position(tilt_position=tilt_target)
        )
        return text + f" Slats back to {tilt_target} %."

    async def _async_calibrate(self) -> None:
        previous = self._motion.position
        previous_tilt = self._motion.tilt
        result: dict[str, float] = {}
        try:
            await self._async_calibration_run("up", "1/3 up to the top (reference)", reference=True)
            down = await self._async_calibration_run("down", "2/3 measuring down")
            up = await self._async_calibration_run("up", "3/3 measuring up")
            if down is None or up is None:
                raise _CalibrationAborted("a measuring run did not start")
            result = {"down": round(down.duration, 1), "up": round(up.duration, 1)}
            if min(result.values()) < MIN_CALIBRATION_RUN_S:
                raise _CalibrationAborted(
                    f"runs too short ({result['up']} s up, {result['down']} s down)"
                )
            self._auto_samples.clear()
            async_store_travel_times(
                self.hass,
                self.config_entry,
                {
                    travel_option_key("up", self._channel_id): result["up"],
                    travel_option_key("down", self._channel_id): result["down"],
                },
            )
            self._reload_travel_times()
            message = f"{self._display_name}: travel time up {result['up']} s, down {result['down']} s."
            try:
                message += await self._async_return_after_calibration(previous, previous_tilt)
            except (_CalibrationAborted, HomeAssistantError) as err:
                # the travel times are stored; only the way back failed
                message += f" Could not return to the previous position: {err}."
                _LOGGER.warning("Calibration: return failed: %s", message)
            else:
                _LOGGER.info("Calibration finished: %s", message)
        except (_CalibrationAborted, HomeAssistantError) as err:
            message = f"{self._display_name}: calibration aborted, {err}. Travel times unchanged."
            _LOGGER.warning("Calibration aborted: %s", message)
        finally:
            self._calibration = None
            self._run_waiter = None
            self._start_waiter = None
            self.async_write_ha_state()
        persistent_notification.async_create(
            self.hass,
            message,
            title="Zeptrion blind calibration",
            notification_id=f"zeptrion_air_calibration_{self.config_entry.entry_id}_{self._channel_id}",
        )

    async def async_blind_store_scene(self, scene: int) -> None:
        """Store the blind's current position on the zApp as scene S1-S4.

        Same as holding the scene key: the command is sent right away and nothing
        moves. The zApp stores the scene relative to the end stop the blind came
        from and replays it as "run to that end stop, then the net time back".
        Coming from the top the replay ends with a run down (slats closed or
        tilted down), coming from the bottom with a run up (slats open). If the
        blind came from the bottom and stands in between, a notification says so.
        """
        if self._motion.moving:
            raise HomeAssistantError(translation_domain=DOMAIN, translation_key="blind_moving_store", translation_placeholders={"entity": self._display_name, "scene": str(scene)})
        if self._calibration_task is not None and not self._calibration_task.done():
            raise HomeAssistantError(translation_domain=DOMAIN, translation_key="blind_busy", translation_placeholders={"entity": self._display_name})
        await self._async_send_store(scene)
        self._remember_scene(scene)
        position = self._motion.position
        if (
            self._motion.last_end_stop == "bottom"
            and self._motion.end_stop is None
            and position is not None
            and STORE_HINT_MIN_POSITION <= position < 99.5
        ):
            persistent_notification.async_create(
                self.hass,
                f"{self._display_name}: scene S{scene} stored at {round(position)} %, coming from the bottom. "
                "On recall the blind runs to the bottom first, then up to this height; the slats end open. "
                "For closed or tilted slats, drive the blind fully up first, then to the height, then store.",
                title="Zeptrion blind scene",
                notification_id=f"zeptrion_air_scene_{self.config_entry.entry_id}_{self._channel_id}",
            )

    async def _async_send_store(self, scene: int) -> None:
        try:
            await self.config_entry.runtime_data.client.async_channel_store_scene(self._channel_id, scene)
        except (ZeptrionAirApiClientCommunicationError, ZeptrionAirApiClientError) as e:
            raise HomeAssistantError(translation_domain=DOMAIN, translation_key="blind_store_scene_failed", translation_placeholders={"entity": self._display_name, "scene": str(scene), "error": str(e)}) from e
        _LOGGER.info("Stored scene S%s for blind %s (channel %s)", scene, self._channel_name, self._channel_id)

    @callback
    def _remember_scene(self, scene: int) -> None:
        """Keep what the zApp will replay for a scene stored from Home Assistant.

        The zApp replays a scene as "run to the end stop it came from, then the
        net time back" in one go. So it reproduces the height, but the slats end
        as that last run leaves them: coming from the top closed, coming from the
        bottom open. Only at an end stop (e.g. at the bottom with the slats tilted
        up) do the slats come back as stored.
        """
        motion = self._motion
        position = motion.position
        came_from = motion.end_stop or motion.last_end_stop
        if position is None or came_from is None:
            self._scenes.pop(scene, None)
            self.async_write_ha_state()
            return
        tilt: float | None = None
        if motion.tilt_time:
            if motion.end_stop is not None:
                tilt = motion.tilt
            else:
                tilt = 0.0 if came_from == "top" else 100.0
        self._scenes[scene] = {
            "position": round(position, 1),
            "tilt": None if tilt is None else round(tilt, 1),
            "end_stop": motion.end_stop,
        }
        self.async_write_ha_state()

    @callback
    def _clear_pending_scene(self) -> None:
        self._pending_scene = None
        self._cancel_scene_apply()

    @callback
    def _cancel_scene_apply(self) -> None:
        if self._scene_apply_cancel:
            self._scene_apply_cancel()
            self._scene_apply_cancel = None

    @callback
    def _schedule_scene_apply(self, delay: float) -> None:
        """After the last run of a recalled scene, show the stored values."""
        if self._pending_scene is None:
            return
        self._cancel_scene_apply()
        self._scene_apply_cancel = async_call_later(self.hass, delay, self._apply_scene)

    @callback
    def _apply_scene(self, _now: Any) -> None:
        self._scene_apply_cancel = None
        pending, self._pending_scene = self._pending_scene, None
        if pending is None or self._motion.moving:
            self._pending_scene = pending if self._motion.moving else None
            return
        scene, valid_until = pending
        values = self._scenes.get(scene)
        if values is None or time.monotonic() > valid_until:
            return
        self._motion.set_known(values["position"], values.get("tilt"), values.get("end_stop"))
        _LOGGER.debug("Blind %s: scene S%s ended at its stored values %s", self._channel_name, scene, values)
        self.async_write_ha_state()

    @callback
    def _expect_scene(self, scene: int) -> None:
        """A recall was sent: show the stored values once its runs have ended."""
        # A recall while the motor runs: the zApp may ignore it (seen
        # 29.11.26), and the stop of the current run is no scene end.
        if scene not in self._scenes or self._motion.moving:
            return
        longest = sum(t for t in (self._travel.up, self._travel.down) if t) or MOVING_CHECK_DEFAULT_S
        self._pending_scene = (scene, time.monotonic() + longest + MOVING_CHECK_MARGIN_S)
        # nothing moves if the blind already stands there
        self._schedule_scene_apply(SCENE_NO_START_S)

    @callback
    def _handle_smartbutton_command(self, command: str) -> None:
        """A Smartbutton programmed from Home Assistant sends this command now."""
        now = time.monotonic()
        if command.startswith("recall_s") and command[-1] in "1234":
            self._motion.scene_hint(now)
            self._mark_source("smartbutton")
            self._expect_scene(int(command[-1]))
            return
        direction: dict[str, Direction] = {
            "open": "up", "move_open": "up", "close": "down", "move_close": "down",
        }
        if command == "stop":
            self._motion.stop_requested(now)
        elif command in direction:
            self._motion.stop_requested(now)
            self._motion.hint(direction[command], now)
        elif (match := _TIMED_MOVE.fullmatch(command)) is not None:
            self._motion.hint(
                direction[match.group(1)], now, timed=True, seconds=int(match.group(2)) / 1000
            )
        else:
            return
        self._mark_source("smartbutton")

    async def _async_recall_scene(self, scene: int) -> None:
        """Recall scene S1-S4 of the blind."""
        _LOGGER.debug("Recalling S%s for blind %s (Channel %s)", scene, self._channel_name, self._channel_id)
        self._motion.scene_hint(time.monotonic())
        self._mark_source("home_assistant")
        client = self.config_entry.runtime_data.client
        try:
            await getattr(client, f"async_channel_recall_s{scene}")(self._channel_id)
            self._expect_scene(scene)
        except Exception as e:
            _LOGGER.error("Recalling S%s for blind %s failed: %s", scene, self._channel_name, e)
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="blind_recall_scene_failed",
                translation_placeholders={"entity": self._display_name, "scene": str(scene), "error": str(e)},
            ) from e

    async def async_blind_recall_s1(self) -> None:
        """Recall scene S1 for the blind."""
        await self._async_recall_scene(1)

    async def async_blind_recall_s2(self) -> None:
        """Recall scene S2 for the blind."""
        await self._async_recall_scene(2)

    async def async_blind_recall_s3(self) -> None:
        """Recall scene S3 for the blind."""
        await self._async_recall_scene(3)

    async def async_blind_recall_s4(self) -> None:
        """Recall scene S4 for the blind."""
        await self._async_recall_scene(4)


def _scene_values(value: Any) -> dict[str, Any] | None:
    """Stored scene values from a restored attribute, or None."""
    if not isinstance(value, dict) or not isinstance(value.get("position"), (int, float)):
        return None
    tilt = value.get("tilt")
    end_stop = value.get("end_stop")
    return {
        "position": float(value["position"]),
        "tilt": float(tilt) if isinstance(tilt, (int, float)) else None,
        "end_stop": end_stop if end_stop in ("top", "bottom") else None,
    }


def _positive(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None



CALIBRATION_RUN_TIMEOUT_S = 300
CALIBRATION_START_TIMEOUT_S = 10
MIN_CALIBRATION_RUN_S = 5.0


class _CalibrationAborted(Exception):
    """A calibration run did not end at the other end stop."""
