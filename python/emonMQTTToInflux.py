import argparse
import datetime
import pytz
from pyemonlib import sink_influx
from pyemonlib.emon_settings import EmonSettings
import paho.mqtt.client as mqtt

# The callback function of connection
def on_connect(client, userdata, flags, rc):
    print(f"Connected with result code {rc}")
    client.subscribe("EmonLog/#")
    
# The callback function for received message
def on_message(client, settings, msg):
    line = msg.payload.decode("utf-8")
    time = datetime.datetime.now(pytz.utc)
    #print(f"command{node}, time {time}, settings {settings[node]}")
    try:
        settings.write_line(time, line)
    except Exception as e:
        print(f"Error processing line: {e}")
    print( line )

def subscribe_mqtt( mqttServer, emonInflux ):   

    mqttClient = mqtt.Client()
    mqttClient.user_data_set( emonInflux )

    mqttClient.on_connect = on_connect
    mqttClient.on_message = on_message
    mqttClient.connect(mqttServer, 1883, 60)
    mqttClient.loop_forever()

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Subscribe to MQTT emon messages and parse to Influx")
    parser.add_argument("-m", "--MQTT", help= "IP address of MQTT server", default="localhost")
    parser.add_argument("-s", "--settingsPath", help= "Path to emon_config.yml containing emon configuration", default="/share/emon_Suite/python/emon_config.yml")
    parser.add_argument("-i", "--influx", help= "IP address of influxDB server", default="localhost")
    args = parser.parse_args()
    mqttServer = str(args.MQTT)

    url = f"http://{args.influx}:8086"
    _client, write_api = sink_influx.connect(url, batch=False)
    emonInflux = sink_influx.InfluxSink(write_api, settings=EmonSettings(args.settingsPath))

    subscribe_mqtt(mqttServer, emonInflux)
