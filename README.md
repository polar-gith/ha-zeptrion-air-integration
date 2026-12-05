# Zeptrion Air for Home Assistant

<!-- ha-marketplace:exclude-start -->
[![Open your Home Assistant instance and open a repository inside the Home Assistant Community Store.](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=polar-gith&repository=ha-zeptrion-air-integration&category=integration)
<!-- ha-marketplace:exclude-end -->

[![Quality scale: Platinum (self-assessed)](https://img.shields.io/badge/quality%20scale-platinum%20%28self--assessed%29-E5E4E2)](docs/details.md#quality)
[![Tests](https://github.com/polar-gith/ha-zeptrion-air-integration/actions/workflows/tests.yml/badge.svg)](https://github.com/polar-gith/ha-zeptrion-air-integration/actions/workflows/tests.yml)
[![Validate](https://github.com/polar-gith/ha-zeptrion-air-integration/actions/workflows/validate.yml/badge.svg)](https://github.com/polar-gith/ha-zeptrion-air-integration/actions/workflows/validate.yml)

Control your **Feller zeptrionAIR** switches (zApps) from Home Assistant: blinds, lights, dimmers, scenes and wall keys. Everything runs locally in your home network, no cloud.

*Compatible with Feller zeptrionAIR. An independent community integration, not made or endorsed by Feller.*

## What you get

- **Blinds and awnings:** open, close, stop, position and slats, scenes S1–S4. Travel times are learned by themselves. Tested with blinds from different manufacturers.
- **Lights and dimmers:** on, off, brightness, scenes S1–S4.
- **Wall keys and Smartbuttons:** every key press can start an automation.
- **Smartfront:** temperature and light sensors, and the key LEDs in any colour, e.g. red while a window is open.
- **Ready-made dashboard** with all blinds and lights, sorted by floor and room.
- English, German, French and Italian.

## Installation

Requires Home Assistant 2026.8 or newer.

<!-- ha-marketplace:exclude-start -->
1. Click the button above, or in Home Assistant open **Settings → Marketplace** (HACS on Home Assistant 2026.10 and older) and search for *Zeptrion Air*.
2. Install it and restart Home Assistant.
<!-- ha-marketplace:exclude-end -->
3. Your zApps are found automatically. Confirm them under **Settings → Devices & services**.

**Tip:** update the zApps to the latest firmware first, in Feller's zeptrion app under **Configuration → Verify and update firmware**.

**Coming from another Zeptrion Air integration** (heldchen, alternize or a fork of it)? Remove it in HACS, install this one and restart. Your devices, entities and settings are kept.

## First steps

- **Blinds:** press the *Calibrate* button of each blind once. It runs up, down and up again and learns how long the blind takes; after that the position is shown. Times can also be set by hand under **Configure**.
- **Dashboard:** create a new dashboard, open its raw configuration editor and enter:

  ```yaml
  strategy:
    type: custom:zeptrion-air
  ```

  Or use normal tile cards; the feature *Zeptrion scenes S1–S4* adds four scene buttons to a tile.
- **Automations with wall keys:** use the trigger *Event received* on the zApp's *Wall keys* entity.

## Good to know

- The zApp does not report blind positions or dimmer brightness, so Home Assistant estimates them from the motor and dimming time.
- Key events, LEDs and sensors need a Smartfront. Older button faces only report that a light or blind changed.
- The zApp cannot be restarted from Home Assistant. A zApp that no longer answers needs a short power cut.

## Troubleshooting

- **zApp not found:** add it by hand with its IP address.
- **Entities unavailable:** check the zApp's Wi-Fi signal sensor and press *Reconnect*.
- **Blind position wrong:** press *Calibrate* once.
- **Scenes feature missing in the dashboard:** reload the browser page.
- **Report a problem:** open an [issue](https://github.com/polar-gith/ha-zeptrion-air-integration/issues/new/choose) and attach the diagnostics (**Settings → Devices & services → Zeptrion Air → ⋮ → Download diagnostics**).

## Remove

Delete every zApp under **Settings → Devices & services → Zeptrion Air**, remove the integration in the Marketplace and restart Home Assistant.

## More

- **[All details](docs/details.md):** every entity and action, how blinds, scenes, wall keys, LEDs and Smartbuttons work, options, Feller API coverage, quality and tests.
- [Changelog](CHANGELOG.md) · [Contributing](CONTRIBUTING.md)

## Credits and license

Based on [alternize/ha-zeptrion-air-integration](https://github.com/alternize/ha-zeptrion-air-integration) by [alternize](https://github.com/alternize); maintained and developed independently by [polar-gith](https://github.com/polar-gith). Connection handling, command rules, Smartfront key decoding and sensors and DHCP discovery build on the work of [Jeremy Diaz (diaznet)](https://github.com/diaznet): [zeptrionair-api](https://github.com/diaznet/zeptrionair-api), [ha-zeptrionair](https://github.com/diaznet/ha-zeptrionair) (MIT).

MIT, see [LICENSE](LICENSE). "Home Assistant" is a project of the Open Home Foundation; "Feller", "zeptrion" and "zeptrionAIR" are trademarks of Feller AG. This project is affiliated with neither.
