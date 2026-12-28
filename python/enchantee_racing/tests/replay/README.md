# Replaying a recorded race

Replay is the primary test strategy for this project (CLAUDE.md). Line-crossing code is
exactly the kind that looks obviously correct and is not, and a recorded race is the only
honest way to find out. This directory has what is needed to put a recording on a broker
and drive the app with it.

## The loop

```
docker compose -f tests/replay/docker-compose.yml up -d          # broker on 1883
python app.py --broker localhost                                 # app on 5002
python tests/replay/replay.py tests/data/20260913_Frostbite_1.TXT --speed 4
```

Then open <http://localhost:5002/hud>, or `/gar`. At 4x the race takes about 40 minutes.

**Keep the speed at 4x or below if the race engine is part of what you are watching.** The
engine's guards run on the app's wall clock, the 10 s hold after each advance among them,
and a replay compresses the race but not the hold. On this course Smith and Lucky Bay are
rounded 45 s apart, so above 4.5x the hold swallows Lucky Bay and the race needs a manual
Next; at 10x that is exactly what happened. For the instruments alone, 60x is fine: the
wind swings and the motor panels come and go in under three minutes.

You also have to start the race: the recording carries the boat, not the race state.
Choose Frostbite course 1 on the race screen before 13:30 on the log's clock and press
Start at 13:30, which is the gun Enchantee sailed (the 13:50 start is the other divisions').

Stop the broker with `docker compose -f tests/replay/docker-compose.yml down`.

## On a laptop with nothing but Python: play_local.py

The loop above needs a broker, and on Windows also Docker Desktop, a local amd64 image and
the C++ build tools for pyemonlib. To look at the screens against a recording, none of that
is needed:

```
pip install flask
python tests/replay/play_local.py tests/data/20260913_Frostbite_1.TXT --speed 4
```

Then open <http://localhost:5002/map>, or `/`, `/gar`, `/hud`. `--start 13:40` skips
ahead on the log's clock, `--host 0.0.0.0` lets a phone or tablet on the same wifi open it
at the laptop's address, and Ctrl+C stops it. On Windows, `py` may be the Python command.

It runs the app in its own process and feeds the store through
`mqtt_client.handle_message`, parsing the log in Python in EmonShared's field order, so
`crosscheck.py --url http://127.0.0.1:5002/api/state` agrees with it field for field. What it
skips is what replay.py is for: the C++ parse, pyemonlib's decoder and the broker. The same 4x
limit applies if the race engine is being watched.

## On the boat's Pi, beside the provisioned stack

The loop above cannot be run as it stands on `enchantee`: the provisioned stack already
holds 1883 and 5002. Both ports move, and the app comes up in a container alongside the
broker rather than from a shell, so the whole rig is one command.

```
REPLAY_MQTT_PORT=1884 REPLAY_APP_PORT=5003 \
  docker compose -f tests/replay/docker-compose.yml --profile app up -d

../venv/bin/python tests/replay/replay.py tests/data/20260913_Frostbite_1.TXT \
  -p 1884 --speed 4
```

Then open <http://enchantee.local:5003/> from a phone or a tablet, which is the point of
running it this way: the deployed copy on <http://enchantee.local/race/> keeps serving the
real broker throughout and is not disturbed.

Bring it down with the profile named, or the app is left running:

```
docker compose -f tests/replay/docker-compose.yml --profile app down
```

`down` without `--profile app` removes the broker and leaves `racing_replay` up, holding
port 5003. That is how compose profiles work rather than a bug, and it is the one thing
about this worth remembering.

### The three things that catch people out

- **`../venv/bin/python`, not `python3`.** On the Pi neither interpreter has both
  dependencies: the system `python3` has Flask but no paho, and `python/venv` has paho but
  no Flask. `replay.py` and `crosscheck.py` need paho, so they need the venv; the tests
  need Flask, so they run under `python3` (HANDOVER.md).
- **`-p 1884` on the replay.** The compose file wires the app to the broker for you, but
  `replay.py` is not in the compose file and still has to be told. Without it the replay
  publishes into the provisioned broker on 1883, which is not harmless: see the comment at
  the top of `docker-compose.yml` for the four things in that stack which react to it.
- **`--url` on the crosscheck.** It defaults to 5002, which is the deployed app, so
  without it you are checking the wrong instance and comparing a replay against live data.

```
../venv/bin/python tests/replay/replay.py tests/data/20260913_Frostbite_1.TXT \
  -p 1884 -x 120 --stop 13:22
../venv/bin/python tests/replay/crosscheck.py tests/data/20260913_Frostbite_1.TXT \
  --at 13:22 --url http://127.0.0.1:5003/api/state
```

That pair takes about 10 s of wall clock and prints `0 of 9 fields disagree`.

### Editing while it runs

The container bind-mounts this checkout over its `/app`, so the image only supplies Python
and its packages and every line being run is the one in the working tree. `static/` edits
are live on the next reload. `templates/` and `config/` are cached by Flask, so those need:

```
docker restart racing_replay
```

That one has cost an hour more than once: a template edit that appears to have done
nothing, on the screen you are staring at.

### Why the app is behind a profile

Without `--profile app` the compose file is exactly the broker it always was, because most
of the time the app is wanted from a shell with `python app.py`, where Ctrl+C and up-arrow
is the fastest edit-and-rerun loop there is. The profile is for when the app is not the
thing being edited: checking a recording, driving a phone at it, or running beside the
provisioned stack as above.

## Useful arguments

| Argument | Effect |
|---|---|
| `--summary` | describe the recording and exit, no broker needed |
| `--speed 60` | 60x, so a minute of race per second |
| `--start 13:25 --stop 13:40` | replay a window, on the log's own clock |
| `--types all` | publish every record type, not just the four the app uses |
| `--progress-seconds 10` | how often to print a position line |

## What is in the Frostbite recording

`tests/data/20260913_Frostbite_1.TXT`, 13 September 2026, 13:04 to 15:53, 51,181 records:
Frostbite course 1, from the 13:30 start. It is the boat's daily log for that day with the
3,005 NUL bytes the logger left at its end removed, and nothing else changed. It is the
first race recorded after the compass was calibrated in the `emon_MiniC5A_anemometer`
sketch, which is why it replaced the August recording as the default: before that the
heading was out by up to 30 degrees depending on where the boat pointed, and GAR's leeway,
the TWD corner and the mark diamond all inherit the heading.

| Record | Rate | Becomes |
|---|---|---|
| `gps/0` | 0.95 Hz | SOG, COG and `gps/position/0` |
| `imu/0` | 0.81 Hz | heading |
| `mwv/0,1,2` | ~0.75 Hz each | apparent bow relative, apparent compass, true |
| `svc/0` | 0.72 Hz | the SevCon panels |
| `bms`, `pth`, `temp1` | low | nothing this app subscribes to, skipped by default |

The SevCon turns from 13:15 to 13:20, motoring out to the start, and from 15:21 to 15:25,
motoring home. It also reads over the 5 rpm deadband for four seconds at 13:54:58,
mid-race, so the motor panels flick on for about fourteen seconds there with the hold.
Probably the prop turning under sail; it is in the data, so it is on the screen.

The engine sails this race with no hand on it: nine automatic roundings and one finish, at
15:13:17 (`tests/test_race.py`). It did not, before two changes it led to (DESIGN 11.2,
11.3): Armstrong was rounded on the correct side 65 m off, outside the old 40 m arming
radius, and a tight rounding of Smith clipped the end of the Smith / Lucky Bay line and was
logged as a breach.

## What is in the Opening Day recording

`tests/data/20261101_OpeningDay_1.TXT`, 1 November 2026, 13:30 to 17:31, 95,060 records:
Opening Day Regatta course 1, from the mooring and back, with the 14:35:04 gun. The boat's
daily log with the 3,001 NUL bytes the logger left at its end removed, and nothing else
changed. The engine sailed this race live with no hand on it, eight automatic roundings
and the finish at 17:11:29, and the offline replay in `tests/test_race.py` reproduces that
to the second. It is also the race event_recorder's race recording was tested against
(event_recorder FR-32): replayed at 1x through the provisioned broker, with the race
selected at 14:25:16 and the 10-minute hooter nudged so the gun falls at 14:35:04.

The recordings from before 13 September 2026 (17 May Frostbite 1, 16 August Frostbite 3)
were removed on 17 Nov 2026: they predate the compass calibration and carry older offsets
and conventions in some of their logged data, so they no longer stand for the boat.

## Checking the replay actually landed

```
python tests/replay/replay.py tests/data/20260913_Frostbite_1.TXT -x 120 --stop 13:22
python tests/replay/crosscheck.py tests/data/20260913_Frostbite_1.TXT --at 13:22
```

`crosscheck.py` finds the last record of each kind before the cutoff and asserts the app
is carrying exactly those numbers, the TWA and AWA derivations and the position fix
included. It covers the log file, the C++ `EmonSerial` parse, pyemonlib's topic
mapping, mosquitto, the subscription, `store.derive` and the served JSON in one command.

It defaults to `/api/state`, which carries position; `--url .../hud/data` checks the HUD
payload alone, which by design does not. Both are served, and `/hud/data` deliberately
keeps the exact shape the Node-RED flow served so the two can be compared field by field.

## Why not emonCSVToMQTT.py

`python/emonCSVToMQTT.py` does this job for the whole emon suite and works. `replay.py`
publishes through the same `MqttSink.publish_line`, so the topics and payloads are
identical, and differs in three ways that matter for a race:

- **Timing is scheduled against the first record** rather than slept per line.
  Per-line sleeps accumulate the scheduler's error, and across 55,000 records that drift
  is larger than the intervals being reproduced.
- **It prints a progress line every few seconds** instead of one line per record. 55,000
  lines of log drowns the thing being tested.
- **It drains before exiting.** Everything is published at QoS 0, so a process that
  returns straight after its last publish takes the tail with it. This cost an
  afternoon's confusion once: every field on the HUD was close but wrong, which looks
  like a broken calculation and is really data from ten seconds earlier.

Use `emonCSVToMQTT.py` for anything else; use this for a race.

## The pyemonlib build

`replay.py` imports `pyemonlib` from source and its `emonSuite` C++ extension from
`python/pyEmon/build/lib.*-cpython-XY/`, where whoever last built it left it. It is not
installed into this venv. If replay reports it cannot find one for your Python version:

```
cd python/pyEmon && pip install -e .
```

Taking the Python from source and only the compiled part from the build tree is
deliberate: putting the whole build tree on the path would silently use a stale
`sink_mqtt.py` or `emon_decoder.py` the day someone edits one without rebuilding.

## emon_config

The replay uses the boat's own config, `provisioning/enchantee/emon_config/`, and has no
copy of its own. The app picks readings out of the envelopes by the names that config
gives (`Enchantee-GPS / speed`, `IMU Sensor / heading`, `SevCon / rpm`, the full list is
`FEEDS` in `mqtt_client.py`), so the replay has to publish under exactly those names.

`-s` takes the directory, and `EmonSettings` loads the newest `YYYYMMDD-HHMM.yml` in force
by the wall clock, as the boat does. Handed a file instead, it still scans that file's
directory, so `-s some/dir/emon_config.yml` does not mean what it looks like.

There used to be a minimal `emon_config.yml` here, from before the app read envelopes,
when names only mattered for `rssi/<node>`. After the 3 Nov 2026 switch its names no
longer matched and a replay published every reading under names the app drops. If a
replay leaves the screens frozen on old values while the broker is clearly busy, a name
mismatch is the first thing to check:

```
python -c "import json,urllib.request as u; print(json.load(u.urlopen('http://127.0.0.1:5002/api/state'))['fields']['hdg'])"
```

An `age` that keeps growing during a replay means nothing is landing.
