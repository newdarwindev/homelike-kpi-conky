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
# Exporter queue_snapshot.py schema v1: counts enumerate exactly these states.
ROW_STATES = {
    "runnable", "waiting_dependencies", "capacity_wait", "unmatched_route",
    "explicit_hold", "obsolete_tail", "running", "ended_waiting_teardown",
    "passed", "workload_failed", "unknown",
}
TEARDOWN_STATES = {"pending", "verified", "unknown", "not_applicable"}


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
        reason = freshness.get("reason")
        if reason == "input_sources_incomplete":
            return unknown("unknown (incomplete sources)")
        if reason == "slot_inventory_missing":
            return unknown("unknown (slot inventory missing)")
        return unknown("unknown (producer unverified)")
    slots, rows, counts = (snapshot.get(key) for key in ("slots", "rows", "counts"))
    if not isinstance(slots, dict) or not isinstance(rows, list) or not isinstance(counts, dict):
        return unknown("unknown (missing queue fields)")
    if len(rows) > 500 or any(
        not isinstance(row, dict) or not isinstance(row.get("state"), str)
        or row["state"] not in ROW_STATES or not isinstance(row.get("teardown"), str)
        or row["teardown"] not in TEARDOWN_STATES
        for row in rows
    ):
        return unknown("unknown (invalid queue rows)")
    states = Counter(row["state"] for row in rows)
    if counts.keys() != ROW_STATES or any(number(counts[key]) != states[key] for key in ROW_STATES):
        return unknown("unknown (queue counts disagree with rows)")
    eligible = number(snapshot.get("runnable"))
    configured, free, active, quarantined = (number(slots.get(k)) for k in ("configured","free","active","quarantined"))
    if any(n is None for n in (configured, free, active, quarantined)) or active + free + quarantined != configured:
        return unknown("unknown (inconsistent slot totals)")
    if eligible != states["runnable"]:
        return unknown("unknown (inconsistent eligible total)")
    compatible_by_job = [number(row.get("compatible_free_slots")) for row in rows if row["state"] == "runnable"]
    if any(n is None or n <= 0 or n > free for n in compatible_by_job):
        return unknown("unknown (invalid compatible capacity)")
    compatible = max(compatible_by_job, default=0)
    # Known counts are lower bounds when specific jobs remain unclassified.
    unclassified = states["unknown"]
    hold_count = states["waiting_dependencies"] + states["explicit_hold"]
    teardown_count = sum(
        row["teardown"] == "pending" or row["state"] == "ended_waiting_teardown"
        for row in rows
    )
    teardown_uncertain = bool(unclassified) or any(
        row["state"] == "workload_failed" and row["teardown"] == "unknown"
        for row in rows
    )

    def show(value, partial=False):
        return ("≥" + str(value) if value else "?") if partial else str(value)

    partial = "partial" if unclassified or teardown_uncertain else "exact"
    route = show(compatible, bool(unclassified)) if eligible or unclassified else "n/a"
    tone = "warning" if unclassified or hold_count or teardown_count or teardown_uncertain else "info"
    return (
        (f"Strix queue {partial} · {show(eligible, bool(unclassified))} eligible · {active}/{configured} active · {route} max/job", tone),
        (f"Dependency/hold {show(hold_count, bool(unclassified))} · Teardown pending {show(teardown_count, teardown_uncertain)} · {age}s old", tone),
    )
