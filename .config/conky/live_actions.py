"""Compact job and pull request observations shared by the dashboard panels."""

import json
import os
import sqlite3
import stat
from collections import Counter, defaultdict, namedtuple
from contextlib import closing
from datetime import datetime
from pathlib import Path
from statistics import median

FLEET_CONFIG = Path("/opt/runspindle-fleet/fleet/config.json")
FLEET_DB = Path.home() / ".local/state/runspindle-fleet/fleet.sqlite"
FLEET_ROUTES = Path.home() / ".local/state/runspindle-fleet/direct-routes-active.json"
SNAPSHOT = Path(os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")) / "conky-actions.json"
ACTIVE = {"in_progress", "queued", "pending", "waiting", "requested"}
FIELDS = (
    "id",
    "workflow_id",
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
    "completed_at",
    "conclusion",
    "labels",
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


def runner_workflows():
    """Read the active route inventory, failing closed when its identity is unclear."""
    try:
        link = FLEET_ROUTES.lstat()
        if not stat.S_ISLNK(link.st_mode) or link.st_uid != os.getuid():
            return None
        path = FLEET_ROUTES.resolve(strict=True)
        if path.parent != FLEET_ROUTES.parent.resolve():
            return None
        info = path.stat()
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.getuid()
            or info.st_mode & 0o077
            or info.st_size > 1_000_000
        ):
            return None
        rows = json.loads(path.read_text())
        if not isinstance(rows, list) or not rows:
            return None
        routes = set()
        for row in rows:
            if not isinstance(row, dict):
                return None
            repository = row.get("repository")
            workflow_id = row.get("workflow_id")
            if (
                not isinstance(repository, str)
                or not repository.startswith("newdarwindev/")
                or type(workflow_id) is not int
                or workflow_id <= 0
            ):
                return None
            routes.add((repository.split("/", 1)[1], workflow_id))
        return [list(route) for route in sorted(routes)]
    except (OSError, ValueError, TypeError, KeyError):
        return None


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


def reservation_key(repo, job):
    return f"{repo}/{job.get('run_id')}/{job.get('run_attempt')}/{job.get('id')}"


def remember_reservations(state, slots, *, limit=1000):
    """Retain reservation timestamps after a VM slot is released."""
    history = state.setdefault("reservation_history", {})
    for repo, job in slots:
        if job.get("first_seen") is not None and all(
            job.get(key) is not None for key in ("id", "run_id", "run_attempt")
        ):
            key = reservation_key(repo, job)
            history.pop(key, None)
            history[key] = job["first_seen"]
    if len(history) > limit:
        state["reservation_history"] = dict(list(history.items())[-limit:])


def reservation_for(state, repo, job):
    """Find the original reservation time in live slots or recent history."""
    for slot_repo, slot_job in state.get("slots", []):
        if slot_repo == repo and reservation_key(slot_repo, slot_job) == reservation_key(
            repo, job
        ):
            if slot_job.get("first_seen") is not None:
                return slot_job["first_seen"]
    return state.get("reservation_history", {}).get(reservation_key(repo, job))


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


BLOCKED_WORKFLOWS = {
    ("runspindle", "system-test", "acceptance-blocked"),
    ("runspindle-core", "orchestration-test", "acceptance-blocked"),
}


def queue_class(repo, job, config, now):
    """Classify an active job without treating acceptance gates as runnable."""
    status = job.get("status")
    if status == "in_progress":
        return "running"
    if status != "queued":
        return "blocked"
    if (repo, job.get("workflow_name"), job.get("name")) in BLOCKED_WORKFLOWS:
        return "blocked"
    stamp = timestamp(job.get("created_at") or job.get("first_seen"))
    if stamp and now - stamp >= config.get("queue_timeout_seconds", 1800):
        return "stale"
    labels = job.get("labels") or []
    routes = config.get("runner_workflows") or []
    try:
        workflow_id = int(job.get("workflow_id"))
    except (TypeError, ValueError):
        workflow_id = None
    if not any(
        isinstance(route, (list, tuple))
        and len(route) == 2
        and route[0] == repo
        and route[1] == workflow_id
        for route in routes
    ):
        return "unmatched"
    if any(
        isinstance(label, str)
        and label.startswith(
            f"runspindle-strix-direct-{job.get('run_id')}-{job.get('run_attempt')}-"
        )
        and len(label) > len(f"runspindle-strix-direct-{job.get('run_id')}-{job.get('run_attempt')}-")
        and job.get("workflow_id")
        and job.get("run_attempt")
        for label in labels
    ):
        return "runnable"
    return "unmatched"


def queue_summary(snapshot, now, *, capacity=None):
    """Summarize observable job classes and estimate spare Strix slots."""
    from collections import Counter

    jobs = merged(snapshot, snapshot.get("slots", []))
    classified = []
    for repo, job in jobs:
        kind = queue_class(repo, job, snapshot.get("config", {}), now)
        stamp = timestamp(job.get("created_at") or job.get("first_seen"))
        classified.append(
            {
                "repository": repo,
                "workflow": job.get("workflow_name") or "workflow",
                "workflow_id": job.get("workflow_id"),
                "job": job.get("name") or "job",
                "class": kind,
                "wait_seconds": int(max(0, now - stamp)) if stamp else None,
                "labels": job.get("labels") or [],
            }
        )
    classes = Counter(row["class"] for row in classified)
    waiting = [
        (repo, job)
        for repo, job in jobs
        if queue_class(repo, job, snapshot.get("config", {}), now) == "runnable"
    ]
    try:
        if capacity is None:
            fleet = json.loads(FLEET_CONFIG.read_text())
            capacity = int(fleet["hosts"]["strix"]["capacity"])
            # Profile markers are root owned regular files with no group/world
            # write access; mirror the runner panel's validation before using.
            import stat

            active_profiles = []
            for filename, enabled in (
                ("enable-light-slot", 3),
                ("enable-third-ordinary-slot", 3),
                ("enable-four-mixed-slots", 4),
            ):
                flag = Path("/etc/runspindle-fleet") / filename
                try:
                    mode = flag.lstat()
                except FileNotFoundError:
                    continue
                if not stat.S_ISREG(mode.st_mode) or mode.st_uid != 0 or mode.st_mode & 0o022:
                    raise ValueError("unsafe slot profile flag")
                active_profiles.append(enabled)
            if len(active_profiles) > 1:
                raise ValueError("conflicting slot profiles")
            if active_profiles:
                capacity = active_profiles[0]
        occupied_count = len(snapshot.get("slots", []))
        idle = max(0, capacity - occupied_count)
    except (OSError, ValueError, KeyError, TypeError):
        idle = None
    oldest_wait = max(
        (now - timestamp(job.get("created_at") or job.get("first_seen")) for _, job in waiting if job.get("created_at") or job.get("first_seen")),
        default=0,
    )
    outcomes = snapshot.get("recent_job_outcomes", [])
    queue_latency = [
        timestamp(job["started_at"]) - timestamp(job["created_at"])
        for job in outcomes
        if job.get("started_at") and job.get("created_at")
        and 0 <= now - timestamp(job.get("completed_at") or job["started_at"]) <= 3600
    ]
    vm_startup = [
        timestamp(job["started_at"]) - timestamp(job["reserved_at"])
        for job in outcomes
        if job.get("started_at") and job.get("reserved_at")
        and 0 <= now - timestamp(job.get("completed_at") or job["started_at"]) <= 3600
    ]
    outcomes = [
        job
        for job in outcomes
        if job.get("completed_at") and 0 <= now - timestamp(job["completed_at"]) <= 3600
    ]
    failures = Counter(
        job.get("conclusion") or "unknown"
        for job in outcomes
        if job.get("conclusion") not in ("success", "skipped", "neutral")
    )
    return {
        "counts": dict(classes),
        "jobs": classified,
        "actual_github_concurrency": classes["running"],
        "queue_latency_median_seconds": int(median(queue_latency)) if queue_latency else None,
        "vm_startup_median_seconds": int(median(vm_startup)) if vm_startup else None,
        "jobs_completed_last_hour": len(outcomes),
        "failure_reasons_last_hour": dict(failures),
        "idle_slots": idle,
        "eligible_wait_seconds": int(oldest_wait),
        "sustained_idle": bool(waiting and idle and oldest_wait >= 180),
    }


def step_label(job, now, width):
    step = job.get("step") or {}
    if not step.get("name"):
        return "Running · step pending"
    name = shorten(step["name"], width)
    return name + (f" {age(step['started_at'], now)}" if step.get("started_at") else "")


def shorten(value, limit):
    value = " ".join(str(value or "—").split())
    return value if len(value) <= limit else value[: limit - 1] + "…"
