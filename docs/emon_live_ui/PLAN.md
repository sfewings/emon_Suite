# emon live UI: the plan, as carried out

The phased plan for branch `emon_live_ui`, kept as the record of what was done, when, on
which machine, how it was checked and what the way back was. Phase and task labels are
unchanged from the plan, because code and compose files cite them (`PLAN 2e`, `PLAN 4c`).
Design and rationale are in `DESIGN.md`; what is still open is in `README.md`.

The plan was written for intermittent work over months on more than one machine: every
task sized for one session, every phase ending deployable with a way back, no phase
depending on a later one. It started on the Windows laptop and finished on the
shannstainable Pi.

**Dates:** branch 19 Oct 2026; phase 1 deployed 21 Oct (shannstainable) and 25 Oct
(enchantee); merged to `master` 27 Oct (the owner brought it forward from the end of
phase 2); phase 2 finished 30 Oct; phase 3 deployed 27 Oct and closed 28 Dec; phase 4 done
28 Dec 2026.

The "way back" image tags named below were removed on 28 Dec 2026 once each change had run
for a day; the way back from any of these changes is now a rebuild from an earlier commit.

---

## Phase 0. Branch and handover (19 Oct 2026, laptop)

Branch `emon_live_ui` from `master` at `5fc8975`; this folder (DESIGN, PLAN, HANDOVER,
INVENTORY, the proposal); a pointer in the root `CLAUDE.md`. Decisions D1 to D6 confirmed
by the owner (DESIGN 2).

---

## Phase 1. Self-describing MQTT and emon_feed

Goal: the bridge publishes the envelope and `emon/config` beside every legacy topic, and
`emon_feed` exists with tests. No consumer changes; legacy topics byte-identical.

### 1a. emon_feed core (19 Oct 2026, laptop)
`pyemonlib/emon_feed.py`, standard library only (DESIGN D4): `Reading`, `envelope()`,
`parse()` accepting envelopes and bare numbers, `Catalogue` built from the names the
envelopes carry (DESIGN 5). Tests that need only pytest, including one that importing it
pulls in none of `emonSuite`, `paho`, `influxdb_client`, `yaml`.

### 1b. Ported calculations (19 Oct 2026, laptop)
From the race app, with their tests: `norm180`, TWA, the AWA fallback, leeway and heel.
From event_recorder: distance between fixes and trapezoidal W to Wh. A `Store` with
`{v, t}` and age, generalised from the race app's. Neither app was changed (DESIGN 7).

### 1c. Decoder (19 Oct 2026, laptop; real house lines added on the Pi)
`pyemonlib/emon_decoder.py`: `decode(line, settings) -> [Emission]` for all 18 payload
types, each carrying the canonical Reading and the legacy MQTT and Influx forms as thunks
(DESIGN 4.1). The two old publishers differed in layout, scaling, order and failure point
far more than expected, which is why. `tests/test_decoder_regression.py` holds the new
code to verbatim copies of the old modules (`tests/legacy/`, never edited) over
`tests/data/emonlog_sample.txt`: synthetic house lines, real boat lines from the Frostbite
recordings, 138 real lines from `/share/Input/20261018.TXT`, rejected lines. At phase 1:
20,674 MQTT publishes and 9,318 Influx points identical across 12 configs.

### 1d. Sinks and shims (19 Oct 2026, laptop)
`sink_mqtt.py` (legacy topics, minus channels named Unused by the owner's decision, plus
retained envelopes on `emon/<node>/<sub>/<field>[/<idx>]` and retained `emon/config` on
load, reload and reconnect) and `sink_influx.py`. `emon_mqtt.py` and `emon_influx.py`
became shims over them, same class names and signatures (DESIGN D4).

### 1e. Deploy (Pi, then boat)
- No consumer subscribes to `#` (checked 19 Oct): the bridges take `EmonLog/#`, the apps
  and Node-RED named topics, so retained envelopes flood nothing.
- **A/B on a throwaway broker** (DESIGN 9.2, `python/pyEmon/tests/ab/`), production image
  against new, the same replay of the fixture plus two hours of the house and Frostbite 1:
  legacy MQTT identical in order (133,415 messages) except the Unused channels; Influx
  line protocol byte-identical (129,821 and 41,133 lines).
- Wheels rebuilt as cp313 for arm64 and armv7 (armv7 had named a cp311 wheel and been
  broken since Feb 2026), then the bridge images.
- **shannstainable, 21 Oct 2026 14:11**: images retagged locally (old ones `:pre-live-ui`),
  bridges recreated. About 200 envelope topics retained; the legacy topics that stopped
  were the 21 transmitting Unused channels; Influx points a minute unchanged. Found:
  `emonSerialToMQTT` crashed on a partial first line, a garbled RSSI line and an empty
  subnode (old behaviour too, hidden by `restart: always`); fixed.
- **enchantee, 25 Oct 2026 20:59**: images built on shannstainable, A/B'd against the
  boat's config (51,504 messages identical in order), pushed by the owner; the three
  bridges and the broker recreated with persistence. The boat's nodes were off at the
  dock, so the checks (race app HUD, a recording, Grafana) waited for the water: confirmed
  by the owner 28 Dec 2026.

Owner, 21 Oct: phase 1 was not merged on its own; the merge waited for phase 2.

---

## Phase 2. emon_live and emon-ui at shannstainable

Goal: a phone-friendly replacement for Node-RED's Instant Data page, run beside it.

### 2a. emon_live skeleton (21 Oct 2026, Pi)
`python/emon_live/`: Flask, an MQTT client into `emon_feed.Store`, `/api/state`,
`/api/feeds`, `/api/config`, serving `ui/` and the site folder, relative URLs only (DESIGN
4.4). Tests on a capture of the 218 retained `emon/#` messages, no broker. Against the
live broker: 217 feeds by name, no duplicates, 2.4 KB gzipped.

### 2b. derived.yml (code 21 Oct, compared 23 Oct 2026, Pi)
Operators in emon_feed and `derived.py`, seeding from Influx in `influx.py` (DESIGN 6.3),
`provisioning/shannstainable/emon-ui/derived.yml` with 62 feeds (INVENTORY 2's rows
marked `derived.yml`). **The owner's decisions, 21 Oct:** the export estimate carried over
as Node-RED computed it (changed 30 Oct, 2h); month and year rain from Influx, not
Node-RED's text files; battery mid-point maxima in emon_live (`daily_max`). After the
findings: solar integrates all three inverters (the Schneider pulse meter no longer works);
foregone unrounded; battery in and out the right way round (Node-RED had them swapped,
DESIGN 6.3); integrate keeps not bridging gaps over 5 min (owner, 23 Oct).

**Compared** with `tools/compare_nodered.py`: 22 Oct replayed against Node-RED's midnight
email, and 23 Oct to 09:46 against its live context. Every counter, maximum and mean
exact (within 2 Wh); export within 0.1 %; inverter PV within 0.4 % except over gaps longer
than 5 min. Solar, foregone and "out to 9am" differed as decided. Node-RED then kept its
context in memory, so every restart zeroed its day; emon_live resumed.

On 21 Oct an unbounded Influx query in this session froze the Pi until its watchdog reset
it. Every query has been bounded since (README, What to watch for).

### 2c. UI engine (21 Oct 2026, Pi)
`ui/`: engine, tile parts, age states (DESIGN D6), theme as server state, domain colours
(DESIGN 4.5), iOS 12 rules from the start and pinned in test_ui. Tile types became parts
of one tile (DESIGN 6.2). `ui/tools/lint_pages.py` (DESIGN 9.4). `site.json` and
`pages/house.json` from the proposal mockup. The owner checked it on a phone, 23 Oct.

### 2d. Node-RED publishes its single-site results (23 Oct 2026, Pi)
One function, inject and mqtt out in Node-RED's Instant data tab: showers today and their
minutes, dog last fed, tank days remaining and average use, as retained envelopes on
`emon/derived/...` every minute (DESIGN D5). Tested under Node against a fake flow
context, deployed through the admin API (deployment type `nodes`), pushed. Food remaining
and showers remaining are in derived.yml.

### 2e. Deploy (23 Oct 2026, Pi; Dashboard 1 off 28 Dec)
- Mosquitto persistence at shannstainable (`f1cf77e`), saved every 5 min.
- The `emon_live` compose service and image (`python/emon_live/Dockerfile`,
  `build.sh -c emon_live`). Two faults in its first minutes: PyYAML missing from
  requirements; `consumed/today` at 58.6 million from a backward reading taken for a
  counter restart, which led to `daily_delta`'s guards (DESIGN 6.3). Then all 20 daily
  counters equalled Influx's last minus first.
- Public at https://shannstainable.fewings.org/live/ (host nginx `location /live/`,
  prefix stripped, `/live` 301 to `/live/`); the repo's `LinuxInstall/` copy of the nginx
  file brought up to the installed one first.
- Ran beside Instant Data until the owner was satisfied. **28 Dec 2026**: Node-RED's seven
  Dashboard 1 tabs disabled; the same day the site root became a 302 to `/live/`.

### 2f. The Energy page and its Sankey (written 29 Oct 2026 on the laptop, checked on the Pi)
`sankey:` in derived.yml, `/api/energy`, `energy.py`, `ui/tiles/sankey.js`, the Energy
page (DESIGN 6.5); `ui/tools/sankey_preview.html` draws it from a fixture. Checked on the
Pi: every period with no failed flow (a month in 2.9 s, memory flat); today's flows equal
the House page's totals (counters exact, solar +0.3 %, export -0.4 %). Fixed: the month's
export was 0 (15 min buckets against a 5 min gap rule). Today's tile shows kWh (new
`scale` on values). **Owner, 29 Oct:** the Sankey stays on the Energy page only; 7 and 30
days stay rolling windows, not calendar weeks and months.

### 2g. Battery banks on the Energy page (29 Oct 2026, Pi)
`banks:` in derived.yml, `banks.py`, `/api/banks`, `ui/tiles/banks.js` (DESIGN 6.6),
checked against the real Influx in a development instance. Found: the Sankey's cache never
answered 7 or 30 days (fixed in both); the Leaf BMS's impossible SoC and a 107 V cell
reading, filtered by `range`; the Main battery monitor's own shunts dead, so the banks use
LiFePO monitor 5. Owner approved; merged `ab3f560`.

### 2h. Supply to demand on the Sankey (30 Oct 2026, Pi)
The owner described the two circuits and chose export option 2 (DESIGN 6.7): `split:`,
`supply.py`, `/api/energy?view=split`, a switch on the tile, a new export estimate (14.9
kWh against Node-RED's 18.1 on 30 Oct) and `derived/office/nightLoad`. Unmatched under
0.1 %. The banks card's Leaf power sign fixed. Found: a development instance shared
production's MQTT client id and knocked it off the broker every 1 to 2 s; read-only
instances now take `emon-live-view-<port>`. Owner approved; merged `d8e4406`.

Same evening, the owner's House page changes (`65ce59a`): numbers in lines set as
readings, the cars' HOME / AWAY as big pills, the race app's font, a Water card.

---

## Phase 3. enchantee

Goal: the boat's Node-RED pages replaced, on the iPad mini 3 and the Waveshare kiosk.

- **Parts** `dial`, `compass`, `cell-bar`, `grafana` (25 Oct 2026, DESIGN 6.2), from the
  Node-RED dashboard's widgets and ranges. The battery voltage dial runs 40 to 60 V, amber
  under 50, red under 48: Node-RED's gauge had the colours the wrong way up for a 16S
  LiFePO4 pack. Owner checked the parts on the iPad, 27 Oct.
- **Pages**, after the owner saw them on the kiosk (27 Oct): Weather, Navigation, Battery,
  Motor, All feeds, Weather the default; no Dials page and no HUD or Race links; large tabs,
  `?text=large` on the kiosk, the race app's font, black nights, reading colours (DESIGN
  6.2). Each fits the kiosk's viewport.
- **derived.yml** with `twa`, `awa`, `leeway`, `heel`, battery and motor energy (DESIGN
  6.3), its Influx series checked on the boat. On a test bench (a throwaway broker and a
  recording replayed through the new bridge image, `replay_live.py`), TWA and leeway
  equalled a hand calculation.
- **Deployed 27 Oct 2026, 21:24** with the owner: emon_live, nginx `/` to it, the kiosk
  launcher (backups in `/home/pi/.cache/` on the boat). The same night, three replays of
  Frostbite 1 on the production broker at the owner's request, cleaned out of Influx, the
  raw log and event_recorder afterwards with `/home/pi/.cache/replay_tonight/cleanup.py`
  (bounded by each replay's start and finish). Merged to `master` 23:43.
- **13 Nov**: the boat's Node-RED log backup to the HOMEMONITOR stick replaced by a host
  systemd timer (`enchantee-log-backup`, provisioning/enchantee README section 11).
  **14 Nov**: Node-RED removed from the boat, its nginx `/nodered/` block with it.
  **16 Nov**: emon_live moved to `/live/`; the root redirects to the race app's GAR page.
- **Closed 28 Dec 2026**: the owner had checked the pages on the iPad and the kiosk and
  sailed a day on them.

---

## Phase 4. Consolidation (28 Dec 2026, shannstainable Pi)

### 4a. office-temperature and harvey-farm
- **office-temperature**: `site.json` and one Offices page, no derived.yml, no code, the
  proof that a new site needs none. Names pinned in
  `python/emon_live/tests/data/office_temperature_feeds.txt` and linted in test_ui; seen
  headless on a throwaway broker. A compose service with `INFLUX_URL=none`. Not deployed
  (that Pi no longer runs from this repo; it would need armv7 images).
- **harvey-farm**: the Farm page and a derived.yml of 19 feeds ported from harvey's
  Node-RED (tank limits 460 to 2340 mm green, 100 to 2050 mm top; produced is the power
  board alone). Checked first from shannstainable with a read-only emon_live seeded from
  harvey's Influx: today's figures equal to harvey's Node-RED. Deployed over SSH: harvey
  was 401 commits behind on June images. The pull stopped on the 1883-owned
  `mosquitto.conf` (README, What to watch for). Bridges with `EMON_SKIP_UNUSED=0`
  (harvey's Node-RED reads channels named Unused), persistence, emon_live; legacy topics
  and Influx unchanged. Public through Tailscale Funnel at `/live` the same day;
  `ui/index.html` adds the trailing slash Funnel does not.

### 4b. Node-RED consolidated
emon_Suite is public and the flows hold email addresses and credentials, so they stayed in
the private `emon-node-red` instead of moving to `provisioning/<site>/node-red/` (owner;
DESIGN 4.6). It is one branch, `main`, with `sites/<site>/` as each site's userDir and a
shared `settings.js` and `entrypoint.sh`. shannstainable's 133 dashboard nodes and five
packages removed; harvey keeps its dashboard. Tested in a networkless throwaway container,
then deployed at both sites (backups
`/home/pi/.cache/nodered_backup/emon-node-red_before_4b_20261228_1449.tgz`, and `_1452` on
harvey). The old branches are tags `archive/nodeRed`, `archive/harvey-farm`,
`archive/Enchantee`, `archive/emon_live_ui`.

### 4c. The shims removed
`emon_mqtt.py` and `emon_influx.py` deleted; what they added to decode and sink moved into
the sinks (`MqttSink.publish_line`, `start`, `on_connect`; `InfluxSink.write_line`,
`sink_influx.connect`); log-file parsing into `emonLogToInflux.py`. The runners, the race
app's `replay.py` and the A/B tools use the sinks. Tests: pyEmon 110, race app 470,
emon_live 141. The images A/B'd against the running ones: 267,081 MQTT messages identical
in order; Influx line protocol byte-identical for shannstainable, harvey-farm and enchantee;
log import byte-identical. Deployed at shannstainable and harvey and pushed; enchantee
takes them at its next pull.

---

## After the plan

Changes made on `master` since, each its own short branch.

- **3 Nov 2026, IMU axes named** in emon_config (`axis0` to `axis2`, DESIGN 5).
- **5 Nov 2026, seeding waits for Influx.** After a watchdog reset the daily totals were
  zero and rain month and year stayed wrong, because Influx was still opening its shards
  when emon_live seeded. `Influx.wait_ready`, a retry on transport failures and a
  `seeding incomplete` summary line (README, What to watch for).
- **21 Nov 2026, the Appliances tile** at shannstainable: a `table` part (DESIGN 6.2), car,
  hot water, dishwasher and washing machine with their pills (`1d4e8c8`).
- **27 Dec 2026, `leaf3`**: each car's 12 V battery on its card. A new field in
  `PayloadLeaf`, receiver and car nodes reflashed (12.80 V and 13.70 V). Both the serial
  and the Influx bridges decode raw lines, so both needed the new image. The reading goes
  to the float `voltage` measurement, as `leaf`'s `value` is an integer and Influx refused
  the float. Pushed to Docker Hub 28 Dec.
- **28 Dec 2026, Node-RED's daily totals survive a restart**: `localfilesystem` context in
  the shared `settings.js` (emon-node-red `0265b42`), Date values read through
  `new Date()`, and the email's restart warning now fires on a missed midnight. Checked by
  restarting each Node-RED: 104 keys at shannstainable and 21 at harvey, none lost.
  emon_live already re-seeded: a restart brought back all 56 derived values.
- **28 Dec 2026, shorter times**: `format: "time"` reads "18:54" today and "Yest 18:54",
  the day small before the time, so the Dog food tile's Hazel fed fits half a phone.
