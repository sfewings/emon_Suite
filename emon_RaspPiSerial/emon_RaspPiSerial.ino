//------------------------------------------------------------------------------------------------------------------------------------------------
//emon_RaspPiSerial. Receive each packet from an emon group and write to Serial for RaspbeerryPi input
//-------------------------------------------------------------------------------------------------------------------------------------------------
#include <avr/wdt.h>    //watchdog timer

#include <EmonShared.h>
#include <SPI.h>

//#define LORA_RF95

#ifdef LORA_RF95
	//Note: Use board config Moteino 8MHz for the Lora 8MHz boards
	#include <RH_RF95.h>
	RH_RF95 g_rfRadio;
	#define RADIO_BUF_LEN   RH_RF95_MAX_PAYLOAD_LEN
	#define LED_PIN 		9
#else
	#include <RH_RF69.h>
	RH_RF69 g_rfRadio;
	#define RADIO_BUF_LEN   RH_RF69_MAX_MESSAGE_LEN
	#define LED_PIN 		9
	#define RFM69_RST     	4
#endif

//#define HOUSE_BANNER
#define BOAT_BANNER
#ifdef HOUSE_BANNER
    #define NETWORK_FREQUENCY 915.0
#elif defined(BOAT_BANNER)
    #define NETWORK_FREQUENCY 914.0
#endif


void SetLed(uint8_t val)
{
	pinMode(LED_PIN, OUTPUT);
	digitalWrite(LED_PIN, val );
}


//--------------------------------------------------------------------------------------------
// Setup
//--------------------------------------------------------------------------------------------
void setup () 
{
	SetLed(HIGH);
	Serial.begin(9600);
	delay(1000);
	Serial.println(F("Fewings Serial output for RaspberryPi"));

#ifndef LORA_RF95
	pinMode(RFM69_RST, OUTPUT);
	digitalWrite(RFM69_RST, LOW);
	delay(1);
	digitalWrite(RFM69_RST, HIGH);
	delay(10);
	delay(10);
#endif

	if (!g_rfRadio.init())
		Serial.println("rf radio init failed");
	if (!g_rfRadio.setFrequency(NETWORK_FREQUENCY))
		Serial.println("rf setFrequency failed");
	g_rfRadio.setHeaderId(BASE_JEENODE);
	Serial.print("RF69 initialise node: ");
	Serial.print(TEMPERATURE_JEENODE);
	Serial.print(" Freq: ");Serial.print(NETWORK_FREQUENCY,1); Serial.println("MHz");

	EmonSerial::PrintRainPayload(NULL);
	EmonSerial::PrintBasePayload(NULL);
	EmonSerial::PrintPulsePayload(NULL);
	EmonSerial::PrintDispPayload(NULL);
	EmonSerial::PrintTemperaturePayload(NULL);
	EmonSerial::PrintHWSPayload(NULL);
	EmonSerial::PrintWaterPayload(NULL);
	EmonSerial::PrintScalePayload(NULL);
	EmonSerial::PrintBatteryPayload(NULL);
	EmonSerial::PrintInverterPayload(NULL);
	EmonSerial::PrintBeehivePayload(NULL);
	EmonSerial::PrintAirQualityPayload(NULL);
	EmonSerial::PrintLeafPayload(NULL);
	EmonSerial::PrintGPSPayload(NULL);
	EmonSerial::PrintPressurePayload(NULL);
	EmonSerial::PrintDalyBMSPayload(NULL);
	EmonSerial::PrintSevConPayload(NULL);
	EmonSerial::PrintAnemometerPayload(NULL);
	EmonSerial::PrintCalibrationPayload(NULL);

#ifndef LORA_RF95
	// The encryption key has to be the same as the one in the client
	uint8_t key[] = { 0x01, 0x02, 0x03, 0x04, 0x05, 0x06, 0x07, 0x08,
	 				0x01, 0x02, 0x03, 0x04, 0x05, 0x06, 0x07, 0x08};
	g_rfRadio.setEncryptionKey(key);
#endif
  	wdt_enable(WDTO_8S);

	SetLed(LOW);
}

#define SERIAL_OUT(NAME, PAYLOAD)\
		Payload##NAME* pPayload = (Payload##NAME*)data; \
		EmonSerial::Print##NAME##PAYLOAD(pPayload);\


void loop () 
{
	volatile uint8_t *data = NULL;
	uint8_t len = 0;
	int node_id = 0;

    wdt_reset();

	if(g_rfRadio.available())
	{
		//read the nodeID early to prevent overwriting before the buffer is read
		node_id = g_rfRadio.headerId();

		SetLed(HIGH);
		uint8_t buf[RADIO_BUF_LEN];
		memset(buf, 0, RADIO_BUF_LEN);

		len = sizeof(buf);
		if (g_rfRadio.recv(buf, &len))
		{
			//RH_RF95::printBuffer("Received: ", buf, len);
			//Serial.print("Got request: ");
			//Serial.print((char*)buf);
			Serial.print("RSSI: ");
			Serial.println(g_rfRadio.lastRssi(), DEC);

			data = buf;

			if (node_id == BASE_JEENODE && len == sizeof(PayloadBase))		
			{
				SERIAL_OUT(Base, Payload);
			}
			if (node_id == PULSE_JEENODE && len == sizeof(PayloadPulse))
			{
				SERIAL_OUT(Pulse, Payload);
			}
			if (node_id == TEMPERATURE_JEENODE && len == sizeof(PayloadTemperature))
			{
				SERIAL_OUT(Temperature, Payload);
			}
			if (node_id == HWS_JEENODE  && len == sizeof(PayloadHWS))
			{
				SERIAL_OUT(HWS, Payload);
			}
			if (node_id == RAIN_NODE  && len == sizeof(PayloadRain))
			{
				SERIAL_OUT(Rain, Payload);
			}
			if (node_id == DISPLAY_NODE && len == sizeof(PayloadDisp))
			{
				SERIAL_OUT(Disp, Payload);
			}
			if (node_id == WATERLEVEL_NODE)
			{
				PayloadWater* pPayload = (PayloadWater*)data;
				int packedSize = EmonSerial::UnpackWaterPayload((byte*)pPayload, pPayload);
				if( len == packedSize)
				{
					EmonSerial::PrintWaterPayload(pPayload);
				}
			}
			if (node_id == SCALE_NODE  && len == sizeof(PayloadScale))
			{
				SERIAL_OUT(Scale, Payload);
			}
			if (node_id == BATTERY_NODE && len == sizeof(PayloadBattery)-2)		//no crc
			{
				//older BatteryNode without CRC
				SERIAL_OUT(Battery, Payload);
			}
			if (node_id == BATTERY_NODE && len == sizeof(PayloadBattery))		//has crc
			{
				PayloadBattery* pPayload = (PayloadBattery*)data;
				if(pPayload->crc == EmonSerial::CalcCrc((const void *) data, sizeof(PayloadBattery)-2) )
				{
					EmonSerial::PrintBatteryPayload(pPayload);
				}
				else
				{
					Serial.print(F("Battery - Bad CRC. Payload CRC="));
					Serial.print(pPayload->crc);
					Serial.print(F(", calculated CRC="));
					Serial.println( EmonSerial::CalcCrc((const void *) data, sizeof(PayloadBattery)-2) );
				}
			}
			if (node_id == INVERTER_NODE  && len == sizeof(PayloadInverter))
			{
				SERIAL_OUT(Inverter, Payload);
			}
			if (node_id == BEEHIVEMONITOR_NODE  && len == sizeof(PayloadBeehive) )
			{
				SERIAL_OUT(Beehive, Payload);
			}
			if (node_id == AIRQUALITY_NODE  && len == sizeof(PayloadAirQuality))
			{
				SERIAL_OUT(AirQuality, Payload);
			}
			if (node_id == LEAF_NODE  && (len == sizeof(PayloadLeaf) || len == PAYLOAD_LEAF_V2_SIZE))	//v2 size from an unflashed car node: buf was zeroed, so auxBatteryVoltage reads 0 (unknown)
			{
				SERIAL_OUT(Leaf, Payload);
			}
			if (node_id == GPS_NODE  && len == sizeof(PayloadGPS))
			{
				SERIAL_OUT(GPS, Payload);
			}
			if (node_id == PRESSURE_NODE  && len == sizeof(PayloadPressure))
			{
				SERIAL_OUT(Pressure, Payload);
			}
			if (node_id == DALY_BMS_NODE  && len == sizeof(PayloadDalyBMS)-2)
			{
				//older DalyBMS without CRC
				SERIAL_OUT(DalyBMS, Payload);
			}
			if (node_id == DALY_BMS_NODE && len == sizeof(PayloadDalyBMS))		//has crc
			{
				PayloadDalyBMS* pPayload = (PayloadDalyBMS*)data;
				if(pPayload->crc == EmonSerial::CalcCrc((const void *) data, sizeof(PayloadDalyBMS)-2) )
				{
					EmonSerial::PrintDalyBMSPayload(pPayload);
				}
				else
				{
					Serial.print(F("DalyBMS - Bad CRC"));
					Serial.print(pPayload->crc);
					Serial.print(F(", calculated CRC="));
					Serial.println( EmonSerial::CalcCrc((const void *) data, sizeof(PayloadBattery)-2) );
				}
			}
			if (node_id == SEVCON_CAN_NODE  && len == sizeof(PayloadSevCon))
			{
				SERIAL_OUT(SevCon, Payload);
			}
			if (node_id == ANEMOMETER_NODE  && len == sizeof(PayloadAnemometer))
			{
				SERIAL_OUT(Anemometer, Payload);
			}
			if (node_id == IMU_NODE && len == sizeof(PayloadIMU))
			{
				SERIAL_OUT(IMU, Payload);
			}
			if (node_id == CALIBRATION_NODE && len == sizeof(PayloadCalibration))
			{
				//Relay of a sensor calibration capture, so a masthead unit can be
				//calibrated in situ without a serial cable. Redirect this serial output
				//to a file and feed it to calibrate4.py. The "RSSI:" lines above and any
				//other traffic interleaved with it are ignored by that script.
				SERIAL_OUT(Calibration, Payload);
			}
		}

		//read the time basePayload 
		if (Serial.available())
		{
			char sendBuf[100];
			memset(sendBuf, 0, 100);
			PayloadBase basePayload;
			Serial.readBytesUntil('\0', sendBuf, 100);
			if (EmonSerial::ParseBasePayload(sendBuf, &basePayload) )
			{
				g_rfRadio.send((const uint8_t*) &basePayload, sizeof(basePayload));
				if( g_rfRadio.waitPacketSent() )
				{
					Serial.println(F("BasePayload with time sent"));
					EmonSerial::PrintBasePayload(&basePayload);  //send it back down the serial line
				}
				else
				{
					Serial.println(F("No packet sent"));
				}
			}
		}

		SetLed(LOW);
	}
} 
