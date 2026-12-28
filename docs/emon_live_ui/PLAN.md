# emon live UI redesign: plan

The phased task list for branch `emon_live_ui`. Design and rationale are in `DESIGN.md`;
cite it by section. Progress is recorded by ticking boxes here **and** adding a line to
the session log in `HANDOVER.md`, in the same commit.

Work is expected to be intermittent, over several sessions and months, on more than one
machine. So:

- Every task is sized to finish in one session and leave the branch working.
- Every phase ends with something deployable and a way back.
- Nothing in a phase depends on a later phase. Phases 1 to 3 can each be merged to
  `master` on their own.
- Where a task needs a particular machine, it says so.

Machine key: **any** (Windows laptop or Pi), **Pi** (shannstainable Pi, worktree per
DESIGN 9.1), **boat** (enchantee Pi or the boat's iPad).

---

## Phase 0. Branch and handover (done 19 Oct 2026, Windows laptop)

- [x] Branch `emon_live_ui` from `master` in emon_Suite.
- [x] `docs/emon_live_ui/`: DESIGN, PLAN, HANDOVER, INVENTORY, proposal.html.
- [x] Pointer in the root `CLAUDE.md`.
- [x] Push the branch to origin so the Pi can fetch it.

---

## Phase 1. Self-describing MQTT and emon_feed

Goal: the bridge publishes the envelope and `emon/config` alongside every legacy topic,
and `emon_feed` exists with tests. **No consumer changes.** Legacy topics are
byte-identical.

### 1a. emon_feed core (done 19 Oct 2026, laptop)
- [x] `pyemonlib/emon_feed.py`, standard library only (DESIGN D4): `Reading`,
      `envelope(reading) -> str`, `parse(topic, payload) -> Reading | None` accepting
      envelopes and bare numbers, `Catalogue` (built from the names in the envelopes
      themselves, DESIGN 5).
- [x] `tests/test_emon_feed.py`, runnable with only pytest. Include a test that importing
      `emon_feed` imports none of `emonSuite`, `paho`, `influxdb_client`, `yaml`.

### 1b. Ported calculations (done 19 Oct 2026, laptop)
- [x] Copy `norm180` (`python/enchantee_racing/engine/nav.py`) and the TWA, AWA
      fallback, leeway and heel derivations (`store.py`: `derive`, `derive_leeway`,
      `derive_heel`) into `emon_feed`, **with their tests**. Do not change the race app;
      it keeps its own copies until it migrates (DESIGN 7).
- [x] Distance between fixes (`event_recorder/live_summary.py` `_metres`, and the
      Haversine sum in `data_processor.py`) and trapezoidal W to Wh integration
      (`data_processor.py` `_calculate_energy_statistics`). Same rule.
- [x] `Store` with `{v, t}` and age, generalised from the race app's `store.py`.

### 1c. Decoder (done 19 Oct 2026, laptop, using the cp314 Windows wheel)
- [x] `pyemonlib/emon_decoder.py`: `decode(line, settings) -> list[Emission]` for all 18
      payload types, each Emission carrying the canonical Reading plus the legacy MQTT
      and Influx forms as thunks (DESIGN 4.1, as built).
- [x] Regression harness `tests/test_decoder_regression.py`: for each
      `provisioning/<site>/emon_config`, run recorded `EmonLog` lines through the old
      `emon_mqtt` and `emon_influx` (with mocked clients capturing every publish and
      Point) and through decoder plus new sinks, and assert identical legacy publishes
      and identical Points. Fixture `tests/data/emonlog_sample.txt` (452 lines, made by
      `make_emonlog_sample.py`): synthetic house lines for every subnode with RSSI and
      relay variants, real boat lines from the Frostbite recordings, rejected lines.
- [x] **Add a real shannstainable log to the fixture** (done 19 Oct 2026, Pi): 138 lines
      from `/share/Input/20261018.TXT`, six per node type and subnode. Regenerate only on
      the shannstainable Pi; the command is in the script's docstring.

### 1d. Sinks and shims (done 19 Oct 2026, laptop)
- [x] `sink_mqtt.py`: legacy topics unchanged except channels named Unused (owner's
      decision, DESIGN 4.2), plus retained envelope on `emon/<node>/<sub>/<field>[/<idx>]`,
      plus retained `emon/config` on load, on every settings reload and on reconnect.
- [x] `sink_influx.py`: generic Point from a Reading, tags as today.
- [x] `emon_mqtt.py` and `emon_influx.py` reduced to shims over decoder and sinks, same
      class names and constructor signatures (DESIGN D4). Regression test passes.

### 1e. Deploy (Pi, then boat)
- [x] Check no consumer subscribes to `#` and would be flooded by retained envelopes.
      Checked 19 Oct 2026: emonMQTTToLog and emonMQTTToInflux take `EmonLog/#`;
      event_recorder and the race app subscribe to named topics; Node-RED's
      subscriptions on `nodeRed` and `Enchantee` are all specific. Recheck harvey-farm's.
- [x] Test against a dev mosquitto on 1884 with a replayed log (DESIGN 9.2). Done 19 Oct
      2026 on the Pi with `python/pyEmon/tests/ab/` (production image vs new image, same
      replay, same broker, capture compared in order). Result in HANDOVER's session log.
- [x] Rebuild the wheel for arm64 and armv7 (DESIGN 9.3), then the
      serial_to_mqtt, mqtt_to_influx and gpsd images. Wheels cp313 for both, committed;
      images built on the Pi as `:live-test`, **not pushed** to Docker Hub.
      mqtt_to_log only imports pyemonlib, so it was not rebuilt.
- [x] Deploy at shannstainable. Watch Node-RED Instant Data and Grafana for a day.
      Deployed 21 Oct 2026 14:11 (local images, see HANDOVER).
- [x] Deploy at enchantee: steps in HANDOVER, "Deploying phase 1 at enchantee". Images
      rebuilt from the branch on 25 Oct with the serial fix and checked against enchantee's
      config (boat A/B); pushed to Docker Hub by the owner. Deployed at enchantee 25 Oct
      2026 20:59 (HANDOVER log). Owner confirmed 28 Dec 2026, with the boat's nodes
      reporting: the race app HUD, an event_recorder recording, Grafana.

Done when: both sites publish `emon/#` and `emon/config` and nothing downstream noticed.
Way back: redeploy the previous image tags (`:pre-live-ui` at shannstainable).
**Owner, 21 Oct 2026:** phase 1 is not merged on its own. The branch merges to `master`
at the end of phase 2 at the earliest, and the enchantee deploy waits until then; push
the rebuilt images (with the `emonSerialToMQTT` fix) to Docker Hub at that point.

---

## Phase 2. emon_live and emon-ui at shannstainable

Goal: a phone-friendly replacement for Instant Data, running beside it.

### 2a. emon_live skeleton (done 21 Oct 2026, Pi)
- [x] `python/emon_live/`: Flask app, MQTT client into `emon_feed.Store`, `/api/state`
      (DESIGN 4.4), serving `ui/` and the site folder. Relative URLs only.
- [x] Tests using a fake clock and injected messages, no broker. Input is a capture of
      every retained `emon/#` message at shannstainable (`tests/data/`).

### 2b. derived.yml (done 23 Oct 2026, Pi)
- [x] Operators `daily_delta`, `integrate`, `sum`, `expr` (DESIGN 6.3) in `emon_feed`,
      wired up in emon_live, publishing `emon/derived/...` (with `--publish`). Also
      `daily_max`, `daily_min`, `mean`, `window_delta`; see DESIGN 6.3 as built.
- [x] Influx seeding on start (Pi to test): a bounded replay of each input, and a
      `first()` baseline for month and year.
- [x] `provisioning/shannstainable/emon-ui/derived.yml`, covering INVENTORY 2 rows marked
      `derived.yml`: 62 feeds.
- [x] Compare each against the Node-RED figure for a full day. 22 Oct 2026 against
      Node-RED's midnight email, and 23 Oct to 09:46 against its live context
      (`tools/compare_nodered.py`): every counter, maximum and mean exact; export within
      0.1 %; inverter PV within 0.4 % except where gaps over 5 min were not bridged
      (HANDOVER). Solar, foregone and battery "out to 9am" differ as decided.

### 2c. UI engine (done 21 Oct 2026, Pi; owner to check on a real phone)
- [x] `ui/`: engine, `value`, `gauge`, `trail`, `led` tiles, age states (DESIGN D6),
      theme as server state, domain colours (DESIGN 4.5). iOS 12 rules from the start.
      Tile types became parts of one tile (DESIGN 6.2 as built). Checked in headless
      Chromium at 1280 and 390 px, day and night; not yet on a phone or the iPad.
- [x] `ui/tools/lint_pages.py` (DESIGN 9.4, as built): clean for shannstainable.
- [x] `provisioning/shannstainable/emon-ui/site.json` and `pages/house.json`, laid out as
      the proposal mockup. Showers, dog fed and tank days remaining wait for 2d.

### 2d. Node-RED publishes its single-site results (done 23 Oct 2026, Pi)
- [x] In `emon-node-red`, branch `emon_live_ui` (worktree `/share/emon-node-red-live`),
      started from a snapshot of the live flows, which were newer than `nodeRed`. One
      function, "Publish emon_live results", with an inject and an mqtt out, on Instant
      data: showers today and their minutes, dog last fed, tank days remaining and
      average use, as retained envelopes on `emon/derived/...` (DESIGN D5). Tested under
      Node against a fake flow context; every envelope parses as its derived feed. Food
      remaining and showers remaining need no Node-RED: `dog/food/kg` and
      `hws/showerMinutes` are in derived.yml.
- [x] Deployed into the running Node-RED (admin API, deployment type `nodes`; owner, 23
      Oct). Four feeds publish every minute; `dog/lastFed` appears at the next feed, as
      Node-RED's context was emptied by that evening's reboot.
- [x] Pushed `emon_live_ui` in emon-node-red (owner, 23 Oct).

### 2e. Deploy (Pi) (running since 23 Oct 2026; beside Instant Data until at least 6 Nov)
- [x] Mosquitto persistence at shannstainable (owner, 23 Oct; on master, `f1cf77e`), so a
      restart or reset keeps the retained envelopes. Saved every 5 min.
- [x] `emon_live` service in `provisioning/shannstainable/docker-compose.yml`, code
      bind-mounted, site folder read-only. Image `sfewings32/emon_live:latest`
      (`python/emon_live/Dockerfile`, `build.sh -c emon_live`), built on the Pi, not
      pushed. Until the merge it runs from the worktree (HANDOVER, Machines).
- [x] Run beside Instant Data. Owner, 30 Oct 2026: leave Node-RED's dashboard running for
      at least another week, so not before 6 Nov. Then disable the Dashboard 1 tabs.
      **Done 28 Dec 2026** (owner): all seven `ui_tab` nodes disabled and hidden through
      the admin API, emon-node-red `nodeRed` `247a61b`; the flows' logic still runs.

### 2f. The Energy page and its Sankey (done 29 Oct 2026; written on the laptop, checked on the Pi)
- [x] `sankey:` block in derived.yml, `/api/energy?period=...` and `energy.py` (DESIGN
      6.5): the flows as site configuration, three window methods over bounded Influx
      queries, a cache so a roomful of screens is one set of queries, `other` as the
      remainder so the diagram balances.
- [x] `ui/tiles/sankey.js` and its CSS: sources, the house, loads, with tabs for now,
      today, yesterday, 7 days and 30 days. `ui/tools/sankey_preview.html` shows it on a
      fixture with nothing running.
- [x] `provisioning/shannstainable/emon-ui/pages/energy.json` and the site.json tab;
      `tests/test_energy.py`; the linter knows the block's feeds.
- [x] **Check on the Pi** (done 29 Oct 2026, shannstainable): tests (80) and linter clean;
      every period answers with no failed flow (month in 2.9 s, memory flat); today's
      flows equal the House page's totals (counters exact, solar +0.3 %, export -0.4 %).
      Found and fixed: the month's export was 0 (15 min buckets against a 5 min gap
      rule). Today's tile shows Solar and Consumed in kWh (new `scale` on values). Steps
      were in HANDOVER, "Checking the Energy page at shannstainable". In short: `lint_pages.py` clean (it cannot run on Windows, where
      `derived.load` fails in `mktime`), the real Influx answers each period with no
      failed flow, and the figures for today agree with the `derived/.../today` totals on
      the House page. The export ribbon is bucketed and only approximate; compare it
      against `derived/export/today` late in a sunny day.
- [x] Looked at headless at 390 and 1280 px (fine). Owner, 29 Oct 2026: the Sankey stays
      on the Energy page only, and 7 and 30 days stay rolling. Asked was whether the Sankey also
      belongs as a tile on the House page, and whether 7 and 30 rolling days should be
      calendar weeks and months instead.

### 2g. Battery banks on the Energy page (done 29 Oct 2026; Pi)
- [x] `banks:` block in derived.yml, `banks.py`, `/api/banks?period=...`,
      `influx.Window.stats` and `stats_many` (DESIGN 6.6); the linter knows the block;
      `tests/test_banks.py` (16).
- [x] `ui/tiles/banks.js`: a card a bank, the Sankey's period tabs, cells drawn now and
      as ranges over a period. On the Energy page between the Sankey and Today.
- [x] Checked on the Pi against the real Influx, every period, in a development
      instance on port 5004 (headless, phone and desktop).
- [x] Owner approved it, 29 Oct 2026; merged to master (`ab3f560`) and production's
      emon_live restarted. Live at shannstainable.fewings.org/live/#energy.

### 2h. Supply to demand on the Sankey (30 Oct 2026; Pi)
- [x] Owner's decisions: the two circuits (DESIGN 6.7), export estimate option 2 (the
      Leaf bank's night discharge as the office's load), a switch on the existing tile,
      House Main and House Office.
- [x] `split:` in derived.yml's `sankey:`, `supply.py`, `/api/energy?view=split`; the
      house view's export takes the split figure (method `split`); new
      `derived/export/now`; the linter knows the block; `tests/test_supply.py` (21).
- [x] Leaf bank power sign in the banks card fixed (its BMS already reports + as out).
- [x] `ui/tiles/sankey.js`: the view switch and the split drawing.
- [x] Checked on the Pi against the real Influx, every period, in a development
      instance on port 5004.
- [x] Owner approved it, 30 Oct 2026; merged to master (`d8e4406`) and production's
      emon_live restarted. Live at shannstainable.fewings.org/live/#energy.

Done when: the family uses the new page on phones and the desktop, and daily totals
survive a restart. Way back: Instant Data is untouched until the last step.

---

## Phase 3. enchantee

Goal: the boat's Node-RED pages replaced, on the iPad mini 3 and the Waveshare kiosk.

- [x] Tiles `dial`, `compass`, `cell-bar`, `grafana`, page menu with `link` entries (any).
      Done 25 Oct 2026 on enchantee (DESIGN 6.2 as built); `link` entries were already in
      the 2c menu. Seen in headless Chromium against a Frostbite replay, not yet on iOS.
- [x] **Check on the iPad mini 3 before anything else** (boat). Owner, 27 Oct 2026, on the
      test bench: the controls look OK, to be improved later.
- [x] `provisioning/enchantee/emon-ui/`: `site.json`, pages `dials`, `navigation`,
      `weather`, `motor`, `battery`; HUD and Race as links to the race app (INVENTORY 4).
      Owner, 27 Oct, after seeing them on the kiosk: no Dials page and no HUD or Race
      links; Motor, Navigation, Weather, Battery; larger tabs; the Power panel on Battery.
      **Started 25 Oct 2026**: a first draft of all five, with the real feed names, written
      to have something to check on the iPad. **27 Oct**: laid out for the iPad and the
      kiosk (page `cols`, DESIGN 6.2); each fits 1024 by 690 headless. Owner to look on the
      iPad and the kiosk. Battery voltage dial (40 to 60 V, amber under 50, red under 48)
      confirmed by the owner, 27 Oct. Owner, 28 Dec 2026: checked on the iPad and the kiosk.
- [x] `derived.yml` with `twa`, `awa`, `leeway`, `heel`, battery energy (DESIGN D3).
      Done 27 Oct 2026 (DESIGN 6.3 as built, phase 3); motor energy too. On the draft pages.
- [x] nginx and kiosk launcher changes in `provisioning/enchantee/etc/...` (DESIGN 6.4).
      Keep Node-RED's UI at `/nodered/ui/` until a sail has been done on the new pages.
      **Deployed 27 Oct 2026, 21:24** (owner's go-ahead): emon_live from the worktree,
      nginx `/` to it, the kiosk launcher on `#motor` (HANDOVER, "Deploying phase 3 at
      enchantee"). Waiting on a day's sailing on the new pages. **14 Nov 2026**: Node-RED
      removed from the boat, its `/nodered/` location with it, at the owner's word,
      ahead of that sail (HANDOVER session log). Owner, 28 Dec 2026: sailed on the new
      pages. **Phase 3 done.**

Done when: a day's sailing on the new pages. Way back: restore the nginx `/` location.

---

## Phase 4. Consolidation

- [x] office-temperature `emon-ui/` folder, the proof that a new site needs no code (done
      28 Dec 2026, shannstainable Pi): `site.json` and one Offices page, no `derived.yml`,
      linted in test_ui against `tests/data/office_temperature_feeds.txt` (names decoded
      from its emon_config), seen headless on a test broker. An `emon_live` service in its
      compose file. **Not deployed** (owner): that Pi no longer runs from this repo; a
      future office deployment needs an armv7 `emon_live` image.
- [x] harvey-farm `emon-ui/` folder, replacing its Node-RED dashboard (emon-node-red branch
      `harvey-farm`), with a `derived.yml` for its daily totals. Deployed on the harvey Pi.
      **Done 28 Dec 2026** (pages, derived.yml, compose, persistence; checked against
      harvey's Influx and Node-RED; deployed, http://100.70.138.43:5003/ over Tailscale):
      HANDOVER, "Deploying emon_live at harvey-farm". It runs beside Node-RED's dashboard
      until the owner retires it. No nginx: harvey.fewings.org has no working proxy (later).
- [x] Move each site's flows to `provisioning/<site>/node-red/flows.json`; shared
      `settings.js` takes `flowFile` from the environment; drop dashboard packages;
      archive the per-site `emon-node-red` branches (DESIGN 4.6). **Done 28 Dec 2026**,
      with the flows in the private emon-node-red, `sites/<site>/`, not in public
      emon_Suite (owner; DESIGN 4.6 as built). Dashboard dropped at shannstainable;
      harvey keeps its own until the owner retires it. `nodeRed` waits on GitHub's default
      branch being switched to `main`.
- [x] Update the runners to use decoder and sinks directly; delete the `emon_mqtt.py`
      and `emon_influx.py` shims (DESIGN D4). Only after `replay.py` in the race app has
      moved too, or been given its own shim. **Done 28 Dec 2026** (shannstainable Pi): the
      shims' glue moved into the sinks (`publish_line`, `write_line`); runners, replay.py
      and A/B tools moved; wheel rebuilt; images A/B'd identical to the running ones
      (HANDOVER session log). Deployed at shannstainable and pushed, 28 Dec 2026.

---

## Later, separate projects (not this branch)

- `enchantee_racing`: names instead of its `TOPICS` map; import emon_feed operators.
- `event_recorder`: snapshot `emon/config` per recording; label plots from it; plots by
  kind; record derived feeds; emon_feed for distance and energy.
- Generic daily email (DESIGN 8).
- Stop publishing legacy topics (DESIGN 8).
