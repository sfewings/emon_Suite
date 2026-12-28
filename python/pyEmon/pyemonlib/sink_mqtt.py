"""Publish decoded emissions to MQTT: legacy topics, envelopes and emon/config (DESIGN 4.2).

Takes any client with paho's publish(topic, payload, qos, retain) signature and imports
nothing from paho itself, so it can be tested with a fake.

A bridge (emonSerialToMQTT, emonGPSDToMQTT, emonTasmotaToMQTT, emonCSVToMQTT, the race
app's replay) makes a paho client and an EmonSettings, gives both to MqttSink, sets
client.on_connect = sink.on_connect, and hands each line to publish_line. That is what
the emon_mqtt class did until PLAN 4c removed it, and publish_line does it the same way.
"""

from __future__ import annotations

import json
import os
from typing import Any, Callable, Iterable, Mapping, Optional

from pyemonlib import emon_decoder
from pyemonlib.emon_decoder import Emission
from pyemonlib.emon_feed import CONFIG_TOPIC, envelope_json


def _env_flag(name: str, default: str = "1") -> bool:
    return os.environ.get(name, default).strip().lower() not in ("0", "false", "no", "off")


def envelopes_enabled_by_default() -> bool:
    """EMON_ENVELOPES=0 in a container's environment turns the emon/... topics off."""
    return _env_flag("EMON_ENVELOPES")


def skip_unused_by_default() -> bool:
    """EMON_SKIP_UNUSED=0 publishes legacy topics for channels named Unused, as before."""
    return _env_flag("EMON_SKIP_UNUSED")


LOG_TOPIC = "EmonLog"     # every line as received; emon_mqtt_to_influx and _to_log read it


def _is_int(s: str) -> bool:
    if s[:1] in ("-", "+"):
        return s[1:].isdigit()
    return s.isdigit()


class MqttSink:
    def __init__(self, client: Any, envelopes: Optional[bool] = None, legacy: bool = True,
                 skip_unused: Optional[bool] = None, log: Callable[[str], None] = print,
                 settings: Any = None):
        """settings: an emon_settings.EmonSettings, needed by publish_line, on_connect and
        publish_current_config. publish and publish_config work without one."""
        self.client = client
        self.envelopes = envelopes_enabled_by_default() if envelopes is None else envelopes
        self.skip_unused = skip_unused_by_default() if skip_unused is None else skip_unused
        self.legacy = legacy
        self.log = log
        self.settings = settings

    def start(self, server: str = "localhost", port: int = 1883, keepalive: int = 120) -> None:
        """Connect the client, start its network thread and publish emon/config, as a
        bridge does at start. on_connect publishes emon/config again on each reconnect."""
        self.client.on_connect = self.on_connect
        self.client.connect(server, port, keepalive)
        self.client.loop_start()
        self.publish_current_config()

    def stop(self) -> None:
        self.client.loop_stop()
        self.client.disconnect()

    def publish_line(self, line: str) -> None:
        """One emon line, as a bridge received it: decoded and published, then the line
        itself on EmonLog. Raises ValueError, publishing nothing, for a line that is
        malformed or names a node type emon_config does not have.

        First picks up a changed settings file, and publishes emon/config if it did.
        """
        if self.settings.check_and_reload_settings():
            self.publish_current_config()

        fields = line.split(",", 2)
        node = fields[0].rstrip("0123456789")
        if len(fields) < 3 or not _is_int(fields[1]):
            raise ValueError(f"Invalid line format: {line}")
        if node not in self.settings.get_current_nodes():
            raise ValueError(f"No current configuration for node: {node} in line: {line}")
        if node != "other" and node not in emon_decoder.DECODERS:
            raise ValueError(f"Unknown device: {node} in line: {line}")

        if node == "other":
            print(line)
        else:
            emissions = emon_decoder.decode(line, self.settings.get_settings()[node])
            self.publish(emissions, context=f"{node}Exception {line}")
        self.client.publish(LOG_TOPIC, line)

    def publish_current_config(self) -> None:
        """emon/config from the settings this sink was given."""
        self.publish_config(self.settings.get_settings(), self.settings.get_current_settings_file())

    def on_connect(self, client: Any, userdata: Any, flags: Any, rc: Any, properties: Any = None) -> None:
        """For paho's on_connect, either callback API. emon/config again on every
        reconnect: a broker without persistence loses retained messages when it restarts."""
        print(f"MQTT: connected with result code {rc}")
        self.publish_current_config()

    def publish(self, emissions: Iterable[Emission], context: str = "") -> None:
        """Legacy topics first, exactly as before; then the envelopes, retained.

        The legacy lane stops at the first exception, as the old per-type functions did
        (see emon_decoder). The envelope lane does not depend on it: canonical readings
        never raise, so a channel missing from emon_config no longer hides the rest.

        Channels named Unused get no envelope, and with skip_unused no legacy topic
        either. That is the one intended change to the legacy topics (DESIGN 4.2).
        """
        emissions = list(emissions)
        if self.legacy:
            for emission in emissions:
                if emission.mqtt is None or (self.skip_unused and emission.unused):
                    continue
                try:
                    out = emission.mqtt()
                    if out is not None:
                        self.client.publish(*out)
                except Exception as ex:  # the old code swallowed and printed, per message
                    self.log(f"MQTT:{context} - {ex}")
                    break
        if self.envelopes:
            for emission in emissions:
                if emission.reading is None:
                    continue
                try:
                    self.client.publish(emission.reading.topic, envelope_json(emission.reading),
                                        retain=True)
                except Exception as ex:
                    self.log(f"MQTT envelope:{context} - {ex}")

    def publish_config(self, settings: Mapping, filename: Optional[str]) -> None:
        """The active settings file, retained, so any consumer can see every name."""
        if not self.envelopes:
            return
        doc = {"file": os.path.basename(filename) if filename else None, "settings": settings}
        try:
            self.client.publish(CONFIG_TOPIC, json.dumps(doc, default=str, separators=(",", ":")),
                                retain=True)
        except Exception as ex:
            self.log(f"MQTT config - {ex}")
