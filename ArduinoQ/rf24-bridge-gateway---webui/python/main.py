import time

from arduino.app_utils import App, Bridge
from arduino.app_bricks.web_ui import WebUI

# The Linux side of the gateway (TUN + routing) runs as a native service on the
# board, talking to the router socket directly, so it owns "rf24r" / "rf24t".
# Nothing here provides them, to avoid conflicting registrations. The web UI only
# polls "rf24_status" (sketch) and "rf24_gw_status" (gateway service).

POLL_INTERVAL = 2.0
# The board is only polled while the dashboard is open: for this many seconds
# after its last request
IDLE_AFTER = 10.0

# The sketch returns its status in parts of this size (BRIDGE_PART_SIZE in
# sketch.ino), as a Bridge message is limited to 256 bytes
STATUS_PART_SIZE = 224

# Field order of the sketch's status text (buildStatus() in sketch.ino)
STATUS_FIELDS = ("uptime", "chip", "channel", "dataRate", "paLevel", "rxRate", "txRate",
                 "rxBytes", "txBytes", "rxPackets", "txPackets", "txFailed", "rejectedNode0",
                 "networkOverruns", "networkCorruption", "userPacketsRx")
DATA_RATES = ("1MBPS", "2MBPS", "250KBPS")
PA_LEVELS = ("MIN", "LOW", "HIGH", "MAX", "ERROR")


def parse_sketch_status(text):
    values, authorized, nodes = text.split("|")
    s = dict(zip(STATUS_FIELDS, (int(v) for v in values.split(","))))
    s["chip"] = bool(s["chip"])
    s["dataRate"] = DATA_RATES[s["dataRate"]] if s["dataRate"] < len(DATA_RATES) else "?"
    s["paLevel"] = PA_LEVELS[s["paLevel"]] if s["paLevel"] < len(PA_LEVELS) else "?"
    s["rxRate"] /= 100
    s["txRate"] /= 100
    s["authorized"] = [int(v) for v in authorized.split(",") if v]
    s["nodes"] = [{"id": int(i), "address": "0" + a} for i, a in (n.split(":") for n in nodes.split(",") if n)]
    return s


def read_sketch_status():
    text = ""
    while True:
        part = Bridge.call("rf24_status", len(text))
        text += part
        if len(part) < STATUS_PART_SIZE:
            return parse_sketch_status(text)

# cors_origins="" keeps other web sites from reading the dashboard through a browser
web_ui = WebUI(cors_origins="")

latest = {"sketch": None, "gateway": None, "sketchError": "waiting for data", "gatewayError": "waiting for data", "time": 0}
last_request = 0.0


def poll():
    try:
        latest["sketch"] = read_sketch_status()
        latest["sketchError"] = None
    except Exception as e:
        latest["sketch"] = None
        latest["sketchError"] = str(e)
    try:
        latest["gateway"] = Bridge.call("rf24_gw_status")
        latest["gatewayError"] = None
    except Exception as e:
        latest["gateway"] = None
        latest["gatewayError"] = str(e)
    latest["time"] = int(time.time())


def status():
    global last_request
    last_request = time.monotonic()
    return latest


# The page in assets/index.html fetches this every few seconds
web_ui.expose_api("GET", "/status", status)


def loop():
    if time.monotonic() - last_request < IDLE_AFTER:
        poll()
    time.sleep(POLL_INTERVAL)


App.run(user_loop=loop)
