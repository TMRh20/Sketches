// RF24 Bridge Gateway - MCU side
// Runs the RF24Mesh master (node 0) and passes raw IP packets between
// RF24Ethernet nodes and the Linux side over the Router Bridge. A Bridge
// message is limited to 256 bytes, so packets cross it in parts of up to
// BRIDGE_PART_SIZE bytes, each tagged with its offset and the packet's size:
//   radio -> Linux : Bridge.notify("rf24r", part, offset, total)
//   Linux -> radio : Bridge.call("rf24t", part, offset, total) -> bool
// The names are kept short so more of each message is packet data: a part of
// 224 bytes plus its MessagePack framing comes to at most 246 bytes.

#include <Arduino_RouterBridge.h>
#include <RF24.h>
#include <RF24Network.h>
#include <RF24Mesh.h>
#include <vector>

// nRF24L01 control pins (SPI uses the default bus) - adjust to your wiring
#define RF24_CE_PIN  7
#define RF24_CSN_PIN 8

// Mesh radio channel (0-125) - every RF24Ethernet node must use the same one
#define RADIO_CHANNEL 60
#define RADIO_DATA_RATE RF24_1MBPS
#define RADIO_PA_LEVEL RF24_PA_MAX

RF24 radio(RF24_CE_PIN, RF24_CSN_PIN);
RF24Network network(radio);
RF24Mesh mesh(radio, network);

const uint16_t BRIDGE_PART_SIZE = 224;

uint8_t txBuf[MAX_PAYLOAD_SIZE];
uint16_t txLen = 0;

// Throughput is reported every STATS_INTERVAL ms, the mesh address table
// every ADDR_INTERVAL ms
const uint32_t STATS_INTERVAL = 2000;
const uint32_t ADDR_INTERVAL = 15000;
uint32_t rxBytes = 0;  // radio -> Linux
uint32_t txBytes = 0;  // Linux -> radio, delivered
uint32_t lastStats = 0;
uint32_t lastAddrPrint = 0;
uint32_t rejectedNode0 = 0;  // Packets claiming to come from node 0, since boot

// Totals since boot and the last measured rates, for the web UI
uint32_t rxTotal = 0;
uint32_t txTotal = 0;
uint32_t rxPackets = 0;
uint32_t txPackets = 0;
uint32_t txFailed = 0;
// As in RF24Gateway: what mesh.update() reports, and user (non-external)
// frames addressed to the master
uint32_t networkOverruns = 0;
uint32_t networkCorruption = 0;
uint32_t userPacketsRx = 0;
float rxRate = 0;  // KB/s
float txRate = 0;

// Radio settings as last read back by checkRadio() from loop(), every
// RADIO_CHECK_INTERVAL ms, so the status handler never touches the radio
const uint32_t RADIO_CHECK_INTERVAL = 1000;
uint32_t lastRadioCheck = 0;
uint8_t radioChannel = 0;
rf24_datarate_e radioDataRate = RF24_1MBPS;
uint8_t radioPALevel = 0;

void checkRadio() {
  lastRadioCheck = millis();
  radioChannel = radio.getChannel();
  radioDataRate = radio.getDataRate();
  radioPALevel = radio.getPALevel();
}

void printStats() {
  uint32_t now = millis();
  float secs = (now - lastStats) / 1000.0;
  if (secs <= 0) {
    return;
  }
  rxRate = rxBytes / 1024.0 / secs;
  txRate = txBytes / 1024.0 / secs;
  Serial.print("Throughput  RX: ");
  Serial.print(rxBytes / 1024.0 / secs, 2);
  Serial.print(" KB/s  TX: ");
  Serial.print(txBytes / 1024.0 / secs, 2);
  Serial.print(" KB/s");
  if (rejectedNode0 > 0) {
    Serial.print("  rejected from node 0: ");
    Serial.print(rejectedNode0);
  }
  Serial.println();
  rxBytes = 0;
  txBytes = 0;
  lastStats = now;
}

void printAddresses() {
  lastAddrPrint = millis();
  Serial.print("Mesh addresses (");
  Serial.print(mesh.addrListTop);
  Serial.println(" nodes):");
  for (uint8_t i = 0; i < mesh.addrListTop; i++) {
    Serial.print("  node ");
    Serial.print(mesh.addrList[i].nodeID);
    if (mesh.addrList[i].address == 0) {
      Serial.println(" -> de-allocated");
    } else {
      Serial.print(" -> 0");
      Serial.println(mesh.addrList[i].address, OCT);
    }
  }
}

// Only these node IDs may join the mesh; any other node is de-allocated
// right after DHCP, as in RF24Mesh_Example_Master
const uint8_t AUTHORIZED_NODES[] = { 4, 62, 63, 64 };

bool isAuthorized(uint8_t nodeID) {
  for (uint8_t id : AUTHORIZED_NODES) {
    if (id == nodeID) {
      return true;
    }
  }
  return false;
}

void removeUnauthorizedNodes() {
  for (uint8_t i = 0; i < mesh.addrListTop; i++) {
    if (mesh.addrList[i].address != 0 && !isAuthorized(mesh.addrList[i].nodeID)) {
      Serial.print("Node ");
      Serial.print(mesh.addrList[i].nodeID);
      Serial.println(" not authorized, de-allocated");
      mesh.addrList[i].address = 0;
    }
  }
}

// Node 0 is this master, so nothing that arrives over the radio can come from
// it: reject frames from mesh address 00, and IP packets whose source is node
// ID 0 (10.1.3.0), before they reach Linux
bool fromNodeZero(const RF24NetworkHeader &header, const uint8_t *pkt, uint16_t len) {
  return header.from_node == 0 || (len >= 20 && (pkt[0] >> 4) == 4 && pkt[15] == 0);
}

// The destination node is the last octet of the IPv4 destination address,
// resolved to an RF24Network address by the mesh.
bool sendPacket(const uint8_t *pkt, uint16_t len) {
  if ((pkt[0] >> 4) != 4) {
    return false;
  }
  int16_t address = mesh.getAddress(pkt[19]);
  // 0 is the master itself, or a de-allocated node
  if (address <= 0) {
    return false;
  }
  RF24NetworkHeader header(address, EXTERNAL_DATA_TYPE);
  if (!network.write(header, pkt, len)) {
    txFailed++;
    return false;
  }
  txBytes += len;
  txTotal += len;
  txPackets++;
  return true;
}

// Linux -> radio, one part per call. Earlier parts answer true once stored;
// the last one sends the packet and answers whether the radio delivered it.
// The gateway keeps a couple of calls in flight; provide_safe runs them in
// order, and a part out of sequence drops the packet.
bool rf24TxPart(std::vector<uint8_t> part, uint16_t offset, uint16_t total) {
  if (offset == 0) {
    txLen = 0;
  }
  if (offset != txLen || total < 20 || total > MAX_PAYLOAD_SIZE || txLen + part.size() > total) {
    txLen = 0;
    return false;
  }
  memcpy(txBuf + txLen, part.data(), part.size());
  txLen += part.size();
  if (txLen < total) {
    return true;
  }
  txLen = 0;
  return sendPacket(txBuf, total);
}

// Polled by the Linux gateway, which attaches to the TUN only while this answers
bool rf24Alive() {
  return true;
}

// Polled by the app's web UI: radio settings, traffic and the mesh address
// table, as compact text that python/main.py turns back into named fields:
//   uptime,chip,channel,dataRate,paLevel,rxRate,txRate,rxBytes,txBytes,
//   rxPackets,txPackets,txFailed,rejectedNode0,networkOverruns,
//   networkCorruption,userPacketsRx|authorized IDs|id:octal address,...
// dataRate and paLevel are the RF24 enum values, the rates are in 1/100 KB/s.
// chip is 1 when the radio reads back the channel, data rate and PA level
// setup() gave it, which a missing or unpowered radio cannot do.
String buildStatus() {
  uint8_t channel = radioChannel;
  rf24_datarate_e rate = radioDataRate;
  uint8_t pa = radioPALevel;
  bool online = channel == RADIO_CHANNEL && rate == RADIO_DATA_RATE && pa == RADIO_PA_LEVEL;
  const uint32_t values[] = {
    millis() / 1000, online, channel, (uint32_t)rate, pa,
    (uint32_t)(rxRate * 100), (uint32_t)(txRate * 100),
    rxTotal, txTotal, rxPackets, txPackets, txFailed, rejectedNode0,
    networkOverruns, networkCorruption, userPacketsRx,
  };
  String s;
  s.reserve(128 + mesh.addrListTop * 8);
  for (uint8_t i = 0; i < sizeof(values) / sizeof(values[0]); i++) {
    if (i) s += ',';
    s += values[i];
  }
  s += '|';
  for (uint8_t i = 0; i < sizeof(AUTHORIZED_NODES); i++) {
    if (i) s += ',';
    s += AUTHORIZED_NODES[i];
  }
  s += '|';
  for (uint8_t i = 0; i < mesh.addrListTop; i++) {
    if (i) s += ',';
    s += mesh.addrList[i].nodeID;
    s += ':';
    s += String(mesh.addrList[i].address, OCT);
  }
  return s;
}

// Status longer than a Bridge message is read in parts of up to
// BRIDGE_PART_SIZE characters; offset 0 takes a fresh snapshot. A part
// shorter than BRIDGE_PART_SIZE is the last one.
String statusSnapshot;

String rf24Status(uint16_t offset) {
  if (offset == 0) {
    statusSnapshot = buildStatus();
  }
  if (offset >= statusSnapshot.length()) {
    return String();
  }
  return statusSnapshot.substring(offset, offset + BRIDGE_PART_SIZE);
}

void setup() {
  Bridge.begin();
  Serial.begin(115200);

  radio.begin();
  radio.setPALevel(RADIO_PA_LEVEL, 0);
  mesh.setNodeID(0);
  if (!mesh.begin(RADIO_CHANNEL, RADIO_DATA_RATE)) {
    Serial.println("RF24: radio not responding, check wiring");
    while (true) {
      delay(1000);
    }
  }
  Serial.println("RF24: mesh master ready");

  // provide_safe runs the handler in the loop() context, so the radio is
  // never touched from two threads at once
  Bridge.provide_safe("rf24t", rf24TxPart);
  Bridge.provide("rf24_alive", rf24Alive);
  Bridge.provide_safe("rf24_status", rf24Status);

  checkRadio();
}

void loop() {
  // Like RF24Ethernet, external data is read from frag_ptr when update()
  // reports it, rather than from the network queue
  uint8_t type = mesh.update();
  if (type == NETWORK_OVERRUN) {
    networkOverruns++;
  } else if (type == NETWORK_CORRUPTION) {
    networkCorruption++;
  }
  mesh.DHCP();
  removeUnauthorizedNodes();

  if (type == EXTERNAL_DATA_TYPE) {
    const uint8_t *data = network.frag_ptr->message_buffer;
    uint16_t size = network.frag_ptr->message_size;
    if (fromNodeZero(network.frag_ptr->header, data, size)) {
      rejectedNode0++;
    } else {
      rxBytes += size;
      rxTotal += size;
      rxPackets++;
      for (uint16_t offset = 0; offset < size; offset += BRIDGE_PART_SIZE) {
        uint16_t n = size - offset < BRIDGE_PART_SIZE ? size - offset : BRIDGE_PART_SIZE;
        Bridge.notify("rf24r",std::vector<uint8_t>(data + offset, data + offset + n), offset, size);
      }
    }
  }

  // Drop anything else addressed to the gateway, counting it as user packets
  while (network.available()) {
    userPacketsRx++;
    RF24NetworkHeader header;
    network.read(header, nullptr, 0);
  }

  if (millis() - lastAddrPrint >= ADDR_INTERVAL) {
    printAddresses();
  }
  if (millis() - lastStats >= STATS_INTERVAL) {
    printStats();
  }
  if (millis() - lastRadioCheck >= RADIO_CHECK_INTERVAL) {
    checkRadio();
  }
}
