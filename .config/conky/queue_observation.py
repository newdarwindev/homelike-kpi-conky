"""Read a bounded, local Strix queue observation without scheduling or querying anything."""

from collections import Counter
from datetime import datetime
import json
import math
import os
from pathlib import Path
import stat
import time

SNAPSHOT = Path.home() / ".local/state/runspindle-fleet/queue-snapshot-v1.json"
MAX_BYTES = 1024 * 1024
MAX_AGE = 300


def number(value):
    return value if type(value) is int and 0 <= value <= 100_000 else None


def timestamp(value):
    if type(value) in (int, float) and math.isfinite(value) and 0 < value < 10_000_000_000:
        return float(value)
    if isinstance(value, str) and len(value) <= 40:
        try:
            dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
            if dt.tzinfo is not None:
                return dt.timestamp()
        except (ValueError, OverflowError, OSError):
            pass
    return None


def unknown(label, tone="warning"):
    return ((f"Strix queue {label} · counts withheld", tone),)


def read_snapshot(path=None):
    try:
        fd = os.open(
            SNAPSHOT if path is None else path,
            os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW | os.O_CLOEXEC,
        )
        with os.fdopen(fd, "rb") as file:
            inf = os.fstat(file.fileno())
            if (
                not stat.S_ISREG(inf.st_mode) or inf.st_uid not in (0, os.getuid())
                or inf.st_mode & 0o022 or not 0 < inf.st_size <= MAX_BYTES
            ):
                return None
            raw = file.read(MAX_BYTES + 1)
            if len(raw) != inf.st_size:
                return None
            return json.loads(raw)
    except (OSError, ValueError, RecursionError):
        return None


def summary(snapshot, now=None):
    """Return at most two compact rows. Never fill unavailable evidence with zero."""
    if now is None:
        now = time.time()
    if not isinstance(snapshot, dict) or type(snapshot.get("schema_version")) is not int or snapshot["schema_version"] != 1:
        return unknown("unknown (no valid snapshot v1)")
    freshness = snapshot.get("freshness")
    if not isinstance(freshness, dict):
        return unknown("unknown (missing freshness)")
    observed, generated = (timestamp(snapshot.get(key)) for key in ("observed_at", "generated_at"))
    if observed is None or generated is None or observed > generated + 5 or generated > now + 5:
        return unknown("unknown (invalid timestamps)")
    age = max(0, int(now - observed))
    limit = number(freshness.get("max_age_seconds"))
    state = freshness.get("state")
    if state == "stale" or (limit and now - observed > min(limit, MAX_AGE)):
        return unknown(f"stale ({age}s old)")
    if state != "fresh" or not limit:
        return unknown("unknown (producer unverified)")
    slots, rows, counts = (snapshot.get(key) for key in ("slots", "rows", "counts"))
    if not isinstance(slots, dict) or not isinstance(rows, list) or not isinstance(counts, dict):
        return unknown("unknown (missing queue fields)")
    if len(rows) > 500 or not all(isinstance(row, dict) and isinstance(row.get("state"), str) for row in rows):
        return unknown("unknown (invalid queue rows)")
    states = Counter(row.get("state") for row in rows if isinstance(row.get("state"), str))
    eligible = number(snapshot.get("runnable"))
    configured = number(slots.get("configured"))
    free = number(slots.get("free"))
    active = number(slots.get("active"))
    if configured is not None and any(n is not None and n > configured for n in (free, active)):
        return unknown("unknown (inconsistent slot totals)")
    if active is not None and free is not None and configured is not None and active + free > configured:
        return unknown("unknown (inconsistent slot totals)")
    if eligible is not None and eligible != states["runnable"]:
        return unknown("unknown (inconsistent eligible total)")
    compatible_by_job = [number(row.get("compatible_free_slots")) for row in rows if row.get("state") == "runnable"]
    compatible = None
    if compatible_by_job and all(value is not None for value in compatible_by_job):
        compatible = max(compatible_by_job)
        if free is not None and compatible > free:
            return unknown("unknown (invalid compatible capacity)")
    # Counts are classified per row, not inferred from labels, free slots or workflow names.
    hold_count = states["waiting_dependencies"] + states["explicit_hold"]
    teardown_count = sum(
        row.get("teardown") == "pending" or row["state"] == "ended_waiting_teardown"
        for row in rows
    )
    teardown_uncertain = any(
        row["state"] == "workload_failed" and row.get("teardown") in (None, "unknown")
        for row in rows
    )
    show = lambda value: "?" if value is None else str(value)
    route = show(compatible) if eligible else ("n/a" if eligible == 0 else "?")
    tone = "warning" if eligible is None or configured is None or hold_count or teardown_count or teardown_uncertain else "info"
    teardown_suffix = " + ?" if teardown_uncertain else ""
    return (
        (f"Strix queue · {show(eligible)} eligible · {show(active)}/{show(configured)} active · {route} compatible max/job", tone),
        (f"Dependency/hold {hold_count} · Teardown pending {teardown_count}{teardown_suffix} · {age}s old", tone),
    )
