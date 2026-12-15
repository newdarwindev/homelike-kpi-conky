"""Summarize the configured Runspindle repositories' self-hosted runners."""

import hashlib
import json
import re
import sqlite3
import stat
import subprocess
import sys
import time

from live_actions import choose, read_snapshot, reservation_job, run_key, shorten, step_label, timing
from collections import Counter
from functools import lru_cache
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime
from pathlib import Path

from conky_style import STYLED, badge, literal, tint


FLEET_CONFIG = Path("/opt/runspindle-fleet/fleet/config.json")
FLEET_DB = Path.home() / ".local/state/runspindle-fleet/fleet.sqlite"
PROFILES = {
    "enable-light-slot": (3, "light"),
    "enable-third-ordinary-slot": (3, "ordinary"),
    "enable-four-mixed-slots": (4, "mixed"),
}
PROFILE_DIR = Path("/etc/runspindle-fleet")
HOST_HELPER = "/opt/runspindle-fleet/tools/runner_fleet/host_helper.py"
OBSERVATION_ERRORS = (subprocess.SubprocessError, OSError, ValueError, KeyError, TypeError)
LIVE_VM_STATES = ("active", "activating", "deactivating", "reloading")
RUNNER_TONES = {"busy": "info", "idle": "good", "offline": "muted", "unregistered": "muted"}
JOB_TONES = {
    "success": "good",
    "failure": "error",
    "timed_out": "error",
    "action_required": "warning",
    "cancelled": "muted",
    "skipped": "muted",
    "neutral": "muted",
    "in_progress": "info",
}


RUNNER_FONT = "DejaVu Sans Mono:size=8"
RUNNER_BOLD = "DejaVu Sans Mono:bold:size=8"
RUNNER_LINE_WIDTH = 77
CONKY_MARKUP = re.compile(r"\$\{[^}]*\}")


def runner_label(value):
    colored = tint(value, "accent")
    return "${font " + RUNNER_BOLD + "}" + colored + "${font " + RUNNER_FONT + "}" if STYLED else colored


def compact_lines(fields, *, indent="  "):
    """Pack related fields into the narrow runner panel without hiding any field."""
    lines = []
    current = indent
    for field in fields:
        if not field:
            continue
        separator = " · " if current != indent else ""
        if separator and len(CONKY_MARKUP.sub("", current + separator + field)) > RUNNER_LINE_WIDTH:
            lines.append(current)
            current = indent
            separator = ""
        current += separator + field
    if current != indent:
        lines.append(current)
    return lines


def runner_panel(text):
    return "${font " + RUNNER_FONT + "}" + text + "${font}" if STYLED else text


def service_badge(text, state):
    tone = {"active": "good", "inactive": "muted", "failed": "error"}.get(state, "warning")
    return badge(text, tone)


def github_summary(snapshot=None, now=None):
    try:
        targets = json.loads(FLEET_CONFIG.read_text())["repositories"]
    except OBSERVATION_ERRORS:
        return badge("GitHub inventory unavailable · fleet configuration unreadable", "warning")
    snapshot = read_snapshot() if snapshot is None else snapshot
    now = time.time() if now is None else now
    inventory = snapshot.get("inventory", {})
    results = [
        Counter(inventory[r]["names"].values())
        for r in targets
        if inventory.get(r, {}).get("ok") and now - inventory[r]["checked"] <= 165
    ]
    checked = f"{len(results)}/{len(targets)} repos checked"
    if len(results) != len(targets):
        return badge(f"GitHub inventory incomplete · {checked}", "warning")

    counts = sum(results, Counter())
    if not counts:
        return f"{badge('GitHub', 'accent')} · {tint('0 self-hosted runners', 'muted')} · {checked}"
    groups = [
        badge(f"{counts[state]} {state}", tone if counts[state] else "muted")
        for state, tone in RUNNER_TONES.items()
        if state != "unregistered"
    ]
    if counts["unknown"]:
        groups.append(badge(f"{counts['unknown']} unknown", "warning"))
    return " · ".join([badge("GitHub", "accent"), *groups, checked])


def slot_resource(slot):
    # Include WAL changes. The idle fleet has thousands of historical rows,
    # but a stable ledger does not require a full rescan every five seconds.
    def signature(path):
        try:
            st = path.stat()
        except FileNotFoundError:
            return None
        return st.st_ino, st.st_size, st.st_mtime_ns

    return cached_resource(
        slot, signature(FLEET_DB), signature(Path(str(FLEET_DB) + "-wal")), int(time.monotonic() // 60)
    )


@lru_cache(maxsize=12)
def cached_resource(slot, db_stamp, wal_stamp, minute):
    connection = sqlite3.connect(f"{FLEET_DB.as_uri()}?mode=ro", uri=True, timeout=1)
    with closing(connection) as db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN")
        return read_slot_resource(db, slot)


def read_slot_resource(db, slot):
    row = db.execute("SELECT * FROM resources WHERE slot = ? AND phase != 'destroyed'", (slot,)).fetchone()
    if row is None:
        row = db.execute(
            """SELECT * FROM resources WHERE slot = ? AND phase = 'destroyed'
               AND json_extract(details, '$.pilot_result.job.conclusion') IS NOT NULL
               ORDER BY updated DESC LIMIT 1""",
            (slot,),
        ).fetchone()
    if row is None:
        return None
    event = db.execute(
        """SELECT at, json_extract(details, '$.job') FROM events
           WHERE resource = ? AND kind = 'reserved' ORDER BY id LIMIT 1""",
        (row["id"],),
    ).fetchone()
    reserved = json.loads(event[1]) if event else {}
    return {
        **row,
        "reserved": reserved,
        "reserved_at": event[0] if event else 0,
        "job_name": reserved.get("name"),
    }


def render_job(label, repository, title, status):
    result = badge(
        status.replace("_", " "),
        JOB_TONES.get(status, "warning" if status == "GitHub status unverified" else "muted"),
    )
    title = literal(" ".join(title.split())[:48])
    return compact_lines((tint(label, "muted"), repository, title, result))


def observe_vm(slot):
    output = subprocess.check_output(
        [
            "/usr/bin/systemctl",
            "show",
            f"runspindle-vm-{slot}.service",
            "--property=LoadState,ActiveState,MainPID,ControlGroup,MemoryPeak",
        ],
        text=True,
        stderr=subprocess.DEVNULL,
        timeout=2,
    )
    fields = dict(line.split("=", 1) for line in output.splitlines() if "=" in line)
    state = fields["ActiveState"]
    pid = fields["MainPID"]
    if (
        fields["LoadState"] not in ("loaded", "not-found")
        or state not in (*LIVE_VM_STATES, "inactive", "failed")
        or not re.fullmatch(r"0|[1-9][0-9]*", pid)
        or (fields["LoadState"] == "not-found" and state != "inactive")
        or (state in ("inactive", "failed") and pid != "0")
        or (state == "active" and pid == "0")
    ):
        raise ValueError("Invalid VM unit observation")
    return fields


def owns_vm(slot, guest, resource_id):
    try:
        ownership = json.loads(
            subprocess.check_output(
                ["/usr/bin/sudo", "-n", "/usr/bin/python3", HOST_HELPER, "observe", str(slot)],
                text=True,
                stderr=subprocess.DEVNULL,
                timeout=2,
            )
        )
        return (
            ownership["slot"] == slot
            and ownership["ActiveState"] == guest["ActiveState"]
            and ownership["MainPID"] == guest["MainPID"]
            and ownership["resource_id"] == resource_id
        )
    except OBSERVATION_ERRORS:
        return False


def slot_summary(config, slot, snapshot):
    prefix = f"Strix slot {slot}"
    try:
        guest = observe_vm(slot)
        state = guest["ActiveState"]
        vm_up = state in LIVE_VM_STATES
    except OBSERVATION_ERRORS:
        return [f"{prefix} · {badge('VM observation unavailable', 'warning')}"]

    label = f"{runner_label(prefix)} · {service_badge(f'VM {state}', state)}"
    try:
        resource = slot_resource(slot)
        if resource is None:
            status = "idle" if state == "inactive" else "runner association unverified"
            return [f"{label} · {badge(status, 'muted' if state == 'inactive' else 'warning')}"]
        details = json.loads(resource["details"])
    except (sqlite3.Error, ValueError, OSError):
        return [f"{label} · {badge('runner ledger unavailable', 'warning')}"]

    repository = resource["repository"]
    short_repo = literal(repository.rsplit("/", 1)[-1])[:37]
    phase = resource["phase"]
    title = resource["job_name"] or f"Job {resource['requested_job']}"
    if vm_up and (phase == "destroyed" or not owns_vm(slot, guest, resource["id"])):
        return [f"{label} · {badge('runner association unverified', 'warning')}"]
    if phase == "destroyed":
        result = details["pilot_result"]["job"]["conclusion"]
        if state == "inactive":
            label += f" · {badge('idle', 'muted')}"
        return [label, *render_job("Last job", short_repo, title, result)]

    displayed_phase = phase.replace("_", " ")
    if state == "inactive" and phase == "registered":
        displayed_phase = "awaiting cleanup"
    phase_tone = "warning" if phase == "uncertain" else "info"
    header = [label, badge(displayed_phase, phase_tone)]
    if state == "active":
        try:
            peak = int(guest["MemoryPeak"])
            group = Path("/sys/fs/cgroup") / guest["ControlGroup"].lstrip("/")
            limit = int((group / "memory.max").read_text())
        except (KeyError, OSError, ValueError):
            pass
        else:
            gib = 1024**3
            tone = "warning" if peak >= 0.9 * limit else "muted"
            header.append(tint(f"peak {peak / gib:.1f}/{limit / gib:g} GiB", tone))
    if vm_up and details.get("runner_id") and not details.get("isolated_direct_pilot"):
        runners = snapshot.get("inventory", {}).get(repository.split("/")[-1], {})
        fresh = runners.get("ok") and time.time() - runners.get("checked", 0) <= 165
        runner_status = (
            runners.get("names", {}).get(resource["runner_name"], "unregistered") if fresh else "unverified"
        )
        header.append(badge(runner_status, RUNNER_TONES.get(runner_status, "warning")))

    repo_name = repository.split("/")[-1]
    details_line = [literal(shorten(repo_name, 23)), literal(shorten(title, 36))]
    local = reservation_job(resource, resource["reserved"], details)
    if not local:
        return compact_lines(header, indent="") + compact_lines(
            [*details_line, badge("Reserved · GitHub status unverified", "warning")]
        )
    run = snapshot.get("runs", {}).get(run_key(repo_name, local), {})
    remote = next((j for j in run.get("jobs", []) if j["id"] == local["id"]), None)
    if (
        remote
        and remote["status"] == "in_progress"
        and (
            remote.get("runner_name") != resource["runner_name"]
            or remote.get("runner_id") != details.get("runner_id")
        )
    ):
        return compact_lines(header, indent="") + compact_lines(
            [*details_line, badge("Runner assignment unverified", "warning")]
        )
    job = choose(remote, local, run.get("checked", 0))
    if not job:
        outcome = local.get("conclusion") or ("awaiting result" if run.get("checked") else "unverified")
        return compact_lines(header, indent="") + compact_lines(
            [*details_line, badge(outcome, JOB_TONES.get(outcome, "muted"))]
        )
    now = time.time()
    duration, late, fresh, stale = timing(job, config, now)
    header.append(tint(duration, "warning" if late else "info"))
    if job["status"] == "in_progress":
        details_line.append(literal(step_label(job, now, 48)))
    details_line.append(tint(fresh, "warning" if stale else "muted"))
    return compact_lines(header, indent="") + compact_lines(details_line)


def configured_profile(capacity, profile_dir=PROFILE_DIR):
    active = []
    for filename, profile in PROFILES.items():
        try:
            flag = (profile_dir / filename).lstat()
        except FileNotFoundError:
            continue
        if not stat.S_ISREG(flag.st_mode) or flag.st_uid != 0 or flag.st_mode & 0o022:
            raise ValueError("unsafe slot profile flag")
        active.append(profile)
    if len(active) > 1:
        raise ValueError("conflicting slot profiles")
    return active[0] if active else (capacity, "standard")


SELECTOR = Path("/etc/runspindle-fleet/serial-release.json")
RELEASES = Path("/opt/runspindle-fleet/serial-releases")
SLOT_VIEW = Path.home() / ".local/bin/strix-ci-slots"


def pool_reading():
    """Read the selected continuous pool. Legacy hosts have no such selection."""
    try:
        raw = SELECTOR.read_bytes()
    except FileNotFoundError:
        return None
    selected = json.loads(raw)
    release = selected["release"]
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{1,99}", release):
        raise ValueError("invalid release")
    manifest = (RELEASES / release / "release.json").read_bytes()
    if hashlib.sha256(manifest).hexdigest() != selected["digest"]:
        raise ValueError("release changed")
    package = json.loads(manifest)
    pool = package.get("pool") or {}
    if not pool.get("continuous"):
        return None
    if (
        package["release"] != release
        or pool["slots"] != list(range(4))
        or pool["maximum"] != 4
        or pool["continuous"]["slots"] != 4
    ):
        raise ValueError("unknown pool layout")
    view = json.loads(
        subprocess.check_output(
            [str(SLOT_VIEW), "--json"],
            stderr=subprocess.DEVNULL,
            timeout=4,
        )
    )
    if (
        SELECTOR.read_bytes() != raw
        or view["release"] != release
        or [lane["slot"] for lane in view["lanes"]] != pool["slots"]
    ):
        raise ValueError("slot selection changed")
    sampled = datetime.fromisoformat(view["utc"]).timestamp()
    if not 0 <= time.time() - sampled <= 10:
        raise ValueError("stale measurement")
    if sum(lane["vm"] is True for lane in view["lanes"]) != view["vms"]:
        raise ValueError("inconsistent VM count")
    return view


def live_rows(view, now):
    elapsed = int(now - datetime.fromisoformat(view["utc"]).timestamp())
    if not 0 <= elapsed <= 12:
        raise ValueError("stale measurement")
    rows = []
    for lane in view["lanes"]:
        vm, phase = lane["vm"], lane["phase"] or "unknown"
        age = lane.get("age")
        if age is not None:
            age += elapsed
        status = phase
        if phase == "registered":
            if not vm:
                status = "VM down"
            elif lane.get("status") == "completed":
                status = "finishing"
            elif age is not None and age > 30:
                status = "stale"
            elif (
                lane.get("status") == "in_progress"
                and lane.get("runner")
                and age is not None
                and 0 <= age <= 30
            ):
                status = "running"
        elif phase == "isolated":
            status = "preparing"
        elif phase == "destroying":
            status = "cleanup"
        name = (lane.get("repository") or "").removeprefix("runspindle-")
        job = "  /  ".join(filter(None, (name, lane.get("name"))))
        if not job and lane.get("job"):
            job = f"job {lane['job']}"
        runner = f"#{lane['runner']}" if lane.get("runner") else "—"
        memory = f"{lane['current'] / 1024:.1f} GiB" if vm else "—"
        rows.append((lane["slot"], status, job or "—", runner, memory))
    running = sum(row[1] == "running" for row in rows)
    total = len(rows)
    header = f"Strix {view['service']}   ·   {view['vms']}/{total} VMs   ·   {running}/{total} running"
    sec = view["history"]["actions"]["seconds"][total]
    span = int(view["window"])
    waiting = view.get("waiting")
    queue = f"{waiting} waiting" if waiting is not None else "queue unknown"
    detail = f"{queue}   ·   {total}/{total} running for {int(sec)}s total in {span // 60}m {span % 60:02d}s"
    return header, rows, detail


def slot_inventory(snapshot):
    config = json.loads(FLEET_CONFIG.read_text())
    capacity, profile = configured_profile(config["hosts"]["strix"]["capacity"])
    if not isinstance(capacity, int) or capacity < 0:
        raise ValueError("Invalid fleet slot capacity")
    with ThreadPoolExecutor(max_workers=min(8, capacity or 1)) as pool:
        slots = list(pool.map(lambda slot: slot_summary(config, slot, snapshot), range(capacity)))
    return profile, slots


def show_slots():
    try:
        view = pool_reading()
        if view:
            header, rows, detail = live_rows(view, time.time())
            print(literal(header))
            for index, status, job, runner, memory in rows:
                print(literal(f"Strix slot {index} · {status} · {job} · {runner} · {memory}"))
            print(literal(detail))
            return
        state = dispatcher_state()
        profile, slots = slot_inventory(read_snapshot())
    except (*OBSERVATION_ERRORS, AttributeError, IndexError, sqlite3.Error):
        print(badge("Strix slots unavailable · check pool status and fleet configuration", "warning"))
        return
    lines = [
        f"{runner_label('Strix dispatcher')} · {service_badge(state, state)} · "
        f"{tint(f'{len(slots)} {profile} slots', 'muted')}"
    ]
    for slot_lines in slots:
        lines.extend(slot_lines)
    print(runner_panel("\n".join(lines)))


def dispatcher_state():
    try:
        result = subprocess.run(
            [
                "/usr/bin/systemctl",
                "--user",
                "show",
                "runspindle-strix-direct.service",
                "--property=ActiveState",
                "--value",
            ],
            capture_output=True,
            text=True,
            timeout=2,
            check=True,
        )
    except (subprocess.SubprocessError, OSError):
        return "unavailable"
    return result.stdout.strip() or "unavailable"


if __name__ == "__main__":
    if "--slots" in sys.argv[1:]:
        show_slots()
    else:
        summary = github_summary()
        print(runner_panel(f"{summary} · {tint(datetime.now().strftime('%H:%M:%S'), 'muted')}"))
