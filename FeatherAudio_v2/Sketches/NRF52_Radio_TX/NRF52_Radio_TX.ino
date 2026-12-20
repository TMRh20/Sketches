#include <AutoAnalogAudio.h>
#include <nrf_to_nrf.h>

AutoAnalog aaAudio;
nrf_to_nrf radio;

uint8_t address[][6] = { "1Node", "2Node" };

#if defined(USE_TINYUSB)
    // Needed for Serial.print on non-MBED enabled or adafruit-based nRF52 cores
    #include "Adafruit_TinyUSB.h"
#endif

#define BUFFER_SIZE 254
/*********************************************************/
/* Tested with MAX98357A I2S breakout on XIAO 52840 Sense
/* BCLK connected to Arduino D1 (p0.03)
/* LRCK connected to Arduino D3 (p0.29)
/* DIN  connected to Arduino D5 (p0.05)
/* SD   connected to Arduino D6 (p1.11)
/*********************************************************/

void setup() {



  aaAudio.dinPin = A2;   // mic DATA
  aaAudio.clkPin = A0;   // mic CLK
  aaAudio.pwrPin = -1;

  aaAudio.I2S_PIN_LRCK = 28;  // Required - Set the SCK pin for I2S on the Feather Express 52840

  aaAudio.maxBufferSize = BUFFER_SIZE;  // Set max buffer size to limit memory use
  
  Serial.begin(115200);
  delay(3000);
    radio.begin();
  radio.setChannel(45);
  radio.setPayloadSize(BUFFER_SIZE);
  radio.setAutoAck(1);
  radio.setRetries(1,2);
  radio.setDataRate(NRF_2MBPS);
  radio.openWritingPipe(address[1]);
  radio.stopListening();


  aaAudio.begin(1,2);  //Setup aaAudio using PDM & I2S
  aaAudio.adcBitsPerSample = 16; // 16-bit samples input from PDM
  aaAudio.dacBitsPerSample = 16; // 16-bit samples output to I2S
  aaAudio.setSampleRate(32000);  // 32kHz
  
  pinMode(6, OUTPUT);  //Connected to SD pin of MAX98357A
  digitalWrite(6,HIGH);

}

void loop() {

  aaAudio.getADC(BUFFER_SIZE/2); // Get data from PDM microphone
  memcpy(aaAudio.dacBuffer16, aaAudio.adcBuffer16, BUFFER_SIZE); // Copy data into output buffer from input buffer

  aaAudio.feedDAC(0,BUFFER_SIZE/2); // Feed the data to I2S output
  radio.write(&aaAudio.dacBuffer16[0], BUFFER_SIZE);

}
