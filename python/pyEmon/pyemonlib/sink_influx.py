"""Write decoded emissions to InfluxDB with the tags emon_influx always used (DESIGN 4.1).

Measurement and tags come from each emission's legacy Influx part, so every existing
Grafana query keeps working. Takes any write_api with influxdb_client's
write(bucket=, record=) signature.

emonMQTTToInflux and emonLogToInflux open a client with connect(), give its write_api and
an EmonSettings to InfluxSink, and hand each line to write_line. That is what the
emon_influx class did until PLAN 4c removed it, and write_line does it the same way.
"""

from __future__ import annotations

from typing import Any, Callable, Iterable

from influxdb_client import InfluxDBClient, Point
from influxdb_client.client.write_api import WriteOptions

from pyemonlib import emon_decoder
from pyemonlib.emon_decoder import Emission

BUCKET = "sensors"


def connect(url: str = "http://localhost:8086", batch: bool = False):
    """An InfluxDB client and its write_api, as the bridges have always opened them.
    batch: large, slow batches for importing log files; otherwise small, quick ones for
    live data. Close the write_api, then the client, to flush what is pending."""
    client = InfluxDBClient(url, token="my-token", org="my-org")
    if batch:
        options = WriteOptions(batch_size=50_000, flush_interval=10_000)
    else:
        options = WriteOptions(batch_size=50, flush_interval=10)
    return client, client.write_api(write_options=options)


class InfluxSink:
    def __init__(self, write_api: Any, bucket: str = BUCKET, log: Callable[[str], None] = print,
                 settings: Any = None):
        """settings: an emon_settings.EmonSettings, needed by write_line."""
        self.write_api = write_api
        self.bucket = bucket
        self.log = log
        self.settings = settings

    def write_line(self, time: Any, line: str, line_number: int = -1) -> None:
        """One emon line, received or logged at `time` (an aware datetime): decoded and
        written. Raises ValueError, writing nothing, for a node type emon_config does not
        have. First switches to the settings file in force at `time`, if that changed.
        line_number, from a log file, goes into the error messages."""
        self.settings.check_and_reload_settings_by_time(time)

        node = line.split(",", 1)[0].rstrip("0123456789")
        if node not in self.settings.get_current_nodes():
            raise ValueError(f"No current configuration for node: {node} in line: {line}")
        if node != "other" and node not in emon_decoder.DECODERS:
            raise ValueError(f"Unknown device: {node} in line: {line}")
        if node == "other":
            print(line)
            return
        t = time.timestamp() if hasattr(time, "timestamp") else None
        emissions = emon_decoder.decode(line, self.settings.get_settings()[node], t)
        context = f"{node}Exception {line}" if line_number == -1 else \
            f"{node}Exception:{line_number}, {line}"
        self.write(emissions, time, context=context)

    def write(self, emissions: Iterable[Emission], time: Any, context: str = "") -> None:
        """In order, stopping at the first exception, as the old per-type functions did."""
        for emission in emissions:
            if emission.influx is None:
                continue
            try:
                out = emission.influx()
                if out is None:
                    continue
                measurement, tags, value = out
                point = Point(measurement)
                for key, tag in tags:
                    point = point.tag(key, tag)
                point = point.field("value", value).time(time)
                self.write_api.write(bucket=self.bucket, record=point)
            except Exception as ex:
                self.log(f"{context} - {ex}")
                break
