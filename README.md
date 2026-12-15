# NOOP Push for Home Assistant

Receives [NOOP](https://github.com/ryanbr/noop)'s self-hosted push (Android) inside Home Assistant,
and sends journal entries back to NOOP, so your journal can be read and edited in both places.

- **NOOP → Home Assistant:** recovery, strain, HRV, resting heart rate, sleep (total, deep, REM, light,
  efficiency, disturbances), blood oxygen, skin temperature deviation, respiratory rate, steps, active
  calories, latest sleep and workout, strap battery, and your journal.
- **Home Assistant → NOOP:** journal answers, through the Home Assistant companion app on the phone and a
  signed broadcast that a forked NOOP build accepts.

NOOP stays the single source of truth. Home Assistant never writes its own copy of the journal: it asks
NOOP to save an answer, and NOOP pushes its journal back, usually within a minute.

## Requirements

- NOOP for Android with self-hosted push. Receiving data works with stock NOOP. Sending journal entries
  needs the fork [dcorney1/noop_fork](https://github.com/dcorney1/noop_fork), which adds a signed journal
  broadcast (`docs/JOURNAL_INTENT.md` there).
- The Home Assistant companion app on the same phone, signed in to your Home Assistant (only for sending
  journal entries).
- Home Assistant 2025.6 or newer.

## The NOOP app

Every merge to the fork's `main` that touches the Android app builds an APK and publishes it as the
fork's latest release, numbered `<upstream version>.<build>` (for example `12.1.0.2`):

- First install: download `NOOP-android-v<version>.apk` from
  [the latest release](https://github.com/dcorney1/noop_fork/releases/latest). Back up in NOOP first
  (Backup & Sync). It installs over an existing NOOP and keeps its data.
- After that, NOOP's **Settings → About → Check for updates** (and its daily check) offers each new build.
- Upstream updates: **Sync fork** on GitHub (or `git pull upstream main` locally and push), which
  triggers a new build.

## Install

1. Settings → **Marketplace** → **Add from link** (upper right). Under **GitHub link** enter
   `dcorney1/ha-noop-push` and select **Add**. If asked for a type, choose **Integration** and select
   **Add** again. (Home Assistant 2026.11 and newer; on older versions use HACS → ⋮ → Custom
   repositories with the same URL. Or copy `custom_components/noop_push` into `/config/custom_components/`
   by hand.)
2. Open **NOOP Push** in the Marketplace, install it, and restart Home Assistant if a repair asks you to.
3. Settings → Devices & services → Add integration → **NOOP Push**.
   - **Phone notify service:** the companion app's notify action for the phone running NOOP, such as
     `notify.mobile_app_pixel_8`. Leave it empty if you only want to receive data.
   - **NOOP app package:** `com.noop.whoop.staging`, the app id of every build from the fork.
4. The next screen shows a URL and a token. In NOOP open **Settings → Advanced → Self-hosted push**, enter
   both, tap **Test connection**, enable push and tap **Export now**.

NOOP accepts plain `http://` only with a numeric private IP address, such as
`http://192.168.1.10:8123/api/noop_push`; it refuses `http://homeassistant.local`. To push from outside
your home network, use your `https://` address (Nabu Casa or a reverse proxy) and turn off **Wi-Fi only**
in NOOP. The options screen shows the URL and token again and can create a new token.

## Entities

All entities belong to one device, **NOOP**.

| Entity | Notes |
|---|---|
| `sensor.noop_recovery`, `_strain`, `_hrv`, `_resting_heart_rate`, `_sleep`, `_deep_sleep`, `_rem_sleep`, `_light_sleep`, `_sleep_efficiency`, `_sleep_disturbances`, `_blood_oxygen`, `_skin_temperature_deviation`, `_respiratory_rate`, `_steps`, `_active_calories`, `_workouts` | The most recent day that has a value. Attributes: `day`, `source`, `statistic_id`. |
| `sensor.noop_last_sleep_start`, `sensor.noop_last_sleep_end` | Timestamps of the latest sleep, with duration, efficiency, resting HR and HRV as attributes. |
| `sensor.noop_last_workout` | Start time of the latest workout; sport, duration, strain, calories and heart rate as attributes. |
| `sensor.noop_strap_battery` | Latest strap battery reading, with `charging`. |
| `switch.noop_<question>` | Today's journal answer, one per question. On = yes. Off = no or unanswered (see the `answered` attribute). |
| `sensor.noop_last_push`, `sensor.noop_journal_entries_pending` | Diagnostics. |

Switches exist for NOOP's ten starter questions plus every question that has appeared in a push. A custom
question shows up after you first answer it in NOOP.

### Which number wins

NOOP sends each data source separately. For each value the integration prefers the score NOOP computed on
the phone (sources ending in `-noop`), then the strap or WHOOP import, then Apple Health / Health Connect
imports. Sleep efficiency is shown as a percent whether NOOP stored a fraction or a percent.

### History with the right dates

A sensor's history is stamped when Home Assistant receives the value, which can be hours later. Every daily
value is therefore also written to long-term statistics under its own date: `noop_push:recovery`,
`noop_push:hrv`, `noop_push:sleep_total`, and so on (the `statistic_id` attribute on each sensor). Use
them in a **Statistics graph** card:

```yaml
type: statistics-graph
title: Recovery and HRV
period: day
stat_types: [mean]
entities:
  - noop_push:recovery
  - noop_push:hrv
```

## Journal from Home Assistant

Turn a journal switch on or off, or call the actions:

```yaml
action: noop_push.log_journal
data:
  question: "Did you use a sauna?"
  answer: true
  notes: "20 min"        # optional; leave out to keep an existing note
  day: "2026-12-15"      # optional; defaults to today
```

```yaml
action: noop_push.log_journal
data:
  question: "Caffeine (mg)"   # a numeric item you created in NOOP
  value: 150
```

```yaml
action: noop_push.clear_journal
data:
  question: "Did you use a sauna?"
```

The question must already exist in NOOP; NOOP matches it ignoring case and extra spaces, and refuses
unknown questions so a typo cannot create a new behaviour. Until NOOP pushes the answer back, the switch
shows the new state with `pending: true`. If NOOP has not confirmed it after 30 minutes, the pending
state is dropped, a warning is logged and a `noop_push_journal_unconfirmed` event fires.

Example: log the sauna automatically.

```yaml
automation:
  - alias: Journal sauna use
    triggers:
      - trigger: state
        entity_id: switch.sauna_heater
        to: "on"
        for: "00:10:00"
    actions:
      - action: noop_push.log_journal
        data:
          question: "Did you use a sauna?"
```

### Water (NOOP's Hydration tracker)

`noop_push.log_water` adds water to NOOP's Hydration tracker (turn on **Settings → Hydration tracking** in
NOOP). A negative amount removes it. Each entry has its own id, so NOOP never counts one twice.

```yaml
action: noop_push.log_water
data:
  amount: 8      # US fl oz; use unit: ml for millilitres
```

[`examples/water-tracker`](examples/water-tracker) turns an M5Stack Dial into a water reminder and logger
that uses this.

### Events

- `noop_push_data_received` with `stream` and `device_id`, after each push NOOP makes.
- `noop_push_journal_unconfirmed` with `question`, `day` and `op`.

## What is not included

- Live data. NOOP pushes after each strap sync, at app launch and (with the fork) after journal edits.
- More than 14 days of history on first sync. NOOP only sends the last 14 days of daily data; older
  history stays on the phone.
- Second-by-second heart rate, RR intervals and raw sensor streams. They are not requested, so NOOP never
  sends them.
- Scores NOOP keeps outside its daily table (sleep performance, stress, VO2max estimate, fitness age), which
  push protocol 1.0 does not carry.
- iPhone and Mac NOOP, which have no push client.

## Troubleshooting

- **NOOP shows an HTTP 401:** the token in NOOP does not match. Copy it again from the integration options.
- **Test connection fails with a cleartext error:** use a numeric IP for `http://`, or an `https://` URL.
- **Journal entries stay pending:** check that the companion app received the notification (it shows a
  toast if the command was malformed), that NOOP's self-hosted push is enabled, that the phone is on Wi-Fi
  if NOOP's *Wi-Fi only* is on, and that the question exists in NOOP.

## Updates

The Marketplace offers each new GitHub release of this repository (tagged `v<version>`, matching
`version` in `custom_components/noop_push/manifest.json`). Restart Home Assistant after updating.

## Development

```sh
pip install -r requirements_test.txt
pytest
```

`tests/fixtures` holds batches produced by NOOP's own push encoder (`PushProtocol.kt`), so the tests replay
exactly what the phone sends.
