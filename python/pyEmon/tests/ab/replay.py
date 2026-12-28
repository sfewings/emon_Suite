"""Feed recorded lines through MqttSink.publish_line, as emonSerialToMQTT does.

Runs inside an emon_serial_to_mqtt image (old or new), so it exercises that image's
installed pyemonlib. Lines may carry the 'dd/mm/yyyy hh:mm:ss,' prefix of the logs.
"""
import re
import sys
import time

import yaml


def open_bridge(broker, settings_path):
    """(publish_line, stop) from this image's pyemonlib: MqttSink since PLAN 4c, the
    emon_mqtt class before it, so the same script drives an old image and a new one."""
    from pyemonlib import sink_mqtt
    if hasattr(sink_mqtt.MqttSink, "publish_line"):
        import paho.mqtt.client as mqtt
        from pyemonlib.emon_settings import EmonSettings
        sink = sink_mqtt.MqttSink(mqtt.Client(), settings=EmonSettings(settings_path))
        sink.start(broker, 1883)
        return sink.publish_line, sink.stop
    from pyemonlib import emon_mqtt
    m = emon_mqtt.emon_mqtt(mqtt_server=broker, mqtt_port=1883, settingsPath=settings_path)
    return m.process_line, lambda: (m.mqttClient.loop_stop(), m.mqttClient.disconnect())

broker, settings_path, *files = sys.argv[1:]

def check_int(s):
    if s[0] in ('-', '+'):
        return s[1:].isdigit()
    return s.isdigit()

nodes = list(yaml.full_load(open(settings_path))) + ['base']
publish_line, stop = open_bridge(broker, settings_path)
time.sleep(1)

stamp = re.compile(r'^\d\d/\d\d/\d{4} \d\d:\d\d:\d\d,')
fed = errors = 0
for path in files:
    for raw in open(path, encoding='utf-8', errors='replace'):
        line = stamp.sub('', raw.rstrip('\r\n'))
        f = line.split(',', 2)
        if len(f) > 2 and f[0].rstrip('0123456789') in nodes and f[1] and check_int(f[1]):
            try:
                publish_line(line)
            except Exception as e:
                errors += 1
                print(f"Error processing line: {e}")
            fed += 1
            time.sleep(0.003)   # paho's queue is unbounded, but keep the broker comfortable
time.sleep(3)
stop()
print(f"REPLAY fed={fed} errors={errors}")
