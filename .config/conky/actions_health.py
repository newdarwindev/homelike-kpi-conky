"""Show recent GitHub Actions failures and monitoring gaps in the right panel."""

import time
from datetime import datetime
from collections import defaultdict
import json
import subprocess

from conky_style import badge
from live_actions import FLEET_CONFIG, merged, queue_summary, read_snapshot, timestamp


BAD = {"failure", "timed_out", "action_required", "startup_failure"}
CAUTION = {"cancelled", "neutral", "skipped", "stale"}


def run_alert(label, run):
    title = run.get("name") or "workflow"
    conclusion = run["conclusion"]
    created = timestamp(run.get("created_at"))
    date = datetime.fromtimestamp(created).strftime("%b %d") if created else ""
    details = " · ".join(filter(None, (f"{label}: {title}", conclusion, date, str(run.get("id", "")))))
    return details, "error" if conclusion in BAD else "warning"


def lines(snapshot, now):
    repos = snapshot.get("health_repos", [])
    recent = snapshot.get("health_runs", {})
    issues = []
    if now - snapshot.get("published", 0) > 30:
        issues.append(("Actions collector stale or stopped", "error"))
    if not snapshot.get("discovery_ok") or now - snapshot.get("discovered", 0) > 165:
        issues.append(("Repository discovery unavailable", "warning"))
    if not snapshot.get("slots_ok"):
        issues.append(("Local runner ledger unavailable", "warning"))
    if snapshot.get("config", {}).get("runner_routes_ok") is False:
        issues.append(("Strix route inventory unavailable", "warning"))
    if not snapshot.get("health_inventory_ok") or now - snapshot.get("health_inventory_checked", 0) > 660:
        issues.append(("Account Actions inventory unavailable", "warning"))
    if not snapshot.get("pr_inventory_ok") or now - snapshot.get("pr_inventory_checked", 0) > 660:
        issues.append(("Open PR checks inventory unavailable", "warning"))
    if now < snapshot.get("backoff_until", 0):
        issues.append(("GitHub API rate limited", "warning"))
    queue = queue_summary(snapshot, now)
    counts = queue["counts"]
    if counts:
        parts = [
            f"{counts.get(kind, 0)} {kind}"
            for kind in ("runnable", "blocked", "stale", "unmatched", "running")
            if counts.get(kind, 0)
        ]
        tone = "error" if counts.get("stale") or counts.get("unmatched") else "warning"
        issues.append(("Queue · " + " · ".join(parts), tone))
        attention = [
            job
            for job in queue["jobs"]
            if job["class"] in {"blocked", "stale", "unmatched"}
        ]
        attention.sort(key=lambda job: job["wait_seconds"] or 0, reverse=True)
        for job in attention[:6]:
            labels = ",".join(job["labels"][:4]) or "no runner labels"
            waiting = (
                f" · {job['wait_seconds'] // 60}m"
                if job["wait_seconds"] is not None
                else ""
            )
            issues.append(
                (
                    f"{job['class']}: {job['repository']}/{job['workflow']}/{job['job']}"
                    f"{waiting} · {labels}",
                    "error" if job["class"] in {"stale", "unmatched"} else "warning",
                )
            )
    if counts or snapshot.get("recent_job_outcomes"):
        metrics = [f"GitHub concurrency {queue['actual_github_concurrency']}"]
        if queue["queue_latency_median_seconds"] is not None:
            metrics.append(f"queue median {queue['queue_latency_median_seconds']}s")
        if queue["vm_startup_median_seconds"] is not None:
            metrics.append(f"VM startup median {queue['vm_startup_median_seconds']}s")
        metrics.append(f"throughput {queue['jobs_completed_last_hour']}/h")
        if queue["failure_reasons_last_hour"]:
            reasons = ", ".join(
                f"{reason} {count}"
                for reason, count in sorted(queue["failure_reasons_last_hour"].items())
            )
            metrics.append(f"failures {reasons}")
        issues.append(("Fleet · " + " · ".join(metrics), "warning" if queue["failure_reasons_last_hour"] else "muted"))
    if queue["sustained_idle"]:
        issues.append(
            (
                f"{queue['idle_slots']} idle Strix slot(s) while eligible work waits "
                f"{queue['eligible_wait_seconds']}s",
                "error",
            )
        )
    for repo in snapshot.get("repos", []):
        name = repo["name"]
        check = snapshot.get("coverage", {}).get(name, {})
        if not check.get("ok") or now - check.get("checked", 0) > 165:
            issues.append((f"{name}: active runs unverified", "warning"))
    for key, run in snapshot.get("runs", {}).items():
        if run.get("failed") or now - (run.get("checked") or run.get("discovered", 0)) > 45:
            issues.append((f"{key}: job status unverified", "warning"))
    queued = defaultdict(list)
    queue_limit = snapshot.get("config", {}).get("queue_timeout_seconds", 1200)
    for repo, job in merged(snapshot, snapshot.get("slots", [])):
        if job.get("status") != "queued":
            continue
        stamp = timestamp(job.get("created_at") or job.get("first_seen"))
        if stamp and now - stamp >= queue_limit:
            queued[repo].append(now - stamp)
    for repo, waits in queued.items():
        age = int(max(waits) // 60)
        count = len(waits)
        issues.append(
            (
                f"{repo}: {count} job{'s' if count != 1 else ''} queued · oldest {age}m",
                "error" if age >= 60 else "warning",
            )
        )
    if queued:

        def service_state(*args):
            try:
                return subprocess.run(
                    ["/usr/bin/systemctl", *args], capture_output=True, text=True, timeout=2
                ).stdout.strip()
            except (OSError, subprocess.TimeoutExpired):
                return "unverified"

        direct = service_state("--user", "is-active", "runspindle-strix-direct.service")
        manager = service_state("is-active", "runspindle-fleet.service")
        if direct not in {"active", "inactive", "failed"} or manager not in {"active", "inactive", "failed"}:
            issues.append(("Strix Actions controller state unverified", "warning"))
        elif direct != "active" and manager != "active":
            issues.append(("No active Strix Actions controller for queued jobs", "error"))
        elif direct == "active" and manager == "active":
            issues.append(("Two Strix Actions controllers competing", "warning"))
        elif manager == "active":
            try:
                supported = set(json.loads(FLEET_CONFIG.read_text())["repositories"])
            except (OSError, ValueError, KeyError, TypeError):
                issues.append(("Fleet manager routes unverified", "warning"))
            else:
                missing = sorted(queued.keys() - supported)
                if missing:
                    issues.append((f"{len(missing)} queued repos outside manager routes", "error"))
    for repo in repos:
        name = repo["name"]
        label = name if len(name) <= 27 else name[:26] + "…"
        record = recent.get(name, {})
        if not record.get("ok") or now - record.get("checked", 0) > 660:
            issues.append((f"{label}: default branch runs unverified", "warning"))
            continue
        # The API returns newest first. Old, superseded feature branches are
        # historical evidence, not current repository health.
        default = (repo.get("defaultBranchRef") or {}).get("name")
        seen = set()
        for run in record.get("runs", []):
            if run.get("head_branch") != default:
                continue
            key = run.get("workflow_id", run.get("name"))
            if key in seen:
                continue
            seen.add(key)
            conclusion = run.get("conclusion")
            if conclusion in BAD | CAUTION:
                issues.append(run_alert(label, run))
        for workflow in record.get("workflows", []):
            title = workflow.get("name") or workflow.get("path") or "workflow"
            if workflow.get("state") != "active":
                issues.append((f"{label}: {title} disabled", "warning"))
            if (
                workflow.get("state") == "active"
                and workflow.get("id") not in seen
                and not record.get("other_runs", {}).get(str(workflow.get("id")))
            ):
                issues.append((f"{label}: {title} has no runs", "warning"))
        for run in record.get("recent_branches", []):
            conclusion = run.get("conclusion")
            if run.get("status") == "queued":
                created = datetime.fromisoformat(run["created_at"].replace("Z", "+00:00")).timestamp()
                if now - created >= queue_limit:
                    branch = (run.get("head_branch") or "?")[:16]
                    if name not in queued:
                        issues.append(
                            (
                                f"{label}: {branch} run queued {int((now - created) // 60)}m",
                                "error" if now - created > 3600 else "warning",
                            )
                        )
            if conclusion in BAD | CAUTION:
                issues.append(run_alert(label, run))
    for key, pr in snapshot.get("pr_checks", {}).items():
        if not pr.get("ok") or now - pr.get("checked", 0) > 660:
            issues.append((f"{key}: PR checks unverified", "warning"))
            continue
        if pr.get("draft") is True:
            key += " (draft)"
        state = pr.get("state")
        if state in {"FAILURE", "ERROR"}:
            issues.append((f"{key}: PR checks {state.lower()} · {pr.get('branch', '?')}", "error"))
        elif state is None or state == "EXPECTED":
            issues.append((f"{key}: PR checks {state or 'missing'}", "warning"))
        elif state == "PENDING":
            updated = datetime.fromisoformat(pr["updated"].replace("Z", "+00:00")).timestamp()
            if now - updated > 1800:
                issues.append((f"{key}: checks pending · PR unchanged for 30+ min", "warning"))
    return issues


def display(snapshot=None, now=None):
    snapshot = read_snapshot() if snapshot is None else snapshot
    now = time.time() if now is None else now
    issues = lines(snapshot, now)
    if issues:
        issues.sort(key=lambda item: item[1] != "error")
        red = sum(tone == "error" for _, tone in issues)
        pages = (len(issues) + 5) // 6
        page = int(now // 10) % pages
        print(
            badge(
                f"Actions · {red} red · {len(issues) - red} yellow · {page + 1}/{pages}",
                "error" if red else "warning",
            )
        )
        for message, tone in issues[page * 6 : (page + 1) * 6]:
            print(badge(message, tone))
    else:
        print(badge(f"Actions healthy · {len(snapshot.get('health_repos', []))} repos checked", "good"))


if __name__ == "__main__":
    display()
