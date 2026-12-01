# Rexense integration for Home Assistant

Control compatible switches connected to a Rexense gateway over your local network. The integration uses `aiorexense` and does not require a cloud account or MQTT broker. It is a custom integration, not part of Home Assistant Core.

## Supported hardware

- Rexense RG5100 gateway running gateway software 4.0.0 or later, with local API `taxonomy_version` 3 or later.
- Paired TL0001 switches. The original Core PR tested an RG5100 on 4.0.0 and a TL0001 with firmware `20260630 17:12`. This release provides switches only; lighting, metering, sensors and discovery are not included.

## Install

After a release is available, use **Settings → Marketplace** (or HACS) to add this repository as a custom repository of type **Integration**. Install **Rexense**, restart Home Assistant, then choose **Settings → Devices & services → Add integration → Rexense**. The proposed minimum is Home Assistant 2026.11.3.

Pair the switch in the gateway before setup. Enter the gateway hostname or IP (not a URL), WebSocket port (default 8090), and an API key if required. Enable WSS when the gateway supports it; leave TLS certificate verification enabled for WSS unless your administrator has explicitly accepted the risk of disabling it.

## What to expect

State comes from the gateway, not the command reply. If state has not been reported it is unknown; while disconnected a switch is unavailable. The client reconnects without automatically replaying earlier control commands. Reload the integration after pairing additional switches. To change the address or credentials, remove and re-add the integration; removal does not unpair devices or revoke the API key.

If upgrading from an older Rexense custom build, back up first and test on a copy: older builds can use different entity IDs, configuration fields or platforms. This version does not migrate those builds.

## Development

Run on Python 3.14.2 or newer: `python -m pip install -r requirements-test.txt`, then `python -m pytest -q`. The validation workflow also checks hassfest and HACS. Before a release, verify on a clean Home Assistant instance: setup, a real off/on command, physical-switch state reports, reload and reconnect after a controlled disconnect.

Adapted from [Core PR #188562](https://github.com/home-assistant/core/pull/188562); gateway protocol library: [aiorexense](https://github.com/RexenseIoT/aiorexense). Source is distributed under Apache-2.0; Rexense branding is not granted by the code license.
