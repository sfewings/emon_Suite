"""Seed derived values from Influx on start, so a restart mid-day resumes the right totals
(DESIGN 4.4, 6.3).

Two ways, both through derived.Derived:

- **Replay.** Every input that derived.yml maps to an Influx series is read back from the
  earliest daily boundary to now and fed through the operators in time order. That
  rebuilds everything a day's worth of readings would have built, including chains such
  as the export estimate, which no single aggregate query can.
- **Baseline.** A month or year delta is not replayed; its counter's first value since
  the boundary is asked for instead.

**Every query names one series and carries a time bound.** An unbounded query against
this Influx (1.x, data since 2019) once froze the shannstainable Pi until its watchdog
reset it (docs/emon_live_ui, PLAN 2b). Each input is replayed only as far back as
Derived.replay_since says it must be, never more than 36 hours, and a baseline query
looks in a window that widens only if it finds nothing.

**Seeding waits for Influx before it asks anything.** After a watchdog reset the whole Pi
cold-boots and Influx 1.x spends minutes opening the shards of a database with data since
2019, while emon_live is up in seconds; `depends_on` waits for the container, not for the
database. Before the hardware watchdog reset of early November 2026 every seeding query
was then refused, each failure was logged and skipped, and nothing retried: the day's
totals counted from the restart, and `rain/month` and `rain/year`, which have no midnight
roll to rescue them, stayed at the rainfall since the reset. So `wait_ready` polls a cheap
bounded query until the database answers, and a query that fails on the transport is
retried a few times rather than abandoning its feed.

Standard library only: InfluxQL over HTTP, as the 1.x /query endpoint takes it.
"""

from __future__ import annotations

import json
import logging
import re
import time as _time
import urllib.parse
import urllib.request
from typing import List, Optional, Tuple

from derived import Derived
from state import emon_feed

log = logging.getLogger(__name__)

MAX_REPLAY_S = 36 * 3600
"""A replay that would reach further back than this is cut short and logged."""

BASELINE_WINDOWS_S = (6 * 3600, 7 * 86400, 400 * 86400)

READY_WAIT_S = 600.0
"""How long wait_ready will wait for Influx to answer before seeding gives up on it. Ten
minutes covers a cold boot's shard opening; past that something is wrong and emon_live is
better serving live values than not starting."""

READY_PROBE_TIMEOUT_S = 5.0
"""A readiness probe is meta-only and must be quick; a slow one means not ready yet."""

READY_BACKOFF_S = (1.0, 2.0, 5.0, 10.0, 15.0)
"""Gaps between probes, the last repeated."""

QUERY_ATTEMPTS = 3
"""A seeding query that fails on the transport is tried this many times in all. A query
Influx itself rejects is not retried: it would be rejected again."""

QUERY_RETRY_S = (2.0, 5.0)
"""Gaps between those attempts."""


def _quote(text: str) -> str:
    return "'" + text.replace("\\", "\\\\").replace("'", "\\'") + "'"


def _ident(text: str) -> str:
    return '"' + text.replace('"', '\\"') + '"'


class Influx:
    def __init__(self, url: str = "http://localhost:8086", db: str = "sensors",
                 timeout: float = 30.0) -> None:
        self.url, self.db, self.timeout = url.rstrip("/"), db, timeout

    def _ask(self, q: str, timeout: Optional[float] = None) -> List[dict]:
        """One attempt. An unreachable or hung Influx raises OSError, a query Influx
        rejects RuntimeError; the two are told apart so only the first is retried."""
        params = urllib.parse.urlencode({"db": self.db, "q": q, "epoch": "ms"})
        with urllib.request.urlopen(f"{self.url}/query?{params}",
                                    timeout=self.timeout if timeout is None else timeout) as r:
            body = json.loads(r.read().decode("utf-8"))
        result = (body.get("results") or [{}])[0]
        if "error" in result:
            raise RuntimeError(result["error"])
        return result.get("series") or []

    def query_series(self, q: str) -> List[dict]:
        """Every series of the answer, each {name, tags, columns, values}, times as epoch
        milliseconds: what a GROUP BY returns.

        Retried while the failure is the transport's: Influx restarting under a query, or
        a connection refused by a database that has not finished opening.
        """
        for attempt in range(QUERY_ATTEMPTS):
            try:
                return self._ask(q)
            except (OSError, json.JSONDecodeError) as ex:
                if attempt == QUERY_ATTEMPTS - 1:
                    raise
                pause = QUERY_RETRY_S[min(attempt, len(QUERY_RETRY_S) - 1)]
                log.warning("influx query failed (%s); retrying in %.0f s", ex, pause)
                _time.sleep(pause)
        return []  # unreachable: the last attempt either returns or raises

    def wait_ready(self, limit: float = READY_WAIT_S, now: Optional[float] = None) -> bool:
        """Poll until the database answers a cheap bounded query, or `limit` passes.

        `SHOW MEASUREMENTS LIMIT 1` reads only metadata, so it costs nothing and scans no
        points (the module docstring's rule), but it is answered only once the database
        is open: exactly the question seeding needs to ask.
        """
        started = _time.time() if now is None else now
        attempt = 0
        while True:
            try:
                self._ask("SHOW MEASUREMENTS LIMIT 1", timeout=READY_PROBE_TIMEOUT_S)
            except Exception as ex:
                waited = _time.time() - started
                if waited >= limit:
                    log.error("influx at %s still not answering after %.0f s: %s",
                              self.url, waited, ex)
                    return False
                pause = READY_BACKOFF_S[min(attempt, len(READY_BACKOFF_S) - 1)]
                if attempt == 0:
                    log.info("waiting for influx at %s: %s", self.url, ex)
                _time.sleep(min(pause, max(0.0, limit - waited)))
                attempt += 1
                continue
            waited = _time.time() - started
            if waited >= 1.0:
                log.info("influx ready after %.0f s", waited)
            return True

    def query(self, q: str) -> List[list]:
        """Rows of the first series, times as epoch milliseconds."""
        series = self.query_series(q)
        return series[0]["values"] if series else []

    def rows(self, measurement: str, sensor: str, since: float, until: float) -> List[Tuple[float, float]]:
        q = (f"SELECT value FROM {_ident(measurement)} WHERE sensor = {_quote(sensor)} "
             f"AND time >= {int(since * 1000)}ms AND time <= {int(until * 1000)}ms")
        return [(ms / 1000.0, v) for ms, v in self.query(q) if isinstance(v, (int, float))]

    def first(self, measurement: str, sensor: str, since: float, until: float) -> Optional[Tuple[float, float]]:
        for window in BASELINE_WINDOWS_S:
            end = min(until, since + window)
            q = (f"SELECT first(value) FROM {_ident(measurement)} WHERE sensor = {_quote(sensor)} "
                 f"AND time >= {int(since * 1000)}ms AND time <= {int(end * 1000)}ms")
            rows = self.query(q)
            if rows:
                return rows[0][0] / 1000.0, rows[0][1]
            if end >= until:
                break
        return None


class Window:
    """Bounded window queries over feeds named as derived.yml names them (energy.py).

    Every query here carries both time bounds and one sensor, for the reason the module
    docstring gives. A feed with no Influx series answers None rather than raising: the
    Sankey draws the ribbons it can.
    """

    def __init__(self, influx: Influx, series_of: dict) -> None:
        self.influx, self.series_of = influx, series_of

    def _where(self, name: str, since: float, until: float, extra: str = "") -> Optional[str]:
        series = self.series_of.get(name)
        if series is None:
            log.warning("no influx series for %r, so it has no energy over a window", name)
            return None
        measurement, sensor = series
        return (f"FROM {_ident(measurement)} WHERE sensor = {_quote(sensor)}{extra} "
                f"AND time >= {int(since * 1000)}ms AND time <= {int(until * 1000)}ms")

    def _scalar(self, q: Optional[str]) -> Optional[float]:
        if q is None:
            return None
        rows = self.influx.query(q)
        value = rows[0][1] if rows else None
        return float(value) if isinstance(value, (int, float)) else None

    def counter_delta(self, name: str, since: float, until: float) -> Optional[float]:
        """last - first of a counter. A counter that rolled over or was reset inside the
        window would read negative; that is clamped to 0, as a lost reading, not a
        negative energy."""
        where = self._where(name, since, until)
        if where is None:
            return None
        rows = self.influx.query(f"SELECT first(value), last(value) {where}")
        if not rows or not isinstance(rows[0][1], (int, float)) or not isinstance(rows[0][2], (int, float)):
            return None
        return max(0.0, float(rows[0][2]) - float(rows[0][1]))

    def integral_wh(self, name: str, since: float, until: float) -> Optional[float]:
        """A feed in W, integrated over the window, in Wh."""
        value = self._scalar(self._maybe(f"SELECT integral(value, 1s) ", name, since, until))
        return None if value is None else value / 3600.0

    def aggregate(self, name: str, since: float, until: float, agg: str = "mean",
                  positive_only: bool = False) -> Optional[float]:
        if agg not in ("mean", "max", "min", "sum", "first", "last"):
            raise ValueError(f"unknown aggregate {agg!r}")
        extra = " AND value > 0" if positive_only else ""
        where = self._where(name, since, until, extra)
        return self._scalar(None if where is None else f"SELECT {agg}(value) {where}")

    def buckets(self, name: str, since: float, until: float, step: int,
                agg: str = "mean") -> List[Tuple[float, float]]:
        """(time, value) a bucket, empty buckets left out, so a gap stays a gap."""
        where = self._where(name, since, until)
        if where is None:
            return []
        q = f"SELECT {agg}(value) {where} GROUP BY time({int(step)}s) fill(none)"
        return [(ms / 1000.0, float(v)) for ms, v in self.influx.query(q)
                if isinstance(v, (int, float))]

    def stats(self, name: str, since: float, until: float,
              valid: Optional[Tuple[float, float]] = None) -> Optional[dict]:
        """{min, max, mean, last} of one feed over the window, or None (banks.py). With
        `valid`, readings outside it are left out as faults."""
        extra = "" if valid is None else f" AND value >= {float(valid[0])} AND value <= {float(valid[1])}"
        where = self._where(name, since, until, extra)
        if where is None:
            return None
        rows = self.influx.query(f"SELECT min(value), max(value), mean(value), last(value) {where}")
        if not rows:
            return None
        lo, hi, mean, last = (float(v) if isinstance(v, (int, float)) else None for v in rows[0][1:5])
        return {"min": lo, "max": hi, "mean": mean, "last": last}

    def stats_many(self, names: List[str], since: float, until: float,
                   valid: Optional[Tuple[float, float]] = None) -> dict:
        """stats() for several feeds of one measurement in a single grouped query, as a
        bank's cells are: {feed: {min, max, mean, last}}. Still one bounded query, the
        sensors matched exactly by an anchored alternation."""
        series = {n: self.series_of.get(n) for n in names}
        known = {n: s for n, s in series.items() if s is not None}
        for n in names:
            if n not in known:
                log.warning("no influx series for %r, so it has no statistics over a window", n)
        if not known:
            return {}
        measurements = {m for m, _ in known.values()}
        if len(measurements) != 1:
            return {n: self.stats(n, since, until, valid) for n in known}
        extra = "" if valid is None else f"AND value >= {float(valid[0])} AND value <= {float(valid[1])} "
        measurement = measurements.pop()
        by_sensor = {s: n for n, (_m, s) in known.items()}
        alternation = "|".join(re.escape(s).replace("/", "\\/") for s in sorted(by_sensor))
        q = (f"SELECT min(value), max(value), mean(value), last(value) FROM {_ident(measurement)} "
             f"WHERE sensor =~ /^({alternation})$/ {extra}"
             f"AND time >= {int(since * 1000)}ms AND time <= {int(until * 1000)}ms GROUP BY sensor")
        out = {}
        for s in self.influx.query_series(q):
            name = by_sensor.get((s.get("tags") or {}).get("sensor"))
            if name is None or not s.get("values"):
                continue
            lo, hi, mean, last = (float(v) if isinstance(v, (int, float)) else None for v in s["values"][0][1:5])
            out[name] = {"min": lo, "max": hi, "mean": mean, "last": last}
        return out

    def _maybe(self, select: str, name: str, since: float, until: float) -> Optional[str]:
        where = self._where(name, since, until)
        return None if where is None else select + where


def seed(derived: Derived, influx: Influx, now: Optional[float] = None) -> List[emon_feed.Reading]:
    """Baselines, then the replay. Returns the derived readings as they stand at the end,
    one per feed, to publish. A failure is logged and seeding carries on without that
    feed: emon_live must start, with today's totals counting from now if need be. How
    many failed is logged at the end, as one line to grep for after a restart."""
    now = _time.time() if now is None else now
    failed = 0

    for entry in derived.long_periods():
        series = derived.influx.get(entry.inputs[0])
        if series is None:
            log.warning("derived/%s: no influx series for %r, so it counts from now",
                        entry.id, entry.inputs[0])
            continue
        start = emon_feed.period_start(now, entry.spec["reset"])
        try:
            found = influx.first(*series, since=start, until=now)
        except Exception as ex:
            log.error("derived/%s: baseline query failed, so it counts from now: %s",
                      entry.id, ex)
            failed += 1
            continue
        if found is not None:
            derived.seed_baseline(entry.key, found[1], found[0])

    events: List[Tuple[float, str, float]] = []
    for name in derived.inputs_outside():
        series = derived.influx.get(name)
        if series is None:
            log.warning("no influx series for %r: what depends on it counts from now", name)
            continue
        since = derived.replay_since(name, now)
        if now - since > MAX_REPLAY_S:
            log.warning("replay of %r cut to %d h", name, MAX_REPLAY_S // 3600)
            since = now - MAX_REPLAY_S
        try:
            rows = influx.rows(*series, since=since, until=now)
        except Exception as ex:
            log.error("replay of %r failed: %s", name, ex)
            failed += 1
            continue
        events.extend((t, name, v) for t, v in rows)
        log.debug("replay %s: %d rows", name, len(rows))
    events.sort(key=lambda e: e[0])

    latest = {}
    for t, name, value in events:
        for reading in derived.on_value(name, value, t):
            latest[reading.key] = reading
    for reading in derived.tick(now):
        latest[reading.key] = reading
    log.info("replayed %d readings into %d derived feeds", len(events), len(latest))
    if failed:
        log.error("seeding incomplete: %d queries failed; those feeds count from now, and "
                  "a month or year total will be wrong until its period rolls", failed)
    return list(latest.values())
