/*
 * Requires https://github.com/TMRh20/microDecoder library
 * Install via Arduino Library Manager
 */

#include <SD.h>
#include <AutoAnalogAudio.h>
#include "mp3.h" // decoder
#include "pcm.h"

mp3 MP3;
pcm audio;
AutoAnalog aaAudio;

/************ USER CONFIGURATION ***************/
const char* audioFilename = "/mp3/waitress.mp3";
String filePath = "/mp3/"; // Directory to look for mp3 files. Change to "/" to look in the root directory
uint8_t SD_CS_PIN = 2;     // Set this to your CS pin for the SD card/module

float volumeControl = 0.2;
#define AUDIO_BUFFER_SIZE 2048 // Should be a multiple of 64

// Buttons: wired between the pin and GND, using the internal pull-ups
#define NEXT_TRACK_PIN  9
#define VOLUME_UP_PIN   6
#define VOLUME_DOWN_PIN 5
#define DEBOUNCE_MS     50

/**********************************************/
File directory;
File myFile;
#define samplesPerQuery 64

// Whether each button was held down the last time we checked
bool nextWasDown = false;
bool volUpWasDown = false;
bool volDownWasDown = false;
uint32_t lastButtonCheck = 0;
/**********************************************/

void setup()
{

    Serial.begin(115200);
    // while (!Serial) delay(10);

    pinMode(NEXT_TRACK_PIN, INPUT_PULLUP);
    pinMode(VOLUME_UP_PIN, INPUT_PULLUP);
    pinMode(VOLUME_DOWN_PIN, INPUT_PULLUP);

    Serial.print("Init SD card...");
    if (!SD.begin(SD_CS_PIN)) {
        Serial.println("init failed!");
        return;
    }
    Serial.println("SD init ok");
    directory = SD.open("/mp3/");

    aaAudio.I2S_PIN_LRCK = 28; // Use different LRCK pin for Feather Express 52840
    aaAudio.maxBufferSize = AUDIO_BUFFER_SIZE;
    aaAudio.begin(0, 2);

    playAudio(audioFilename);
}

/**********************************************/

void loop()
{

    loadBuffer();
    handleButtons();

    // Control via Serial for testing
    if (Serial.available()) {
        char c = Serial.read();
        if (c == '=') {
            volumeUp();
        }
        else if (c == '-') {
            volumeDown();
        }
        else if (c == 'p') {
            playAudio("atliens.mp3");
        }
        else if (c == 'c') {
            playAudio("dopeBoys.mp3");
        }
        else if (c == 'd') {
            playAudio("waitress.mp3");
        }
        else if (c == 'e') {
            playAudio("dontbog.mp3");
        }
        else if (c == 'f') {
            playAudio("noceil.mp3");
        }
        else if (c == 'g') {
            nextTrack();
        }

        Serial.println(volumeControl);
    }
}

/**********************************************/

// Returns true only at the moment a button goes from released to pressed
bool justPressed(uint8_t pin, bool& wasDown)
{
    bool isDown = (digitalRead(pin) == LOW);
    bool pressed = isDown && !wasDown;
    wasDown = isDown;
    return pressed;
}

/**********************************************/

void handleButtons()
{
    // Only look at the buttons every DEBOUNCE_MS so contact bounce is ignored
    if (millis() - lastButtonCheck < DEBOUNCE_MS) {
        return;
    }
    lastButtonCheck = millis();

    if (justPressed(NEXT_TRACK_PIN, nextWasDown)) {
        nextTrack();
    }
    if (justPressed(VOLUME_UP_PIN, volUpWasDown)) {
        volumeUp();
        Serial.println(volumeControl);
    }
    if (justPressed(VOLUME_DOWN_PIN, volDownWasDown)) {
        volumeDown();
        Serial.println(volumeControl);
    }
}

/**********************************************/

void volumeUp()
{
    volumeControl = min(2.0, volumeControl + 0.1);
}

void volumeDown()
{
    volumeControl = max(0.0, volumeControl - 0.1);
}

/**********************************************/

void nextTrack()
{

    File entry = directory.openNextFile();
    if (!entry) {
        directory.rewindDirectory();
        entry = directory.openNextFile();
    }
    if (entry) {
        if (!entry.isDirectory()) {
            Serial.print("Playing: ");
            Serial.println(entry.name());
            String fullPath = filePath;
            fullPath += entry.name();
            playAudio(fullPath.c_str());
        }
        entry.close();
    }
}

/**********************************************/

void playAudio(const char* audioFile)
{

    MP3.end();
    if (myFile) {
        myFile.close();
    }
    aaAudio.disableDAC();

    // Open the designated file
    myFile = SD.open(audioFile);

    if (myFile) {

        MP3.begin(myFile);
        MP3.getMetadata();
        aaAudio.setSampleRate(MP3.Fs, 1);
        Serial.println(MP3.Fs);
        aaAudio.dacBitsPerSample = MP3.bitsPerSample;
        Serial.println(MP3.bitsPerSample);
    }
    else {
        Serial.println("Failed to open file");
    }
}

/**********************************************/

void loadBuffer()
{

    uint32_t sampleCounter = 0;
    if (myFile.available() >= AUDIO_BUFFER_SIZE) {
        for (uint32_t i = 0; i < AUDIO_BUFFER_SIZE / samplesPerQuery; i++) {
            audio = MP3.decode();
            memcpy(&aaAudio.dacBuffer16[sampleCounter], audio.interleaved, samplesPerQuery * 2); // 128 bytes
            sampleCounter += samplesPerQuery;                                                    // 64 samples per go
        }
        for (uint32_t i = 0; i < AUDIO_BUFFER_SIZE; i++) {
            int16_t sample = 0;
            memcpy(&sample, &aaAudio.dacBuffer16[i], 2);
            sample *= volumeControl;
            memcpy(&aaAudio.dacBuffer16[i], &sample, 2);
        }
        aaAudio.feedDAC(0, sampleCounter);
    }
    else {
        nextTrack();
    }
}

/**********************************************/
