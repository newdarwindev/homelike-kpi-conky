"""Compact job and pull request observations shared by the dashboard panels."""

import json
import os
import sqlite3
from collections import Counter, defaultdict, namedtuple
from contextlib import closing
from datetime import datetime
from pathlib import Path

FLEET_CONFIG = Path("/opt/runspindle-fleet/fleet/config.json")
FLEET_DB = Path.home() / ".local/state/runspindle-fleet/fleet.sqlite"
SNAPSHOT = Path(os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")) / "conky-actions.json"
ACTIVE = {"in_progress", "queued", "pending", "waiting", "requested"}
FIELDS = (
    "id",
    "name",
    "run_id",
    "run_attempt",
    "status",
    "workflow_name",
    "head_branch",
    "runner_id",
    "runner_name",
    "started_at",
    "created_at",
    "conclusion",
)


Pulls = namedtuple("Pulls", "ready drafts numbers checks tone")
UNKNOWN_PULLS = Pulls("?", "?", "", "?", "warning")


def pr_summaries(snapshot, now):
    """Join the five-minute PR inventory to the faster repository counts."""
    by_repo = defaultdict(list)
    fresh = (
        snapshot.get("pr_inventory_ok")
        and now - snapshot.get("pr_inventory_checked", 0) <= 660
        and snapshot.get("discovery_ok")
        and now - snapshot.get("discovered", 0) <= 165
        and now - snapshot.get("published", 0) <= 30
    )
    if fresh:
        for key, pr in snapshot.get("pr_checks", {}).items():
            name, number = key.rsplit("#", 1)
            by_repo[name].append((int(number), pr))

    result = {}
    for repo in snapshot.get("repos", []):
        name = repo["name"]
        count = repo["pullRequests"]["totalCount"]
        rows = by_repo[name]
        if (
            not fresh
            or len(rows) != count
            or any(
                not pr.get("ok") or now - pr.get("checked", 0) > 660 or not isinstance(pr.get("draft"), bool)
                for _, pr in rows
            )
        ):
            result[name] = UNKNOWN_PULLS
            continue
        drafts = sorted(n for n, pr in rows if pr["draft"])
        numbers = " ".join(f"#{n}" for n in drafts[-4:])
        if len(drafts) > 4:
            numbers += f" +{len(drafts) - 4}"
        states = Counter(pr.get("state") for _, pr in rows)
        failed = states["ERROR"] + states["FAILURE"]
        waiting = states["PENDING"] + states["EXPECTED"]
        missing = states[None]
        parts = [(failed, "failed"), (waiting, "pending"), (missing, "missing"), (states["SUCCESS"], "ok")]
        checks = " · ".join(f"{n} {label}" for n, label in parts if n)
        tone = "error" if failed else "warning" if waiting else "muted" if missing else "good"
        if missing and missing == count:
            checks = "No checks"
        if sum(n for n, _ in parts) != count:
            checks, tone = "?", "warning"
        result[name] = Pulls(count - len(drafts), len(drafts), numbers, checks, tone)
    if not fresh or any(p.ready == "?" for p in result.values()):
        return result, "?", "?"
    return result, sum(p.ready for p in result.values()), sum(p.drafts for p in result.values())


def read_snapshot():
    try:
        value = json.loads(SNAPSHOT.read_text())
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def timestamp(value):
    if isinstance(value, (int, float)):
        return value
    if value:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()


def age(stamp, now):
    seconds = max(0, int(now - timestamp(stamp)))
    if seconds < 60:
        return f"{seconds}s"
    if seconds < 3600:
        return f"{seconds // 60}m"
    return f"{seconds // 3600}h{seconds % 3600 // 60:02d}m"


def run_key(repo, job):
    return f"{repo}/{job['run_id']}/{job['run_attempt']}"


def project(job):
    row = {key: job.get(key) for key in FIELDS}
    step = next((s for s in job.get("steps") or [] if s.get("status") == "in_progress"), {})
    row["step"] = {k: step.get(k) for k in ("number", "name", "started_at")} if step else None
    return row


def reservation_job(resource, reserved, details):
    if not reserved or not reserved.get("run_attempt") or reserved["id"] != resource["requested_job"]:
        return None
    if reserved["run_id"] != details.get("run_id"):
        return None
    job = project(reserved)
    job.update(checked=resource["reserved_at"], first_seen=resource["reserved_at"])
    obs = details.get("job_observation") or {}
    if obs and all(obs.get(k, job[k]) == job[k] for k in ("id", "run_id", "run_attempt")):
        job.update({k: v for k, v in obs.items() if v is not None or k == "step"})
        job["checked"] = obs["observed_at"]
        if obs["status"] == "in_progress":
            job["runner_name"] = resource["runner_name"]
    return job


def occupied():
    with closing(sqlite3.connect(f"{FLEET_DB.as_uri()}?mode=ro", uri=True, timeout=1)) as db:
        db.row_factory = sqlite3.Row
        # Start with the partial occupied_slot index. The opposite join order
        # walks the entire historical event ledger even on an idle machine.
        rows = db.execute("""SELECT r.*, e.at AS reserved_at, json_extract(e.details,'$.job') AS job
                             FROM resources r CROSS JOIN events e ON e.resource=r.id AND e.kind='reserved'
                             WHERE r.phase!='destroyed'""")
        result = []
        for row in rows:
            job = reservation_job(row, json.loads(row["job"]), json.loads(row["details"]))
            if job:
                result.append((row["repository"].split("/")[-1], job))
        return result


def terminal_slots(runs):
    """A finished slot can be reused before the next attempt-specific jobs poll."""
    job_ids = {job["id"] for run in runs.values() for job in run["jobs"]}
    result = []
    if job_ids:
        with closing(sqlite3.connect(f"{FLEET_DB.as_uri()}?mode=ro", uri=True, timeout=1)) as db:
            rows = db.execute(
                """SELECT repository, requested_job, json_extract(details, '$.job_observation')
                                 FROM resources WHERE phase='destroyed'
                                 AND requested_job IN (SELECT value FROM json_each(?))
                                 AND json_extract(details, '$.job_observation.status')='completed'""",
                (json.dumps(list(job_ids)),),
            )
            for repo, job_id, data in rows:
                obs = json.loads(data)
                if obs.get("id") == job_id and obs.get("run_attempt"):
                    result.append((repo.split("/")[-1], dict(obs, checked=obs["observed_at"])))
    return result


def choose(remote, local, checked):
    if local and local["status"] == "completed":
        return None
    if local and local["checked"] > checked:
        return local if local["status"] in ACTIVE else None
    return remote


def merged(snapshot, slots, *, include_inactive=False):
    jobs = {}
    for key, run in snapshot.get("runs", {}).items():
        for job in run.get("jobs", []):
            jobs[key, job["id"]] = job
        if include_inactive:
            for job_id in run.get("inactive_jobs", []):
                jobs[key, job_id] = {"id": job_id, "status": "completed"}
    for repo, job in [*slots, *snapshot.get("terminal_slots", [])]:
        key = run_key(repo, job)
        identity = key, job["id"]
        remote = jobs.get(identity)
        checked = snapshot.get("runs", {}).get(key, {}).get("checked", 0)
        chosen = choose(remote, job, checked)
        if include_inactive and job["status"] == "completed":
            chosen = job
        if chosen:
            jobs[identity] = chosen
        else:
            jobs.pop(identity, None)
    return [(key.rsplit("/", 2)[0], job) for (key, _), job in jobs.items()]


def timing(job, config, now):
    running = job["status"] == "in_progress"
    stamp = job.get("started_at" if running else "created_at")
    label = "running" if running else job["status"]
    if not stamp and not running:
        stamp = job.get("first_seen")
        if job["status"] == "queued":
            label = "seen queued"
    limit = config.get("job_timeout_seconds", 900) if running else config.get("queue_timeout_seconds", 1800)
    duration = f"{label} {age(stamp, now)}" if stamp else label
    late = bool(stamp and now - timestamp(stamp) >= limit)
    checked = job.get("checked")
    stale = not checked or now - checked > 45
    freshness = ("stale · " if stale else "") + (
        f"checked {age(checked, now)} ago" if checked else "unverified"
    )
    return duration, late, freshness, stale


def step_label(job, now, width):
    step = job.get("step") or {}
    if not step.get("name"):
        return "Running · step pending"
    name = shorten(step["name"], width)
    return name + (f" {age(step['started_at'], now)}" if step.get("started_at") else "")


def shorten(value, limit):
    value = " ".join(str(value or "—").split())
    return value if len(value) <= limit else value[: limit - 1] + "…"
