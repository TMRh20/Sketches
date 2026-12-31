# RF24Gateway on the Arduino VENTUNO Q (Linux SPI)

Runs RF24Gateway (`rf24gatewayd`) as a systemd service on the VENTUNO Q's Linux side, with the nRF24L01 on the 40-pin header (JHAT). The RF24 installer (`install.sh`) does most of the work. This lists only what the VENTUNO Q needs on top of it.

An easier, alternative method of running the radio from the MCU and feeding raw IP data through the bridge can be found here: https://github.com/TMRh20/Sketches/tree/master/ArduinoQ/rf24-bridge-gateway---webui

## Files in this folder

| File | Installs to | What it is |
|---|---|---|
| `rf24_spidev_overlay.py` | (run in place) | Adds `/dev/spidev0.0` to the boot device tree (step 1) |
| `90-spidev.rules` | `/etc/udev/rules.d/` | `/dev/spidev*` → group `spi` (step 2) |
| `rf24-firewall.sh` | `/usr/local/sbin/` | iptables/ip6tables rules for `tun_nrf24` (step 8) |
| `tun-nrf24.service` | `/etc/systemd/system/` | Loads the firewall at boot (step 8) |

The installer already creates `rf24gateway.service`, `/etc/rf24gateway/rf24gateway.conf`, the `rf24gateway` user (sysusers.d, with groups `spi` and `gpio`) and `rf24gateway-ui`.

Order on a fresh board: steps 1–2, reboot, run the RF24 installer (below), then steps 3–9.

## 1. Enable spidev (device tree)

The kernel can't load overlays at runtime (`CONFIG_OF_OVERLAY` is off), and `arduino-linux-config` only applies its own built-in overlays. So `rf24_spidev_overlay.py` merges a spidev node by hand into `combined-dtb.dtb` in the `dtb_a` partition. The tree that gets changed is the `arduino,monza` one, number 20 of the 24.

The controller is `/soc@0/geniqup@9c0000/spi@98c000` (bus alias `spi0`, DT label **`spi3`**, `qup0_se3`). Don't use `&spi0` in an overlay: that label is a different controller, and it's disabled.

Run these from the current working directory, which must contain `rf24_spidev_overlay.py`:

```sh
# dry run (no root, changes nothing)
python3 -B rf24_spidev_overlay.py --input /lib/firmware/$(uname -r)/device-tree/qcom/combined-dtb.dtb --output /tmp/test.dtb
# merge into dtb_a (backs up to /var/backups/rf24-spidev/), then reboot
sudo python3 -B rf24_spidev_overlay.py
sudo reboot
ls -l /dev/spidev0.0
```

Rerun the merge (and reboot) after every kernel update or `arduino-linux-config hw enable|disable|reload`. Each of these rewrites `dtb_a` without the spidev node. Check with `sudo python3 -B rf24_spidev_overlay.py --check`.

Undo: `sudo python3 -B rf24_spidev_overlay.py --restore /var/backups/rf24-spidev/combined-dtb.original.dtb`, then reboot.

## 2. spidev permissions

```sh
sudo groupadd -f spi
sudo usermod -aG spi arduino
sudo install -m 644 90-spidev.rules /etc/udev/rules.d/
```

## Running the RF24 installer

Download it into the current working directory, make it executable, and run it as your normal user. It asks for `sudo` itself when it needs it. It clones and builds the libraries in an `rf24libs` folder in your home folder, or in the folder you pass as its first argument.

```sh
wget https://raw.githubusercontent.com/nRF24/.github/main/installer/install.sh
chmod +x install.sh
./install.sh
```

Answers for the VENTUNO Q:

- **Libraries:** `y` for RF24, RF24Network, RF24Mesh and RF24Gateway.
- **Hardware driver:** `1` (SPIDEV). The service only works with SPIDEV.
- **Install RF24Gateway as a service:** `y`.
  - Mode: `2` (GUI-noInterrupts), or `1` (Headless). For `3` (GUI-Interrupts), the IRQ wire must be on header pin 16, and the IRQ pin is **105** (see step 4).
  - User: press Enter for `rf24gateway`.
  - IP address, netmask, channel and allowed nodeIDs: whatever your mesh uses (e.g. `10.1.3.1`, `255.255.255.0`, `60`).
- **Start the service now:** `n`. It can't open the radio until steps 3–6 are done.

Expect a warning that `rf24gateway` isn't in the `gpio` group, or a service that restart-loops. Steps 3–6 fix both. If you run the installer again later, redo step 3: the installer rebuilds RF24 without `RF24_LINUX_GPIO_CHIP`.

## 3. Rebuild RF24 for the right GPIO chip

`/dev/gpiochip0` (RF24's default) is a 12-line PMIC chip. The SoC pins (TLMM, `f100000.pinctrl`, 134 lines) are on **`/dev/gpiochip2`**. The installer can't pass `RF24_LINUX_GPIO_CHIP`, so after running it, rebuild RF24 by hand. Without this, everything fails with `GPIOException: pin number ... not available for /dev/gpiochip0`.

From the `rf24libs` folder the installer created:

```sh
cd RF24/build
cmake .. -D RF24_DRIVER=SPIDEV -D RF24_LINUX_GPIO_CHIP=/dev/gpiochip2
make && sudo make install && sudo ldconfig
```

`RF24_LINUX_GPIO_CHIP` is only used inside librf24's `gpio.cpp` and `interrupt.cpp`, and `rf24gatewayd` links `librf24.so.1` dynamically. So RF24Network, RF24Mesh and RF24Gateway don't need rebuilding for this; restarting `rf24gateway` is enough. If the installer is run again and rebuilds RF24, repeat this step.

## 4. Pins (Raspberry Pi-standard wiring)

Line numbers are gpiochip2 lines. Source: Arduino ABX00181 full pinout, page 4 (JHAT).

| Signal | Header pin | Pi GPIO | VENTUNO Q |
|---|---|---|---|
| CE | 15 | GPIO22 | **90** |
| CSN | 24 | CE0 | GPIO_28 `SE3_CS` → `csn = 0` (`/dev/spidev0.0`) |
| IRQ | **16** (not 18) | GPIO23 | **105** |
| MOSI / MISO / SCK | 19 / 21 / 23 | 10 / 9 / 11 | GPIO_26 / 25 / 27 (`SE3_*`) |

Header pins 8, 10, 11 and 36 are shared with the onboard Wi-Fi/Bluetooth UART. Avoid them while Bluetooth is on.

**IRQ differs from the Raspberry Pi wiring.** The Pi default is header pin 18 (GPIO24), which is `GPIO_106` here, but that pin can't raise interrupts on the VENTUNO Q. Move the radio's IRQ wire to header **pin 16** and use **105**, in the examples and in `rf24gateway.conf`. Only GPIOs routed through the SoC's PDC wakeup controller get interrupts, and `GPIO_106` isn't one of them. Header pins 7 (83), 29 (89) and 32 (77) also work.

In the examples: `RF24 radio(90, 0);` and `IRQ_PIN 105`.

## 5. /etc/rf24gateway/rf24gateway.conf

The installer asks for the IP, netmask, channel, allowed nodes and (in GUI-Interrupts mode) the IRQ pin: enter **105**, not the Pi default (see step 4). It doesn't ask for CE/CSN, so set those yourself:

```
ce_pin = 90
csn = 0
irq_pin = 105
```

## 6. Service user: gpiod group

The installer puts `rf24gateway` in `spi` and `gpio` (the Raspberry Pi OS groups). On this board `/dev/gpiochip*` belong to **`gpiod`**, and `gpio` owns nothing. Without `gpiod`, `rf24gatewayd` aborts with `GPIOException` and the service restart-loops.

```sh
sudo usermod -aG gpiod rf24gateway
sudo systemctl restart rf24gateway
systemctl status rf24gateway     # should stay "active (running)"
```

## 7. Viewing the UI

`rf24gateway-ui` (detach with `Ctrl-A` then `D`).

## 8. Firewall

`rf24gatewayd` creates `tun_nrf24` itself, so `tun-nrf24.service` only loads the firewall. `rf24-firewall.sh` removes its old rules first, so rerunning it doesn't add duplicates. Set `LAN_IF` in it if the board isn't on `wlp3s0`. It reads the broker address from `ip` in `/etc/rf24gateway/rf24gateway.conf`, and fails if there isn't one.

```sh
sudo install -m 755 rf24-firewall.sh /usr/local/sbin/
sudo install -m 644 tun-nrf24.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now tun-nrf24
sudo systemctl restart tun-nrf24     # after editing the rules
```

What it allows. Docker sets the `FORWARD` policy to `DROP`.

- Mesh → board (`RF24-IN`, from `INPUT -i tun_nrf24`): established traffic, and MQTT (TCP 1883) to the gateway's own address only. Everything else is dropped.
- Mesh → elsewhere (`RF24-FWD`, from `DOCKER-USER -i tun_nrf24`): established traffic, and MQTT to the gateway's address when the broker is a container publishing port 1883 (Docker DNATs that, so it's forwarded, not `INPUT`). Nodes can't open connections to the LAN or the internet. To use a broker elsewhere, add `-p tcp -m conntrack --ctorigdst <broker IP> --ctorigdstport 1883 -j ACCEPT` above the DROP. DNS (UDP 53) is commented out; enable it if nodes resolve names through an outside server, since nothing answers DNS on the gateway IP.
- Replies back to the mesh: `DOCKER-USER -i $LAN_IF -o tun_nrf24 RELATED,ESTABLISHED ACCEPT`. Replies arrive on the LAN interface, so they never go through `RF24-FWD`.
- IPv6 from the mesh: dropped (`ip6tables` `INPUT` and `FORWARD -i tun_nrf24`). The mesh is IPv4-only, but `tun_nrf24` still gets a `fe80::` address, and without these rules IPv6 isn't filtered at all.
- Mesh traffic leaves with `10.1.3.x` source addresses, so outside servers can only answer if the network knows the way back. Either add NAT (below), or add a route on the LAN router: `10.1.3.0/24 via <board IP>`. With a router route and a server on the same LAN, the path is asymmetric, so add the route on the server too.

### Disabling IPv6 board-wide (optional)

Nothing here needs IPv6: interfaces only have `fe80::` link-local addresses, plus `::1` on loopback. To turn it off and keep it off across reboots:

```sh
printf 'net.ipv6.conf.all.disable_ipv6 = 1\nnet.ipv6.conf.default.disable_ipv6 = 1\n' | sudo tee /etc/sysctl.d/90-disable-ipv6.conf
sudo sysctl --system
ip -6 addr     # should print nothing
```

- `all` covers the interfaces that exist now, including loopback. `default` covers interfaces created later: `tun_nrf24`, which `rf24gatewayd` recreates, and Docker's bridges.
- NetworkManager can turn IPv6 back on when Wi-Fi reconnects. If `wlp3s0` gets an `fe80::` address again: `sudo nmcli connection modify "<wifi name>" ipv6.method disabled` (find the name with `nmcli -t -f NAME,DEVICE connection show --active`).
- SSH keeps working: it listens on `[::]`, which also accepts IPv4. CUPS loses its `::1` socket and keeps its IPv4 one. `localhost` in `/etc/hosts` also maps to `::1`. Most programs fall back to 127.0.0.1, but one that insists on `::1` will fail to connect.
- Keep the firewall's IPv6 drop rules anyway. They still protect the mesh if IPv6 is ever turned back on.
- Undo: `sudo rm /etc/sysctl.d/90-disable-ipv6.conf`, then reboot.

### NAT (if the LAN router has no route to the mesh)

Most networks don't have a route back to `10.1.3.0/24`. Masquerade the mesh's traffic behind the board's LAN address instead. IP forwarding is already on (Docker enables `net.ipv4.ip_forward`). Check with `sysctl net.ipv4.ip_forward`.

Temporary:

```sh
sudo iptables -t nat -A POSTROUTING -s 10.1.3.0/24 -o wlp3s0 -j MASQUERADE
sudo iptables -t nat -L POSTROUTING -v -n     # the counter goes up as nodes connect out
```

Permanent: add to the end of `rf24-firewall.sh`. The `-D` line keeps reruns from adding duplicates.

```sh
# NAT the mesh behind the LAN address (skip if the LAN router routes 10.1.3.0/24 to the board)
$IPT -t nat -D POSTROUTING -s 10.1.3.0/24 -o $LAN_IF -j MASQUERADE 2>/dev/null
$IPT -t nat -A POSTROUTING -s 10.1.3.0/24 -o $LAN_IF -j MASQUERADE
```

To remove it when the service stops, add this to `tun-nrf24.service`:

```ini
ExecStop=-/usr/sbin/iptables -t nat -D POSTROUTING -s 10.1.3.0/24 -o wlp3s0 -j MASQUERADE
```

Use your mesh subnet (`ip`/`netmask` in `rf24gateway.conf`) and LAN interface (`wlp3s0` for Wi-Fi; check with `ip route | grep default`). NAT only lets nodes connect out: LAN machines still can't open connections to a node without a route.

Temporary rules must be **inserted above the DROP** (`-I CHAIN N`), not appended (`-A`). Check positions with `sudo iptables -L RF24-FWD -n --line-numbers`. For example, to let nodes reach an outside HTTP server:

```sh
sudo iptables -I RF24-FWD 3 -p tcp -m conntrack --ctorigdstport 80 -j ACCEPT
```

A restart of `tun-nrf24` drops temporary rules. To keep a rule, add it to `rf24-firewall.sh`, above its chain's DROP.

**MQTT broker:** Mosquitto must listen on the gateway address, e.g. `listener 1883 10.1.3.1` in `/etc/mosquitto/conf.d/rf24.conf`, matching `ip` in `rf24gateway.conf`. If the two differ, Mosquitto can't bind and restart-loops, and nothing answers on 1883. After changing `ip`, update the listener and run `sudo systemctl restart rf24gateway tun-nrf24 mosquitto`.

`ufw` and `nftables` are installed but not enabled.

## 9. Pace traffic into the mesh (reliability)

Without pacing, TCP to RF24Ethernet nodes stalls: downloads time out, and pages load partly or not at all. A server sends a full TCP window back-to-back. For lwIP nodes that's 4 × 536-byte segments (`TCP_WND` = 4 × `TCP_MSS` in lwIP-Arduino-Maintained's `lwipopts.h`). rf24gatewayd forwards the segments as fast as the TUN delivers them. The node can't take in that many RF24Network fragments at once, so segments are lost, and recovery waits on the server's retransmit timer.

Rate-limiting `tun_nrf24` spaces the packets out, and that's what fixed it:

```sh
sudo tc qdisc replace dev tun_nrf24 root tbf rate 15kbit burst 1600 latency 1s
tc -s qdisc show dev tun_nrf24     # watch "dropped": if it climbs, the queue is too small for the rate
sudo tc qdisc del dev tun_nrf24 root   # remove it
```

- At 15 kbit/s, a 576-byte packet goes out about every 300 ms. `latency 1s` queues about 3.5 KB, enough for a 4-segment window.
- `burst` has to be at least the MTU (1500), so 1600 is the minimum.
- Only traffic into the mesh is limited (about 1.9 KB/s, shared by all nodes). Traffic from the nodes isn't.
- Rates that are too low backfire. At 5 kbit/s, packets wait in the queue longer than the server's retransmit timer, so the server resends, and the queue overflows and drops packets.

The qdisc is lost whenever `tun_nrf24` is recreated, including at reboot. This udev rule reapplies it each time the interface appears:

```sh
echo 'ACTION=="add", SUBSYSTEM=="net", KERNEL=="tun_nrf24", RUN+="/usr/sbin/tc qdisc replace dev tun_nrf24 root tbf rate 15kbit burst 1600 latency 1s"' | sudo tee /etc/udev/rules.d/91-rf24-tun-pacing.rules
sudo udevadm control --reload
```

Optional, on lwIP nodes: `#define TCP_WND (1 * TCP_MSS)` (and `PBUF_POOL_SIZE` 8 instead of 4) in `lwipopts.h` makes servers send one segment per ACK.

## Troubleshooting

- **See the traffic:** `sudo tcpdump -i tun_nrf24 -n host 10.1.3.<ID>`. Run a second capture on the LAN interface to see whether packets cross the firewall.
- **Measure the radio link:** `ping -n -c 20 -i 1 -s 508 10.1.3.<ID>` from the board. Small pings should be tens of ms. Latency that grows with size, or any loss, points to the radio link.
- **Interrupt mode:** check that the IRQ actually fires with `grep 'RF24 IRQ' /proc/interrupts`. The counter must rise with traffic. If it stays at 0, check that the IRQ wire is on header pin 16 (not the Pi-default pin 18), or use the non-interrupt mode.
