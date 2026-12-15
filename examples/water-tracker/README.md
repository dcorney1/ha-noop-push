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

## Use

The first dial you set up shows `--` until Home Assistant sends today's number, within a few seconds.
Press to log, hold to undo. In NOOP, open Hydration to see the day's total.

The entries are sent as you log them. If the phone is off, the companion app delivers them when it comes
back, up to 24 hours later. Each entry has its own id, so a repeat never counts twice.

## Files

- [`esphome/water-dial.yaml`](esphome/water-dial.yaml): the Dial firmware, as an ESPHome package. Pins follow
  M5Stack's ESPHome guide for the Dial v1.1 (SKU K130-V11).
- [`homeassistant/noop_water.yaml`](homeassistant/noop_water.yaml): count, schedule and reminder logic.
- `../../tests/test_water_package.py`: tests for the package, run by this repo's CI.
