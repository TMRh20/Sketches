# 📡 RF24 Bridge Gateway

MCU-side nRF24 radio modem: RF24Mesh master that passes raw IP packets between RF24Ethernet nodes and a Linux TUN gateway over the Bridge.

![Simple RF24 mesh: the board's mesh master and gateway, with four RF24Ethernet nodes, two of them relayed by another node](assets/mesh-topology.svg)

## How it works

- **Sketch (MCU):** runs the RF24Mesh master (node 0) and hands out mesh addresses. IP packets from RF24Ethernet nodes go to Linux, and packets from Linux go to the node whose ID is the last octet of the destination IP (`10.1.3.4` → node 4).
- **Gateway (`gateway/rf24_bridge_gateway.py`, Linux):** connects a TUN interface (`tun_nrf24`) to the sketch through the Arduino Router. It runs on the board itself, as a normal user without root. It can't run as the app's Python, because app containers have their own network namespace.
- A Bridge message is limited to 256 bytes on the MCU, so packets cross it in parts of up to 224 bytes (`rf24t` / `rf24r`) and are reassembled on the other side. That allows the standard 1500-byte MTU. The gateway keeps two parts in flight to the sketch (`TX_WINDOW`), so the sketch doesn't wait for each answer to make the round trip before the next part arrives.
- The gateway follows the app. It polls the sketch (`rf24_alive`), attaches to the TUN when the app starts, and lets go when the app stops.

## Using it from App Lab

After a one-time setup on the board (below), you do everything from App Lab:

- **Start the gateway:** click **Run**. The sketch is flashed, the mesh master starts, and the gateway connects `tun_nrf24` to it within a few seconds. Nodes can then join the mesh.
- **Stop the gateway:** stop the app. The gateway lets go of `tun_nrf24`, which shows `NO-CARRIER`, and traffic to the mesh is dropped.
- **Change the radio settings:** edit `sketch/sketch.ino` and run the app again.
  - **Pins:** CE is pin 7 and CSN is pin 8 by default (`RF24_CE_PIN`, `RF24_CSN_PIN`), with the radio on the default SPI bus.
  - **Channel:** set with `RADIO_CHANNEL` (default `60`). Pick a channel above the 2.4 GHz Wi-Fi band (about 85–125) if nearby Wi-Fi interferes. Every RF24Ethernet node must use the same channel.
  - **Transmit power:** set with `radio.setPALevel(...)`.
  - **Allowed nodes:** only the node IDs in `AUTHORIZED_NODES` (default `4, 62, 63, 64`) may join the mesh. The master takes back the address of any other node right after giving it one, and the Serial Monitor shows `Node <ID> not authorized, de-allocated`. Add a node's ID to the list before you connect it.
  - **Node 0 is rejected:** node 0 is the mesh master itself, so the sketch drops every packet from the radio that claims to come from it, either from mesh address `00` or with the source IP `10.1.3.0`. These packets never reach Linux. The Serial Monitor's throughput line counts them as `rejected from node 0`.
- **Change the gateway:** edit `gateway/rf24_bridge_gateway.py`. The gateway restarts with the new code the next time you stop the app.
- **Check the radio:** open the Serial Monitor. It shows `RF24: mesh master ready`, or `RF24: radio not responding, check wiring`.

The gateway's own log isn't shown in App Lab. Read it in a terminal with `journalctl --user -u rf24-gateway -f`.

## One-time setup on the board

These steps run in a terminal on the board, such as an SSH session. You only do them once; they then apply automatically at every boot. Steps 1 and 2 need `sudo`, because they change the system outside the app. Step 3 runs as the user `arduino`, without root.

The examples use the mesh subnet `10.1.3.0/24`, the gateway address `10.1.3.1` and the user `arduino`. Adjust these values to match your setup.

### 1. Install the gateway dependency and allow router access

```sh
sudo apt-get install -y python3-msgpack
sudo usermod -aG arduino-router arduino
```

### 2. Create the TUN interface and the firewall

The mesh only gets to reach an MQTT broker (port 1883), either on the board (`10.1.3.1:1883`) or in a container. Everything else from `tun_nrf24` is dropped, including ping and any other app's web UI. There is no NAT, so the nodes have no access to the wider network.

Save the firewall rules as `/usr/local/sbin/rf24-firewall.sh` and make the file executable (`sudo chmod 755 /usr/local/sbin/rf24-firewall.sh`):

```sh
#!/bin/sh
# Mesh -> board itself
/usr/sbin/iptables -N RF24-IN
/usr/sbin/iptables -A RF24-IN -m conntrack --ctstate RELATED,ESTABLISHED -j ACCEPT
/usr/sbin/iptables -A RF24-IN -p tcp -m tcp --dport 1883 -j ACCEPT
/usr/sbin/iptables -A RF24-IN -j DROP
/usr/sbin/iptables -I INPUT -i tun_nrf24 -j RF24-IN
# Mesh -> containers (Docker's published ports)
/usr/sbin/iptables -N RF24-FWD
/usr/sbin/iptables -A RF24-FWD -m conntrack --ctstate RELATED,ESTABLISHED -j ACCEPT
/usr/sbin/iptables -A RF24-FWD -p tcp -m conntrack --ctorigdstport 1883 -j ACCEPT
/usr/sbin/iptables -A RF24-FWD -j DROP
/usr/sbin/iptables -I DOCKER-USER -i tun_nrf24 -j RF24-FWD
```

The `RF24-IN` chain handles traffic from the mesh to the board itself, and `RF24-FWD` handles traffic from the mesh to containers, such as app web UIs or a broker running in Docker. Both accept replies to traffic the board starts, so pinging a node from the board still works, and new MQTT connections. They drop everything else. `RF24-FWD` matches the port the node asked for (`--ctorigdstport`), because Docker may rewrite it to a different port inside the container.

Save the following as `/etc/systemd/system/tun-nrf24.service`. It creates the interface at boot, owned by `arduino`, with IPv6 off, and then loads the firewall. It starts after Docker, because the `DOCKER-USER` chain only exists once Docker has created it. Stopping it removes every rule the script added, so restarting it doesn't leave duplicate rules behind.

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
ExecStop=-/usr/sbin/ip link delete tun_nrf24

[Install]
WantedBy=multi-user.target
```

Enable it and start it:

```sh
sudo systemctl daemon-reload
sudo systemctl enable --now tun-nrf24.service
```

To change the rules, edit `rf24-firewall.sh`. Then run `sudo systemctl restart tun-nrf24` and restart the gateway (step 3):

- **Allow MQTT from one node only:** add `-s 10.1.3.<nodeID>` to both port 1883 rules.
- **Allow nodes to ping the board:** add `/usr/sbin/iptables -A RF24-IN -p icmp -j ACCEPT` before the `RF24-IN` `DROP` line.
- **Check what the rules match:** `sudo iptables -L RF24-IN -v -n` and `sudo iptables -L RF24-FWD -v -n` show the counters.

Don't clear the firewall with a bare `iptables -F`: it also removes Docker's rules.

The broker has to listen on the TUN address. Mosquitto 2.x listens only on localhost by default, so add this to `/etc/mosquitto/conf.d/rf24.conf` and restart Mosquitto:

```
listener 1883 10.1.3.1
allow_anonymous true
```

`allow_anonymous true` lets any client connect without logging in. Use `password_file` instead if anything other than your own nodes can reach the broker.

Mosquitto has to start after `tun-nrf24`. At boot it usually starts first, before `10.1.3.1` exists. It then can't bind its listener and fails, and after a few quick restarts systemd gives up. Save the following as `/etc/systemd/system/mosquitto.service.d/rf24.conf` (create the folder with `sudo mkdir -p /etc/systemd/system/mosquitto.service.d`). The `network-online.target` lines also let a Mosquitto bridge to another broker resolve its address at boot.

```ini
[Unit]
After=tun-nrf24.service network-online.target
Wants=tun-nrf24.service network-online.target

[Service]
RestartSec=5
```

Apply it:

```sh
sudo systemctl daemon-reload
sudo systemctl restart mosquitto
```

### 3. Run the gateway as a service

The gateway runs as a systemd user service of `arduino`, so it needs no root. The user needs lingering, so that the service starts at boot without anyone logging in. Check it with `loginctl show-user arduino -p Linger`, and turn it on once with `sudo loginctl enable-linger arduino` if it shows `no`.

Save the following as `~/.config/systemd/user/rf24-gateway.service`. The service runs the gateway straight from the app's folder. It waits in the background and becomes active when you run the app. `--exit-on-stop` makes the gateway exit each time the app stops, and `Restart=always` starts it again, so it picks up any changes you made to `gateway/rf24_bridge_gateway.py` in App Lab.

```ini
[Unit]
Description=RF24 Bridge Gateway (TUN <-> Arduino Router)

[Service]
ExecStart=/usr/bin/python3 -u -B /home/arduino/ArduinoApps/rf24-bridge-gateway/gateway/rf24_bridge_gateway.py --exit-on-stop
Restart=always
RestartSec=2

[Install]
WantedBy=default.target
```

Enable it and start it:

```sh
systemctl --user daemon-reload
systemctl --user enable --now rf24-gateway.service
```

Setup is done. From now on, use App Lab as described above.

To debug, stop the service and run the gateway by hand with `-v`, which logs every packet:

```sh
systemctl --user stop rf24-gateway
python3 gateway/rf24_bridge_gateway.py -v
```

## Connecting a node

Give each RF24Ethernet node:

- the same mesh channel as the sketch
- a unique node ID that is listed in the sketch's `AUTHORIZED_NODES`, and the IP address `10.1.3.<nodeID>`
- gateway `10.1.3.1`
- the MQTT broker `10.1.3.1`, port 1883

Run the app in App Lab, then power up the node. Check that the board can reach it with `ping 10.1.3.<nodeID>`.

### Testing with the `mqtt_basic` example

For a first test, use the `mqtt_basic` example from the RF24Ethernet library on the node (**File → Examples → RF24Ethernet → MQTT → mqtt_basic** in the Arduino IDE). It needs the **MQTT** library by Joël Gähwiler (`arduino-mqtt`), which you can install from the Library Manager. Before you upload it, set these values to match your mesh:

- the node ID in `mesh.setNodeID(...)`, and the matching IP address `10.1.3.<nodeID>`
- the gateway and the MQTT server address, both `10.1.3.1`
- the channel, by passing it to `mesh.begin(...)`, for example `mesh.begin(60)`. Without it, RF24Mesh uses its default channel, which doesn't match the sketch.

Then watch the messages arrive on the board:

```sh
mosquitto_sub -h 10.1.3.1 -t '#' -v
```

## Troubleshooting

- **The node gets no mesh address:** check that the app is running in App Lab, the Serial Monitor shows `RF24: mesh master ready`, the channels match, the node's ID is in `AUTHORIZED_NODES` (otherwise the Serial Monitor shows `not authorized, de-allocated`), and the radio has a stable power supply (a 10 µF capacitor across VCC/GND helps). After the app restarts, nodes need to renew their address.
- **Nothing reaches the mesh while the app runs:** check `systemctl --user status rf24-gateway` and its log (`journalctl --user -u rf24-gateway`). It should show `Sketch running: attached to tun_nrf24`.
- **Ping works but MQTT doesn't:** check that the broker listens on `10.1.3.1:1883` (`ss -ltn | grep 1883`) and that the port 1883 rule counts packets (`sudo iptables -L RF24-IN -v -n`).
- **MQTT stops working after a reboot:** `systemctl status mosquitto` shows `failed` and `Start request repeated too quickly`. Mosquitto started before `tun_nrf24` existed. Add the Mosquitto boot-order override from step 2, then run `sudo systemctl restart mosquitto`.
- **Packet loss:** the log shows `tx failures`, which are packets the radio couldn't deliver. Try another channel, a higher PA level, or less distance.
- **`$/register ... failed`:** another gateway instance is already running.
