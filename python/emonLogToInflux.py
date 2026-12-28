import os
import datetime
import argparse

import pytz

from pyemonlib import sink_influx
from pyemonlib.emon_settings import EmonSettings


def replace_at_position_with_comma(line, position):
    s = list(line)
    s[position] = ','
    return ''.join(s)


def process_file(sink, path):
    """Every line of one daily log file (dd/mm/yyyy hh:mm:ss,<emon line>, Perth time) to Influx."""
    try:
        local = pytz.timezone("Australia/Perth")
        f = open(path, "r")
        num_lines = sum(1 for line in f)
        lineNumber = 0
        currentPercent = 0
        f.seek(0)
        for line in f:
            try:
                lineNumber = lineNumber+1
                colonPositionAfterDateTime = line[19:].find(":")
                if(colonPositionAfterDateTime != -1):     # 20190314.TXT to 20190624.TXT used : to separate node name from values
                    line = replace_at_position_with_comma(line, colonPositionAfterDateTime+19)
                if (line[19] != ',' and line[19] == ' '): # 20211231.TXT to 20220116.TXT had a space instead of comma after the date-time
                    line = replace_at_position_with_comma(line, 19)
                date_node_line = line.split(',',2)
                dateStr = date_node_line[0]
                line = date_node_line[1] + ',' + date_node_line[2]
                time = datetime.datetime.now()
                if("rain" in date_node_line[2]):
                    continue    # skip rain,rain,txCount,temperature,supplyV|ms_since_last_pkt
                if( " AM" in dateStr or" PM" in dateStr  ):
                    time = datetime.datetime.strptime(dateStr, "%d/%m/%Y %I:%M:%S %p")
                else:
                    time = datetime.datetime.strptime(dateStr, "%d/%m/%Y %H:%M:%S")
                local_dt = local.localize(time, is_dst=None)
                utc_dt = local_dt.astimezone(pytz.utc)
                sink.write_line(utc_dt, line, lineNumber)
                if(int(lineNumber/num_lines*100)>currentPercent):
                    currentPercent = int(lineNumber/num_lines*100)
                    print( f"{currentPercent}%", end='\r' )
            except Exception as ex:
                print(f"Exception in process_file {line}:{lineNumber} - {ex}")

    except Exception as ex:
        print(f"Exception in process_file - {ex}")


def process_files(path, fromFile="", toFile="", influxURL="", settingsPath = ""):
    client, write_api = sink_influx.connect(influxURL, batch=True)
    sink = sink_influx.InfluxSink(write_api, settings=EmonSettings(settingsPath))

    try:
        files = os.listdir(path)
        files.sort()

        start    = 0
        end = len(files)
        if( len(fromFile) != 0 ):
            start  = files.index(fromFile)
        if( len(toFile) != 0 ):
            end = files.index(toFile)+1
        
        for i in range(start, end):
            file = files[i]
            if file.endswith(".TXT"):
                print(f"{datetime.datetime.now()}, {i-start} of {end-start}, {file}")
                process_file(sink, os.path.join(path,file))
    finally:
        # Ensure all batches are flushed and written to influxdb before exiting
        print("Flushing and closing InfluxDB connection...")
        write_api.close()
        client.close()

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Import emon log.TXT files to Influx")
    parser.add_argument("--fromFile", help= "the start text file to import from", default="")
    parser.add_argument("--toFile", help= "the last text file to import from", default="")
    parser.add_argument("-i", "--influx", help= "IP address of influxDB server", default="localhost")
    parser.add_argument("-s", "--settingsPath", help= "Path to emon_config.yml containing emon configuration", default="/share/emon_Suite/python/emon_config.yml")
    parser.add_argument("path", help= "Input folder to read .TXT files from", default="/share/Input")
    args = parser.parse_args()

    influxURL = f"http://{args.influx}:8086"
    
    process_files(str(args.path) , str(args.fromFile), str(args.toFile), influxURL, str(args.settingsPath))
