#!/usr/bin/env python3
"""Adds a spidev device to the VENTUNO Q's 40-pin header SPI controller, so the
radio can be driven from Linux through /dev/spidev0.0.

The kernel can't load overlays at runtime and arduino-linux-config only applies
its own built-in ones, so this merges the overlay into the boot device tree
(combined-dtb.dtb in the dtb_a partition), the same file arduino-linux-config
writes. combined-dtb.dtb holds one device tree per board; only the
"arduino,monza" one is changed.

`arduino-linux-config hw reload`, which also runs after every kernel update,
rewrites that file and drops the spidev device: run this again afterwards.

  sudo python3 rf24_spidev_overlay.py              # merge into dtb_a, then reboot
  sudo python3 rf24_spidev_overlay.py --check      # is it in dtb_a?
  sudo python3 rf24_spidev_overlay.py --restore F  # put a backup back
  python3 rf24_spidev_overlay.py --input F --output G   # dry run on a copy
"""

import argparse
import datetime
import os
import struct
import subprocess
import sys
import tempfile

# The controller behind the "spi0" bus alias (label spi3, qup0_se3, gpio25-28).
# Note: the device tree label "spi0" is a different, disabled controller.
SPI_PATH = "/soc@0/geniqup@9c0000/spi@98c000"
NODE_PATH = SPI_PATH + "/spidev@0"
SPI_HZ = 10000000
BOARD_COMPATIBLE = "arduino,monza"

PARTITION = "/dev/disk/by-partlabel/dtb_a"
DTB_NAME = "combined-dtb.dtb"
BACKUP_DIR = "/var/backups/rf24-spidev"

# "rohm,dh2228fv" is one of the compatibles the spidev driver binds to
OVERLAY = f"""/dts-v1/;
/plugin/;

/ {{
	fragment@0 {{
		target-path = "{SPI_PATH}";
		__overlay__ {{
			#address-cells = <1>;
			#size-cells = <0>;

			spidev@0 {{
				compatible = "rohm,dh2228fv";
				reg = <0>;
				spi-max-frequency = <{SPI_HZ}>;
			}};
		}};
	}};
}};
"""

FDT_MAGIC = 0xD00DFEED


def run(*cmd):
    return subprocess.run(cmd, check=True, capture_output=True, text=True).stdout


def ok(*cmd):
    return subprocess.run(cmd, capture_output=True).returncode == 0


def split_dtbs(data):
    """Splits a concatenation of device tree blobs."""
    blobs = []
    offset = 0
    while offset < len(data):
        magic, size = struct.unpack(">II", data[offset:offset + 8])
        if magic != FDT_MAGIC or size < 8 or offset + size > len(data):
            raise SystemExit(f"Not a device tree blob at offset {offset}")
        blobs.append(data[offset:offset + size])
        offset += size
    return blobs


def board_index(blobs, work):
    """Index of the one blob for this board."""
    matches = []
    for i, blob in enumerate(blobs):
        path = os.path.join(work, f"{i}.dtb")
        with open(path, "wb") as f:
            f.write(blob)
        if BOARD_COMPATIBLE in run("fdtget", "-t", "s", path, "/", "compatible").split():
            matches.append(i)
    if len(matches) != 1:
        raise SystemExit(f"Expected one {BOARD_COMPATIBLE} device tree, found {len(matches)}")
    return matches[0]


def is_applied(data):
    with tempfile.TemporaryDirectory() as work:
        blobs = split_dtbs(data)
        i = board_index(blobs, work)
        return ok("fdtget", os.path.join(work, f"{i}.dtb"), NODE_PATH, "compatible")


def merge(data):
    """Returns data with the overlay applied, or None if it already is."""
    with tempfile.TemporaryDirectory() as work:
        blobs = split_dtbs(data)
        i = board_index(blobs, work)
        base = os.path.join(work, f"{i}.dtb")
        if ok("fdtget", base, NODE_PATH, "compatible"):
            return None
        if run("fdtget", "-t", "s", base, SPI_PATH, "compatible").strip() == "":
            raise SystemExit(f"{SPI_PATH} not found")

        dts = os.path.join(work, "spidev.dts")
        dtbo = os.path.join(work, "spidev.dtbo")
        merged = os.path.join(work, "merged.dtb")
        with open(dts, "w") as f:
            f.write(OVERLAY)
        run("dtc", "-q", "-I", "dts", "-O", "dtb", "-o", dtbo, dts)
        run("fdtoverlay", "-i", base, "-o", merged, dtbo)

        # Check the result before it goes anywhere near the boot partition
        if run("fdtget", "-t", "s", merged, NODE_PATH, "compatible").strip() != "rohm,dh2228fv":
            raise SystemExit("Merged device tree has no spidev node")
        if run("fdtget", "-t", "s", merged, "/", "compatible") != run("fdtget", "-t", "s", base, "/", "compatible"):
            raise SystemExit("Merged device tree changed the board compatible")
        with open(merged, "rb") as f:
            blobs[i] = f.read()
        split_dtbs(blobs[i])

        print(f"Device tree {i} of {len(blobs)}: added {NODE_PATH}")
        return b"".join(blobs)


def write_file(path, data):
    tmp = path + ".new"
    with open(tmp, "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)
    os.sync()


class DtbPartition:
    """Mounts dtb_a for the duration of a with block."""

    def __init__(self, writable):
        self.options = "rw" if writable else "ro"

    def __enter__(self):
        if os.geteuid() != 0:
            raise SystemExit("Run with sudo")
        self.mnt = tempfile.mkdtemp(prefix="dtb_a.")
        run("mount", "-t", "vfat", "-o", self.options, PARTITION, self.mnt)
        path = os.path.join(self.mnt, DTB_NAME)
        if not os.path.isfile(path):
            files = ", ".join(os.listdir(self.mnt))
            self.__exit__()
            raise SystemExit(f"{DTB_NAME} not found in dtb_a (has: {files})")
        return path

    def __exit__(self, *exc):
        subprocess.run(["umount", self.mnt])
        os.rmdir(self.mnt)


def backup(data):
    os.makedirs(BACKUP_DIR, exist_ok=True)
    original = os.path.join(BACKUP_DIR, "combined-dtb.original.dtb")
    if not os.path.exists(original):
        write_file(original, data)
    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    path = os.path.join(BACKUP_DIR, f"combined-dtb.{stamp}.dtb")
    write_file(path, data)
    print(f"Backup: {path}")


def main():
    parser = argparse.ArgumentParser(description="Add spidev on spi@98c000 to the boot device tree")
    parser.add_argument("--check", action="store_true", help="report whether dtb_a has the spidev device")
    parser.add_argument("--restore", metavar="FILE", help="write a backup back to dtb_a")
    parser.add_argument("--input", metavar="FILE", help="dry run: read this file instead of dtb_a")
    parser.add_argument("--output", metavar="FILE", help="dry run: write the result here")
    args = parser.parse_args()

    if args.input:
        with open(args.input, "rb") as f:
            data = merge(f.read())
        if data is None:
            print("Already applied")
        elif args.output:
            write_file(args.output, data)
            print(f"Wrote {args.output}")
        return

    if args.check:
        with DtbPartition(writable=False) as path:
            with open(path, "rb") as f:
                print("spidev: applied" if is_applied(f.read()) else "spidev: not applied")
        return

    if args.restore:
        with open(args.restore, "rb") as f:
            data = f.read()
        split_dtbs(data)
        with DtbPartition(writable=True) as path:
            write_file(path, data)
        print("Restored. Reboot to apply.")
        return

    with DtbPartition(writable=True) as path:
        with open(path, "rb") as f:
            current = f.read()
        data = merge(current)
        if data is None:
            print("Already applied")
            return
        backup(current)
        write_file(path, data)
    print("Done. Reboot, then check: ls -l /dev/spidev0.0")


if __name__ == "__main__":
    try:
        main()
    except subprocess.CalledProcessError as e:
        sys.exit(f"{' '.join(e.cmd)} failed: {e.stderr.strip()}")
