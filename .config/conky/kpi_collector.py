"""Collect and compact trusted engineering KPI receipts for the desktop strip."""
import argparse
import asyncio
import base64
import fcntl
import io
import json
import os
import re
import tempfile
import time
import zipfile
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

from actions_collector import Client, GH_BIN
from live_actions import read_snapshot

OWNER = "newdarwindev"
PROJECTS = {"runspindle": (166, "validation.yml"), "meeting-camera-lab": (100, "ci.yml")}
STATE = Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local/state")) / "conky-kpi"
STATE.mkdir(mode=0o700, parents=True, exist_ok=True)
PERIOD = 300
LIMIT = 16_000_000
SHA = re.compile(r"[a-f0-9]{40}")
PURPOSES = ("product", "tooling", "tests", "docs", "review", "excluded")


def read(name, default):
    try:
        return json.loads((STATE / name).read_text())
    except (OSError, ValueError):
        return default


def publish(name, data):
    with tempfile.NamedTemporaryFile(dir=STATE, mode="w", delete=False) as file:
        file.write(data)
    os.replace(file.name, STATE / name)


class GitHub(Client):
    async def get(self, path):
        etag, previous = self.cache.get(path, (None, None))
        args = ("-H", f"If-None-Match: {etag}") if etag else ()
        headers, body = await self.request("kpi", path, *args)
        if body is None:
            return previous
        self.cache[path] = headers.get("ETag"), body
        return body

    async def archive(self, repo, item, filename):
        if time.time() < self.until:
            raise RuntimeError("GitHub backoff")
        if not 0 < item["size_in_bytes"] <= LIMIT:
            raise ValueError("Receipt archive exceeds size limit")
        process = await asyncio.create_subprocess_exec(
            GH_BIN, "api", f"repos/{repo}/actions/artifacts/{int(item['id'])}/zip",
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
        try:
            data = await asyncio.wait_for(process.stdout.readexactly(LIMIT + 1), 25)
        except asyncio.IncompleteReadError as end:
            data = end.partial
        finally:
            if process.returncode is None and ('data' not in locals() or len(data) > LIMIT):
                process.kill()
            await process.wait()
        if process.returncode or len(data) > LIMIT:
            raise RuntimeError("Receipt download failed")
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            if archive.namelist() != [filename] or archive.getinfo(filename).file_size > LIMIT:
                raise ValueError("Unexpected receipt archive")
            return json.loads(archive.read(filename))


def churn(entry):
    totals = entry.get("totals")
    if not totals or not SHA.fullmatch(entry.get("merge_base") or ""):
        return None
    return {k: entry[k] for k in ("merge_base", "pr_head")} | {
        "totals": {name: {k: int(totals[name][k]) for k in ("added", "removed", "files", "unavailable")}
                   for name in PURPOSES}}


def compact_attempts(receipts):
    """Reconcile outcomes within a run without saving individual case IDs."""
    cases = {}
    first = {}
    summaries = {}
    rows = []
    for row in sorted(receipts, key=lambda item: int(item["attempt"])):
        attempt = int(row["attempt"])
        for item in row["observations"]:
            scope = (item["suite"], item["shard"], item.get("target"))
            if "native_ran" in item:
                summaries[scope] = (item["native_ran"], item["skipped"])
            elif item.get("case_id"):
                key = (*scope, item["case_id"])
                ownership, initial = cases.get(key, (attempt, {}))
                observed = dict(initial)
                for field in ("discovered", "started", "outcome"):
                    if item.get(field):
                        observed[field] = item[field]
                cases[key] = (attempt if item.get("started") or item.get("outcome") else ownership, observed)
                if item.get("outcome"):
                    first.setdefault(key, item["outcome"])
        outcomes = Counter(item["outcome"] for _, item in cases.values() if item.get("outcome"))
        tests = dict(outcomes=outcomes, started=sum(bool(i.get("started")) for _, i in cases.values()),
                     discovered=sum(bool(i.get("discovered")) for _, i in cases.values()),
                     reused=sum(a != attempt for a, _ in cases.values()),
                     changed=sum(i.get("outcome") != first[k] for k, (_, i) in cases.items() if k in first),
                     native=sum(x[0] for x in summaries.values()), skipped=sum(x[1] for x in summaries.values()))
        coverage = row.get("coverage")
        if coverage:
            eligible, covered = [sum(len(set(f[key])) for f in coverage["files"].values())
                                 for key in ("eligible", "covered")]
            coverage = dict(scope=[coverage[k] for k in ("tool", "version", "scope_digest")],
                            eligible=eligible, covered=covered)
        jobs = row["jobs"]
        cohort = [row["workflow_path"], row.get("workflow_blob"), row["event"], row["cache"],
                  sorted([j["job_key"], j["runner_class"]] for j in jobs)]
        rows.append({k: row.get(k) for k in (
            "run_id", "attempt", "checked_out_sha", "status", "elapsed_seconds",
            "job_span_seconds", "submission_to_terminal_seconds", "submission_to_last_job_seconds",
            "started_at", "evidence_url")} | dict(cohort=cohort, tests=tests if cases or summaries else None,
                coverage=coverage, jobs=[{k: j.get(k) for k in
                    ("job_key", "runner_class", "wait_seconds", "runner_seconds", "steps")} for j in jobs],
                changes=[(p["pr"], result) for p in row.get("pull_requests", []) if (result := churn(p))]))
    return rows


def fixture_rows(repo):
    name = "deposit" if repo == "runspindle" else "teachback"
    return [r for r in read("latency.json", []) if r["probe"] == name][-60:]


def import_fixture(path):
    """Import the sanitized JSON printed by either native synthetic timer."""
    if path.stat().st_size > 32_768:
        raise ValueError("Receipt exceeds size limit")
    receipt = json.loads(path.read_text())
    suite = receipt["suite"]
    probe, observer_key, deadline = {
        "synthetic/demo-suite": ("deposit", "observer_revision", 120),
        "synthetic/partner-fixture": ("teachback", "checked_out_sha", 60),
    }[suite]
    observer = receipt[observer_key]
    revision = receipt["fixture_revision"]
    correlation = receipt["correlation_id"]
    if (receipt["schema_version"] != 1 or receipt["oracle_version"] != 1
            or receipt["clock"] != "monotonic_ns" or receipt["unit"] != "ns"
            or not SHA.fullmatch(observer) or not SHA.fullmatch(revision)
            or not re.fullmatch(r"[a-f0-9-]{16,64}", correlation)
            or (probe == "deposit" and receipt["upstreamExecuted"] is not False)):
        raise ValueError("Unexpected fixture receipt provenance")
    verdict = receipt["status"].lower()
    ns = receipt["value"]
    if verdict == "verified" and (type(ns) is not int or not 0 <= ns <= deadline * 1_000_000_000):
        raise ValueError("Verified duration is out of range")
    with (STATE / "latency.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        rows = read("latency.json", [])
        if any(row["probe"] == probe and row["correlation"] == correlation for row in rows):
            return
        rows.append(dict(probe=probe, correlation=correlation, verdict=verdict, scope="synthetic",
                         seconds=ns / 1_000_000_000 if verdict == "verified" else None,
                         observed_at=datetime.now(timezone.utc).isoformat(), observer_revision=observer,
                         fixture_revision=revision, provider=receipt.get("provider")))
        publish("latency.json", json.dumps([row for item in ("deposit", "teachback")
                                           for row in [r for r in rows if r["probe"] == item][-60:]]))


async def collect(client, name, old):
    number, workflow = PROJECTS[name]
    repo = f"{OWNER}/{name}"
    endpoint = f"repos/{repo}"
    pr, artifacts = await asyncio.gather(
        client.get(f"{endpoint}/pulls/{number}"),
        client.get(f"{endpoint}/actions/artifacts?per_page=100"))
    head = pr["head"]["sha"]
    short = dict(number=number, head=head, base=pr["base"]["sha"], state="merged" if pr["merged_at"] else pr["state"])
    artifacts = [a for a in artifacts["artifacts"] if not a["expired"] and a.get("workflow_run")]
    # Check the publisher run against the repository-owned workflow and default branch.
    publishers = await client.get(f"{endpoint}/actions/workflows/kpi-report.yml/runs?per_page=100") if (
        name == "meeting-camera-lab" or short["state"] == "merged") else {}
    default = pr["base"]["repo"]["default_branch"]
    trusted = {r["id"] for r in publishers.get("workflow_runs", [])
               if r["head_branch"] == default and (r.get("head_repository") or {}).get("full_name") == repo
               and r["event"] in ("workflow_run", "schedule") and r["conclusion"] == "success"}
    attempt_items = [a for a in artifacts if a["workflow_run"]["id"] in trusted
                     and re.fullmatch(r"kpi-attempt-\d+-\d+", a["name"])][:60]
    ids = sorted(a["id"] for a in attempt_items)
    attempts = old.get("attempts", [])
    if ids != old.get("receipt_ids"):
        new_ids = set(ids) - set(old.get("receipt_ids", []))
        changed_runs = {a["name"].split("-")[2] for a in attempt_items if a["id"] in new_ids}
        raw_runs = {}
        for item in attempt_items:
            _, _, run, attempt = item["name"].split("-")
            if run not in changed_runs:
                continue
            row = await client.archive(repo, item, "attempt.json")
            if (row.get("schema_version") == 1 and row.get("repository") == repo
                    and str(row["run_id"]) == run and str(row["attempt"]) == attempt
                    and SHA.fullmatch((row.get("checked_out_sha") or row.get("pr_head")) or "")
                    and (row["event"], row["workflow_path"]) in {
                        ("push", f".github/workflows/{workflow}"), ("pull_request", ".github/workflows/kpi-pr.yml")}):
                raw_runs.setdefault(run, []).append(row)
        new_rows = [r for run in raw_runs.values() for r in compact_attempts(run)]
        rows = {(str(r["run_id"]), str(r["attempt"])): r for r in attempts}
        rows.update({(str(r["run_id"]), str(r["attempt"])): r for r in new_rows})
        attempts = sorted(rows.values(), key=lambda r: r["started_at"])[-120:]
    changes = list(old.get("changes", []))
    changes += [dict(change, pr=pr_number, observed_at=r["started_at"], source=r["evidence_url"])
                for r in attempts for pr_number, change in r["changes"]]
    if name == "runspindle" and short["state"] == "open" and not any(
            c["pr_head"] == head and c["pr"] == number for c in changes):
        runs = await client.get(f"{endpoint}/actions/workflows/kpi-pr.yml/runs?head_sha={head}&per_page=20")
        valid_runs = {r["id"]: r for r in runs["workflow_runs"]
                      if r["head_sha"] == head and r["event"] == "pull_request" and r["conclusion"] == "success"
                      and (r.get("head_repository") or {}).get("full_name") == repo
                      and any(p["number"] == number for p in r["pull_requests"])}
        for item in artifacts:
            run = valid_runs.get(item["workflow_run"]["id"])
            if run and item["name"] == f"kpi-lines-{run['run_attempt']}":
                row = await client.archive(repo, item, "lines.json")
                if row["pr_head"] == head and row["base_tip"] == short["base"] and (change := churn(row)):
                    changes.append(dict(change, pr=number, observed_at=run["created_at"], source=run["html_url"]))
                    break
    changes = list({(c["pr"], c["pr_head"], c["merge_base"]): c for c in changes}.values())[-80:]
    if short["state"] == "merged":
        newer = max((c["pr"] for c in changes if c["pr"] > number), default=None)
        if newer:
            candidate_pr = await client.get(f"{endpoint}/pulls/{newer}")
            candidate_head = candidate_pr["head"]["sha"]
            if any(c["pr"] == newer and c["pr_head"] == candidate_head for c in changes):
                head = candidate_head
                short = dict(number=newer, head=head, base=candidate_pr["base"]["sha"],
                             state="merged" if candidate_pr["merged_at"] else candidate_pr["state"])
    if name == "meeting-camera-lab":
        issue = await client.get(f"{endpoint}/issues/94")
        short["staffed_issue"] = issue["state"]
    active = read_snapshot().get("runs", {})
    candidates = await client.get(f"{endpoint}/actions/workflows/{workflow}/runs?head_sha={head}&event=push&per_page=5")
    current = next((r for r in candidates["workflow_runs"] if r["head_sha"] == head
                    and (r.get("head_repository") or {}).get("full_name") == repo), {})
    if not current and name == "runspindle" and short["state"] == "open":
        checks = await client.get(f"{endpoint}/commits/{head}/check-runs?per_page=100")
        pattern = re.compile(rf"https://github.com/{repo}/actions/runs/(\d+)/job/\d+")
        run_ids = {m[1] for check in checks["check_runs"] if check["name"].startswith("validation / ")
                   and (m := pattern.fullmatch(check["details_url"] or ""))}
        if run_ids:
            candidate = await client.get(f"{endpoint}/actions/runs/{max(run_ids, key=int)}")
            if (candidate["head_sha"] == head and candidate["path"] == f".github/workflows/{workflow}"
                    and (candidate.get("head_repository") or {}).get("full_name") == repo):
                current = candidate
    if current:
        slot = active.get(f"{name}/{current['id']}/{current['run_attempt']}", {})
        short.update(ci=current["status"], result=current["conclusion"], attempt=current["run_attempt"],
                     run=current["id"], active_jobs=sum(j["status"] == "in_progress" for j in slot.get("jobs", [])))
    months = dict(old.get("months", {}))
    for item in artifacts:
        match = re.fullmatch(r"kpi-month-(\d{4}-\d\d)", item["name"])
        if not match or item["workflow_run"]["id"] not in trusted:
            continue
        month = match[1]
        if months.get(month, {}).get("id", 0) >= item["id"]:
            continue
        doc = await client.archive(repo, item, month + ".json")
        if doc.get("repository") == repo and doc.get("month") == month and doc.get("schema_version") == 1:
            months[month] = dict(id=item["id"], groups=doc["groups"])
    if name == "runspindle" and short["state"] == "merged":
        try:
            branch = await client.get(f"{endpoint}/branches/kpi-history")
        except RuntimeError as error:
            if str(error) != "GitHub HTTP 404":
                raise
        else:
            sha = branch["commit"]["sha"]
            if old.get("history_sha") != sha:
                tree = await client.get(f"{endpoint}/git/trees/{sha}")
                for file in sorted(tree["tree"], key=lambda row: row["path"])[-12:]:
                    if match := re.fullmatch(r"(\d{4}-\d\d)\.json", file["path"]):
                        blob = await client.get(f"{endpoint}/git/blobs/{file['sha']}")
                        document = json.loads(base64.b64decode(blob["content"]))
                        if document.get("repository") == repo and document.get("month") == match[1]:
                            months[match[1]] = dict(id=0, groups=document["groups"])
                old["history_sha"] = sha
    return dict(pr=short, attempts=attempts, receipt_ids=ids, changes=changes, checked=time.time(),
                history_sha=old.get("history_sha"),
                months=dict(sorted(months.items())[-12:]), latency=fixture_rows(name))


async def collect_cycle(client, model):
    from kpi_render import render
    start = time.monotonic()
    client.counts.clear()
    for repo in model:
        model[repo]["latency"] = fixture_rows(repo)
    render(model)
    for repo in PROJECTS:
        try:
            model[repo] = await collect(client, repo, model.get(repo, {}))
        except (OSError, RuntimeError, TimeoutError, ValueError, KeyError, TypeError, zipfile.BadZipFile) as error:
            print(f"{repo}: {error}", flush=True)
            model.setdefault(repo, {})["offline"] = True
        publish("history.json", json.dumps(model, separators=(",", ":")))
        render(model)
    return max(PERIOD - (time.monotonic() - start), 0)


async def main(once=False):
    with (STATE / "collector.lock").open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        client = GitHub(0, {})
        model = read("history.json", {})
        while True:
            delay = await collect_cycle(client, model)
            if once:
                return
            await asyncio.sleep(delay)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--import-fixture", type=Path, metavar="RECEIPT.json")
    parser.add_argument("--once", action="store_true", help="collect and render one snapshot, then exit")
    options = parser.parse_args()
    if options.import_fixture:
        import_fixture(options.import_fixture)
    else:
        asyncio.run(main(options.once))
