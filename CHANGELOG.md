# Changelog

All notable changes to this integration. Versions follow Home Assistant style (`YEAR.MONTH.PATCH`); every version is a [GitHub release](https://github.com/polar-gith/ha-zeptrion-air-integration/releases) and installable through HACS.

## 2026.12.5 – unreleased

- The integration talks to the zApps through diaznet's library [zeptrionair-api](https://github.com/diaznet/zeptrionair-api) (0.2.1 plus the changes proposed to it: fallback addresses, a fresh connection per request, the safe resend of repeatable commands, the resync after a change, the tolerant liveness check, `ChannelUpdate.pushed`). It is bundled in `zeptrionair_api/` so that it cannot clash with another installed version; once the changes are released, it becomes a normal requirement.
- Requests, the event stream and all reads (identification, channels, values, MAC, Wi-Fi signal, Smartfront, sensors, LEDs) and all commands run on the library; entities, options and behaviour are unchanged. `xmltodict` is no longer needed. Key functions (`btfu`) are decoded by the library. Smartbutton programming runs on the library too: it finds the programming path (`/zapi/smartbt`, or `/zapi/smartfront` as named in Feller's document), merges and compacts the programme and checks its size against the zApp's 730-byte limit before anything blinks.
- Event stream: after a command and while idle, all channels are read again; a WebSocket that has gone silent is reconnected.
- Diagnostics: the counters `liveness_checks` and `resyncs` are gone (the library keeps them internal).
- Credits: the integration now uses diaznet's library instead of following his code.
- Lights no longer read their state 0.3 s after a command (this could make a light flicker in Home Assistant); the library's check after every command takes care of a missed update.

## 2026.12.4 – 2026-12-07

- Notifications only for real errors: a finished blind calibration, a scene hint and the Smartbutton prompt are written to the log instead; a failed calibration or Smartbutton programming still shows a notification.
- Spelling: zeptrionAIR everywhere, including the integration's name in Home Assistant and the Marketplace.
- New logo and icon: the house with the light bulb, with "zeptrionAIR – for Feller" in a plain typeface instead of the Feller signature. The radio-wave logo is kept in `docs/brand/waves/`, the original logo in `docs/brand/previous/`.
- README: the overview at the top is a list.
- README: small logo next to the title; independence note "An independent community integration for Feller zeptrionAIR, not made or endorsed by Feller."; the tested installation is described without counts.

## 2026.12.3 – 2026-12-05

- Wall keys: presses up to 1 s apart now count as a double press (was 0.4 s). The zApp swallows a second press that follows too quickly, so the presses it reports of a double press lie up to about 0.9 s apart.
- Program Smartbutton: no notification stays behind when the Smartbutton was programmed and remembered; a notification remains only when something went wrong or no Smartbutton was pressed.
- Debug log of every key frame from the zApp, to trace key presses that do not arrive.

## 2026.12.2 – 2026-12-05

- Wall keys: one event entity per key (*Key 1* … *Key 8*, device class `button`) with the standard button event types of Home Assistant (`press_start`, `press_end`, `long_press_start`, `long_press_end`, `single_press`, `multi_press` with `press_count`). The triggers *Button pressed* (also double to quadruple press), *Button held* and *Button hold ended* of Home Assistant 2026.12 now work with the wall keys and Smartbuttons. The entity *Wall keys* stays as it is.
- New action *Remember Smartbutton* (`remember_smartbutton`): enters what a Smartbutton already sends (e.g. programmed with the zeptrion app) without programming it; nothing blinks. Its presses are then followed like those of a Smartbutton programmed from Home Assistant.
- Dimmers: new option *dim time* per dimmer (default 5500 ms, 1000–20000): how long the dimmer takes from 100 % to its minimum, used to set a brightness. Dimmers differ, so the fixed 5.5 s did not fit every one.
- Blinds: new option *Type* per channel: *Venetian blind* (slats that tilt; device class `blind`, drawn as a venetian blind in the new cover dialog of Home Assistant 2026.12), *Roller shutter* (no slats: no slat actions, no slat position; device class `shutter`) or *Automatic* (default): venetian blind if a slat tilt time is set, otherwise as before. **Note:** blinds with a slat tilt time change from device class `shutter` to `blind`; automations, templates or dashboards that filter on the device class (e.g. shutter triggers) need `blind` now.
- Awnings: channels set up as awning in the zApp get the device class `awning` (drawn as an awning in Home Assistant 2026.12) and no slat actions; *Awning* is also a choice of the option *Type*.
- The MAC address of each zApp is stored with its device, and DHCP finds a known zApp by it even under another host name, so its IP address stays up to date.
- Old blinds card: venetian blinds show a blinds icon; roller shutters show no slat buttons.
- A zApp that cannot be reached is logged once at info level instead of as error (Home Assistant 2026.12 and newer).
- No more deprecation warning about `DeviceEntry.config_entries` on Home Assistant 2026.12 (Smartbutton actions).
- The Marketplace page leaves out the install badge and install steps (Home Assistant 2026.12 and newer).
- Code clean-up: unused constants, parameters and fields removed; log messages formatted lazily; a zApp whose Wi-Fi signal cannot be read at setup (HTTP 500 on firmware from 2018) no longer logs a warning.
- Blinds: `last_run.stopped_by_hand` is only true when a person ended the run; timed runs and scenes ended by the zApp showed true.

## 2026.12.1 – 2026-12-05

- Connection: requests and the event stream go to the zApp's last known IP address (kept up to date by mDNS and DHCP) and fall back to its `.local` name, and the other way round. A failing mDNS lookup in Home Assistant (seen 05.12.2026: "MDNS lookup failed", commands from HA lost while the wall keys worked) no longer cuts off the zApps. Diagnostics show which address is in use.
- Connection: if the router gave the stored IP address to another zApp, setup notices the wrong serial number, drops that address (also for Smartbutton requests to this zApp) and uses the name; if the name does not answer either, setup is retried later instead of steering the other zApp. *Reconfigure* with a name drops the old IP address (discovery fills in the new one).
- Smartbuttons programmed from Home Assistant are remembered. Their press is followed like a command from Home Assistant: blinds know the direction and commanded time (`started_by: smartbutton`), and recalled scenes stored from Home Assistant show their stored values, for blinds and lights. The notification names the programmed Smartbutton.
- Blinds: the run back of a recalled scene counts as started by whoever recalled it (it showed `other`).
- Blinds: a scene recalled while the motor still runs no longer shows the stored values when that run stops; the zApp may ignore such a recall, and the blind showed the scene although it stood elsewhere.

## 2026.11.31 – 2026-11-29

- Examples in the documentation and the setup and action texts use neutral names.
- Blinds: slats estimated a few percent open after closing count as closed, so the dead time applies when opening them again (identical steps showed 16 % or 60 % before).
- Blinds: scenes stored from Home Assistant are remembered as the zApp replays them (height; slats as stored at an end stop, otherwise closed coming from the top and open coming from the bottom). Recalled from Home Assistant, the blind shows these values when its runs have ended, also when the zApp first runs back to its reference end stop. Attributes `scene_s1` … `scene_s4`.
- Blinds: steps, slat tilt and *set position* always count with their commanded time; the reported start and end vary by a few tenths of a second over Wi-Fi, which made identical steps show different slat angles.
- Commands no longer get lost after a pause: every request uses a fresh connection (the zApp drops idle connections without notice). Open, close, stop, on, off and scenes are sent once more if the connection dropped before any answer; timed moves never.
## 2026.11.30 – 2026-11-29

- Blinds: new option *slat dead time when opening* per channel (default 350 ms). Opening the slats from fully closed, nothing turns during that time; the slats then open between the dead time and the slat tilt time. From partly open and when turning down there is no dead time. Small tilt angles (S1–S4 near the bottom) were estimated too large before.
- Blinds: *Store S1–S4* and `blind_store_scene` store right away, like holding the scene key; the blind no longer runs to the top and back first. That run made all blinds go up when several scenes were stored at once, and lost the slat tilt on the way back. Coming from the bottom and standing in between, a notification says that the replay ends with a run up.
- Blinds: calibration aborts when the zApp ends a run far earlier than the known travel time allows, instead of taking that point as the end stop.
- Blinds: steps, slat tilt and *set position* count with their commanded time, also when the zApp reports the end of the run later; pure slat turns at an end stop no longer creep the position (0 → 2–4 %) and keep the end stop.
- Blinds: a second, short report of a timed run right after it ends (seen after 400–500 ms steps) no longer makes position and slat tilt unknown.
- README: shorter and simpler for everyday users; all details moved to [docs/details.md](docs/details.md). Marked as an independent community integration compatible with Feller zeptrionAIR.
- Fix: after calibrating, a blind that was fully closed stayed at the top; it now runs down again. The slats also get their previous tilt back, and the run back is shown in the `calibration` attribute. If only the way back fails, the measured travel times are kept and the notification says so.
- README: dim, travel and slat tilt times depend on the installation; Smartfront LEDs can be set individually in any colour and brightness, unlike in the Feller app.
- Lights and blinds stay in sync when a Smartbutton switches several channels of one zApp at once: the zApp does not always report every channel (seen repeatedly on a 3340-4-B with three switched channels, where only one of three channels was reported; 3340-2-B devices switched by the same key reported both channels). After every reported change, all channel states of that zApp are now read again 1.5 s later and corrected where needed. Diagnostics show the number of resyncs and corrections.

## 2026.11.29 – 2026-11-23

- Wall key events of older button faces (keys 9–16) are translated as well (German, French, Italian, English); keys 1–8 already were.
- Scenes feature and blinds card press the standard *Scene S1*–*S4* button of the device; only if that button is disabled do they call `blind_recall_sN` / `light_recall_scene`. Dashboards and automations need no changes; all actions stay.
- Dimmers: full dim travel is now 5.5 s instead of 3.4 s (measured by hand on a 3340-2-B and a 3340-4-B, firmware 01.08.28). Low brightness values were too bright before, because dimming stopped too early.
- README: *Without custom cards* – scenes, storing, calibrating and slat steps with standard entities.

## 2026.11.28 – 2026-11-22

- Step actions also under the names of the HomersDroid fork: `blind_step_up` / `blind_step_down` (same as `blind_up_step` / `blind_down_step`).
- All four step actions take an optional `duration` in milliseconds (100–32000); without it the step duration option applies.
- README: switching from alternize/ha-zeptrion-air-integration and its forks.

## 2026.11.27 – 2026-11-22

- Actions are translated (German, French, Italian) and have icons.
- Blinds and lights take their name from their channel device (Home Assistant naming rule). Names you set yourself are kept; otherwise a blind or light now shows the name of its device where the two differed.
- Scene, store and calibrate buttons, channel sensors and the Wi-Fi signal sensor are translated; their icons come from `icons.json`.
- Error messages are translated (German, French, Italian, English).
- *zeptrionAIR Blinds Card*: cleaner, more compact layout with the blind's name, state and position; the running direction is highlighted; button tooltips in the user's language.
- Setup dialogs explain their fields; the discovery dialog labels the step duration.
- Fix: adding an already configured zApp by hand ended with "unknown error" instead of "already configured".
- Generated dashboard in the user's language (German, French, Italian, English).
- *zeptrionAIR Blinds Card* deprecated in favour of the tile card feature *Zeptrion scenes S1–S4*.
- README: examples, troubleshooting, removal; hint to update the zApp firmware with Feller's zeptrion app.
- Quality scale: every rule up to Platinum met (self-assessed, `quality_scale.yaml`); README section *Quality*.
- Tests: switching from heldchen/ha-zeptrion-air (entity IDs, devices, actions kept), config flow, card resource, diagnostics; coverage above 97 % and strict type check in CI, now against the newest Home Assistant release (Python 3.14); weekly Dependabot updates for the test requirements and GitHub Actions.
- Internal: parallel updates declared for every platform; type fixes; unreachable checks and an unused dim command removed.

## 2026.11.26 – 2026-11-22

- This changelog.
- Issue forms for bug reports (zApp model, firmware, Smartfront, diagnostics, debug log) and feature requests.
- Automated tests for the dashboard parts (scenes feature, dashboard strategy, blinds card) in CI.
- Contribution guidelines updated: checks to run.

## 2026.11.25 – 2026-11-22

- Blinds report who started a run: attribute `started_by` (while moving) and `last_run.started_by` = `home_assistant`, `wall_key` (Smartfront key) or `other` (keys of an older button face, a Smartbutton, another zApp).
- README: older button faces report no key presses, only the channel starting and stopping (seen on a 3340-2-B with firmware 01.08.26).

## 2026.11.24 – 2026-11-22

- Dashboard strategy `custom:zeptrion-air`: all blinds and lights, one view per floor, one section per area, tiles with open/close, tilt, brightness and scenes.

## 2026.11.23 – 2026-11-22

- Tile card feature *Zeptrion scenes S1–S4* (`custom:zeptrion-air-scenes`) for blinds and lights.
- README: section *Dashboard cards*.

## 2026.11.22 – 2026-11-22

- Wall keys of button faces without `/zapi/smartfront/id`: event entity created with the first reported key press.
- Blinds card: scene buttons call `blind_recall_s1`–`s4` on the cover (before: guessed button entity IDs, which failed for renamed entities).
- Manifest: categories and connectivity for the Marketplace.

## 2026.11.21 – 2026-11-22

- Actions `blind_up_step` / `blind_down_step` (one step, option *step duration*), compatible with heldchen/ha-zeptrion-air automations.
- README: switching from heldchen/ha-zeptrion-air.

## 2026.11.20 – 2026-11-20

- Fixes from the HACS review: blinds card served as a static file, card values escaped, LICENSE lists Jeremy Diaz.

## 2026.11.19 – 2026-11-19

- HACS validation without exceptions; README lists the tested installation. Repository detached from the fork network.

## 2026.11.18 – 2026-11-14

- README and API notes after review; hardware version in the device info.

## 2026.11.17 – 2026-11-14

- No more Wi-Fi repair notices; button *Reconnect* instead of *Restart* (the zApp ignores the reboot command).
- Smartfront LEDs shown by default, light sliders only; *Undo LED change*.

## 2026.11.16 – 2026-11-14

- Smartfront LEDs as lights, Smartbutton programming, names written to the zApp.

## 2026.11.15 – 2026-11-14

- zApp rooms suggested as areas, reconfigure flow, discovery via `_http._tcp`, French and Italian, CI checks.

## 2026.11.14 – 2026-11-13

- Scenes S1–S4 for switches and dimmers.
- Blinds follow scenes and runs started by any zApp or device; calibration run replaces the learning mode.

## 2026.11.13 – 2026-11-13

- Calibration starts at the top when the zApp ignores *open* there.

## 2026.11.12 – 2026-11-13

- Store blind scenes S1–S4; calibration run. zApp API documentation (with permission of Feller AG).

## 2026.11.11 – 2026-11-12

- Hidden diagnostic sensors for connections and outages per zApp.

## 2026.11.10 – 2026-11-12

- Blind actions registered at platform setup, so renamed blinds keep them.

## 2026.11.9 – 2026-11-11

- A scene started at an end stop moves away from it.

## 2026.11.8 – 2026-11-11

- Tilt buttons turn the slats one step.

## 2026.11.7 – 2026-11-11

- Slat position derived from a known end stop.

## 2026.11.6 – 2026-11-11

- Travel times taken over from full runs the zApp ends by itself; slat tilt time per blind (tilt position and buttons); light polling option removed (all channels re-read after every reconnect).

## 2026.11.4 – 2026-11-11

- Blinds: direction from commands and wall keys, estimated position from travel times, set position, restored after restart.

## 2026.11.3 – 2026-11-11

- Connection: WebSocket with liveness check and backoff, states re-read after reconnect, entities unavailable only after 60 s.
- Commands sent exactly once, reads retried, at most two requests per zApp.
- Smartfront: wall key events, temperature/illuminance/humidity; DHCP discovery; diagnostics; tests against a simulated zApp.

## 2026.11.2 – 2026-11-10

- High-resolution brand images.

## 2026.11.1 – 2026-11-10

- Single-channel zApps keep their channel sub-device; deprecated `CONNECTION_CLASS` removed; own Feller icon and logo.

## 2026.11.0 – 2026-11-10

- Home Assistant style versioning. No functional changes.

## 2025.6.7 – 2026-11-10

- Dashboard card resource registered only once (duplicates removed on start).

## 2025.6.6 – 2026-11-03

- Options dialog fixed on current Home Assistant releases.

## 2025.6.5 – 2026-11-03

- Light polling as an option per hub (off by default); English and German translations.

## 2025.6.4 – 2026-11-03

- Lights polled every 60 s.

## 2025.6.3 – 2026-11-02

- Devices linked to their hub with `via_device_id`; requires Home Assistant 2026.8.

## 2025.6.2 – 2026-11-02

- Light platform for switches and dimmers; Lovelace card resource registered with the correct type.

Earlier versions: see [alternize/ha-zeptrion-air-integration](https://github.com/alternize/ha-zeptrion-air-integration), based on [heldchen/ha-zeptrion-air](https://github.com/heldchen/ha-zeptrion-air).
