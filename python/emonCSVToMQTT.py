import argparse
import datetime
import time
import os
import yaml
import paho.mqtt.client as mqtt
from pyemonlib.emon_settings import EmonSettings
from pyemonlib.sink_mqtt import MqttSink


def check_int(s):
    """Check if a string is an integer"""
    if s[0] in ('-', '+'):
        return s[1:].isdigit()
    return s.isdigit()


def writeLog(logPath, line):
    """Write log message with timestamp"""
    current_time = datetime.datetime.now()
    logLine = f"{current_time.strftime('%d/%m/%Y %H:%M:%S')},{line}"
    print(logLine)
    if os.path.exists(logPath):
        filePath = f"{logPath}/{current_time.strftime('%Y%m%d_emonCSVToMQTT.TXT')}"
        with open(filePath, "a+", encoding='utf-8') as f:
            f.write(logLine)
            f.write('\n')


def parse_timestamp(timestamp_str):
    """Parse timestamp string in format DD/MM/YYYY HH:MM:SS"""
    return datetime.datetime.strptime(timestamp_str, '%d/%m/%Y %H:%M:%S')


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Read CSV file and publish to MQTT")
    parser.add_argument("-f", "--file", help="Path to CSV input file", required=True)
    parser.add_argument("-s", "--settingsPath", help="Path to emon_config.yml containing emon configuration", 
                        default="/share/emon_Suite/python/emon_config.yml")
    parser.add_argument("-l", "--logPath", help="Path to log directory", 
                        default="/share/Output/emonCSVToMQTT")
    parser.add_argument("-m", "--MQTT", help="IP address of MQTT server", default="localhost")
    parser.add_argument("-x", "--speed", help="Playback speed multiplier (e.g. 10 = 10x faster, 0.5 = half speed)",
                        type=float, default=1.0)
    parser.add_argument("-o", "--offset", help="Start offset in H:MM or HH:MM format (e.g. 1:10 = skip 1 hour 10 minutes into file)",
                        type=str, default=None)
    args = parser.parse_args()

    mqttServer = str(args.MQTT)
    csvFile = str(args.file)
    logPath = str(args.logPath)
    playbackSpeed = args.speed

    if playbackSpeed <= 0:
        print("Error: Speed multiplier must be greater than 0")
        exit(1)

    # Parse offset time if provided
    offsetSeconds = 0
    if args.offset:
        try:
            offset_parts = args.offset.split(':')
            if len(offset_parts) != 2:
                raise ValueError("Expected H:MM or HH:MM format")
            offsetSeconds = int(offset_parts[0]) * 3600 + int(offset_parts[1]) * 60
        except (ValueError, IndexError) as e:
            print(f"Error: Invalid offset format '{args.offset}'. Use H:MM or HH:MM (e.g. 1:10)")
            exit(1)

    speedLabel = f"{playbackSpeed}x speed" if playbackSpeed != 1.0 else "real-time"
    offsetLabel = f", offset: {args.offset}" if args.offset else ""
    writeLog(logPath, f"Starting emonCSVToMQTT with file: {csvFile}, MQTT: {mqttServer}, playback: {speedLabel}{offsetLabel}")

     # Create MQTT instance
    try:
        emonMQTT = MqttSink(mqtt.Client(), settings=EmonSettings(args.settingsPath))
        emonMQTT.start(mqttServer, 1883)
        writeLog(logPath, f"Connected to MQTT server at {mqttServer}")
    except Exception as e:
        writeLog(logPath, f"Error connecting to MQTT: {str(e)}")
        exit(1)

    # Read and process CSV file
    try:
        with open(csvFile, 'r', encoding='utf-8') as f:
            lines = f.readlines()
        
        if not lines:
            writeLog(logPath, "CSV file is empty")
            exit(1)

        previous_timestamp = None
        start_after_timestamp = None
        skipping = offsetSeconds > 0

        for line_num, line in enumerate(lines, 1):
            line = line.rstrip('\r\n')
            if not line.strip():
                continue  # Skip empty lines
            
            try:
                # Parse the line: timestamp,device_name,data...:RSSI
                parts = line.split(',', 2)
                
                if len(parts) < 3:
                    writeLog(logPath, f"Line {line_num}: Invalid format - {line}")
                    continue
                
                timestamp_str = parts[0]
                device_data = parts[1] + ',' + parts[2]
                
                # Parse timestamp
                current_timestamp = parse_timestamp(timestamp_str)

                # Calculate start timestamp on first valid line
                if skipping and start_after_timestamp is None:
                    start_after_timestamp = current_timestamp + datetime.timedelta(seconds=offsetSeconds)
                    writeLog(logPath, f"Skipping to {start_after_timestamp.strftime('%d/%m/%Y %H:%M:%S')}")

                # Skip lines until we reach the offset time
                if skipping:
                    if current_timestamp < start_after_timestamp:
                        continue
                    else:
                        skipping = False
                        writeLog(logPath, f"Resuming playback at {current_timestamp.strftime('%d/%m/%Y %H:%M:%S')}")

                # If not the first line, wait for the time difference
                if previous_timestamp is not None:
                    time_diff = (current_timestamp - previous_timestamp).total_seconds()
                    if time_diff > 0:
                        sleep_time = time_diff / playbackSpeed
                        writeLog(logPath, f"Waiting {sleep_time:.1f}s (original: {time_diff}s at {playbackSpeed}x)")
                        time.sleep(sleep_time)
                    elif time_diff < 0:
                        writeLog(logPath, f"Warning: Line {line_num} has earlier timestamp than previous line")
                                
                writeLog(logPath, f"Processing: {line}")
                emonMQTT.publish_line(device_data)
                
                previous_timestamp = current_timestamp
                
            except ValueError as e:
                writeLog(logPath, f"Line {line_num}: Error parsing line - {str(e)}")
                writeLog(logPath, f"  Line content: {line}")
                continue
            except Exception as e:
                writeLog(logPath, f"Line {line_num}: Unexpected error - {str(e)}")
                writeLog(logPath, f"  Line content: {line}")
                continue
        
        writeLog(logPath, f"Successfully processed {len(lines)} lines from {csvFile}")
        
    except FileNotFoundError:
        writeLog(logPath, f"Error: CSV file not found - {csvFile}")
        exit(1)
    except Exception as e:
        writeLog(logPath, f"Error reading CSV file: {str(e)}")
        exit(1)
    
    writeLog(logPath, "emonCSVToMQTT completed successfully")
