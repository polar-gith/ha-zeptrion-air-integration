<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/brand/dark_banner.png">
    <img src="docs/brand/banner.png" alt="zeptrionAir for Feller" width="480">
  </picture>
</p>

# Zeptrion Air for Home Assistant

> **Development line.** This repository is the next version of [polar-gith/ha-zeptrion-air-integration](https://github.com/polar-gith/ha-zeptrion-air-integration), built on diaznet's [zeptrionair-api](https://github.com/diaznet/zeptrionair-api) library. It is not in the Marketplace; once it has proven itself, it replaces the current version there. Same domain, entities and options, so switching back and forth keeps everything.

**Control your Feller zeptrionAIR switches from Home Assistant: blinds, lights, dimmers, scenes and wall keys. Local, real-time, no cloud.**

<!-- ha-marketplace:exclude-start -->
[![Open your Home Assistant instance and open a repository inside the Home Assistant Community Store.](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=polar-gith&repository=ha-zeptrion-air-integration&category=integration)
<!-- ha-marketplace:exclude-end -->

[![Release](https://img.shields.io/github/v/release/polar-gith/ha-zeptrion-air-integration)](https://github.com/polar-gith/ha-zeptrion-air-integration/releases/latest)
[![Quality scale: Platinum (self-assessed)](https://img.shields.io/badge/quality%20scale-platinum%20%28self--assessed%29-E5E4E2)](docs/details.md#quality)
[![Tests](https://github.com/polar-gith/ha-zeptrion-air-integration/actions/workflows/tests.yml/badge.svg)](https://github.com/polar-gith/ha-zeptrion-air-integration/actions/workflows/tests.yml)
[![Validate](https://github.com/polar-gith/ha-zeptrion-air-integration/actions/workflows/validate.yml/badge.svg)](https://github.com/polar-gith/ha-zeptrion-air-integration/actions/workflows/validate.yml)

*An independent community integration for Feller zeptrionAIR, not made or endorsed by Feller.*

---

## At a glance

| | |
|---|---|
| 🪟 **Blinds** | Up, down, stop, position and slat angle, scenes S1–S4. Learns the travel times by itself. Venetian blinds, roller shutters and awnings. |
| 💡 **Lights** | On, off and brightness for switches and dimmers, scenes S1–S4. |
| 🔘 **Wall keys** | Every key on the wall can start an automation: pressed, pressed twice, held. |
| ✨ **Smartbuttons** | Program them from Home Assistant. They keep working even when Home Assistant is down. |
| 🎨 **Key LEDs** | Any colour and brightness, for example red while a window is open. |
| 🌡️ **Sensors** | Temperature and light from the Smartfront, Wi-Fi signal of every zApp. |
| 📋 **Dashboard** | A ready-made dashboard with all blinds and lights, by floor and room. |
| 🌍 **Languages** | English, German, French and Italian. |

Everything stays in your home network. Changes at the wall show up in Home Assistant instantly.

---

## Quick start

Requires Home Assistant 2026.8 or newer (2026.12 for the new key triggers).

<!-- ha-marketplace:exclude-start -->
1. **Install:** click the button above, or open **Settings → Marketplace** in Home Assistant (HACS on 2026.10 and older), search for *Zeptrion Air* and install it.
2. **Restart** Home Assistant.
<!-- ha-marketplace:exclude-end -->
3. **Confirm your zApps:** they are found automatically. Accept them under **Settings → Devices & services**.
4. **Calibrate your blinds:** press the *Calibrate* button of each blind once. The blind runs up, down and up again and from then on shows its position.

That's it. 🎉

> **Tip:** update the zApps to the latest firmware first, in Feller's zeptrion app under **Configuration → Verify and update firmware**.

<details>
<summary><b>Coming from another Zeptrion Air integration?</b></summary>

From heldchen, alternize or a fork of it: remove it in the Marketplace (HACS), install this one and restart. Your devices, entities and settings are kept.

</details>

---

## Using it

### 🪟 Blinds

Use them like any blind in Home Assistant: open, close, stop, drag to a position, tilt the slats. Each blind also has buttons for its scenes **S1–S4**, the same scenes as on the wall.

Home Assistant shows the position as soon as the travel times are known. They are learned automatically from every full run, or right away with *Calibrate*.

<details>
<summary><b>Advanced: type, slats, travel times, scenes</b></summary>

- **Type** (venetian blind, roller shutter, awning): set it per blind under **Configure**. It decides how Home Assistant draws the blind and whether slat buttons appear. *Automatic* works for most installations.
- **Slats:** with a slat tilt time (usually 1–2 s), the blind reports a slat position and can be tilted to an exact angle. Opening from fully closed starts with a short dead time (default 350 ms).
- **Travel times** are set per blind, because every blind is different. They are learned from full runs, measured with *Calibrate* or entered by hand.
- **Scenes:** *Store S1–S4* saves the current height as a scene on the zApp. Drive the blind fully up first, then to the height, then store.
- **Who moved it:** the attribute `last_run.started_by` says whether a run came from Home Assistant, a wall key, a Smartbutton or something else. That lets automations react to manual changes only.

All details: [Blinds](docs/details.md#blinds) · [Options](docs/details.md#options-per-hub)

</details>

### 💡 Lights and dimmers

Switch on and off, set the brightness, recall scenes S1–S4. Changes at the wall appear in Home Assistant instantly.

<details>
<summary><b>Advanced: brightness, dim time, scenes</b></summary>

- The zApp has no "set brightness" command. The integration switches the light on and dims down for the right time. Brightness is therefore an estimate.
- **Dim time** (default 5.5 s) depends on the dimmer and lamp. Set it per dimmer under **Configure**: hold the key from full brightness and measure how long the light keeps getting darker.
- **Scenes** store on or off and the dim level. Scenes stored through Home Assistant also restore the brightness shown.

All details: [Lights](docs/details.md#lights)

</details>

### 🔘 Wall keys

Every key of a Smartfront has its own entity (*Key 1*, *Key 2*, …). Build automations with the standard triggers **Button pressed**, **Button held** and **Button hold ended**: one press, two presses, a long press, all on the same key.

<details>
<summary><b>Advanced: event types, the Wall keys entity, older button faces</b></summary>

- Each key entity reports `press_start`, `press_end`, `long_press_start`, `long_press_end`, `single_press` and `multi_press` (with `press_count`). A long press starts after 0.5 s; presses within 1 s are counted together.
- The entity *Wall keys* of each zApp reports `key_<n>_press` and `key_<n>_release` for all keys, for existing automations:

  ```yaml
  triggers:
    - trigger: event.received
      target:
        entity_id: event.zapp_12345678_wall_keys
      options:
        event_type:
          - key_5_press
  ```

- Older button faces without a Smartfront report no key presses. Use the state of the blind or light as trigger instead.

All details: [Wall keys](docs/details.md#wall-keys-smartfront)

</details>

### ✨ Smartbuttons

Smartbuttons send commands straight to other zApps, for example "all blinds downstairs to S1". Program them from Home Assistant: **Developer tools → Actions → Zeptrion Air: Program Smartbutton**. Choose what it should do, press *Perform action*, then press the blinking key.

They keep working even when Home Assistant is down, and Home Assistant follows what they do.

<details>
<summary><b>Advanced: remembering existing Smartbuttons, limits, example</b></summary>

- **Remember Smartbutton** enters what an existing Smartbutton already does, without reprogramming it. Home Assistant then shows the right position and direction when it is pressed.
- A Smartbutton holds about three to six commands (at most 730 bytes per programme). For more, leave it as it is and use its press as an automation trigger.
- Commands: `open`, `close`, `stop`, `recall_s1`–`recall_s4`, `on`, `off`, `toggle`, timed moves like `move_close_5000`.

  ```yaml
  action: zeptrion_air.program_smartbutton
  data:
    device_id: <zApp device>
    actions:
      - entity_id: cover.kitchen_blind
        command: recall_s1
      - entity_id: cover.dining_blind
        command: recall_s1
  ```

All details: [Smartbuttons](docs/details.md#smartbuttons)

</details>

### 🎨 Key LEDs

Each key LED is a light entity (*Smartfront LED 1*, …) with colour and brightness. Use it as a status display: red while a window is open, green when the alarm is off. 10–25 % brightness is usually enough.

<details>
<summary><b>Advanced: undo, how it differs from the Feller app</b></summary>

- *Undo LED change* steps back through the last 20 LED changes.
- The Feller app offers nine colours and one colour for all keys. Here every LED gets its own colour and brightness.
- The zApp still uses the LEDs for its own signals and shows your colour in between.

All details: [Smartfront LEDs](docs/details.md#smartfront-leds)

</details>

### 📋 Dashboard

Create a new dashboard, open its raw configuration editor and enter:

```yaml
strategy:
  type: custom:zeptrion-air
```

You get one view per floor and one section per room, with every blind and light. New zApps appear automatically.

<details>
<summary><b>Advanced: tile cards and the scenes feature</b></summary>

- Prefer your own layout? Use normal tile cards. The feature **Zeptrion scenes S1–S4** adds four scene buttons to a tile:

  ```yaml
  type: tile
  entity: cover.living_room_blind
  features:
    - type: cover-open-close
    - type: cover-tilt
    - type: custom:zeptrion-air-scenes
  ```

- To change the ready-made dashboard by hand, choose *Take control* in its menu.
- The old *Zeptrion Air Blinds Card* is deprecated. Replace it by a tile card with the scenes feature.

All details: [Dashboard cards](docs/details.md#dashboard-cards)

</details>

---

## Good to know

- **Positions are estimates.** The zApp reports neither blind position nor brightness, so Home Assistant calculates them from motor and dimming times.
- **Smartfront needed** for key events, LEDs and sensors. Older button faces only report that a light or blind changed.
- **No remote restart.** A zApp that no longer answers needs a short power cut.
- **Robust connection.** The integration reaches every zApp by its IP address and falls back to its name. It also recognises a zApp by its MAC address when its address changes.

<details>
<summary><b>Advanced: connection, options, Feller API, quality</b></summary>

- [Connection](docs/details.md#connection): IP address and name, real-time updates, reconnects, what happens when a zApp is offline.
- [Options](docs/details.md#options-per-hub): every setting per zApp and channel.
- [Feller API coverage](docs/details.md#feller-api-coverage): which parts of the zApp API are used, and why some are not.
- [Tested installation](docs/details.md#tested-installation): 17 zApps, 10 blinds, 13 lights.
- [Quality](docs/details.md#quality): all rules of the Home Assistant quality scale up to Platinum, more than 97 % test coverage.

</details>

---

## Troubleshooting

| Problem | Solution |
|---|---|
| zApp not found | Add it by hand with its IP address under **Settings → Devices & services → Add integration**. |
| Entities unavailable | Check the zApp's *Wi-Fi signal* sensor and press *Reconnect*. |
| Blind position wrong | Press *Calibrate* once. |
| Scenes feature missing in the dashboard | Reload the browser page. |
| Something else | Open an [issue](https://github.com/polar-gith/ha-zeptrion-air-integration/issues/new/choose) and attach the diagnostics: **Settings → Devices & services → Zeptrion Air → ⋮ → Download diagnostics**. |

## Remove

Delete every zApp under **Settings → Devices & services → Zeptrion Air**, remove the integration in the Marketplace and restart Home Assistant.

---

## More

📖 [All details](docs/details.md) · 📝 [Changelog](CHANGELOG.md) · 🤝 [Contributing](CONTRIBUTING.md) · 🐞 [Issues](https://github.com/polar-gith/ha-zeptrion-air-integration/issues)

<details>
<summary><b>Credits and license</b></summary>

Based on [alternize/ha-zeptrion-air-integration](https://github.com/alternize/ha-zeptrion-air-integration) by [alternize](https://github.com/alternize); maintained and developed independently by [polar-gith](https://github.com/polar-gith). Talks to the zApps through [zeptrionair-api](https://github.com/diaznet/zeptrionair-api) by [Jeremy Diaz (diaznet)](https://github.com/diaznet) (MIT), bundled in `custom_components/zeptrion_air/zeptrionair_api/`.

MIT, see [LICENSE](LICENSE). "Home Assistant" is a project of the Open Home Foundation; "Feller", "zeptrion" and "zeptrionAIR" are trademarks of Feller AG. This project is affiliated with neither.

</details>
