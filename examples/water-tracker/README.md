# Water tracker on an M5Stack Dial, logged to NOOP

A water reminder and logger on an M5Stack Dial v1.1. Every glass you log on a dial is added to NOOP's
Hydration tracker on your phone. One or more dials can share the same count.

- **The ring** fills toward your daily goal (64 oz by default). It turns amber, and the dial beeps, when
  you are at least one glass behind for the time of day (07:00 to 21:00). The beep repeats hourly while
  you stay behind.
- **Turn the knob** to choose an amount, 4 to 32 oz.
- **Press the button** to log it. **Hold it for a second** to undo the last entry.
- **Touch the screen** to wake it. It dims after 30 seconds.

How it fits together: the dials run ESPHome and show numbers Home Assistant keeps. Each entry also goes to
NOOP through the `noop_push.log_water` action. That action sends a signed message through the Home
Assistant companion app, so the dial works wherever your phone gets Home Assistant notifications.

What NOOP sees: each glass is added to the Hydration tracker's day total, exactly like tapping it in NOOP,
so it appears on the Hydration screen and the Today card. Anything you tap in NOOP itself also counts
there. The dials only show what was logged on the dials, because NOOP does not send hydration back to Home
Assistant.

## What you need

- The forked NOOP app built after the water change was merged (12.1.0.3 or later). Use NOOP's **Check for
  updates** or [the latest release](https://github.com/dcorney1/noop_fork/releases/latest).
- In NOOP: **Settings → Hydration tracking** turned on.
- The NOOP Push integration 0.2.0 or later, set up with your phone's notify service.
- The ESPHome Device Builder (Settings → Apps, or Add-ons on older versions → search "ESPHome").

## 1. Home Assistant package

1. Copy [`homeassistant/noop_water.yaml`](homeassistant/noop_water.yaml) to `/config/packages/`.
2. Make sure `configuration.yaml` loads packages:

   ```yaml
   homeassistant:
     packages: !include_dir_named packages
   ```

3. Restart Home Assistant. You get **Water today**, **Water goal**, **Water expected by now**,
   **Water behind schedule**, and the **Log water** / **Undo last water entry** scripts.

To change the reminder hours, edit the two `07:00` / `21:00` pairs in the package. To change the goal,
edit `initial: 64` there (the UI slider resets to it on restart).

## 2. Each dial

1. In the ESPHome Device Builder: **New device → Continue → name it** (for example `water-dial-kitchen`)
   → **ESP32-S3** → **Skip**. It creates a config with your Wi-Fi and keys.
2. Edit that config and add these lines at the end:

   ```yaml
   packages:
     water: github://dcorney1/ha-noop-push/examples/water-tracker/esphome/water-dial.yaml@main
   ```

3. **Install → Plug into this computer** for the first install over USB-C, then press the Dial's reset
   button. Later updates go over Wi-Fi.
4. Home Assistant discovers the dial: **Settings → Devices & services → ESPHome → Add**.
5. **Important:** on that ESPHome device, open **Configure** and turn on **Allow the device to perform
   Home Assistant actions**. Without it, pressing the button does nothing.

Repeat for the second dial with another name.

## A dial away from home (office, hotspot)

At home, Home Assistant connects to the dial. On another network it can't, so
[`esphome/water-dial-remote.yaml`](esphome/water-dial-remote.yaml) reverses it: the dial reads
`sensor.water_dial_status` over HTTPS once a minute and right after each press, and posts presses to a
webhook. Everything after that (count, reminders, NOOP) is the same. If Home Assistant can't be reached,
the ring turns grey and the dial shows **Offline**; a press then double-beeps and shows "Not sent".

You need:

1. **A way to reach Home Assistant**, either:
   - a public https address: your Home Assistant Cloud (Nabu Casa) remote URL, or Tailscale Funnel on your
     `….ts.net` address (a Tailscale-only address won't work; the dial can't run Tailscale), or
   - a WireGuard tunnel home, which keeps Home Assistant private: see
     [Over a WireGuard tunnel](#over-a-wireguard-tunnel) below.
2. **The webhook package**: copy [`homeassistant/noop_water_remote.yaml`](homeassistant/noop_water_remote.yaml)
   to `/config/packages/`, add a secret to `/config/secrets.yaml`, and restart:

   ```yaml
   water_dial_webhook: paste-a-long-random-string-here   # e.g. output of: openssl rand -hex 24
   ```

3. **A read-only-ish token**: Settings → People → **Add person** "Water dial" with **Can log in** on and
   **Administrator** off. Sign in as that user once (a private browser window), open its profile →
   **Security** → **Long-lived access tokens** → **Create token**, and copy it.
4. **The dial**: in the ESPHome Device Builder, create a new ESP32-S3 device (for example
   `water-dial-office`). In its YAML:
   - list every network it may use under `wifi:` (office Wi-Fi and your phone's hotspot):

     ```yaml
     wifi:
       networks:
         - ssid: !secret office_wifi_ssid
           password: !secret office_wifi_password
         - ssid: !secret hotspot_ssid
           password: !secret hotspot_password
     ```

   - and add at the end:

     ```yaml
     substitutions:
       ha_url: https://your-home-assistant.example     # no trailing slash
       ha_token: !secret water_dial_token
       webhook_id: !secret water_dial_webhook

     packages:
       water: github://dcorney1/ha-noop-push/examples/water-tracker/esphome/water-dial-remote.yaml@main
     ```

   Put the values in ESPHome's **Secrets** (⋮ → Secrets): the Wi-Fi names and passwords, the token, and the
   same webhook string as in Home Assistant. Install over USB.

To check it at the office: the dial shows today's total (not `--`, not **Offline**) within a minute of
joining Wi-Fi. Press the button: one beep, the ring moves within a couple of seconds, **Water today** on your
phone goes up, and so does NOOP's Hydration screen. Home Assistant isn't adding this dial as a device; that's
expected for the remote variant.

### Over a WireGuard tunnel

The dial runs WireGuard itself ([`esphome/wireguard.yaml`](esphome/wireguard.yaml)) and connects to Home
Assistant's **WireGuard** app. The app passes the dial's traffic onto your home network, so `ha_url` is Home
Assistant's home address in plain `http://`. Traffic flows one way: the app keeps the tunnel inside its own
container, so Home Assistant can't open a connection to the dial. That's why this uses the remote firmware
rather than the home one, and why firmware updates for this dial go over USB.

1. **A home address the dial can find**: your home's public IP, or better a DDNS name (the **Duck DNS** app,
   or your router's DDNS) since home IPs change.
2. **Forward UDP port 51820** on your home router to Home Assistant. Without the right key WireGuard answers
   nothing, so this exposes far less than a public login page.
3. **The WireGuard app**: Settings → Apps → install **WireGuard**, and set its configuration (YAML mode):

   ```yaml
   server:
     host: yourhome.duckdns.org
     addresses:
       - 172.27.66.1
     dns: []
   peers:
     - name: water-dial
       addresses:
         - 172.27.66.2
       allowed_ips: []
       client_allowed_ips:
         - 192.168.0.0/24        # your home network
   ```

   Start it, then read the dial's keys in the Terminal: `cat /ssl/wireguard/water-dial/client.conf`.
   `PrivateKey` under `[Interface]` is the dial's key; `PublicKey` under `[Peer]` is the app's.
4. **Home Assistant's home address**: `ha network info` in the Terminal (the `ipv4` address), e.g.
   `192.168.0.20`.
5. **The dial** as in step 4 above, with these substitutions and both packages:

   ```yaml
   substitutions:
     ha_url: http://192.168.0.20:8123
     ha_token: !secret water_dial_token
     webhook_id: !secret water_dial_webhook
     wg_address: 172.27.66.2
     wg_private_key: !secret wg_private_key
     wg_peer_endpoint: yourhome.duckdns.org
     wg_peer_public_key: !secret wg_peer_public_key
     home_subnet: 192.168.0.0/24

   packages:
     water: github://dcorney1/ha-noop-push/examples/water-tracker/esphome/water-dial-remote.yaml@main
     tunnel: github://dcorney1/ha-noop-push/examples/water-tracker/esphome/wireguard.yaml@main
   ```

To check the tunnel: the WireGuard app's log, or its **Web UI**, shows `water-dial` with a recent handshake;
the dial's own log shows `wireguard` connected and then a successful status poll.

If the office network itself uses `192.168.0.x`, the dial can't tell your home addresses from the office's.
Then change your home subnet, or use a public address instead. Some office firewalls block WireGuard; your
phone's hotspot is the fallback.

## Goal: body weight plus workouts

The daily goal is set for you: **0.5 oz per pound of body weight**, plus **12 oz for every 30 minutes of
workout** NOOP recorded today (from the NOOP integration's *Workout minutes today*). Set **Body weight** once
in Home Assistant (Settings → Devices & services → Helpers); until you do, the baseline is 64 oz. Both rates
are helpers too (*Water per pound of body weight*, *Extra water per 30 min of workout*). The goal updates as
workouts arrive and at the start of each day; the "expected by now" schedule follows it.

These are common rules of thumb, not medical advice; adjust them to suit you.

If a smart scale already reports your weight to Home Assistant, copy it into the helper with an automation:

```yaml
automation:
  - alias: Water - weight from the scale
    triggers:
      - trigger: state
        entity_id: sensor.your_scale_weight   # in lb
    conditions:
      - "{{ trigger.to_state.state | is_number }}"
    actions:
      - action: input_number.set_value
        target:
          entity_id: input_number.water_body_weight_lb
        data:
          value: "{{ trigger.to_state.state | float | round(0) }}"
```

## Use

The first dial you set up shows `--` until Home Assistant sends today's number, within a few seconds.
Turn the knob to pick an amount, press to log, hold to undo. The glass fills toward your goal, with moving water, rising bubbles and a slosh each time you log: blue when
on track, amber when behind, grey when the dial can't reach Home Assistant. The white line across it marks
where you should be by now.

Double-press for **Sound**: turn the knob (or drag the ring) to set the volume, down to Off, and press to
close. The dial keeps the setting through restarts; `volume:` in your device YAML is only the starting point. In NOOP, open Hydration to see the day's total.

The entries are sent as you log them. If the phone is off, the companion app delivers them when it comes
back, up to 24 hours later. Each entry has its own id, so a repeat never counts twice.

## Files

- [`esphome/water-dial.yaml`](esphome/water-dial.yaml): the Dial firmware, as an ESPHome package. Pins follow
  M5Stack's ESPHome guide for the Dial v1.1 (SKU K130-V11).
- [`esphome/water-dial-remote.yaml`](esphome/water-dial-remote.yaml): the same dial for networks away from home.
- [`esphome/wireguard.yaml`](esphome/wireguard.yaml): optional WireGuard tunnel for the remote dial.
- [`homeassistant/noop_water.yaml`](homeassistant/noop_water.yaml): count, schedule and reminder logic.
- [`homeassistant/noop_water_remote.yaml`](homeassistant/noop_water_remote.yaml): the webhook for remote dials.
- `../../tests/test_water_package.py`: tests for the package, run by this repo's CI.
