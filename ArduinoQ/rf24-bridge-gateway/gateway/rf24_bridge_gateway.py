#!/usr/bin/env python3
"""Python version of rf24_bridge_gateway: passes raw IP packets between an
existing TUN interface on Linux and the RF24 Bridge Gateway sketch, through the
Arduino Router. Runs on the board itself (not inside an app), without root:

  sudo ip tuntap add dev tun_nrf24 mode tun user $USER     # once, plus address/MTU
  sudo apt-get install -y python3-msgpack                  # once
  python3 rf24_bridge_gateway.py [-i tun_nrf24] [-s /var/run/arduino-router.sock] [-v]

The user needs to be in the arduino-router group to reach the router socket.
The gateway follows the sketch: it polls the sketch's "rf24_alive" and stays
attached to the TUN only while that answers, so it can be left running all the
time and the interface goes to NO-CARRIER whenever the app is stopped.
"""

import argparse
import collections
import fcntl
import ipaddress
import os
import selectors
import socket
import struct
import sys
import time

import msgpack

TUNSETIFF = 0x400454CA
IFF_TUN = 0x0001
IFF_NO_PI = 0x1000

# MessagePack-RPC message types
REQUEST, RESPONSE, NOTIFICATION = 0, 1, 2

# Router and Arduino_RouterBridge error codes
ROUTE_ALREADY_EXISTS_ERR = 0x05
FUNCTION_NOT_FOUND_ERR = 0xFE

MAX_QUEUE = 64

# A Bridge message is limited to 256 bytes on the MCU, so packets cross it in
# parts of this size, tagged with their offset and the packet's total size
# (BRIDGE_PART_SIZE in sketch.ino). The method names are short to leave room
# for data: a 224-byte part comes to at most 246 bytes with its framing.
BRIDGE_PART_SIZE = 224
RX_METHOD = "rf24r"  # Sketch -> gateway notifications
TX_METHOD = "rf24t"  # Gateway -> sketch requests
# Parts sent to the sketch before the first one is answered, so the next part
# is already waiting when the sketch has handled one. 1 waits for every answer.
TX_WINDOW = 1
TX_TIMEOUT = 5.0

# Seconds between "rf24_alive" polls and before an unanswered one counts as missed;
# the sketch counts as stopped after PROBE_MISSES misses in a row
PROBE_INTERVAL = 2.0
PROBE_TIMEOUT = 3.0
PROBE_MISSES = 3


def tun_open(name):
    """Attaches to an existing persistent TUN owned by this user. Raises OSError."""
    fd = os.open("/dev/net/tun", os.O_RDWR | os.O_CLOEXEC)
    try:
        fcntl.ioctl(fd, TUNSETIFF, struct.pack("16sH", name.encode(), IFF_TUN | IFF_NO_PI))
    except OSError:
        os.close(fd)
        raise
    return fd


def log_packet(direction, p):
    """One line per IPv4 packet: direction, addresses, protocol, ports and TCP flags."""
    if len(p) < 20 or p[0] >> 4 != 4:
        print(f"{direction} non-IPv4, {len(p)} bytes", flush=True)
        return
    ihl = (p[0] & 0x0F) * 4
    src, dst, proto = ipaddress.IPv4Address(p[12:16]), ipaddress.IPv4Address(p[16:20]), p[9]
    frag_offset = (struct.unpack_from("!H", p, 6)[0] & 0x1FFF) * 8
    if frag_offset:
        # A later fragment carries no transport header
        print(f"{direction} {src} > {dst} proto {proto} fragment @{frag_offset} {len(p)} bytes", flush=True)
    elif proto in (socket.IPPROTO_TCP, socket.IPPROTO_UDP) and len(p) >= ihl + 4:
        sport, dport = struct.unpack_from("!HH", p, ihl)
        flags = ""
        if proto == socket.IPPROTO_TCP and len(p) >= ihl + 14:
            f = p[ihl + 13]
            flags = "".join(c for bit, c in ((0x02, "S"), (0x10, "A"), (0x08, "P"), (0x01, "F"), (0x04, "R")) if f & bit)
            if f & 0x02:
                # Show the MSS option of SYN and SYN-ACK packets
                end, i = min(ihl + (p[ihl + 12] >> 4) * 4, len(p)), ihl + 20
                while i < end and p[i] != 0:
                    if p[i] == 1:
                        i += 1
                    elif p[i] == 2 and i + 4 <= end:
                        flags += f" mss={struct.unpack_from('!H', p, i + 2)[0]}"
                        break
                    elif i + 1 < end and p[i + 1] >= 2:
                        i += p[i + 1]
                    else:
                        break
        name = "TCP" if proto == socket.IPPROTO_TCP else "UDP"
        print(f"{direction} {src}:{sport} > {dst}:{dport} {name} {flags} {len(p)} bytes", flush=True)
    else:
        print(f"{direction} {src} > {dst} proto {proto} {len(p)} bytes", flush=True)


class TxPacket:
    """A packet on its way to the sketch, part by part."""

    __slots__ = ("data", "offset", "failed")

    def __init__(self, data):
        self.data = data
        self.offset = 0  # Of the next part to send
        self.failed = False


class RouterLink:
    """MessagePack-RPC client for the Arduino Router: packets arrive from the
    sketch as RX_METHOD notifications and go back to it as TX_METHOD requests."""

    def __init__(self, path):
        self.path = path
        self.sock = None
        self.next_id = 1
        self.rx = collections.deque()
        self.rx_part = bytearray()
        self.tx_queue = collections.deque()
        self.tx_packet = None  # TxPacket whose parts are being sent
        # Request id -> (TxPacket, time sent) of the parts awaiting their answer
        self.tx_inflight = collections.OrderedDict()
        self.tx_failures = 0
        self.tx_dropped = 0
        self.rx_dropped = 0
        # Whether the sketch is running, from polling its "rf24_alive"
        self.alive = False
        self.probe_id = None
        self.probe_sent = 0.0
        self.misses = 0
        self.miss_reason = ""

    def connect(self, timeout=5.0):
        """Connects and registers RX_METHOD. Raises OSError on failure."""
        self.close()
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(timeout)
        try:
            sock.connect(self.path)
            self.sock = sock
            self.unpacker = msgpack.Unpacker(raw=False)
            register_id = self._send_request("$/register", [RX_METHOD])

            deadline = time.monotonic() + timeout
            while True:
                sock.settimeout(max(deadline - time.monotonic(), 0.01))
                data = sock.recv(4096)
                if not data:
                    raise ConnectionError("router closed the connection")
                self.unpacker.feed(data)
                for msg in self.unpacker:
                    if isinstance(msg, list) and len(msg) == 4 and msg[0] == RESPONSE and msg[1] == register_id:
                        error, result = msg[2], msg[3]
                        if error is not None and result is None:
                            code, text = (error + [None, None])[:2] if isinstance(error, list) else (None, error)
                            hint = " (another client already provides it)" if code == ROUTE_ALREADY_EXISTS_ERR else ""
                            raise ConnectionError(f"$/register {RX_METHOD} failed: {text}{hint}")
                        sock.settimeout(timeout)  # Sends stay bounded
                        return
                    self._handle(msg)
        except (OSError, socket.timeout):
            self.close()
            raise

    def close(self):
        if self.sock is not None:
            self.sock.close()
            self.sock = None
        self.alive = False
        self.probe_id = None
        self.misses = 0
        self.miss_reason = "router connection closed"
        self.rx_part.clear()
        self.tx_queue.clear()
        self.tx_packet = None
        self.tx_inflight.clear()

    def tick(self):
        """Housekeeping, to call at least once a second: polls the sketch and
        gives up on packet parts that were never answered."""
        self.probe()
        if self.tx_inflight:
            _, sent, _ = next(iter(self.tx_inflight.values()))
            if time.monotonic() - sent > TX_TIMEOUT:
                for packet, _, offset in self.tx_inflight.values():
                    self._tx_failed(packet, offset, f"no answer within {TX_TIMEOUT:g}s")
                self.tx_inflight.clear()
                self._pump()

    def probe(self):
        """Polls the sketch's "rf24_alive"; the answers update self.alive."""
        now = time.monotonic()
        if self.probe_id is not None:
            if now - self.probe_sent < PROBE_TIMEOUT:
                return
            self.probe_id = None
            self._miss(f"no answer within {PROBE_TIMEOUT:g}s")
        if now - self.probe_sent >= PROBE_INTERVAL:
            self.probe_id = self._send_request("rf24_alive", [])
            self.probe_sent = now

    def _miss(self, reason):
        self.misses += 1
        self.miss_reason = reason
        if self.alive:
            print(f"rf24_alive missed {self.misses}/{PROBE_MISSES}: {reason}", file=sys.stderr, flush=True)
        if self.misses >= PROBE_MISSES:
            self.alive = False

    def fileno(self):
        return self.sock.fileno()

    def update(self):
        """Handles what the router has sent. Call when the socket is readable."""
        data = self.sock.recv(65536)
        if not data:
            raise ConnectionError("router closed the connection")
        self.unpacker.feed(data)
        for msg in self.unpacker:
            self._handle(msg)

    def write(self, packet):
        """Queues a packet for the sketch. Its result arrives later; only failures are counted."""
        if len(self.tx_queue) >= MAX_QUEUE:
            self.tx_dropped += 1
            return
        self.tx_queue.append(packet)
        self._pump()

    def _pump(self):
        """Sends parts, of this packet and the next ones, until TX_WINDOW are awaiting their answer."""
        while len(self.tx_inflight) < TX_WINDOW:
            if self.tx_packet is None:
                if not self.tx_queue:
                    return
                self.tx_packet = TxPacket(self.tx_queue.popleft())
            packet = self.tx_packet
            offset = packet.offset
            part = packet.data[offset:offset + BRIDGE_PART_SIZE]
            msgid = self._send_request(TX_METHOD, [part, offset, len(packet.data)])
            self.tx_inflight[msgid] = (packet, time.monotonic(), offset)
            packet.offset += len(part)
            if packet.offset >= len(packet.data):
                self.tx_packet = None  # All parts sent

    def _tx_failed(self, packet, offset, reason):
        """Counts a packet as failed once, logs why, and sends none of its remaining parts."""
        if not packet.failed:
            packet.failed = True
            self.tx_failures += 1
            p = packet.data
            # A refused last part means the sketch found no mesh address for the
            # destination or the radio did not deliver it; an earlier one, a part
            # out of sequence
            which = "last part" if offset + BRIDGE_PART_SIZE >= len(p) else f"part @{offset}"
            print(f"tx failed: {ipaddress.IPv4Address(p[12:16])} > {ipaddress.IPv4Address(p[16:20])}"
                  f" proto {p[9]} {len(p)} bytes, {which}: {reason}", file=sys.stderr, flush=True)
        if self.tx_packet is packet:
            self.tx_packet = None

    def _send_request(self, method, params):
        msgid = self.next_id
        self.next_id = (self.next_id + 1) & 0xFFFFFFFF or 1
        self.sock.sendall(msgpack.packb([REQUEST, msgid, method, params], use_bin_type=True))
        return msgid

    def _handle(self, msg):
        if not isinstance(msg, list) or len(msg) < 3:
            return
        kind = msg[0]
        if kind == NOTIFICATION and len(msg) == 3:
            if msg[1] == RX_METHOD and isinstance(msg[2], list) and len(msg[2]) == 3:
                self._rx_part(*msg[2])
        elif kind == REQUEST and len(msg) == 4:
            # In case the sketch uses call instead of notify
            msgid, method, params = msg[1], msg[2], msg[3]
            if method == RX_METHOD and isinstance(params, list) and len(params) == 3:
                self._rx_part(*params)
                reply = [RESPONSE, msgid, None, True]
            else:
                reply = [RESPONSE, msgid, [FUNCTION_NOT_FOUND_ERR, f"Method not found: '{method}'"], None]
            self.sock.sendall(msgpack.packb(reply, use_bin_type=True))
        elif kind == RESPONSE and len(msg) == 4:
            error, result = msg[2], msg[3]
            if self.probe_id is not None and msg[1] == self.probe_id:
                self.probe_id = None
                if result is True:
                    self.alive = True
                    self.misses = 0
                else:
                    self._miss(f"answered {error if error is not None else result!r}")
            elif msg[1] in self.tx_inflight:
                packet, _, offset = self.tx_inflight.pop(msg[1])
                if result is not True:
                    # The sketch refused a part, or the radio did not deliver the packet
                    self._tx_failed(packet, offset, f"error {error!r}" if error is not None else f"answered {result!r}")
                self._pump()

    def _rx_part(self, part, offset, total):
        """Collects the parts of a packet from the sketch and queues it once complete."""
        # Byte vectors may arrive as bin or as an array of integers
        if isinstance(part, list):
            try:
                part = bytes(part)
            except (TypeError, ValueError):
                part = None
        if offset == 0:
            self.rx_part.clear()
        if not isinstance(part, bytes) or offset != len(self.rx_part) or offset + len(part) > total:
            # A part went missing: drop the packet
            self.rx_part.clear()
            self.rx_dropped += 1
            return
        self.rx_part += part
        if len(self.rx_part) < total:
            return
        packet = bytes(self.rx_part)
        self.rx_part.clear()
        if len(self.rx) >= MAX_QUEUE:
            self.rx_dropped += 1
            return
        self.rx.append(packet)


def main():
    parser = argparse.ArgumentParser(description="RF24 Bridge Gateway: TUN <-> Arduino Router")
    parser.add_argument("-i", "--interface", default="tun_nrf24", help="existing TUN interface (default: tun_nrf24)")
    parser.add_argument("-s", "--socket", default="/var/run/arduino-router.sock", help="router socket")
    parser.add_argument("-v", "--verbose", action="store_true", help="log every packet")
    parser.add_argument("--exit-on-stop", action="store_true",
                        help="exit when the sketch stops, so a service manager restarts the gateway with its current code")
    args = parser.parse_args()

    link = RouterLink(args.socket)
    sel = selectors.DefaultSelector()
    tun = None  # Attached only while the sketch is running
    reported = (0, 0, 0)

    def detach(reason):
        nonlocal tun
        if tun is not None:
            sel.unregister(tun)
            os.close(tun)
            tun = None
            link.rx.clear()
            print(f"{reason}: detached from {args.interface}", flush=True)

    try:
        while True:
            if link.sock is None:
                try:
                    link.connect()
                except (OSError, socket.timeout) as e:
                    print(f"Router: {e}", file=sys.stderr, flush=True)
                    time.sleep(2)
                    continue
                router_sock = link.sock
                sel.register(router_sock, selectors.EVENT_READ, "router")
                print(f"Connected to the Arduino Router, {RX_METHOD} registered", flush=True)

            try:
                for key, _ in sel.select(timeout=1.0):
                    if key.data == "tun":
                        # Linux -> radio: only IPv4 is routed by the sketch
                        packet = os.read(tun, 65536)
                        if len(packet) >= 20 and packet[0] >> 4 == 4:
                            if args.verbose:
                                log_packet("to radio  ", packet)
                            link.write(packet)
                    else:
                        link.update()

                # Radio -> Linux
                while link.rx and tun is not None:
                    packet = link.rx.popleft()
                    if args.verbose:
                        log_packet("from radio", packet)
                    try:
                        os.write(tun, packet)
                    except OSError as e:
                        print(f"tun write: {e}", file=sys.stderr, flush=True)

                link.tick()
            except OSError as e:  # Includes ConnectionError and socket.timeout
                print(f"Router connection lost: {e}", file=sys.stderr, flush=True)
                sel.unregister(router_sock)
                link.close()
                detach("Router connection lost")
                continue

            # Follow the sketch: the TUN carries traffic only while it runs
            if link.alive and tun is None:
                try:
                    tun = tun_open(args.interface)
                except OSError as e:
                    print(f"Cannot attach to {args.interface}: {e.strerror}", file=sys.stderr, flush=True)
                    time.sleep(2)
                    continue
                sel.register(tun, selectors.EVENT_READ, "tun")
                print(f"Sketch running: attached to {args.interface}", flush=True)
            elif not link.alive and tun is not None:
                detach(f"Sketch stopped ({link.miss_reason})")
                if args.exit_on_stop:
                    print("Exiting, to restart with the current gateway code", flush=True)
                    return

            if (link.tx_failures, link.rx_dropped, link.tx_dropped) != reported:
                reported = (link.tx_failures, link.rx_dropped, link.tx_dropped)
                print(f"tx failures: {reported[0]}, rx dropped: {reported[1]}, tx queue full: {reported[2]}",
                      file=sys.stderr, flush=True)
    except KeyboardInterrupt:
        pass
    finally:
        link.close()
        if tun is not None:
            os.close(tun)


if __name__ == "__main__":
    main()
