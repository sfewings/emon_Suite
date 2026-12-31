# emon live UI: the record

The live pages of every site (`emon_live`, the `ui/` page engine, each site's
`provisioning/<site>/emon-ui/`) and the self-describing MQTT under them (`emon/...`
envelopes, `emon_feed`, `emon_decoder` and the two sinks in pyemonlib). They replaced
Node-RED's Dashboard 1 pages, which could not reflow to a phone or show that a value was
old, and the two publishers that decoded every payload twice.

**Status: complete.** Built on branch `emon_live_ui` from 19 Oct 2026, merged into
`master` on 27 Oct 2026, every phase of the plan closed on 28 Dec 2026. New work on any of
it is an ordinary short branch from `master` (DESIGN 9.1). This folder is now a record:
what was built and why, what was done when, and what is still open.

| File | What it is |
|---|---|
| this file | where everything runs, how to work on it, what to watch for, what is open |
| `DESIGN.md` | the design as built: decisions, envelope, naming, page files, derived.yml, engineering rules. Code cites it by section (`DESIGN 6.3`); keep the numbers |
| `PLAN.md` | the phases as carried out, with dates, checks and the ways back, then what was added after. Code cites its phases (`PLAN 4c`) |
| `INVENTORY.md` | the old system as found on 19 Oct 2026: what Node-RED computed, the daily emails, bugs seen |
| `proposal.html` | the illustrated proposal the design came from (revision 3); open in a browser |

The session-by-session handover kept during the build (`HANDOVER.md`) was folded into
this file and `PLAN.md` on 28 Dec 2026. Its last full version is in git at `271fe7f`:
`git show 271fe7f:docs/emon_live_ui/HANDOVER.md`.

---

## Where it runs

| Site | Pages | Address | Notes |
|---|---|---|---|
| shannstainable (Pi `raspberrypi`) | House, Energy, All feeds | https://shannstainable.fewings.org/live/ (the site root 302s there), http://192.168.1.131:5003/ | host nginx `location /live/`, prefix stripped. Node-RED (`emon-node-red` `sites/shannstainable/`) keeps the emails, WhatsApp and the `emon/derived` results of DESIGN D5; no dashboard |
| enchantee (the boat) | Weather, Navigation, Battery, Motor, All feeds | http://enchantee.local/live/ (the root 302s to the race app's GAR page) | kiosk opens `/live/?text=large#weather`; iPad mini 3 (iOS 12) is the browser floor. No Node-RED since 14 Nov 2026 |
| harvey-farm (Pi `raspberrypi-harvey`, Tailscale 100.70.138.43) | Farm, All feeds | https://raspberrypi-harvey.tail88018e.ts.net/live/ (public, Tailscale Funnel), http://100.70.138.43:5003/ on the tailnet | Funnel serves `/` to Grafana and `/live` to emon_live; Node-RED's dashboard still runs beside it (`sites/harvey-farm/`) |
| office-temperature | Offices | not deployed | folder and compose service only (PLAN 4a); that Pi no longer runs from this repo |

On every deployed site emon_live is the `emon_live` compose service in
`/share/emon_Suite/provisioning/<site>/`, image `sfewings32/emon_live:latest` (arm64,
Docker Hub), with `python/`, `ui/` and the site's `emon-ui/` bind-mounted read-only from
the production checkout. The bridges (`emon_serial_to_mqtt`, `emon_mqtt_to_influx`,
`emon_gpsd_to_mqtt`, `emon_mqtt_to_log`, `emon_tasmota_to_mqtt`) publish the envelopes;
Mosquitto keeps retained messages on disk at all three sites (autosave every 5 min).

Every site's Node-RED is the private repo `emon-node-red`, branch `main`, one folder a
site under `sites/`, picked by `NODE_RED_SITE` in the compose file (DESIGN 4.6). Its flow
context is kept in files, so a restart keeps the day's totals.

---

## Working on it

**Never in the production checkout.** On a Pi, `/share/emon_Suite` is what the
containers run. Make a worktree per task, merge `--no-ff` into `master`, pull, remove the
worktree (DESIGN 9.1). Read the root `CLAUDE.md` on container mounts first.

**What a change needs to go live:**

| Changed | To take effect |
|---|---|
| a page file, `site.json`, `derived.yml`, anything in `ui/` | nothing: read live (reload the browser) |
| Python under `python/emon_live/` or `emon_feed.py` | `docker restart emon_live` |
| `python/emon_live/requirements.txt` | rebuild the image: `python/build.sh -c emon_live` |
| anything else in pyemonlib (decoder, sinks) | rebuild the wheel, then the bridge images (DESIGN 9.3), and deploy them as below |

**Tests**, on shannstainable with the venv `/home/pi/.cache/emon_live_venv` (pytest,
flask, paho-mqtt, pyyaml):

```bash
cd python/emon_live && /home/pi/.cache/emon_live_venv/bin/python -m pytest -q tests   # 141
cd python/pyEmon && <venv with the cp313 aarch64 wheel installed>/bin/python -m pytest -q tests   # 110
```

The pyEmon suite needs a pyemonlib wheel installed for the compiled extension (DESIGN
9.5); without one the decoder regression test skips. On Windows the period and lint tests
fail on `time.tzset` and `mktime`, with or without any change: run them on a Pi.

**The page linter**, against the live broker (read only) or a pinned name list:

```bash
python ui/tools/lint_pages.py provisioning/<site>/emon-ui --broker localhost
```

Nodes that are silent show as missing. `python/emon_live/tests/data/*_feeds.txt` pin the
names for enchantee (decoded from a recording, as the boat's broker is often empty at the
dock), harvey-farm and office-temperature, and test_ui lints each site against them.

**A development instance** beside production: mount the worktree, publish nothing, use a
free port (5000, 1880, 1883, 3000, 5003, 8002, 8086, 9000 and 9443 are taken at
shannstainable):

```bash
W=/share/emon_Suite-<task>
docker run -d --name emon_live_preview --network shannstainable_default \
  -p 127.0.0.1:5009:5003 -e PUBLISH_DERIVED=0 -e TZ=Australia/Perth \
  -e MQTT_IP=mqtt -e MQTT_PORT=1883 -e INFLUX_URL=http://influxdb:8086 \
  -e SITE_DIR=/site -e UI_DIR=/ui \
  -v $W/python:/python:ro -v $W/provisioning/shannstainable/emon-ui:/site:ro -v $W/ui:/ui:ro \
  sfewings32/emon_live:latest
chromium --headless --no-sandbox --hide-scrollbars --virtual-time-budget=8000 \
  --window-size=390,1800 --screenshot=x.png http://localhost:5009/
docker rm -f emon_live_preview
```

A read-only instance takes the MQTT client id `emon-live-view-<port>`, so it cannot knock
production (`emon-live`) off the broker, which it did twice before 30 Oct 2026. Headless
Chromium's `--window-size` includes about 88 px of window: for a 740 px viewport, ask
for 828. Test anything that publishes against a throwaway broker, never the live one (DESIGN
9.2); `python/pyEmon/tests/ab/` has the replay and A/B tools.

**Deploying new bridge images**, the pattern used every time, with its way back:

```bash
for i in emon_serial_to_mqtt emon_mqtt_to_influx; do
  docker tag sfewings32/$i:latest   sfewings32/$i:pre-<change>   # the way back
  docker tag sfewings32/$i:<built>  sfewings32/$i:latest
done
cd /share/emon_Suite/provisioning/<site>
docker compose up -d --no-deps emon_serial_to_mqtt emon_mqtt_to_influx
```

Then watch for a few minutes: restarts, logs, Influx points a minute against before,
envelopes and legacy topics on the broker. Push to Docker Hub once it has run; the other
sites pull `:latest`. Way back: tag `:pre-<change>` as `:latest`, the same `up`.

---

## What to watch for

These cost time during the build. Each is still true.

- **Every Influx query is time-bounded** (`WHERE time > ...`). `ORDER BY time DESC LIMIT n`
  does not limit the scan. An unbounded query on 21 Oct 2026 froze the shannstainable Pi
  until its hardware watchdog reset it; emon_live's seeding only ever asks for the period
  since a boundary.
- **After a reset, Influx is slow to open** its shards, and emon_live is up in seconds.
  Seeding waits up to 10 min for Influx (`INFLUX_WAIT_S`) and retries what the transport
  drops. Check after any reset:
  `docker logs emon_live 2>&1 | grep -E "influx ready|not answering|seeding incomplete"`.
- **Influx field types are fixed per measurement.** A float into `leaf` (integer `value`)
  was refused on 27 Dec 2026. Run `SHOW FIELD KEYS FROM <measurement>` before adding a
  float to an existing measurement; the tests' fake Influx cannot see this.
- **The `mqtt` container owns `mosquitto-config/`** (uid 1883) at shannstainable and
  harvey. A `git pull` that changes `mosquitto.conf` stops part way ("unable to unlink").
  `sudo chown pi:pi` the folder and file, `git reset --hard <target>`; the broker takes
  them back on its next start.
- **Node-RED**: `flows.json` is compact on one line; keep it so
  (`json.dumps(o, separators=(",", ":"), ensure_ascii=False)` round-trips it). Deploy a
  change through the admin API (GET `/flows` with `Node-RED-API-Version: v2`, back it up to
  `/home/pi/.cache/nodered_backup/`, POST with `Node-RED-Deployment-Type: nodes`). A Date
  kept in context comes back as text after a restart: read it through `new Date()`.
- **No `node` on the host.** Run JS with
  `docker run --rm --network none --entrypoint node -v <dir>:/w:ro nodered/node-red:latest /w/x.js`;
  without `--entrypoint` the image starts Node-RED.
- **The shannstainable Pi hard-resets now and then** (hardware watchdog,
  `RuntimeWatchdogSec=15`), cause unknown; heavy work (big queries, headless Chromium,
  several VS Code servers) at once has preceded some. After a stall read `sar` and
  `/var/log/memtop.log`. Retained messages survive (persistence), emon_live re-seeds,
  Node-RED's context is on disk.
- `docker logs --since` has returned nothing on this Pi; use `--tail`.
- A `docker pull --platform linux/arm/v7 python:3.13` replaces the local arm64 base and
  breaks the next image build: afterwards `docker pull --platform linux/arm64 python:3.13`.

---

## Outstanding

Nothing in the plan is left undone. These are what the work left open or found on the
way, roughly in order of how much they matter.

### Security

1. **The pages are open to anyone who finds them**, and anyone can switch a site's theme
   (POST `/api/settings`). Read-only data, so far accepted.
2. Credential follow-ups found during the work are not recorded here, as this repository
   is public. The owner has them.

### Sites

3. ~~**enchantee** on the PLAN 4c images~~: done 31 Dec 2026. The four bridges run the
   28 Dec Hub images (the old ones tagged `:pre-4c`); the `emon_Suite-live` worktree was
   already gone. Docker Hub's `emon_live` (23 Oct) and `emon_event_recorder` (13 Nov) are
   older than the local builds enchantee runs, so `:latest` was put back on the local
   ones: until newer builds are pushed, pull by service there, not a bare
   `docker compose pull`. `/share/emon-node-red` is left on disk there, unused.
4. **harvey**: retire Node-RED's dashboard when the owner is ready (the Farm page
   replaces it). The weather station (`pantech` JSON topic) is not on the Farm page: emon_live
   does not yet subscribe to feeds outside `emon/` (item 7).
5. **harvey.fewings.org cannot reach harvey.** Starlink's carrier-grade NAT means no port
   forward works. Options: a redirect to the Funnel URL from fewings.org, IPv6 (untested
   inbound), Starlink's public IPv4 option, or a tunnel service. Separately, harvey's
   nginx fails to start because Funnel holds 443 on its Tailscale address: disable it or
   move it.
6. **dyndns updates are refused** (`error-auth`) at both sites since 6 Dec 2026, 04:30 to
   05:30 AWST. The fault is on the dyndns.php / DNS Made Easy side; harvey's record is
   stuck at 65.181.23.150.

### Features not built

7. **Feeds outside emon** (ecowitt, pantech) are accepted by raw topic (DESIGN 5) but not
   subscribed to (`python/emon_live/mqtt_client.py`).
8. **The linter is not run by `build.sh`** (DESIGN 9.4); it runs in test_ui and by hand.
9. **A trail starts empty** each time a page opens: there is no history endpoint
    (DESIGN 6.2).
10. **A midnight missed while Node-RED is down** leaves the next day's Node-RED totals
    spanning two days; the email warns. A catch-up on start would fix it.
11. **Deferred by design** (DESIGN 8): a generic daily email rendered by emon_live; shower
    detection, dog fed and tank days as derived.yml operators (DESIGN D5, when a second
    site needs one); server-sent events; stopping the legacy topics, once Node-RED, both
    apps and every Grafana dashboard have moved.
12. **The wider family** (DESIGN 7), separate projects: `enchantee_racing` to use feed
    names and emon_feed's functions in place of its `TOPICS` map and own copies;
    `event_recorder` to snapshot `emon/config` per recording, label plots from it, record
    derived feeds and use emon_feed for distance and energy.
13. Each inverter also reports AC output (`inverter/power/N`), unused.

### Build tree

14. **armv7**: `python/pyEmon/dist`'s armv7 and cp311 wheels predate PLAN 4c (they hold
    the shims). An armv7 image, which an office deployment would need for emon_live and
    the bridges, needs a cp313 armv7 wheel built first.
15. **`python/pyEmon/build`** is a local cp311 build from Nov 2025, before `PayloadIMU`:
    the race app's replay drops imu lines with it. Rebuild before relying on replay for
    imu.

### Sensors and data, for the owner

Found while comparing figures; none blocks anything.

16. **Inverters drop out** for 5 to 7 minutes at a time (Inverter 3 six times in a day).
    derived.yml's `integrate` does not bridge gaps over 5 min (owner's decision, 23 Oct
    2026), so those minutes are lost from solar.
17. **Corrupted serial lines** (one carrying another node's numbers, 23 Oct 2026) and
    **relayed duplicates** of packets reach MQTT and Influx. `daily_delta` is guarded
    against both; the cause is not found.
18. **Sensors not reporting** at shannstainable: the Schneider pulse meter (`pulse/0/1`,
    no longer works); the Front yard node, mains and bore water (silent since 28 Oct
    2026); the rain tank height (reads 0).
19. **Batteries**: the Main battery monitor's bank shunts are frozen (the banks use
    LiFePO monitor 5); Bank 2's cell 16 went both lowest and highest over 30 days; Bank
    3's S1 sagged to -1.355 V; the Leaf BMS sends impossible SoC (filtered).
20. **enchantee's anemometer pressure** reads about 101,820 under an hPa label in the 13
    Sep 2026 recording (pascals), where May's read 1017: the node or its config.
21. Each car's **12 V battery** reading is unchecked against a meter.
22. From INVENTORY 5, not rechecked since: the legacy `bms/` and `sevCon/` topics that
    lack the slash before the subnode (fixed in `emon/` only); event_recorder labelling
    `gps/speed` km/h where it is knots; Node-RED's `msg.paylaod` typo in the HWS heat pump
    node. And on enchantee, `event_recorder`'s `/health` answers in about 5 s, past its
    health check's timeout.

---

## Machines

- **shannstainable Pi** (`raspberrypi`, aarch64, Python 3.11): production checkout
  `/share/emon_Suite` on `master`; Node-RED's `/share/emon-node-red` (private, `main`) is
  production too. No `mosquitto_sub` on the host: use the `mqtt` container's, or paho.
  Recorded serial logs in `/share/Input/`. Its `pi` key is authorised on harvey.
- **enchantee** (aarch64, Python 3.13, 192.168.1.128 at the dock): conventions in
  `python/enchantee_racing/CLAUDE.md`. The boat's nodes are often off at the dock, so feed
  names come from decoding a recording (`python/enchantee_racing/tests/data/`) through the
  bridge image's `emon_decoder`, in `/tmp` inside `emon_serial`. To see pages with data,
  replay a recording into a throwaway broker (`python/pyEmon/tests/ab/replay_live.py`) and
  point a development emon_live at it with `--influx none`, or the default is the boat's
  production Influx.
- **harvey** (`raspberrypi-harvey`, aarch64, `ssh pi@100.70.138.43`): runs `master` from
  `provisioning/harvey-farm`. Starlink, no inbound IPv4. Its Tailscale Funnel config before
  `/live` was added is `/home/pi/.cache/tailscale_serve_before_live.json` there.
- **The Windows laptop** where the work started: repo inside OneDrive, `py -3` for Python,
  no node or headless browser. Fine for code and the tests that do not need a time zone.
