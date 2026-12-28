"""paho-mqtt subscriptions, writing into store.py, plus the demo driver.

Topics are confirmed from the Sailing HUD tab of docs/reference/flows.json and listed
in DESIGN 3. Payloads from existing devices are bare numbers, one value per topic:
speeds in knots, angles in degrees. Do not change that for existing topics.

gps/position/0 is the one exception, and the one topic that carries a JSON object:

    {"lat":-32.0039101,"lon":115.8137589,"ts":1787132108}

One topic with both values, because two separate topics can be sampled either side of a
fix boundary and give a position that is half of one fix and half of the next. Near a
mark that is a few metres; on a line-crossing test it can put the boat on the wrong side
of the finish (DESIGN 3). It is published by pyemonlib's gps decoder (emon_decoder), verified
arriving off a replay of the 16 August 2026 Frostbite recording at about 1 Hz.

The payload's ts is the receiving host's clock, not the time of the fix, as the comment
on the publishing side says. Staleness here counts from arrival like every other reading:
using ts would measure the clock skew between publisher and app rather than fix age, and
the 5 s position cutoff is about how old the fix is (DESIGN 9.5).

There is no sentinel to check for. The publisher skips the topic entirely when there is
no fix, so a lost fix simply ages out past the cutoff, which is exactly the wanted
behaviour.

The demo driver at the bottom is a port of the two disabled inject nodes on the same
tab. Driving the display without the boat is how the motor panel swap gets checked at
the dock, and how finish detection will be checked later (DESIGN 9.1).
"""

from __future__ import annotations

import json
import logging
import math
import threading
from typing import Any, Callable, Optional

from emon_feed_import import emon_feed

from engine import nav
from store import RECORDING_KEY, Store, parse_number

log = logging.getLogger(__name__)

FEEDS = {
    "Enchantee-GPS / speed": "sog",
    "Enchantee-GPS / course": "cog",
    "IMU Sensor / heading": "hdg",
    # The accelerometer's athwartships and vertical axes, in g, for heel on the GAR dial
    # (DESIGN 9.12). Not FIELDS: heel is derived from them in store.py, as leeway is
    # from cog and hdg. The axes are named in emon_config, so these read as directions
    # rather than as indices 1 and 2.
    "IMU Sensor / acc port-starboard": "accy",
    "IMU Sensor / acc vertical": "accz",
    "True wind / windSpeed": "tws",
    "True wind / windDirection": "twd",
    "Apparent wind / windSpeed": "aws",
    # The masthead unit's own bow-relative reading.
    "Boat reference wind / windDirection": "awa",
    # Apparent wind as a compass bearing, the fallback awa is computed from.
    "Apparent wind / windDirection": "awd",
    "SevCon / rpm": "rpm",
    "SevCon / batteryCurrent": "cur",
    "SevCon / controllerTemperature": "ctrl",
    "SevCon / motorTemperature": "mot",
}
"""Feed name to HUD field. Was a map of legacy MQTT topics; the boat publishes an
envelope per reading now (emon_live_ui DESIGN 4.2) carrying the name emon_config gives
the channel, and a name survives a node being renumbered where a topic does not."""

POSITION_FEED = "Enchantee-GPS / position"
"""Apart from FEEDS because its value is an object, not a bare number."""

RACE_EVENT_TOPIC = "race/event"
"""Outbound. Every race transition is published here for event_recorder to log, which is
what makes next season's replay tests possible (DESIGN 11.9)."""

ENVELOPE_TOPIC = "emon/#"
"""Every reading the boat decodes, one retained JSON envelope each. One subscription in
place of the fourteen topics this app used to name: what it wants is identified by the
name inside the message, so the topic only has to reach it."""

RECORDING_TOPIC = "event_recorder/recording/+/status"
"""event_recorder's status for each recording in progress, once a second (its FR-22). Only
whether one is running is used, for the dot on the Log link (DESIGN 9.13). A wildcard,
because the recording id is in the topic."""

SUBSCRIPTIONS = (ENVELOPE_TOPIC, RECORDING_TOPIC)
"""The legacy topics are gone (3 Nov 2026). The boat publishes both lanes, but reading
the envelopes is what lets the legacy ones be switched off (PLAN, "Later": stop
publishing legacy topics), and listening to both would have kept this app as a reason
not to. A bridge rolled back to an image without the envelope decoder blanks the HUD
until it is rolled forward; every image published on 3 Nov carries it."""

DEFAULT_BROKER = "localhost"
DEFAULT_PORT = 1883
DEFAULT_KEEPALIVE = 60


def parse_position(payload: Any) -> Optional[dict]:
    """Parse a gps/position payload into {"lat": .., "lon": ..}, or None if unusable.

    Rejects anything that is not a JSON object with two coordinates in range. The
    publisher already skips the topic when there is no fix, so this is a guard against a
    garbled message rather than the normal no-fix path, and a garbled fix is the one
    reading that must never reach a line-crossing test.
    """
    if isinstance(payload, (bytes, bytearray)):
        payload = payload.decode("utf-8", "replace")
    if isinstance(payload, str):
        try:
            payload = json.loads(payload)
        except (ValueError, TypeError):
            return None
    if not isinstance(payload, dict):
        return None
    try:
        lat = float(payload["lat"])
        lon = float(payload["lon"])
    except (KeyError, TypeError, ValueError):
        return None
    # NaN first, and separately from the range check, because NaN does not fail a range
    # check: every comparison with it is False, so abs(nan) > 90.0 is False and a NaN
    # would be stored as a valid fix. json.loads accepts a bare NaN token, and float()
    # accepts the result without complaint, so it is reachable from a garbled payload.
    if not math.isfinite(lat) or not math.isfinite(lon):
        return None
    if abs(lat) > 90.0 or abs(lon) > 180.0:
        return None
    return {"lat": lat, "lon": lon}


def handle_message(store: Store, topic: str, payload: Any, ts: Optional[float] = None,
                   on_events: Optional[Callable[[dict], None]] = None) -> bool:
    """Route one message into the store. Returns whether it was kept.

    A topic that is not ours, or a payload that does not parse, is dropped silently: the
    broker carries far more than this app cares about, and a bad reading must not take
    the network loop down with it.

    on_events is called once per race event a fix produces. Passed in rather than reached
    for, so this stays callable from a test with no broker anywhere: the demo driver and
    the unit tests leave it out and the events are simply returned to nobody.

    MqttClient deliberately does not pass it. Events are also queued in the store, and
    publishing both the returned copy and the queued one sends each event twice; see
    MqttClient._on_message. The parameter stays because it is how a test observes the
    events a single fix produced, with no store drain and no broker involved.
    """
    if topic.startswith("event_recorder/recording/") and topic.endswith("/status"):
        try:
            status = json.loads(payload if isinstance(payload, str) else payload.decode())
        except (ValueError, UnicodeDecodeError, AttributeError):
            return False
        if not isinstance(status, dict):
            return False
        store.set(RECORDING_KEY, status, ts)
        return True

    # Everything else is an envelope, and what it is is in the message rather than in
    # the topic. emon/config, derived feeds and every channel this app does not use all
    # arrive here too and fall out at the FEEDS lookup.
    reading = emon_feed.parse(topic, payload)
    if reading is None:
        return False
    name = emon_feed.feed_key(reading)

    if name == POSITION_FEED:
        position = parse_position(reading.value)
        if position is None:
            return False
        # on_position rather than set, because a fix is the one reading that makes the
        # race engine run, and it has to see the course and speed that arrived
        # alongside it.
        for event in store.on_position(position, ts):
            if on_events is not None:
                on_events(event)
        return True

    key = FEEDS.get(name)
    if key is None:
        return False
    value = parse_number(reading.value)
    if value is None:
        return False
    store.set(key, value, ts)
    return True


class MqttClient:
    """Subscribes to the HUD topics and writes every reading into the store.

    paho 1.x callback signatures, matching the pin in requirements.txt and the version
    already deployed alongside event_recorder on this Pi.
    """

    def __init__(
        self,
        store: Store,
        broker: str = DEFAULT_BROKER,
        port: int = DEFAULT_PORT,
        keepalive: int = DEFAULT_KEEPALIVE,
        client_id: str = "enchantee-racing",
    ) -> None:
        import paho.mqtt.client as mqtt  # imported here so the demo runs without paho

        self.store = store
        self.broker = broker
        self.port = port
        self.keepalive = keepalive
        self.client = mqtt.Client(client_id=client_id)
        self.client.on_connect = self._on_connect
        self.client.on_disconnect = self._on_disconnect
        self.client.on_message = self._on_message

    def _on_connect(self, client, userdata, flags, rc) -> None:
        if rc != 0:
            log.error("mqtt connect failed, rc=%s", rc)
            return
        # Subscribed on every connect, not once at startup, so a broker restart does
        # not leave the page quietly frozen on its last values.
        for topic in SUBSCRIPTIONS:
            client.subscribe(topic)
        log.info("mqtt connected to %s:%s, %d topics", self.broker, self.port, len(SUBSCRIPTIONS))

    def _on_disconnect(self, client, userdata, rc) -> None:
        log.warning("mqtt disconnected, rc=%s. paho will retry", rc)

    def _on_message(self, client, userdata, message) -> None:
        try:
            handle_message(self.store, message.topic, message.payload)
            # Drain and publish, rather than passing on_events to handle_message.
            #
            # store.on_position both queues its events and returns them, so publishing
            # the returned ones here left the same events sitting in the queue for
            # app.py to drain as well. That was harmless only because app.py's publisher
            # was never wired; with it wired, every rounding and finish would go to the
            # broker twice.
            #
            # The queue is the single delivery path, and whoever drains publishes. Doing
            # it here keeps the property that made on_events worth having: a fix-driven
            # event is published on this thread, at once, and does not wait for a browser
            # to poll (DESIGN 2). Draining after every message, not only a position,
            # covers a transition that the clock caused between fixes.
            for event in self.store.drain_events():
                self.publish_event(event)
        except Exception:  # a malformed reading must never kill the network loop
            log.exception("dropped a message on %s", message.topic)

    def publish_event(self, event: dict) -> None:
        """Publish one race transition for event_recorder to log (DESIGN 11.9)."""
        try:
            self.client.publish(RACE_EVENT_TOPIC, json.dumps(event, separators=(",", ":")))
            log.info("race event: %s leg %s %s (%s)", event.get("type"), event.get("leg"),
                     event.get("leg_name"), event.get("source"))
        except Exception:
            log.exception("could not publish a race event")

    def start(self) -> None:
        """Connect and run the network loop on its own thread.

        connect_async so a broker that is not up yet delays nothing: the pages must
        serve, showing dashes, whether or not the boat's broker is reachable.
        """
        self.client.connect_async(self.broker, self.port, self.keepalive)
        self.client.loop_start()

    def stop(self) -> None:
        self.client.loop_stop()
        try:
            self.client.disconnect()
        except Exception:
            pass


# --- demo mode -------------------------------------------------------------
#
# Ports the "Demo values" and "Demo motor values" function nodes. Both inject nodes
# ship disabled in the flow; here they are off unless asked for on the command line.


def demo_readings(tick: int) -> list:
    """A plausible upwind reach, one second per tick."""
    wobble = math.sin(tick / 9.0)
    hdg = 192.0 + wobble * 3.0
    twd = 84.0 + wobble * 6.0
    tws = 19.5 + wobble * 1.2
    sog = 15.9 + wobble * 0.6
    # Heeled to starboard, the wind being on the port side, and rolling faster than the
    # rest wobbles so GAR's fading heel lines have something to show.
    heel = math.radians(12.0 + math.sin(tick / 2.0) * 5.0)
    return [
        ("Enchantee-GPS / speed", sog),
        ("Enchantee-GPS / course", (hdg + 4.0) % 360.0),
        ("IMU Sensor / heading", hdg),
        ("IMU Sensor / acc port-starboard", math.sin(heel)),
        ("IMU Sensor / acc vertical", math.cos(heel)),
        ("True wind / windSpeed", tws),
        ("True wind / windDirection", twd % 360.0),
        ("Apparent wind / windSpeed", tws + 6.0),
        ("Boat reference wind / windDirection", (304.0 + wobble * 4.0) % 360.0),
    ]


def demo_motor_readings(tick: int) -> list:
    """The SevCon running, so the motor panels can be checked at the dock."""
    wobble = math.sin(tick / 11.0)
    return [
        ("SevCon / rpm", 1450.0 + wobble * 120.0),
        ("SevCon / batteryCurrent", 62.4 + wobble * 8.0),
        ("SevCon / controllerTemperature", 41.0 + wobble * 2.0),
        ("SevCon / motorTemperature", 58.0 + wobble * 3.0),
    ]


def demo_envelope(name: str, value: Any) -> tuple:
    """A (topic, payload) pair for a demo reading, shaped like the boat's envelopes.

    The demo feeds these through handle_message rather than writing into the store
    directly, so it goes down the same parse and feed-name path a real reading does. A
    demo that bypassed that would still look right on the dock with envelope handling
    completely broken, which is the one thing it is there to catch.

    group and name are the feed name split back apart; the topic is synthetic, because
    nothing downstream reads it once the envelope is parsed.
    """
    group, _, field = name.partition(" / ")
    body = {"s": emon_feed.ENVELOPE_VERSION, "v": value,
            "node": "demo", "field": field, "group": group, "name": field}
    topic = "emon/demo/" + field.replace(" ", "_")
    return topic, json.dumps(body, separators=(",", ":"))


DEMO_START = {"lat": -32.002349, "lon": 115.812409}
"""Where the demo boat starts: the middle of the PFSYC start line. Passed in from
lines.json by app.py when it can be; this is the fallback so the demo runs standalone."""


class DemoDriver:
    """Feeds demo readings into the store once a second, on a daemon thread.

    Goes in through handle_message, the same path a real message takes, so the demo
    exercises the topic map, the number parsing and the position parsing rather than
    side-stepping them.
    """

    def __init__(self, store: Store, motor: bool = False, interval_s: float = 1.0,
                 start: Any = None) -> None:
        self.store = store
        self.motor = motor
        self.interval_s = interval_s
        self.position = nav.as_latlon(start or DEMO_START)
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self.tick = 0

    def step(self) -> None:
        """One tick's worth of readings. Called by the thread, and by the tests."""
        self.tick += 1
        readings = demo_readings(self.tick)
        if self.motor:
            readings = readings + demo_motor_readings(self.tick)
        for name, value in readings:
            handle_message(self.store, *demo_envelope(name, value))

        # Dead reckon the position from the speed and course this same tick published,
        # rather than inventing a track alongside them. A demo boat whose position
        # disagrees with its own SOG and COG would make every bearing and
        # distance-to-mark look wrong for reasons that have nothing to do with the code
        # under test. The original inject nodes had no position to publish, so there is
        # nothing to port here (DESIGN 9.1).
        readings = dict(readings)
        sog_knots = readings["Enchantee-GPS / speed"]
        cog = readings["Enchantee-GPS / course"]
        metres = sog_knots * nav.METRES_PER_NM / 3600.0 * self.interval_s
        self.position = nav.destination(self.position, cog, metres)
        handle_message(self.store, *demo_envelope(POSITION_FEED, {
            "lat": round(self.position.lat, 7), "lon": round(self.position.lon, 7)}))

    def _run(self) -> None:
        while not self._stop.is_set():
            self.step()
            self._stop.wait(self.interval_s)

    def start(self) -> None:
        log.warning("demo mode: feeding synthetic readings, the boat's data is not in use")
        self._thread = threading.Thread(target=self._run, name="demo", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=2.0)
