# Zeptrion Air – details

Everything the [README](../README.md) leaves out: all entities and actions, how blinds, lights, scenes, wall keys, LEDs and Smartbuttons behave, options, the Feller API coverage and the quality checks.

**Contents:** [What you get](#what-you-get) · [Blinds](#blinds) · [Lights](#lights) · [Dashboard cards](#dashboard-cards) · [Wall keys](#wall-keys-smartfront) · [Smartfront LEDs](#smartfront-leds) · [Smartbuttons](#smartbuttons) · [Names in the zApp](#names-in-the-zapp) · [Connection](#connection) · [Options](#options-per-hub) · [Feller API coverage](#feller-api-coverage) · [Tested installation](#tested-installation) · [Examples](#examples) · [Quality](#quality) · [Limitations](#limitations) · [Reference](#reference)

## What you get

| Per zApp | Entities |
|---|---|
| Blind / awning channel (cat. 5/6) | Cover with direction, position and slats; buttons *Scene S1–S4*, *Store S1–S4* and *Calibrate* (the last two under *Configuration*) |
| Switch / dimmer channel (cat. 1/3) | Light (on/off or brightness); buttons *Scene S1–S4* and *Store S1–S4* (the latter under *Configuration*) |
| Smartfront fitted | Event *Wall keys*, sensors temperature (module heat, reads above room temperature) and, if present, illuminance / humidity; light *Smartfront LED n* per key in use; button *Undo LED change* |
| Always | Button *Reconnect*; Wi-Fi signal; hidden diagnostic counters *Connections*, *Short outages*, *Long outages*; sensors name / group / icon ID per channel (disabled) |

Actions: `zeptrion_air.blind_up_step`, `blind_down_step` (same as `blind_step_up`, `blind_step_down`; optional `duration` in ms, 100–32000, otherwise the step duration option), `blind_recall_s1`, `blind_recall_s2`, `blind_recall_s3`, `blind_recall_s4`, `blind_store_scene` (`scene: 1-4`), `blind_calibrate`, `light_store_scene`, `light_recall_scene` (`scene: 1-4`), `program_smartbutton`, `write_name_to_zapp`.

## Blinds

**Direction and end stops.** The zApp only reports "motor runs" / "motor stands". The direction comes from what started the run: a Home Assistant command or a Smartfront wall key. A run nobody stopped ended at the end stop (the zApp switches the motor off there), so the blind is shown fully open or closed.

**Position.** With travel times known, the position is estimated from the motor time, shown while moving and *set position* works (`move_open_<ms>` / `move_close_<ms>`; above 32 s start + stop). A run reaching 95 % of the travel time snaps to the end. The position survives a restart. A run started by another device without known direction makes the position unknown until the next full run. Timed commands from Home Assistant (steps, slat tilt, *set position*) count with their commanded time, which the zApp runs exactly, also when start and end are reported a few tenths of a second off; a second short report of the same run right after it (seen after 400–500 ms steps) changes nothing.

**Travel times** are set in three ways:
- automatically: a full run from one end stop to the other that nobody stopped lasted the travel time (option *Take over blind travel times from the zApp*, on by default),
- with **Calibrate**: fully up (skipped if the blind is already at the top; the zApp then ignores *open*), fully down, fully up, then back to the previous position (also fully closed) and the previous slat tilt; the two full runs are stored and the result is written to the log (a notification appears only if the calibration fails). Stopping or reversing aborts without changes; so does a run that the zApp ends far earlier than the known travel time allows (the blind is then in between, its position unknown). Use it after installing or replacing a blind,
- by hand in the hub options.

Blinds of different height have different times; measure each one.

Travel and slat tilt times depend on the blind and its slats, so they are set or learned per channel; values from another installation are only a starting point.

**Type.** The option *Type* says what is mounted: a *venetian blind* (slats that tilt), a *roller shutter* (no slats) or an *awning*. It sets the device class, so the cover dialog of Home Assistant 2026.12 draws a venetian blind, a roller shutter or an awning; roller shutters and awnings get no slat buttons. *Automatic* (default) treats a channel set up as awning in the zApp as awning, a channel with a slat tilt time as venetian blind, and leaves the others as before.

**Slats.** With a slat tilt time (typically 1–2 s), the first part of a run after a change of direction turns the slats. The blind then reports a tilt position (100 = open) and supports *set tilt position*; the tilt buttons turn the slats one step (option *step duration*). Opening the slats from fully closed starts with a dead time in which nothing turns (option *slat dead time when opening*, default 350 ms): the slats then open between the dead time and the tilt time, e.g. between 0.35 s and 1.2 s. From partly open, and when turning down, there is no dead time. Measure both on one blind: step the slats up from fully closed in 100 ms steps and note when they start to move and when they are fully open.

**Who started a run.** The attribute `started_by` (while the blind moves) and `last_run.started_by` say who started it: `home_assistant` (a command or action from Home Assistant), `wall_key` (a Smartfront key of this zApp), `smartbutton` (a Smartbutton programmed from Home Assistant, see *Smartbuttons*) or `other` (keys of an older button face, other Smartbuttons, another zApp or device). The run back of a recalled scene counts for whoever recalled it. `last_run.stopped_by_hand` is true only when a person ended the run (stop, key press or key release), not when the zApp ended a timed run or a scene. Automations can thus react to runs started at the wall only.

**Scenes S1–S4.** The zApp stores a scene as the end stop the blind came from plus the net motor time from there, and replays it as "run to that end stop, then the net time back". Feller therefore says: drive the blind fully **up** first, then to the height, then store. Coming from the top the replay ends with a run down (slats closed/tilted); coming from the bottom it ends with a run up (slats open). The slat angle itself is not stored.
- *Store S1–S4* (and `blind_store_scene`) store right away, like holding the scene key; nothing moves. The zApp itself knows which end stop the blind came from. If it came from the bottom and stands in between, the log says that the replay will end with a run up (slats open). For a position at the bottom with the slats partly open, store coming from the bottom: fully down, then tilt the slats up, then store. Refused while the blind moves.
- Scenes are recalled from anywhere: the *Scene* buttons, wall keys, Smartbuttons of any zApp (they can send any command to any zApp) or other devices. The integration follows the runs without knowing who started them: from an end stop the run goes away from it; from a known position in between a run that ends at an end stop is recognised by its duration, and the run back follows. A run of unknown direction that ends elsewhere makes the position unknown until the next full run.
- Scenes cannot be read back from the zApp. A scene stored from Home Assistant is remembered (attributes `scene_s1` … `scene_s4`: position, slats, end stop) as the zApp replays it: the height as stored; the slats as stored only at an end stop (e.g. at the bottom tilted up), otherwise closed when stored coming from the top and open when stored coming from the bottom. Recalled from Home Assistant (buttons, actions), the blind shows these values once its runs have ended. The same holds for Smartbuttons programmed from Home Assistant. Recalls from wall keys or other Smartbuttons are followed by the estimate. A recall sent while the blind still moves shows no stored values: the zApp may ignore it.

**Wall keys.** Depending on the blind, a wall key starts a full run, or moves only while held (a short tap turns the slats). A run that ends within 1 s after the key is released counts as stopped by hand, not as arrived at the end stop.

## Lights

Switches use on/off, dimmers brightness. The zApp has no "set brightness" command: brightness is reached by switching on and dimming down for a time (full travel 5.5 s, measured on a 3340-2-B and a 3340-4-B with firmware 01.08.28), and the zApp reports any lit dimmer as `100`, so brightness is optimistic. `transition` is ignored. On/off changes from the wall are pushed in real time. The 5.5 s are a measured example: how far a dimmer goes down, and how long it takes, depends on the dimmer and the lamp. So the option *dim time* sets it per dimmer (1000–20000 ms): hold the key down from full brightness and stop the time until the light no longer gets darker.

**Scenes S1–S4.** A switch or dimmer channel stores its current state as a scene too: on or **off**, and for dimmers the dim level. *Store S1–S4* (and `light_store_scene`) store it on the zApp like holding the scene key; *Scene S1–S4* (and `light_recall_scene`) recall it. Scenes stored through Home Assistant are also kept by the integration (attributes `scene_s1` … `scene_s4`, brightness 0–255, 0 = off), so a recall from Home Assistant shows the stored brightness. A scene recalled elsewhere (wall key, Smartbutton, other device) or stored with the scene key is only seen as on/off; the brightness shown stays the last known one.

## Dashboard cards

Use the standard **tile card**; its features cover most of it: *Cover open/close*, *Cover position*, *Cover tilt* and *Cover tilt position* for blinds, *Light brightness* for lights. The integration adds one feature, **Zeptrion scenes S1–S4** (`custom:zeptrion-air-scenes`), with four buttons that recall the scenes of the tile's blind or light:

```yaml
type: tile
entity: cover.living_room_blind
features:
  - type: cover-open-close
  - type: cover-tilt
  - type: custom:zeptrion-air-scenes
```

The feature presses the *Scene S1*–*S4* button of the tile's blind or light; if that button is disabled, it calls `blind_recall_s1`–`s4` (blinds) or `light_recall_scene` (lights) instead. The feature is offered for Zeptrion Air blinds and lights only. The older *Zeptrion Air Blinds Card* (`custom:zeptrion-air-blinds-card`) is **deprecated**: it still works in existing dashboards but will be removed in a future version; replace it by a tile card with this feature.

**Ready-made dashboard:** the dashboard strategy *Zeptrion Air* builds a dashboard from all Zeptrion Air blinds and lights, one view per floor and one section per area, with tiles for open/close, tilt, brightness and scenes. It is generated on every load, so new zApps and area changes show up without editing. Create a new dashboard, open its raw configuration editor and enter:

```yaml
strategy:
  type: custom:zeptrion-air
  scenes: true   # scene buttons S1–S4 on every tile (default)
```

To adjust it by hand, use *Take control* in the dashboard menu; Home Assistant then saves the generated cards as a normal dashboard.

**Without custom cards:** everything is also available as standard entities, so plain tile, button or entities cards are enough:

| Function | Standard entity / action |
|---|---|
| Recall scene S1–S4 (blind or light) | button *Scene S1*–*S4* of the channel → `button.press` |
| Store scene S1–S4 | button *Store S1*–*S4* |
| Calibrate travel times | button *Calibrate* |
| One slat step up / down | `cover.open_cover_tilt` / `cover.close_cover_tilt` (tile feature *Cover tilt*) |

```yaml
type: tile
entity: button.living_room_blind_scene_s1
```

The actions `blind_recall_s1`–`s4`, `blind_up_step` / `blind_down_step` and the other `zeptrion_air` actions remain available, so existing dashboards and automations keep working unchanged.

## Wall keys (Smartfront)

One event entity per zApp with event types `key_<n>_press` / `key_<n>_release` for every key in use. Attributes: `key`, `function` (`channel`, `smartbutton`, `unknown`), `code`; channel keys also `channels` and `direction`. Smartbuttons can thus trigger automations:

```yaml
triggers:
  - trigger: event.received
    target:
      entity_id: event.zapp_12345678_wall_keys
    options:
      event_type:
        - key_5_press
```

(Before Home Assistant 2026.7: a `state` trigger on the entity with a condition on its `event_type` attribute.)

**One entity per key** (*Key 1* … *Key 8*, device class `button`) reports the standard button event types of Home Assistant: `press_start` (key down), `press_end` (key up after a short press), `long_press_start` (held for 0.5 s), `long_press_end` (released after holding), `single_press` and `multi_press` (with `press_count`) once no further press follows within 1 s. So the triggers *Button pressed* (once to four times), *Button held* and *Button hold ended* of Home Assistant 2026.12 work with every key in use. The zApp only reports the key going down and up; holding and counting are worked out by the integration, so `single_press` and `multi_press` come 1 s after the last release, while `press_end` comes at once. A key pressed or released while its report is lost (seen now and then) is counted as well as possible; a hold is never reported as press. The entity attributes say what the key does (`function`, `channels`, `direction`).

**Older button faces** without key functions (`/zapi/smartfront/id` missing) do not report key presses: on a 3340-2-B with firmware 01.08.26 the keys only show up as the channel starting and stopping (`eid1`), no key event (`eid2`). Use the state of the blind or light as trigger instead; blinds tell such runs apart by `last_run.started_by: other` (see [Blinds](#blinds)). Should a zApp without key functions report key presses after all, the event entities are created with the first one (keys by number only, `function: unknown`, attribute `keys_learnt: true`).

## Smartfront LEDs

Each key in use has an LED whose **background colour** can be set, e.g. as status display (window open = red). Per LED there is a light *Smartfront LED n* with colour and brightness sliders. The button *Undo LED change* of the zApp steps back through the last 20 LED changes (made in Home Assistant since the last restart). The zApp keeps using the LEDs for its own indications and shows the background colour otherwise. Turning an LED light off clears its background colour; the zApps come with a pink background (`#ff006d`). The LEDs are bright: 10–25 % is usually enough.

This goes beyond the Feller app: there, a front offers nine colours and four brightness levels, and only one colour for all Smartbuttons and one for all keys. The LEDs themselves show any colour, and the integration sets every LED on its own, in any colour and brightness.

## Smartbuttons

Smartbuttons can be (re)programmed from Home Assistant, like with the zeptrion app: **Tools → Actions → Zeptrion Air: Program Smartbutton** (`zeptrion_air.program_smartbutton`). Choose the zApp that has the Smartbutton, the commands (blinds or lights of **any** zApp, e.g. `recall_s1`, `open`, `close`, `stop`, `toggle`, `on`, `off`, `move_close_5000`) and/or raw HTTP requests in the Feller format, then *Perform action*. The Smartbuttons blink; press the one to program within the wait time (default 60 s). A notification appears only if programming fails; a successful programming, or no press within the wait time (nothing changes), is written to the log.

- The programmed Smartbutton works directly between the zApps, also when Home Assistant is down.
- The previous programme of that Smartbutton is replaced; it cannot be read back.
- **Home Assistant remembers the programme** (the commands chosen under *actions*, not raw requests) if the zApp reports which Smartbutton was pressed. A press of that Smartbutton is then followed like a command from Home Assistant: blinds know direction and commanded time of the run (`started_by: smartbutton`), and a scene stored from Home Assistant shows its stored values, for blinds and lights. The log names the Smartbutton ("Smartbutton 3 programmed …"). Smartbuttons programmed with the zeptrion app, or before this version, are followed by the estimate as before; program them again from Home Assistant, or enter their programme with *Remember Smartbutton*.
- **Remember Smartbutton** (`zeptrion_air.remember_smartbutton`) enters what a Smartbutton already sends, without programming it: nothing blinks and the zApp is not changed. Give the zApp, the key number (as in the wall keys event) and the commands it sends; without commands the entry is removed. Only as good as the commands entered: Home Assistant cannot read the programme back from the zApp.
- The zApp accepts one request of at most 730 bytes, header included: usually three to six commands. A longer programme is refused before anything blinks.
- For anything more complex, leave the Smartbutton as it is and use its press as trigger of an automation (see *Wall keys*): every press arrives as event.

Example, one Smartbutton for scene S1 of all blinds downstairs:

```yaml
action: zeptrion_air.program_smartbutton
data:
  device_id: <zApp device>
  actions:
    - entity_id: cover.kitchen_blind
      command: recall_s1
    - entity_id: cover.dining_blind
      command: recall_s1
    - entity_id: cover.terrace_blind
      command: recall_s1
```

## Names in the zApp

`zeptrion_air.write_name_to_zapp` writes the name shown in Home Assistant, and the area as group, into the zApp (at most 32 bytes each), so the zeptrion app shows the same names. Name and group can also be given explicitly.

## Connection

All communication with the zApps goes through diaznet's library [zeptrionair-api](https://github.com/diaznet/zeptrionair-api), bundled in `custom_components/zeptrion_air/zeptrionair_api/`; the rules below are the library's.

Requests and the WebSocket go to the zApp's last known IP address, so they need no mDNS name lookup; mDNS and DHCP announcements keep that address up to date; DHCP also recognises a zApp by its MAC address (read from `/zrap/net/mac`, never from `/zrap/net`, which can hold the Wi-Fi password), even under another host name. If the address does not answer (for example a new address from the router), the zApp's name `zapp-<serial>.local` is used, and the other way round, so a failing mDNS lookup in Home Assistant no longer cuts off the zApps. At setup the serial number is checked: if the IP address now reaches another zApp, that address is dropped and the name is used; if the name does not answer, setup is retried later. *Reconfigure* with a name drops the stored IP address. Push updates over the zApp WebSocket. After 60 s without a frame `GET /zrap/rssi` checks the zApp; reconnects back off from 1 to 60 s; after every reconnect all channels are read once. Entities turn unavailable only after 60 s without connection. Every request uses a fresh connection (the zApp drops idle ones without notice, and a command over such a connection is lost). Commands are sent once; only open, close, stop, on, off and scenes are sent a second time if the connection dropped before any answer (a repeated timed move would act twice). Reads are retried, at most two requests run per zApp. The button *Reconnect* reloads a zApp in Home Assistant (connection, channel states, entities; they are unavailable for about half a minute, blind positions are kept); the zApp itself cannot be restarted remotely, a hanging zApp needs a short power cut. *Download diagnostics* gives connection statistics with host, serial and names redacted.

## Options (per hub)

**Settings → Devices & services → Zeptrion Air → (hub) → Configure.** Changed travel times apply without a reload.

| Option | Default | |
|---|---|---|
| Blind step duration (ms) | 250 | single step of the step buttons / tilt buttons, 100–32000 |
| Take over blind travel times from the zApp | on | see *Travel times* |
| Channel n: travel time up / down (s) | 0 | 0 = unknown (no position) |
| Channel n: type | Automatic | *Venetian blind* (device class `blind`, slat actions), *Roller shutter* (device class `shutter`, no slat actions or slat position), *Awning* (device class `awning`, no slat actions), *Automatic*: awning if set up as awning in the zApp, venetian blind with a slat tilt time, otherwise shutter as before |
| Channel n: dim time (ms) | 5500 | dimmers only: time from 100 % to the minimum with the key held down |
| Channel n: slat tilt time (s) | 0 | 0 = no slats |
| Channel n: slat dead time when opening (ms) | 350 | opening from fully closed: time before the slats start to turn |

## Feller API coverage

Based on Feller's *zApp API* 10.ZEPAPI-E.1612 ([docs/api](api)).

| API | Use in Home Assistant |
|---|---|
| `/zrap/chctrl` on, off, toggle, dim, open, close, move, stop, timed commands | lights, covers, step and tilt buttons, Smartbutton commands |
| `/zrap/chctrl` `store_s1-4`, `recall_s1-4` | scene buttons and actions (blinds and lights) |
| `/zrap/chctrl` `delete_s1-4` | not offered (not needed; a scene is overwritten by storing) |
| `/zrap/chscan`, WebSocket `/zrap/ws` | states, pushed in real time; read again after every reconnect |
| `/zrap/chnotify` (long poll) | not used; the WebSocket replaces it |
| `/zrap/chdes` read / write | device names, rooms as suggested areas, `write_name_to_zapp` |
| `/zrap/id`, `/zrap/rssi` | device info, Wi-Fi sensor, liveness check |
| `/zrap/sys` reboot | not usable: firmware 01.08.28 answers 302 but does not restart (tested); button *Reconnect* reloads the zApp in Home Assistant instead; factory and network reset deliberately not offered |
| `/zrap/net`, `/zrap/netscan` | not used (network setup belongs in the zeptrion app; `/zrap/net` contains the Wi-Fi password) |
| `/zrap/loc`, `/zrap/date`, `/zrap/ntp`, `/zrap/scheduler` | not used: timers and clock of the zApp stay in the zeptrion app; use Home Assistant automations instead |
| `/zapi/smartfront/id`, `/sensors` | wall keys, Smartfront sensors |
| `/zapi/smartfront/led` (background colour) | lights *Smartfront LED n* |
| Smartbutton programming `prgm` / `prgn` / `prgs` | `program_smartbutton` |
| mDNS `zapp-*` | discovery (plus DHCP) |

## Tested installation

Developed and tested against one real installation (November 2026):

| | Count |
|---|---|
| zApp wall modules | 17 (15 × 3340-2-B, 2 × 3340-4-B), all firmware 01.08.28 |
| Remote zApps in the distribution board | 3 of the 17, without Smartfront: 2 dimmers, 1 switch |
| Blinds | 10, on 7 zApps, from different manufacturers (venetian blinds with slats); travel, tilt and dead times are set or learned per blind |
| Lights | 13 channels: 7 dimmers, 6 on/off |
| Smartfronts | 14, with 84 LEDs and wall keys on all 14 |

Not tested: awnings and firmware older than 01.08.28.

## Examples

- **Shade at the wall only:** react to `last_run.started_by: other` or `wall_key` to pause a sun automation for a while after someone moved a blind by hand.
- **Smartbutton as scene key:** program a Smartbutton with `program_smartbutton` to recall S1 on all blinds of a floor; it works between the zApps also when Home Assistant is down.
- **Status LED:** set a Smartfront LED red while a window is open (light *Smartfront LED n*, colour and brightness).
- **Wall key as trigger:** start any automation from a key press (`event.received` on *Wall keys*, see above).

## Quality

- Meets every rule of the [Home Assistant integration quality scale](https://developers.home-assistant.io/docs/core/integration-quality-scale/) up to **Platinum**: fully async, Home Assistant's web session shared, strict typing, translated entities, errors and actions, diagnostics, reconfiguration and discovery. Each rule with its status in [quality_scale.yaml](../custom_components/zeptrion_air/quality_scale.yaml) (done, or exempt with the reason).
- Self-assessed: Home Assistant awards the tiers to core integrations only. This integration stays a custom integration (HACS / Marketplace); it is not planned for Home Assistant core.
- Every change runs the full test suite (more than 97 % coverage, against a simulated zApp) on the newest Home Assistant release, strict type checking and the HACS and hassfest validation. Dependencies and actions are kept current by weekly Dependabot pull requests.

## Limitations

- Blind positions and dimmer brightness are estimates; the zApp reports neither. Scenes cannot be read back. Position estimates rely on the timing of the WebSocket messages and get less accurate on zApps with a weak Wi-Fi signal.
- LEDs, Smartbuttons, Smartfront sensors and wall-key events need a Smartfront; older button faces report no key presses (see *Wall keys*).
- The zApp cannot be restarted remotely (firmware 01.08.28 ignores the reboot command).
- Channel name / group / icon sensors are read at setup (and follow `write_name_to_zapp`).

## Reference

- zApp API by Feller: [docs/zapp-api.md](zapp-api.md) (summary, observed behaviour) and the PDF in [docs/api](api).
- Protocol notes by diaznet: [zeptrionair-api `docs/protocol.md`](https://github.com/diaznet/zeptrionair-api/blob/main/docs/protocol.md).
- The blinds card is served at `/api/zeptrion_air/zeptrion-air-blinds-card.js` and registered once as a dashboard resource.
- Versions follow `YEAR.MONTH.PATCH`, released as tags `vYYYY.M.PATCH`; changes per version in [CHANGELOG.md](../CHANGELOG.md).
- Bugs and ideas: [issue forms](https://github.com/polar-gith/ha-zeptrion-air-integration/issues/new/choose); contributing: [CONTRIBUTING.md](../CONTRIBUTING.md).
