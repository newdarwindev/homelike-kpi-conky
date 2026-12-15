"""Read-only inventory of local disks, filesystems, swap and thin pool usage."""

import json
import os
import subprocess
import sys
from pathlib import Path

from conky_style import badge, literal, tint


MOUNT_LABELS = {
    "/srv/builds": "Builds",
    "/srv/kubernetes": "Kubernetes",
    "/srv/runspindle-capacity-20261115": "Fleet",
    "/srv/share64_relay": "Share64",
    "/srv/stean-deck": "stean-deck",
    "/var/lib/docker": "Docker",
}
DEVICE_LABELS = {"pve-transmission--data": "Transmission"}
COLUMN_WIDTH = 36
BAR_WIDTH = 7
ERRORS = (subprocess.SubprocessError, OSError, ValueError, KeyError, IndexError, TypeError)


def inventory(command, key):
    return json.loads(subprocess.check_output(command, text=True, timeout=4, stderr=subprocess.DEVNULL))[key]


def pool_usage():
    try:
        report = inventory(
            [
                "/usr/bin/sudo",
                "-n",
                "/usr/sbin/lvs",
                "--reportformat",
                "json",
                "-o",
                "data_percent,metadata_percent",
                "pve/data",
            ],
            "report",
        )
        pool = report[0]["lv"][0]
        data, meta = float(pool["data_percent"]), float(pool["metadata_percent"])
        peak = max(data, meta)
        tone = "error" if peak >= 90 else "warning" if peak >= 75 else "muted"
        return f"Pool  {data:.1f}% data  ·  {meta:.1f}% metadata", tone
    except ERRORS:
        return "Pool unavailable", "warning"


def size(amount):
    for unit in ("B", "K", "M", "G", "T", "P"):
        if amount < 1024 or unit == "P":
            precision = 1 if 0 < amount < 10 else 0
            return f"{amount:.{precision}f}".removesuffix(".0") + unit
        amount /= 1024


def usage_bar(percent):
    ticks = BAR_WIDTH * 2
    filled = (ticks * percent + 50) // 100
    if 0 < percent < 100:
        filled = max(1, min(ticks - 1, filled))
    blocks, half = divmod(filled, 2)
    return ("▄" * blocks + "▖" * half).ljust(BAR_WIDTH, "▁")


def mounted(target):
    label = MOUNT_LABELS.get(target, target)
    try:
        stats = os.statvfs(target)
    except OSError:
        return label, "unavailable", None, "warning"
    used = stats.f_blocks - stats.f_bfree
    usable = used + stats.f_bavail
    percent = (100 * used + usable - 1) // usable if usable else 0
    available = stats.f_bavail * stats.f_frsize
    free = size(available)
    tone = "error" if percent >= 90 else "warning" if percent >= 75 else "good"
    if target == "/":
        gib = available / 1024**3
        free = f"{gib:.1f}G"
        tone = "error" if gib < 30 else "warning" if gib <= 35 else "good"
    return label, free, percent, tone


def volumes():
    devices = inventory(
        ["/usr/bin/lsblk", "--bytes", "--list", "--json", "--output", "NAME,MAJ:MIN,TYPE,SIZE,FSTYPE,LABEL"],
        "blockdevices",
    )
    mounts = inventory(
        ["/usr/bin/findmnt", "--kernel", "--list", "--json", "--output", "MAJ:MIN,TARGET,SOURCE,FSROOT"],
        "filesystems",
    )
    targets = {}
    for mount in sorted(
        mounts, key=lambda m: (m["target"] != "/", m["fsroot"] != "/", m["target"].count("/"), m["target"])
    ):
        if mount["source"].startswith("/dev/"):
            targets.setdefault(mount["maj:min"], mount["target"])
    disks = [(d["name"], f"{size(d['size'])} disk", None, "accent") for d in devices if d["type"] == "disk"]
    entries = [mounted(target) for target in targets.values()]
    swaps = set()
    try:
        for row in Path("/proc/swaps").read_text().splitlines()[1:]:
            dev = os.stat(row.split()[0]).st_rdev
            swaps.add(f"{os.major(dev)}:{os.minor(dev)}")
    except OSError:
        swaps = None
    for device in devices:
        filesystem = device["fstype"]
        if (
            device["maj:min"] in targets
            or device["type"] in ("disk", "loop")
            or not filesystem
            or filesystem in ("LVM2_member", "linux_raid_member")
        ):
            continue
        name = device["name"]
        label = device["label"] or DEVICE_LABELS.get(name, name)
        state, tone = "unmounted", "muted"
        if filesystem == "swap":
            active = swaps is not None and device["maj:min"] in swaps
            state = "swap" if swaps is None else "swap on" if active else "swap off"
            tone = "accent" if active else "muted"
        entries.append((label, f"{size(device['size'])} {state}", None, tone))
    return disks + entries


def storage_cells():
    cells = []
    for label, detail, percent, tone in volumes():
        bar = ""
        if percent is not None:
            bar = " " + usage_bar(percent)
            detail += f" {percent}%"
        reading = f"{label} {detail}{bar}".ljust(COLUMN_WIDTH)
        cells.append(tint(literal(reading), tone))
    return cells


if __name__ == "__main__":
    if "--pool" in sys.argv:
        print(tint(*pool_usage()))
        sys.exit()
    try:
        entries = storage_cells()
    except ERRORS:
        print(badge("Storage inventory unavailable", "warning"))
    else:
        for start in range(0, len(entries), 2):
            print("".join(entries[start : start + 2]).rstrip())
