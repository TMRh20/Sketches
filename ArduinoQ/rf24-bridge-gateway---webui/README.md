# 📡 RF24 Bridge Gateway

An RF24Mesh master that connects RF24Ethernet nodes to the board's Linux network, with a web dashboard.

![Simple RF24 mesh: the board's mesh master and gateway, with four RF24Ethernet nodes, two of them relayed by another node](assets/mesh-topology.svg)

## How it works

- **Sketch (MCU):** runs the mesh master (node 0) and hands out mesh addresses. Packets for `10.1.3.<ID>` go to node `<ID>`.
- **Gateway (`gateway/rf24_bridge_gateway.py`):** connects the TUN interface `tun_nrf24` to the sketch through the Arduino Router. It runs on the board as a normal user, outside the app's container. It attaches when the app starts and lets go when it stops.
- Packets cross the Bridge in parts of up to 224 bytes, so the standard 1500-byte MTU works.

## Using it

After the one-time setup below, click **Run** in App Lab. Stopping the app takes `tun_nrf24` offline.

Settings in `sketch/sketch.ino` (run the app again after changing them):

- **Pins:** `RF24_CE_PIN` (7) and `RF24_CSN_PIN` (8), radio on the default SPI bus.
- **Radio:** `RADIO_CHANNEL` (60), `RADIO_DATA_RATE` and `RADIO_PA_LEVEL`. Every node must use the same channel; above 85 avoids Wi-Fi.
- **Allowed nodes:** `AUTHORIZED_NODES`. Any other node loses its address right after getting it. Packets claiming to come from node 0 are dropped.

Changes to `gateway/rf24_bridge_gateway.py` take effect the next time you stop the app. The gateway's log is at `journalctl --user -u rf24-gateway -f`.

**Dashboard:** open `http://<board IP>:7000` (App Lab shows the address when the app starts). Mesh nodes can't reach it.

## One-time setup on the board

Run these in a terminal on the board. The examples use the subnet `10.1.3.0/24`, the gateway address `10.1.3.1` and the user `arduino`.

### 1. Dependency and router access

```sh
sudo apt-get install -y python3-msgpack
sudo usermod -aG arduino-router arduino
```

### 2. TUN interface and firewall

Nodes may only reach MQTT (port 1883) on the gateway address `10.1.3.1`, whether the broker runs on the board or in a container publishing that port. Nodes can't open connections to anything else, on the LAN or the internet, and there's no NAT. IPv6 from the mesh is dropped.

Save as `/usr/local/sbin/rf24-firewall.sh`, then `sudo chmod 755` it:

```sh
#!/bin/sh
# MQTT broker = the gateway address (must match the ip addr line in tun-nrf24.service)
BROKER=10.1.3.1
IPT=/usr/sbin/iptables
IP6T=/usr/sbin/ip6tables

# Remove the previous rules, so running this again doesn't add duplicates
$IPT -D INPUT -i tun_nrf24 -j RF24-IN 2>/dev/null
$IPT -D DOCKER-USER -i tun_nrf24 -j RF24-FWD 2>/dev/null
$IPT -F RF24-IN 2>/dev/null; $IPT -X RF24-IN 2>/dev/null
$IPT -F RF24-FWD 2>/dev/null; $IPT -X RF24-FWD 2>/dev/null
$IP6T -D INPUT -i tun_nrf24 -j DROP 2>/dev/null
$IP6T -D FORWARD -i tun_nrf24 -j DROP 2>/dev/null

# Mesh -> board itself
$IPT -N RF24-IN
$IPT -A RF24-IN -m conntrack --ctstate RELATED,ESTABLISHED -j ACCEPT
$IPT -A RF24-IN -p tcp -m tcp -d $BROKER --dport 1883 -j ACCEPT
$IPT -A RF24-IN -j DROP
$IPT -I INPUT -i tun_nrf24 -j RF24-IN
# Mesh -> containers (Docker's published ports are DNAT'd, so they're forwarded) and elsewhere
$IPT -N RF24-FWD
$IPT -A RF24-FWD -m conntrack --ctstate RELATED,ESTABLISHED -j ACCEPT
$IPT -A RF24-FWD -p tcp -m conntrack --ctorigdst $BROKER --ctorigdstport 1883 -j ACCEPT
$IPT -A RF24-FWD -j DROP
$IPT -I DOCKER-USER -i tun_nrf24 -j RF24-FWD
# No IPv6 from the mesh (also disabled on tun_nrf24 by the service; this covers it being re-enabled)
$IP6T -I INPUT -i tun_nrf24 -j DROP
$IP6T -I FORWARD -i tun_nrf24 -j DROP
```

Save as `/etc/systemd/system/tun-nrf24.service`:

```ini
[Unit]
Description=TUN interface and MQTT-only firewall for the RF24 gateway
After=docker.service
Wants=docker.service

[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart=/usr/sbin/ip tuntap add dev tun_nrf24 mode tun user arduino
ExecStart=/usr/sbin/sysctl -w net.ipv6.conf.tun_nrf24.disable_ipv6=1
ExecStart=/usr/sbin/ip addr add 10.1.3.1/24 dev tun_nrf24
ExecStart=/usr/sbin/ip link set tun_nrf24 up
ExecStart=/usr/local/sbin/rf24-firewall.sh
ExecStop=-/usr/sbin/iptables -D INPUT -i tun_nrf24 -j RF24-IN
ExecStop=-/usr/sbin/iptables -D DOCKER-USER -i tun_nrf24 -j RF24-FWD
ExecStop=-/usr/sbin/iptables -F RF24-IN
ExecStop=-/usr/sbin/iptables -X RF24-IN
ExecStop=-/usr/sbin/iptables -F RF24-FWD
ExecStop=-/usr/sbin/iptables -X RF24-FWD
ExecStop=-/usr/sbin/ip6tables -D INPUT -i tun_nrf24 -j DROP
ExecStop=-/usr/sbin/ip6tables -D FORWARD -i tun_nrf24 -j DROP
ExecStop=-/usr/sbin/ip link delete tun_nrf24

[Install]
WantedBy=multi-user.target
```

```sh
sudo systemctl daemon-reload
sudo systemctl enable --now tun-nrf24.service
```

After editing the rules, run `sudo systemctl restart tun-nrf24`. Don't use a bare `iptables -F`, which also removes Docker's rules. If you use a different gateway address, change it in `BROKER`, the `ip addr add` line and the Mosquitto listener below.

**MQTT broker:** Mosquitto has to listen on `10.1.3.1`. If it can't bind that address, it restart-loops and nothing answers on 1883. Add to `/etc/mosquitto/conf.d/rf24.conf`:

```
listener 1883 10.1.3.1
allow_anonymous true
```

And make it start after the interface, in `/etc/systemd/system/mosquitto.service.d/rf24.conf`:

```ini
[Unit]
After=tun-nrf24.service network-online.target
Wants=tun-nrf24.service network-online.target

[Service]
RestartSec=5
```

```sh
sudo systemctl daemon-reload
sudo systemctl restart mosquitto
```

### 3. Gateway service

Turn on lingering once, so the service starts at boot: `sudo loginctl enable-linger arduino`.

Save as `~/.config/systemd/user/rf24-gateway.service`:

```ini
[Unit]
Description=RF24 Bridge Gateway (TUN <-> Arduino Router)

[Service]
ExecStart=/usr/bin/python3 -u -B /home/arduino/ArduinoApps/rf24-bridge-gateway-webui/gateway/rf24_bridge_gateway.py --exit-on-stop
Restart=always
RestartSec=2

[Install]
WantedBy=default.target
```

```sh
systemctl --user daemon-reload
systemctl --user enable --now rf24-gateway.service
```

To debug, stop the service and run `python3 gateway/rf24_bridge_gateway.py -v`, which logs every packet.

### 4. Linux SPI (optional)

To drive the radio from Linux later, `linux-spi/README.md` adds `/dev/spidev0.0` on the 40-pin header.

## Connecting a node

Give each RF24Ethernet node the sketch's channel, a node ID from `AUTHORIZED_NODES`, the IP `10.1.3.<ID>`, and `10.1.3.1` as gateway and MQTT broker. The RF24Ethernet `mqtt_basic` example is a good first test (pass the channel to `mesh.begin(...)`). Watch messages arrive with `mosquitto_sub -h 10.1.3.1 -t '#' -v`.

## Troubleshooting

- **Node gets no address:** check the channel, `AUTHORIZED_NODES`, and the radio's power supply (a 10 µF capacitor across VCC/GND helps). Nodes renew their address after the app restarts.
- **Nothing reaches the mesh:** the gateway log should show `Sketch running: attached to tun_nrf24`.
- **MQTT doesn't work:** check `ss -ltn | grep 1883` and `sudo iptables -L RF24-IN -v -n`. Nodes must use the gateway address as the broker; any other address is dropped.
- **Packet loss (`tx failed` in the gateway log):** try another channel, a higher PA level, or a better power supply.
- **`$/register ... failed`:** another gateway is already running.
