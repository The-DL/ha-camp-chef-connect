# Camp Chef Connect for Home Assistant

Unofficial Home Assistant integration for Camp Chef WiFi pellet grills (Woodwind,
SmokePro, Apex and other Gen 2 "Camp Chef Connect" controllers), using the same
cloud service as the Camp Chef Connect app.

This is a fork of
[AndrewReaganM/ha-camp-chef-connect](https://github.com/AndrewReaganM/ha-camp-chef-connect)
with stricter remote control checks and faster detection of a lost connection.

Not affiliated with or endorsed by Camp Chef or Vista Outdoor.

## Why cloud?

The grill's WiFi module listens on no local ports at all; it only makes an
outbound connection to Camp Chef's servers. The only local alternative is
Bluetooth (see [doggkruse/ha-campchef](https://github.com/doggkruse/ha-campchef)),
which needs a Bluetooth adapter or ESPHome proxy within range of the grill.

## What you get

| Entity | Notes |
| --- | --- |
| Climate | Chamber temperature, set point, shut down (off). |
| Chamber / set temperature | Sensors, °F (converted to your unit system). |
| Probe 1–4 | Unknown when no probe is plugged in. 2-probe models get 2. |
| Pellet level | As reported by the controller. |
| Mode | standby, run, high, feed, shutdown fan, cook program. |
| Smoke level | 1–10 while running. A sensor, plus a slider when read-only is off. |
| Fault / Last fault | Flame out, over temperature, sensor error. |
| Connected, WiFi signal, Transitioning | Diagnostics (the last two disabled by default). |

### Deliberate limits

- **Read-only by default.** The climate and smoke level controls do not exist
  until you turn off **Read-only** in the integration's options.
- **Model name.** The grill only reports a short code such as `CDLX`. Set
  **Model name** in the options to show the real name on the device page; the
  code stays next to it. It is ignored if the account has more than one grill.
- **No remote ignition.** Setting the climate to heat while the grill is off is
  refused. Light the grill at the controller; after that you can change the
  temperature and smoke level and shut it down from Home Assistant.
- Before every temperature or smoke change the grill is asked for its current
  mode. If it does not answer, or is not running, nothing is sent.
- Shutting down sends the controller into its normal shutdown cycle (fan runs
  to burn off the firepot, then standby). The action fails with an error unless
  the grill itself reports that it is off or cooling down.
- A mode this integration does not know is shown as unknown, not as off.

## Install (HACS)

1. HACS → ⋮ → Custom repositories → add this repository's URL, category **Integration**.
2. Install **Camp Chef Connect** and restart Home Assistant.
3. Settings → Devices & services → Add integration → **Camp Chef Connect**.
4. Enter the email address you use in the Camp Chef Connect app. Camp Chef
   emails you a one-time PIN; enter it to finish.

If you signed in to the app with Apple using "Hide my email", use the
`@privaterelay.appleid.com` address shown in your Apple ID settings.

## How it works

The Camp Chef cloud (`api.campchef.app`, a Lightning Server backend) relays the
grill's Bluetooth characteristics over a websocket (`ws.api.campchef.app`,
channel `/client-socket/<grillId>`). Each frame is `[characteristic, op, payload]`
base64-encoded, with the same payload encoding as the grill's BLE interface.
The integration keeps one channel open per grill, receives pushed updates, and
re-reads mode and chamber temperature every 15 seconds and the rest every 60.
A grill that stops answering becomes unavailable after 40 seconds. The session token is refreshed
automatically; if Camp Chef rejects it, Home Assistant asks you to log in again.

### When the grill is off

Most of the time the grill is switched off. The cloud keeps the channel open
anyway and announces the grill's WiFi state on it (`22 04 00` offline,
`22 04 02` online), so entities go unavailable as soon as the grill drops off
and come back, fully re-read, as soon as it reports in. Home Assistant starts
without waiting when the cloud says the grill is off, and a brief cloud
reconnect does not make entities unavailable.

### Changes from Home Assistant

Temperature, smoke and shutdown are written directly to the grill, exactly like
the app's direct path. A new temperature or smoke level is shown immediately and
reverted if the grill does not confirm it; a shutdown is shown once confirmed. The integration
never edits the cloud's stored cook goal. With debug logging on, every write
records who requested it (user or automation) and every frame sent and
received.

## Development

```bash
pip install pytest-homeassistant-custom-component pytest-timeout
python -m pytest tests
```

`tests/test_protocol.py` covers the wire format; `tests/test_integration.py`
runs the config flow and entities against a fake cloud on localhost.
