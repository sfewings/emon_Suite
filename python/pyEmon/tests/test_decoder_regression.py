"""The decoder and sinks against the old publishers, line by line, for every site config.

tests/legacy holds emon_mqtt.py and emon_influx.py verbatim from master before phase 1.
For each emon_config file in provisioning/ (and python/testing_emon_settings, which names
most node types) and each line of tests/data/emonlog_sample.txt, the old class and the
sinks the bridges now use (MqttSink.publish_line, InfluxSink.write_line; the shims that
sat between were removed in PLAN 4c) are driven side by side with fake MQTT and Influx
clients, and must produce:

- exactly the same legacy MQTT publishes, in order, with skip_unused off;
- the same publishes minus the topics of channels named Unused, with skip_unused on, which
  is the one intended change (DESIGN 4.2);
- byte-identical Influx line protocol, in order;
- the same exception, where the old code raised one.

Needs a build of the emonSuite extension (conftest.py); skipped without one.
"""

import glob
import json
import os
import shutil
import time
from datetime import datetime, timezone

import pytest

from tests.conftest import HAS_EMONSUITE, REPO

pytestmark = pytest.mark.skipif(not HAS_EMONSUITE, reason="needs a build of pyemonlib.emonSuite")

if HAS_EMONSUITE:
    import paho.mqtt.client as paho_client

    from pyemonlib import emon_feed
    from pyemonlib.emon_settings import EmonSettings
    from pyemonlib.sink_influx import InfluxSink
    from pyemonlib.sink_mqtt import MqttSink
    from tests.legacy import emon_influx_legacy, emon_mqtt_legacy

HERE = os.path.dirname(os.path.abspath(__file__))
SAMPLE = os.path.join(HERE, "data", "emonlog_sample.txt")
T_FIXED = 1787132108.0
WHEN = datetime.fromtimestamp(T_FIXED, tz=timezone.utc)

CONFIGS = sorted(
    glob.glob(os.path.join(REPO, "provisioning", "*", "emon_config", "*.yml"))
    + glob.glob(os.path.join(REPO, "python", "testing_emon_settings", "emon_config", "*.yml"))
)


def _config_id(path):
    rel = os.path.relpath(path, REPO).replace("\\", "/")
    return rel.replace("/emon_config/", ":").replace("provisioning/", "")


def _lines():
    with open(SAMPLE, encoding="utf-8") as f:
        return [line.rstrip("\n") for line in f if line.strip()]


# --- fakes ------------------------------------------------------------------------------

def _wire(payload):
    """What paho would put on the wire for a payload."""
    if payload is None:
        return b""
    if isinstance(payload, (bytes, bytearray)):
        return bytes(payload)
    if isinstance(payload, str):
        return payload.encode("utf-8")
    if isinstance(payload, (int, float)):
        return str(payload).encode("ascii")
    raise TypeError(f"paho would refuse {type(payload)}")


class FakeMqtt:
    def __init__(self, *args, **kwargs):
        self.published = []

    def connect(self, *a, **k):
        pass

    def disconnect(self):
        pass

    def loop_start(self):
        pass

    def loop_stop(self):
        pass

    def publish(self, topic, payload=None, qos=0, retain=False):
        self.published.append((topic, _wire(payload), qos, retain))


class FakeWriteApi:
    def __init__(self):
        self.lines = []

    def write(self, bucket, record):
        self.lines.append((bucket, record.to_line_protocol()))

    def close(self):
        pass


class FakeInflux:
    def __init__(self, *a, **k):
        self.api = FakeWriteApi()

    def write_api(self, *a, **k):
        return self.api

    def close(self):
        pass


@pytest.fixture
def fakes(monkeypatch):
    monkeypatch.setattr(paho_client, "Client", FakeMqtt)
    monkeypatch.setattr(emon_influx_legacy, "InfluxDBClient", FakeInflux)
    # gps/position carries int(time.time()); both old and new read the same clock.
    monkeypatch.setattr(time, "time", lambda: T_FIXED)


def _settings_dir(tmp_path, config):
    d = tmp_path / "config"
    d.mkdir()
    shutil.copy(config, d / "emon_config.yml")
    return str(d / "emon_config.yml")


def _mqtt_sink(path, **kw):
    """An MqttSink on a fake client, started as a bridge starts one."""
    sink = MqttSink(FakeMqtt(), settings=EmonSettings(path), **kw)
    sink.start("localhost", 1883)
    return sink


def _run(obj, call):
    try:
        call()
        return None
    except Exception as ex:  # the old classes raise ValueError for bad lines
        return (type(ex).__name__, str(ex))


def _unused_topics(settings):
    """Legacy topics belonging to channels named Unused, worked out from the config alone,
    independently of the decoder."""
    topics = set()
    for node, subs in (settings or {}).items():
        if not isinstance(subs, dict):
            continue
        for sub, ns in subs.items():
            if not isinstance(ns, dict):
                continue
            for key, value in ns.items():
                if value != "Unused" or not isinstance(key, str) or not key[1:].isdigit():
                    continue
                ch, n = key[0], int(key[1:])
                if node == "temp" and ch == "t":
                    topics.add(f"temperature/temp/{sub}/{n}")
                elif node == "pulse" and ch == "p":
                    topics.update({f"power/{sub}/{n}", f"pulse/{sub}/{n}"})
                elif node == "hws" and ch == "t":
                    topics.add(f"temperature/HWS/{n}")
                elif node == "hws" and ch == "p":
                    topics.add(f"pump/HWS/{n}")
                elif node == "wtr" and ch == "f":
                    topics.add(f"water/flowCount/{sub}/{n}")
                elif node == "wtr" and ch == "h":
                    topics.add(f"water/height/{sub}/{n}")
                elif node == "bat" and ch == "v":
                    topics.add(f"battery/voltage/{sub}/{n}")
    return topics


def _without_leaf_aux_mqtt(published):
    """The intended addition: leaf3 lines (Dec 2026) carry the car's 12V battery, which the
    legacy modules predate. Every other publish must match."""
    return [p for p in published if not p[0].startswith("leaf/auxBatteryVoltage/")]


def _without_leaf_aux_influx(points):
    """As _without_leaf_aux_mqtt, for Influx."""
    return [p for p in points if not p[1].startswith("voltage,sensor=leaf/auxBatteryVoltage/")]


# --- the tests --------------------------------------------------------------------------

@pytest.mark.parametrize("config", CONFIGS, ids=[_config_id(c) for c in CONFIGS])
def test_mqtt_legacy_topics_are_unchanged(fakes, tmp_path, config, capsys):
    path = _settings_dir(tmp_path, config)
    old = emon_mqtt_legacy.emon_mqtt(settingsPath=path)
    new = _mqtt_sink(path, envelopes=False, skip_unused=False)
    new_skip = _mqtt_sink(path, envelopes=False, skip_unused=True)
    unused = _unused_topics(old.settings)

    for line in _lines():
        for client in (old.mqttClient, new.client, new_skip.client):
            client.published.clear()
        e_old = _run(old, lambda: old.process_line(line))
        e_new = _run(new, lambda: new.publish_line(line))
        e_skip = _run(new_skip, lambda: new_skip.publish_line(line))
        assert e_new == e_old, line
        assert e_skip == e_old, line
        assert _without_leaf_aux_mqtt(new.client.published) == old.mqttClient.published, line

        expected = [p for p in old.mqttClient.published if p[0] not in unused]
        got = _without_leaf_aux_mqtt(new_skip.client.published)
        if got != expected:
            # The one way they may differ: an Unused channel whose legacy topic raised in
            # the old code (a missing key) and so hid everything after it. Skipping it
            # lets the rest through, which is better, and the extra topics must be ones
            # the old code would otherwise have sent.
            assert [p for p in got if p[0] in unused] == [], line
            assert all(p in got for p in expected), line
    capsys.readouterr()


def _tasmota_pulse_subnodes(config):
    """Pulse subnodes that are Tasmota plugs (a 'tasmota' key), as strings."""
    import yaml
    with open(config) as f:
        pulse = (yaml.safe_load(f) or {}).get("pulse") or {}
    return {str(sub) for sub, node in pulse.items() if isinstance(node, dict) and node.get("tasmota")}


def _without_tasmota_unused(points, line, tasmota):
    """The one intended difference: a Tasmota plug's Unused pulse channels are not written
    to Influx (emon_decoder._pulse, owner 20 Nov 2026). Every other point must match."""
    fields = line.split(",")
    if fields[0] != "pulse3" or len(fields) < 2 or fields[1] not in tasmota:
        return points
    sub = fields[1]
    return [p for p in points
            if not (p[1].startswith((f"power,sensor=power/{sub}/", f"pulse,sensor=pulse/{sub}/"))
                    and ",sensorName=Unused " in p[1])]


@pytest.mark.parametrize("config", CONFIGS, ids=[_config_id(c) for c in CONFIGS])
def test_influx_points_are_unchanged(fakes, tmp_path, config, capsys):
    path = _settings_dir(tmp_path, config)
    tasmota = _tasmota_pulse_subnodes(config)
    old = emon_influx_legacy.emon_influx(settingsPath=path, batchProcess=False)
    new = InfluxSink(FakeWriteApi(), settings=EmonSettings(path))
    for line in _lines():
        old.write_api.lines.clear()
        new.write_api.lines.clear()
        assert _run(new, lambda: new.write_line(WHEN, line)) == \
            _run(old, lambda: old.process_line(WHEN, line)), line
        assert _without_leaf_aux_influx(new.write_api.lines) ==             _without_tasmota_unused(old.write_api.lines, line, tasmota), line
    capsys.readouterr()


@pytest.mark.parametrize("config", CONFIGS, ids=[_config_id(c) for c in CONFIGS])
def test_envelopes_are_well_formed_named_and_unique(fakes, tmp_path, config, capsys):
    path = _settings_dir(tmp_path, config)
    new = _mqtt_sink(path, envelopes=True, skip_unused=True)
    config_msgs = [p for p in new.client.published if p[0] == emon_feed.CONFIG_TOPIC]
    assert len(config_msgs) == 1 and config_msgs[0][3] is True, "emon/config, retained, at start"
    doc = json.loads(config_msgs[0][1])
    assert doc["file"] == "emon_config.yml" and isinstance(doc["settings"], dict)
    assert new.client.on_connect == new.on_connect, "start() hands paho the reconnect hook"
    new.client.published.clear()
    new.on_connect(new.client, None, {}, 0)   # paho calls this on every reconnect
    assert [(p[0], p[3]) for p in new.client.published] == [(emon_feed.CONFIG_TOPIC, True)], \
        "and again on reconnect, for a broker that lost its retained messages"

    catalogue = emon_feed.Catalogue()
    for line in _lines():
        new.client.published.clear()
        _run(new, lambda: new.publish_line(line))
        envelopes = [p for p in new.client.published if p[0].startswith("emon/")]
        topics = [p[0] for p in envelopes]
        assert len(topics) == len(set(topics)), f"two readings share a topic: {line}"
        for topic, payload, qos, retain in envelopes:
            assert retain is True, topic
            reading = emon_feed.parse(topic, payload)
            assert reading is not None and reading.topic == topic, topic
            assert reading.name and reading.name != "Unused", topic
            assert reading.t == T_FIXED, topic
            catalogue.add(reading)
    # Across every line, one name never means two channels.
    assert catalogue.duplicates == {}
    capsys.readouterr()


def test_imu_axes_take_their_names_from_the_config():
    """Which way each axis points is a fact about how the sensor was mounted, so it is
    named in emon_config (imu axis0/1/2) and travels in every envelope. Without those
    keys the name is the index, as it always was."""
    from pyemonlib import emon_decoder
    line = "imu,0,0.1,0.2,0.3,0.4,0.5,0.6,700,800,900,180.0"

    unnamed = {0: {"name": "IMU Sensor"}}
    names = [e.reading.name for e in emon_decoder.decode(line, unnamed, T_FIXED)
             if e.reading is not None and e.reading.field == "acc"]
    assert names == ["acc 0", "acc 1", "acc 2"]

    named = {0: {"name": "IMU Sensor", "axis0": "fore-aft",
                 "axis1": "port-starboard", "axis2": "vertical"}}
    emissions = [e for e in emon_decoder.decode(line, named, T_FIXED)
                 if e.reading is not None]
    acc = [e.reading.name for e in emissions if e.reading.field == "acc"]
    assert acc == ["acc fore-aft", "acc port-starboard", "acc vertical"]

    # The field stays in front, or acc, mag and gyro would share three names and
    # DESIGN 5 makes a duplicate name a lint error.
    gyro = [e.reading.name for e in emissions if e.reading.field == "gyro"]
    assert gyro == ["gyro fore-aft", "gyro port-starboard", "gyro vertical"]
    assert len({e.reading.name for e in emissions}) == len(emissions)

    # The legacy topics are indexed and unaffected: naming is an envelope-only change.
    topics = [e.mqtt()[0] for e in emissions if e.mqtt is not None]
    assert "imu/0/acc/0" in topics and "imu/0/gyro/2" in topics


def test_leaf3_carries_the_12v_battery_and_older_lines_do_not():
    """leaf3 adds the 12V auxiliary battery in 0.01 V, printed in volts. 0 is a car node
    that has not read it yet and gets no reading; leaf and leaf2 lines never have one."""
    from pyemonlib import emon_decoder, emonSuite
    ns = {0: {"name": "Leaf"}, 1: {"name": "Outlander"}}

    def aux(line):
        return [e for e in emon_decoder.decode(line, ns, T_FIXED)
                if e.reading is not None and e.reading.field == "auxBatteryVoltage"]

    found = aux("leaf3,1,113672,294,22,99,36720,10,150,12.66|00000010:-70")
    assert len(found) == 1
    r = found[0].reading
    assert (r.group, r.name, r.value, r.unit, r.kind) ==         ("Outlander", "auxBatteryVoltage", 12.66, "V", "voltage")
    assert found[0].mqtt() == ("leaf/auxBatteryVoltage/1", 12.66)
    # Influx: the float "voltage" measurement. "leaf"'s value field is an integer in every
    # site's Influx, which refuses a float there (27 Dec 2026).
    measurement, tags, value = found[0].influx()
    assert (measurement, dict(tags)["sensor"], value) == \
        ("voltage", "leaf/auxBatteryVoltage/1", 12.66)
    assert isinstance(value, float)
    assert aux("leaf3,0,113672,294,22,99,36720,10,150,0.00") == []
    assert aux("leaf2,0,160341,1,23,40,1615,1,0") == []
    assert aux("leaf,0,57876,77,36,64,11440,8") == []

    # The serial text round-trips through the C++ parser at 0.01 V.
    p = emonSuite.PayloadLeaf()
    assert emonSuite.EmonSerial.ParseLeafPayload("leaf3,0,1,2,3,4,5,6,7,13.9", p) == 3
    assert p.auxBatteryVoltage == 1390 and p.chargeTimeRemaining == 7


def test_the_sample_covers_every_payload_type():
    from pyemonlib import emon_decoder
    nodes = {line.split(",", 1)[0].rstrip("0123456789") for line in _lines()}
    assert set(emon_decoder.DECODERS) <= nodes
