"""Movement tracking of one Zeptrion blind: direction, estimated position, travel times.

The zApp only reports "motor runs" (100) and "motor stands" (0) for a blind
channel; the relay stays on for its configured run time (typically about 60 s),
also after the blind has reached its end stop. Direction therefore has to come
from what started the movement (a command from Home Assistant or a wall key),
and a position can only be estimated from the time the motor ran.

Rules:
* A direction hint (command or wall key) is valid for HINT_VALID_S seconds; a
  movement that starts without one has an unknown direction (scene, Smartbutton
  or wall key of any zApp, another device, ...). At a known end stop it can only
  move away from it. From a known position in between, a run that ends at an end
  stop is recognised by its duration; otherwise the position becomes unknown.
* A movement that ends without a stop request (HA stop, wall key) ran into the
  relay timer, so the blind is at its end stop: position 0 or 100.
* A movement that reaches FULL_RUN_FRACTION of the travel time also snaps to the end.
* Travel times: a full run that the zApp ended by itself measures the travel time
  of its direction (taken over automatically, and used by the calibration run).
* Scenes: the zApp first runs the blind down to the bottom end stop, then up for
  the stored time (see scene_hint).

The idea of direction from wall keys and position estimation with snapping
follows diaznet/ha-zeptrionair (MIT).
"""

from __future__ import annotations

import statistics
from dataclasses import dataclass, field
from typing import Literal

Direction = Literal["up", "down"]
EndStop = Literal["top", "bottom"]

HINT_VALID_S = 3.0
# A run that ends this soon after a wall key was released was stopped by the release
# (hold-to-move, or a short tap that only turns the slats).
KEY_RELEASE_STOP_S = 1.0
# Scene: largest deviation of the first run from the time to an end stop that is
# still accepted as "ran to that end stop".
SCENE_MATCH_S = 2.0
SCENE_MATCH_FRACTION = 0.25
FULL_RUN_FRACTION = 0.95
MIN_SAMPLE_S = 5.0
SAMPLE_AGREEMENT_S = 1.0
MIN_SAMPLES = 2
# After a timed command from Home Assistant the zApp sometimes reports the run a
# second time (motor runs / stands again within a second, seen on 01.08.28 after
# 400-500 ms steps). A start this soon after such a run, without a command or
# key of its own, and this short, is that repeated report: it changes nothing.
ECHO_WINDOW_S = 1.0
# Slats estimated below this are treated as closed (dead time when opening):
# the estimate after closing can stay a few percent above 0.
CLOSED_TILT = 5.0
ECHO_MAX_S = 1.0


@dataclass(frozen=True)
class TravelTimes:
    """Full travel time per direction in seconds (None = not known)."""

    up: float | None = None
    down: float | None = None

    def for_direction(self, direction: Direction) -> float | None:
        value = self.up if direction == "up" else self.down
        return value if value and value > 0 else None

    @property
    def complete(self) -> bool:
        return self.for_direction("up") is not None and self.for_direction("down") is not None


@dataclass(frozen=True)
class Run:
    """A finished movement."""

    direction: Direction | None
    duration: float
    stopped_by_hand: bool
    start_end: EndStop | None
    timed: bool = False
    # Ended by a person (stop command, key press or key release). Unlike
    # stopped_by_hand, a timed run or a scene ended by the zApp is not.
    by_hand: bool = False

    @property
    def is_travel_sample(self) -> bool:
        """True if this run measured the full travel time of its direction."""
        if (
            self.direction is None
            or not self.stopped_by_hand
            or self.timed
            or self.duration < MIN_SAMPLE_S
        ):
            return False
        expected_start: EndStop = "bottom" if self.direction == "up" else "top"
        return self.start_end == expected_start


    @property
    def is_auto_sample(self) -> bool:
        """True if the zApp ended this run by itself after a full travel.

        The zApp switches a blind's relay off when the blind arrives at its end
        stop (its run time is learned by the device), so a run from one end stop
        to the other that nobody stopped lasted the full travel time.
        """
        if self.direction is None or self.stopped_by_hand or self.timed or self.duration < MIN_SAMPLE_S:
            return False
        expected_start: EndStop = "bottom" if self.direction == "up" else "top"
        return self.start_end == expected_start


@dataclass
class _Hint:
    direction: Direction | None
    at: float
    timed: bool = False
    scene: bool = False
    seconds: float | None = None


class CoverMotion:
    """State machine for one blind channel."""

    def __init__(
        self,
        travel: TravelTimes | None = None,
        position: float | None = None,
        tilt_time: float | None = None,
        tilt: float | None = None,
        tilt_dead_time: float = 0.0,
    ) -> None:
        self.travel = travel or TravelTimes()
        self.position: float | None = position
        # Slats (venetian blinds): on a change of direction the motor first turns
        # the slats for ``tilt_time`` seconds before the height changes.
        # Tilt position: 100 = slats open (turned by moving up), 0 = closed.
        self.tilt_time: float | None = tilt_time if tilt_time and tilt_time > 0 else None
        self.tilt: float | None = tilt
        # Dead time: opening the slats from fully closed, the first part of the
        # turn changes nothing (measured about 0.35 s, at the bottom and at any
        # height); from partly open, or turning down, there is none. ``tilt_time``
        # is the whole turn from closed to open including the dead time, so from
        # closed the slats open between the dead time and ``tilt_time``.
        self.tilt_dead_time: float = max(0.0, tilt_dead_time)
        self._start_tilt: float | None = None
        self.end_stop: EndStop | None = (
            "top" if position == 100 else "bottom" if position == 0 else None
        )
        # The end stop the blind came from last: the zApp stores a scene relative
        # to it (Feller: store coming from the top).
        self.last_end_stop: EndStop | None = self.end_stop
        self.moving = False
        self.direction: Direction | None = None
        self._started_at: float | None = None
        self._start_position: float | None = None
        self._start_end: EndStop | None = None
        self._stop_requested = False
        self._timed = False
        self._hint: _Hint | None = None
        self._target: float | None = None
        self._scene_from: float | None = None
        self._scene_tilt: float | None = None
        self._user_stop = False
        self._hand_stop = False
        self._key_released_at: float | None = None
        self._commanded: float | None = None
        self._echo_until: float | None = None
        self._echo_saved: tuple[float | None, EndStop | None, float | None] | None = None

    # ---------------------------------------------------------------- inputs

    def hint(
        self,
        direction: Direction | None,
        now: float,
        target: float | None = None,
        timed: bool = False,
        seconds: float | None = None,
    ) -> None:
        """A command or wall key that will start a movement (None = direction unknown).

        ``timed``: a timed command (move_open_<ms>, ...) that stops by itself
        before the end stop, so its end is not a full run.
        ``seconds``: the motor time of that timed command. The zApp may report
        the end of such a run late; position and slats follow the commanded
        time, not the reported one.
        """
        self._hint = _Hint(direction, now, timed, seconds=seconds)
        self._target = target

    def scene_hint(self, now: float) -> None:
        """A scene S1-S4 was recalled.

        The zApp stores a scene as its reference end stop (the end stop the blind
        came from when the scene was stored; Feller: store from the top) plus the
        net motor time from there. On recall it runs to the reference end stop
        and then, right away, the net time back. Standing at an end stop the
        existing rules already follow this; from a known position in between the
        end stop of the first run is told by its duration (see _finish).
        """
        self._hint = _Hint(None, now, scene=True)
        self._target = None

    def key_released(self, now: float) -> None:
        """A wall key of this channel was released."""
        if self.moving:
            self._key_released_at = now

    def stop_requested(self, now: float) -> None:
        """A stop command or a wall key press while moving."""
        if self.moving:
            self._stop_requested = True
            self._user_stop = True
            self._hand_stop = True

    def on_value(self, value: int, now: float) -> Run | None:
        """Feed a channel value (100 = motor runs, 0 = stands). Returns the finished run."""
        if value == 100:
            self._start(now)
            return None
        if value == 0:
            return self._finish(now)
        return None

    def mark_end_stop(self, end_stop: EndStop) -> None:
        """The blind is known to be at this end stop."""
        if self.moving:
            return
        self.end_stop = end_stop
        self.last_end_stop = end_stop
        self.position = 100.0 if end_stop == "top" else 0.0
        if self.tilt_time:
            self.tilt = 100.0 if end_stop == "top" else 0.0

    def set_known(self, position: float, tilt: float | None, end_stop: EndStop | None) -> None:
        """Position, slats and end stop are known (e.g. a scene stored from Home Assistant)."""
        if self.moving:
            return
        self.position = position
        self.end_stop = end_stop
        if end_stop is not None:
            self.last_end_stop = end_stop
        if self.tilt_time:
            self.tilt = tilt
            self.tilt_from_end_stop()

    def forget_position(self) -> None:
        """Position, end stop and slats are no longer known."""
        if self.moving:
            return
        self.position = None
        self.end_stop = None
        self.tilt = None

    def expected_run_seconds(self, direction: Direction) -> float | None:
        """Seconds a run from the current position to the end stop of ``direction`` takes."""
        if self.moving or self.position is None:
            return None
        height = self._height_travel(direction)
        if height is None:
            return None
        share = (100 - self.position) / 100 if direction == "up" else self.position / 100
        if share <= 0:
            return None
        return self._tilt_needed(direction, self.tilt) + share * height

    def tilt_from_end_stop(self) -> None:
        """Derive an unknown slat position from a known end stop.

        Arriving at the top the slats are open, at the bottom closed. Used after
        a restart or when a tilt time is set while the blind stands at an end.
        """
        if self.moving or self.tilt_time is None or self.tilt is not None:
            return
        if self.end_stop is not None:
            self.tilt = 100.0 if self.end_stop == "top" else 0.0

    # ---------------------------------------------------------------- output

    def current_position(self, now: float) -> float | None:
        """Estimated position, also while moving."""
        if not self.moving:
            return self.position
        return self._estimate(self._elapsed(now))

    def reached_end(self, now: float) -> bool:
        """True while moving if the estimate says the end stop has been reached."""
        if not self.moving or self.direction is None:
            return False
        travel = self.travel.for_direction(self.direction)
        if travel is None or self._start_position is None:
            return False
        position = self._estimate(self._elapsed(now))
        target_end = 100.0 if self.direction == "up" else 0.0
        return position == target_end

    def current_tilt(self, now: float) -> float | None:
        """Estimated slat position, also while moving (None without a tilt time)."""
        if self.tilt_time is None:
            return None
        if not self.moving:
            return self.tilt
        return self._estimate_tilt(self._elapsed(now))

    def seconds_for(self, target: float) -> tuple[Direction, float] | None:
        """Direction and motor time to move from the current position to target."""
        if self.position is None or self.moving:
            return None
        delta = target - self.position
        if abs(delta) < 0.5:
            return None
        direction: Direction = "up" if delta > 0 else "down"
        travel = self._height_travel(direction)
        if travel is None:
            return None
        return direction, self._tilt_needed(direction, self.tilt) + abs(delta) / 100 * travel

    def seconds_for_tilt(self, target: float) -> tuple[Direction, float] | None:
        """Direction and motor time to turn the slats from their current tilt to target."""
        if self.tilt_time is None or self.moving:
            return None
        current = self.tilt
        if current is None:
            # unknown: turn fully towards the nearer end of the request
            direction: Direction = "up" if target >= 50 else "down"
            return direction, self.tilt_time
        delta = target - current
        if abs(delta) < 0.5:
            return None
        direction = "up" if delta > 0 else "down"
        return direction, self._turn_seconds(direction, current, abs(delta))

    # ------------------------------------------------------------- internals

    def _start(self, now: float) -> None:
        if self.moving:
            return
        hint = self._hint
        self._hint = None
        valid = hint if hint and now - hint.at <= HINT_VALID_S else None
        echo_until, self._echo_until = self._echo_until, None
        self._commanded = None
        if valid is None and echo_until is not None and now <= echo_until:
            # Possibly the repeated report of the timed run that just ended (see
            # ECHO_WINDOW_S); decided by its duration in _finish.
            self._echo_saved = (self.position, self.end_stop, self.tilt)
            self._begin(now, None, timed=True)
            return
        if (
            (valid is None or valid.scene)
            and self.end_stop is None
            and self.position is not None
        ):
            # Direction unknown from a known position in between: a scene (from
            # Home Assistant, a wall key, a Smartbutton or another zApp) or a
            # plain open/close from another device. If the run ends at an end
            # stop, its duration tells which one (see _scene_end_stop); a scene
            # then runs back right away.
            self._scene_from = self.position
            self._scene_tilt = self.tilt
            self._begin(now, None, timed=True)
            return
        direction = hint.direction if hint and now - hint.at <= HINT_VALID_S else None
        timed = bool(hint and direction is not None and hint.timed)
        if timed and hint is not None and hint.seconds:
            self._commanded = hint.seconds
        if direction is None and self.end_stop is not None:
            # Scene or other device, but the blind stands at an end stop: it can
            # only move away from it. Such a run stops by itself (zApp scene
            # timing), so it counts as timed, not as a run into the end stop.
            direction = "up" if self.end_stop == "bottom" else "down"
            timed = True
        self._begin(now, direction, timed)

    def _begin(self, now: float, direction: Direction | None, timed: bool) -> None:
        self.moving = True
        self.direction = direction
        self._started_at = now
        self._start_end = self.end_stop if direction is not None else None
        self._start_position = self.position if direction is not None else None
        self._start_tilt = self.tilt if direction is not None else None
        self._timed = timed
        self._stop_requested = self._timed
        self._user_stop = False
        self._hand_stop = False
        self._key_released_at = None
        if direction is None:
            self.position = None
            self.end_stop = None
            self.tilt = None

    def _finish(self, now: float) -> Run | None:
        if not self.moving:
            return None
        scene_from, scene_tilt = self._scene_from, self._scene_tilt
        self._scene_from = self._scene_tilt = None
        duration = self._elapsed(now)
        echo, self._echo_saved = self._echo_saved, None
        if echo is not None and duration <= ECHO_MAX_S:
            self.moving = False
            self.position, self.end_stop, self.tilt = echo
            self.direction = None
            self._started_at = None
            self._target = None
            return Run(direction=None, duration=duration, stopped_by_hand=True, start_end=None, timed=True)
        commanded, self._commanded = self._commanded, None
        # Position and slats: a timed command from Home Assistant runs for its
        # commanded time on the zApp; the reported start and end come over the
        # network and vary by a few tenths of a second. Only a stop by hand ends
        # it earlier.
        if commanded and not self._user_stop:
            effective = commanded
        elif commanded:
            effective = min(duration, commanded)
        else:
            effective = duration
        if self._key_released_at is not None and now - self._key_released_at <= KEY_RELEASE_STOP_S:
            # ended by releasing the wall key (hold-to-move or a slat tap)
            self._stop_requested = True
            self._hand_stop = True
        scene_end = (
            None
            if scene_from is None or self._user_stop
            else self._scene_end_stop(scene_from, scene_tilt, duration)
        )
        if scene_end is not None:
            self.direction = "up" if scene_end == "top" else "down"
        run = Run(
            direction=self.direction,
            duration=duration,
            stopped_by_hand=self._stop_requested,
            start_end=self._start_end,
            timed=self._timed,
            by_hand=self._hand_stop,
        )
        self.moving = False
        travel = self.travel.for_direction(self.direction) if self.direction else None

        if scene_end is not None:
            # scene, first part: the zApp ended the run at its reference end stop;
            # the run back for the stored time follows right away
            self.position = 100.0 if scene_end == "top" else 0.0
            self.end_stop = scene_end
            if self.tilt_time:
                self.tilt = self.position
            self._hint = _Hint("down" if scene_end == "top" else "up", now, timed=True)
        elif self.direction is None:
            self.position = None
            self.end_stop = None
            self.tilt = None
        elif not run.stopped_by_hand or (travel is not None and effective >= FULL_RUN_FRACTION * travel):
            # ran into the relay timer (or long enough): at the end stop
            self.position = 100.0 if self.direction == "up" else 0.0
            self.end_stop = "top" if self.direction == "up" else "bottom"
            if self.tilt_time:
                self.tilt = 100.0 if self.direction == "up" else 0.0
        else:
            self.tilt = self._estimate_tilt(effective)
            self.position = self._estimate(effective)
            self.end_stop = None
            if self.position == 100.0:
                self.end_stop = "top"
            elif self.position == 0.0:
                self.end_stop = "bottom"

        if self.end_stop is not None:
            self.last_end_stop = self.end_stop
        if commanded is not None:
            self._echo_until = now + ECHO_WINDOW_S
        self.direction = None
        self._started_at = None
        self._start_position = None
        self._start_tilt = None
        self._target = None
        return run

    def _scene_end_stop(
        self, start: float, start_tilt: float | None, duration: float
    ) -> EndStop | None:
        """End stop the first run of a scene went to, told by its duration."""
        candidates: list[tuple[float, EndStop]] = []
        for direction, end in (("down", "bottom"), ("up", "top")):
            height = self._height_travel(direction)  # type: ignore[arg-type]
            if height is None:
                return None
            share = start / 100 if direction == "down" else (100 - start) / 100
            expected = self._tilt_needed(direction, start_tilt) + share * height  # type: ignore[arg-type]
            candidates.append((abs(duration - expected), end))  # type: ignore[arg-type]
        candidates.sort()
        error, end = candidates[0]
        expected_other = candidates[1][0]
        limit = max(SCENE_MATCH_S, SCENE_MATCH_FRACTION * (duration or 1.0))
        if error > limit or error == expected_other:
            return None
        return end

    def _elapsed(self, now: float) -> float:
        return 0.0 if self._started_at is None else now - self._started_at

    def _height_travel(self, direction: Direction) -> float | None:
        """Seconds the height takes end to end (full travel minus the slat turn)."""
        travel = self.travel.for_direction(direction)
        if travel is None:
            return None
        return max(1.0, travel - (self.tilt_time or 0.0))

    def _tilt_needed(self, direction: Direction, start_tilt: float | None) -> float:
        """Seconds the slats turn before the height changes."""
        if self.tilt_time is None:
            return 0.0
        if start_tilt is None:
            return self.tilt_time
        target = 100.0 if direction == "up" else 0.0
        if abs(target - start_tilt) < 0.5:
            return 0.0
        return self._turn_seconds(direction, start_tilt, abs(target - start_tilt))

    def _capped_dead_time(self) -> float:
        assert self.tilt_time is not None
        return min(self.tilt_dead_time, 0.9 * self.tilt_time)

    def _dead_time(self, direction: Direction, start_tilt: float | None) -> float:
        """Dead time of a slat turn: only when opening from fully closed (or unknown)."""
        if direction != "up" or self.tilt_time is None:
            return 0.0
        if start_tilt is not None and start_tilt >= CLOSED_TILT:
            return 0.0
        return self._capped_dead_time()

    def _turn_rate_time(self, direction: Direction) -> float:
        """Seconds the slats take from 0 to 100 % once they move.

        Opening: the tilt time minus the dead time (from closed the slats open
        between the dead time and the tilt time). Closing: the tilt time.
        """
        assert self.tilt_time is not None
        if direction == "up":
            return self.tilt_time - self._capped_dead_time()
        return self.tilt_time

    def _turn_seconds(self, direction: Direction, start_tilt: float | None, share: float) -> float:
        """Motor time to turn the slats by ``share`` percent in ``direction``."""
        return self._dead_time(direction, start_tilt) + share / 100 * self._turn_rate_time(direction)

    def _estimate_tilt(self, elapsed: float) -> float | None:
        if self.tilt_time is None or self.direction is None:
            return None
        target = 100.0 if self.direction == "up" else 0.0
        start = self._start_tilt
        if start is None:
            start = 0.0 if self.direction == "up" else 100.0
        if abs(target - start) < 0.5:
            return target
        change = (
            max(0.0, elapsed - self._dead_time(self.direction, self._start_tilt))
            / self._turn_rate_time(self.direction)
            * 100
        )
        value = start + (change if self.direction == "up" else -change)
        value = min(value, target) if self.direction == "up" else max(value, target)
        return round(min(100.0, max(0.0, value)), 1)

    def _estimate(self, elapsed: float) -> float | None:
        if self.direction is None or self._start_position is None:
            return None
        travel = self.travel.for_direction(self.direction)
        height_travel = self._height_travel(self.direction)
        if travel is None or height_travel is None:
            return None
        height_elapsed = max(0.0, elapsed - self._tilt_needed(self.direction, self._start_tilt))
        change = height_elapsed / height_travel * 100
        if elapsed >= FULL_RUN_FRACTION * travel:
            change = 100.0
        value = self._start_position + (change if self.direction == "up" else -change)
        return round(min(100.0, max(0.0, value)), 1)


# ------------------------------------------------------------- travel times


@dataclass
class TravelTimeSamples:
    """Travel time measurements of one blind; a value counts when two agree."""

    up: list[float] = field(default_factory=list)
    down: list[float] = field(default_factory=list)

    def add(self, run: Run) -> bool:
        if not run.is_travel_sample or run.direction is None:
            return False
        (self.up if run.direction == "up" else self.down).append(round(run.duration, 2))
        return True

    def result(self, direction: Direction) -> float | None:
        """Agreed travel time: the largest group of at least MIN_SAMPLES values that
        lie within SAMPLE_AGREEMENT_S of each other, averaged."""
        values = sorted(self.up if direction == "up" else self.down)
        best: list[float] = []
        start = 0
        for end in range(len(values)):
            while values[end] - values[start] > SAMPLE_AGREEMENT_S:
                start += 1
            if end - start + 1 > len(best):
                best = values[start : end + 1]
        if len(best) < MIN_SAMPLES:
            return None
        return round(statistics.mean(best), 1)
