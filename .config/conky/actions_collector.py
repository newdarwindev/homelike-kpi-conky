"""Discover repositories every two minutes and poll each watched attempt independently."""

import asyncio
import json
import logging
import os
import sqlite3
import tempfile
import time
from collections import Counter
from datetime import datetime
from email.parser import Parser
from email.utils import parsedate_to_datetime
from urllib.parse import quote

from live_actions import (
    ACTIVE,
    FLEET_CONFIG,
    SNAPSHOT,
    occupied,
    project,
    read_snapshot,
    remember_reservations,
    reservation_for,
    runner_workflows,
    run_key,
    terminal_slots,
)

QUERY = """query($owner:String!) { repositoryOwner(login:$owner) {
  repositories(first:30,ownerAffiliations:[OWNER],orderBy:{field:PUSHED_AT,direction:DESC}) {
    nodes { name pushedAt pullRequests(states:OPEN){totalCount} issues(states:OPEN){totalCount}
    defaultBranchRef { name target { ... on Commit { oid committedDate messageHeadline } } } }
  } } }"""
# Fetch open PRs with the repository inventory, including the rollup for
# the exact head. This bypasses the search index and its result limit.
PULLS = """pageInfo { hasNextPage endCursor }
  nodes { number isDraft updatedAt headRefName headRefOid commits(last:1) {
    nodes { commit { oid statusCheckRollup { state } } }
  } }"""
HEALTH_QUERY = (
    """query($owner:String!,$after:String) { repositoryOwner(login:$owner) {
  repositories(first:50,after:$after,ownerAffiliations:[OWNER],isArchived:false,
               orderBy:{field:PUSHED_AT,direction:DESC}) {
    nodes { name defaultBranchRef { name } pullRequests(states:OPEN,first:10) { """
    + PULLS
    + """ } }
    pageInfo { hasNextPage endCursor }
  } } }"""
)
PR_QUERY = (
    """query($owner:String!,$repo:String!,$after:String!) {
  repository(owner:$owner,name:$repo) { pullRequests(states:OPEN,first:50,after:$after) {
    """
    + PULLS
    + """ } } }"""
)
GH_BIN = os.environ.get("GH_BIN", "gh")
ERRORS = (OSError, ValueError, TypeError, KeyError, IndexError, TimeoutError, RuntimeError)


class TransientFailure(RuntimeError):
    """A read failed before GitHub could return a usable response."""


def retry_at(value, now):
    if value and value.isdecimal():
        return now + int(value)
    if value:
        try:
            return max(now, parsedate_to_datetime(value).timestamp())
        except (ValueError, TypeError, OverflowError):
            pass
    return now + 60


class Client:
    def __init__(self, backoff, counts):
        # Older snapshots recorded only a single shared deadline.
        self.backoff = backoff if isinstance(backoff, dict) else {"shared": backoff}
        self.counts = counts
        self.cache = {}
        self.next_retry = 0

    @property
    def until(self):
        """Latest deadline for the dashboard's rate-limit warning."""
        return max(self.backoff.values(), default=0)

    def blocked(self, path):
        resource = self.resource(path)
        return time.time() < max(self.backoff.get("shared", 0), self.backoff.get(resource, 0))

    @staticmethod
    def resource(path):
        return "graphql" if path == "graphql" else "core"

    def defer(self, resource, deadline):
        self.backoff[resource] = max(self.backoff.get(resource, 0), deadline)

    def observe_limits(self, path, status, headers, body, err):
        now = time.time()
        retry = headers.get("Retry-After")
        exhausted = headers.get("X-RateLimit-Remaining") == "0"
        if exhausted:
            # Before login gh can reach GraphQL without the desktop keyring.
            # Its anonymous 0/0 quota resets hourly, even when the authenticated
            # account has thousands of requests available seconds later.
            if path == "graphql" and status == 403 and headers.get("X-RateLimit-Limit") == "0":
                # Both cold sweeps can be in flight. A second response must
                # not move the deadline past the first sweep's wake-up.
                if retry or self.backoff.get("shared", 0) <= now:
                    self.defer("shared", retry_at(retry, now))
                    logging.warning("GitHub GraphQL returned zero quota (403). Waiting for gh login.")
                return
            reset = headers.get("X-RateLimit-Reset", "")
            deadline = int(reset) + 1 if reset.isdecimal() else retry_at(retry, now)
            self.defer(self.resource(path), deadline)
        # Secondary limits and server Retry-After instructions apply across APIs.
        if (retry and status in {403, 429, 503}) or (
            not exhausted and (status == 429 or (status == 403 and b"rate limit" in (body + err).lower()))
        ):
            self.defer("shared", retry_at(retry, now))

    async def request(self, kind, path, *args):
        # All calls are reads. Give a brief network or server failure one more
        # chance without doubling traffic during a sustained outage. Keep the
        # same overall deadline and count the extra request in our telemetry.
        async with asyncio.timeout(18):
            try:
                return await self._request(kind, path, *args)
            except TransientFailure:
                if time.monotonic() < self.next_retry or self.blocked(path):
                    raise
                self.next_retry = time.monotonic() + 10
                await asyncio.sleep(0.75)
                return await self._request(kind, path, *args)

    async def _request(self, kind, path, *args):
        if self.blocked(path):
            raise RuntimeError("GitHub backoff")
        bucket = self.counts.setdefault(str(int(time.time()) // 60), {})
        bucket[kind] = bucket.get(kind, 0) + 1
        proc = await asyncio.create_subprocess_exec(
            GH_BIN,
            "api",
            "--hostname",
            "github.com",
            "--include",
            path,
            *args,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            out, err = await proc.communicate()
        except asyncio.CancelledError:
            if proc.returncode is None:
                try:
                    proc.kill()
                except ProcessLookupError:
                    pass
            # Drain both pipes so a partially read large response cannot
            # block process reaping beyond the request deadline.
            await proc.communicate()
            raise
        head, _, body = out.replace(b"\r\n", b"\n").partition(b"\n\n")
        first, _, rest = head.partition(b"\n")
        if not first.startswith(b"HTTP/"):
            raise TransientFailure("GitHub transport unavailable")
        status = int(first.split()[1])
        headers = Parser().parsestr(rest.decode())
        self.observe_limits(path, status, headers, body, err)
        if status == 304:
            return headers, None
        if status in {408, 500, 502, 503, 504}:
            raise TransientFailure(f"GitHub HTTP {status}")
        if proc.returncode or status != 200:
            raise RuntimeError(f"GitHub HTTP {status}")
        value = json.loads(body)
        if not isinstance(value, (dict, list)) or (isinstance(value, dict) and "errors" in value):
            raise RuntimeError("Invalid GitHub response")
        return headers, value

    async def page(self, kind, endpoint, field, compact, number):
        sep = "&" if "?" in endpoint else "?"
        path = f"{endpoint}{sep}per_page=100&page={number}"
        cached = self.cache.get((kind, path))
        args = ("-H", f"If-None-Match: {cached[0]}") if cached else ()
        headers, body = await self.request(kind, path, *args)
        if body is None:
            if not cached:
                raise RuntimeError("304 without cached page")
            return cached[1], cached[2]
        rows = [row for item in body[field] if (row := compact(item)) is not None]
        more = 'rel="next"' in headers.get("Link", "")
        self.cache.pop((kind, path), None)
        if headers.get("ETag"):
            self.cache[kind, path] = headers["ETag"], rows, more
        return rows, more

    async def pages(self, kind, endpoint, field, compact):
        result = []
        page = 1
        while True:
            rows, more = await self.page(kind, endpoint, field, compact, page)
            result.extend(rows)
            if not more:
                return result
            page += 1


def compact_run(run):
    """Shared fields for recent history, default branches and job discovery."""
    row = {
        k: run.get(k)
        for k in (
            "id",
            "workflow_id",
            "run_attempt",
            "name",
            "status",
            "conclusion",
            "head_branch",
            "event",
            "html_url",
            "created_at",
        )
    }
    row["pull_requests"] = [{"number": p["number"]} for p in run.get("pull_requests", [])]
    return row


def run_info(run):
    if run["status"] not in ACTIVE:
        return None
    return {
        "run_id": run["id"],
        "workflow_id": run.get("workflow_id"),
        "run_attempt": run["run_attempt"],
        "workflow_name": run["name"],
        "head_branch": run.get("head_branch"),
        "pr": next((p["number"] for p in run.get("pull_requests", [])), None),
    }


class Collector:
    def __init__(self):
        self.config = json.loads(FLEET_CONFIG.read_text())
        self.owner = self.config["owner"]
        workflows = runner_workflows()
        self.state = read_snapshot()
        settings = {
            k: self.config[k] for k in ("queue_timeout_seconds", "job_timeout_seconds")
        }
        settings.update(
            runner_workflows=workflows or [],
            runner_routes_ok=workflows is not None,
        )
        self.state.update(
            owner=self.owner,
            config=settings,
        )
        self.runs = self.state.setdefault("runs", {})
        self.coverage = self.state.setdefault("coverage", {})
        backoff = self.state.get("backoff", self.state.get("backoff_until", 0))
        self.client = Client(backoff, self.state.setdefault("request_minutes", {}))
        self.started = time.time()
        self.last_write = 0
        self.dirty = True
        self.local = set()
        self.workers = {}
        self.discovery_slots = asyncio.Semaphore(5)

    def publish(self, *, heartbeat=False):
        # Coalesce simultaneous repository responses into one atomic write.
        # The local slot loop flushes pending edits within two seconds.
        self.dirty |= not heartbeat
        elapsed = time.monotonic() - self.last_write
        if elapsed < 1.5 or (not self.dirty and elapsed < 10):
            return
        now = time.time()
        counts = Counter()
        for minute, buckets in list(self.client.counts.items()):
            if int(minute) <= int(now) // 60 - 60:
                del self.client.counts[minute]
            else:
                counts.update(buckets)
        self.state.update(
            published=now,
            started=self.started,
            backoff=self.client.backoff,
            backoff_until=self.client.until,
            requests_last_hour=dict(counts),
        )
        with tempfile.NamedTemporaryFile(dir=SNAPSHOT.parent, delete=False, mode="w") as f:
            f.write(json.dumps(self.state, separators=(",", ":")))
        os.replace(f.name, SNAPSHOT)
        self.last_write = time.monotonic()
        self.dirty = False

    def watch(self, repo, info):
        key = run_key(repo, info)
        if key not in self.runs:
            self.runs[key] = {"jobs": [], "checked": 0, "discovered": time.time()}
        self.runs[key].update({k: v for k, v in info.items() if v is not None})
        if key not in self.workers or self.workers[key].done():
            self.workers[key] = asyncio.create_task(self.poll(repo, self.runs[key]))

    def forget(self, key):
        task = self.workers.pop(key, None)
        if task:
            task.cancel()
        del self.runs[key]
        repo, rid, attempt = key.rsplit("/", 2)
        prefix = f"repos/{self.owner}/{repo}/actions/runs/{rid}/attempts/{attempt}/jobs?"
        for key in list(self.client.cache):
            if key[1].startswith(prefix):
                del self.client.cache[key]

    async def poll(self, repo, run):
        if not hasattr(self, "state"):
            self.state = {}
        rid, attempt = run["run_id"], run["run_attempt"]
        endpoint = f"repos/{self.owner}/{repo}/actions/runs/{rid}/attempts/{attempt}/jobs"
        while True:
            start = time.monotonic()
            try:
                jobs = await self.client.pages("jobs", endpoint, "jobs", project)
                if any(j["run_id"] != rid or j["run_attempt"] != attempt for j in jobs):
                    raise ValueError("attempt mismatch")
                now = time.time()
                prior = {j["id"]: j["first_seen"] for j in run["jobs"]}
                outcomes = {
                    (row.get("run_id"), row.get("run_attempt"), row.get("id")): row
                    for row in self.state.get("recent_job_outcomes", [])
                }
                for job in jobs:
                    if job.get("status") == "completed" and job.get("conclusion"):
                        outcome = {
                            key: job.get(key)
                            for key in (
                                "id",
                                "run_id",
                                "run_attempt",
                                "workflow_id",
                                "workflow_name",
                                "name",
                                "conclusion",
                                "created_at",
                                "started_at",
                                "completed_at",
                            )
                        }
                        outcome["repository"] = repo
                        identity = (job["run_id"], job["run_attempt"], job["id"])
                        reserved_at = reservation_for(self.state, repo, job)
                        if reserved_at is None:
                            reserved_at = outcomes.get(identity, {}).get("reserved_at")
                        if reserved_at is not None:
                            outcome["reserved_at"] = reserved_at
                        outcomes[identity] = outcome
                recent = sorted(
                    outcomes.values(),
                    key=lambda row: row.get("completed_at") or "",
                )[-500:]
                self.state["recent_job_outcomes"] = recent
                active = []
                for job in jobs:
                    if job["status"] in ACTIVE:
                        job = dict(job, first_seen=prior.get(job["id"], now), checked=now, pr=run.get("pr"))
                        for k in ("workflow_name", "head_branch"):
                            job[k] = job[k] or run.get(k)
                        job["workflow_id"] = run.get("workflow_id")
                        active.append(job)
                run.update(
                    jobs=active,
                    checked=now,
                    failed=False,
                    inactive_jobs=[job["id"] for job in jobs if job["status"] not in ACTIVE],
                )
            except ERRORS:
                run["failed"] = True
            self.publish()
            await asyncio.sleep(max(0, 15 - (time.monotonic() - start)))

    async def active_runs(self, repo):
        endpoint = f"repos/{self.owner}/{repo}/actions/runs"
        rows, more = await self.client.page("discovery", endpoint, "workflow_runs", compact_run, 1)
        self.state.setdefault("recent_runs", {})[repo] = {
            "checked": time.time(),
            "complete": not more,
            "runs": rows,
        }
        # The status-filtered index can omit active attempts on the recent
        # page. Keep both sources and let the attempt's jobs confirm activity.
        found = {run_key(repo, info): info for r in rows if (info := run_info(r))}
        if not more:
            return list(found.values())
        # Older queued or approval-gated runs may sit beyond the first page.
        for status in sorted(ACTIVE):
            rows = await self.client.pages(
                "discovery", f"{endpoint}?status={status}", "workflow_runs", run_info
            )
            for info in rows:
                found[run_key(repo, info)] = info
        return list(found.values())

    async def discover_repo(self, repo):
        try:
            async with self.discovery_slots:
                found = await self.active_runs(repo)
            keys = set()
            for info in found:
                self.watch(repo, info)
                keys.add(run_key(repo, info))
            for key in list(self.runs):
                if key.startswith(repo + "/") and key not in keys | self.local and not self.runs[key]["jobs"]:
                    self.forget(key)
            self.coverage[repo] = {"checked": time.time(), "ok": True}
        except ERRORS:
            self.coverage.setdefault(repo, {})["ok"] = False
        self.publish()

    async def inventory(self):
        inventory = self.state.setdefault("inventory", {})

        async def check(repo):
            try:
                async with self.discovery_slots:
                    rows = await self.client.pages(
                        "inventory",
                        f"repos/{self.owner}/{repo}/actions/runners",
                        "runners",
                        lambda r: (
                            r["name"],
                            ("busy" if r["busy"] else "idle") if r["status"] == "online" else r["status"],
                        ),
                    )
                inventory[repo] = {"ok": True, "checked": time.time(), "names": dict(rows)}
            except ERRORS:
                inventory.setdefault(repo, {})["ok"] = False

        await asyncio.gather(*(check(repo) for repo in self.config["repositories"]))

    async def account_inventory(self):
        """Publish a consistent account and PR list only after the last page."""
        repos, checks = {}, {}
        cursor = None
        while True:
            args = ("-f", "query=" + HEALTH_QUERY, "-f", "owner=" + self.owner)
            if cursor:
                args += ("-f", "after=" + cursor)
            _, body = await self.client.request("health_inventory", "graphql", *args)
            page = body["data"]["repositoryOwner"]["repositories"]
            checked = time.time()
            for repo in page["nodes"]:
                name = repo["name"]
                repos[name] = {"name": name, "defaultBranchRef": repo["defaultBranchRef"]}
                pulls = repo["pullRequests"]
                while True:
                    for pr in pulls["nodes"]:
                        commits = pr["commits"]["nodes"]
                        commit = commits[-1]["commit"] if commits else {}
                        rollup = commit.get("statusCheckRollup")
                        checks[f"{name}#{pr['number']}"] = {
                            "checked": checked,
                            "ok": bool(commit) and commit["oid"] == pr["headRefOid"],
                            "draft": pr.get("isDraft"),
                            "branch": pr["headRefName"],
                            "head": pr["headRefOid"],
                            "state": rollup["state"] if rollup else None,
                            "updated": pr["updatedAt"],
                        }
                    if not pulls["pageInfo"]["hasNextPage"]:
                        break
                    _, extra = await self.client.request(
                        "pr_checks",
                        "graphql",
                        "-f",
                        "query=" + PR_QUERY,
                        "-f",
                        "owner=" + self.owner,
                        "-f",
                        "repo=" + name,
                        "-f",
                        "after=" + pulls["pageInfo"]["endCursor"],
                    )
                    pulls = extra["data"]["repository"]["pullRequests"]
            if not page["pageInfo"]["hasNextPage"]:
                break
            cursor = page["pageInfo"]["endCursor"]
        now = time.time()
        self.state.update(
            health_repos=list(repos.values()),
            health_inventory_checked=now,
            health_inventory_ok=True,
            pr_checks=checks,
            pr_inventory_ok=True,
            pr_inventory_checked=now,
        )
        self.state["health_runs"] = {k: v for k, v in self.state.get("health_runs", {}).items() if k in repos}
        return list(repos.values())

    async def health_record(self, name, branch):
        if not branch:
            return {"checked": time.time(), "ok": True, "runs": []}
        base = f"repos/{self.owner}/{name}/actions"
        workflows = await self.client.pages(
            "health_workflows",
            f"{base}/workflows",
            "workflows",
            lambda w: {k: w.get(k) for k in ("id", "name", "state", "path")},
        )
        # A complete, recent discovery page already answers both questions.
        recent = self.state.get("recent_runs", {}).get(name, {})
        checked = time.time()
        if 0 <= checked - recent.get("checked", 0) < 125 and all(
            "workflow_id" in r for r in recent.get("runs", [])
        ):
            rows, more, checked = recent["runs"], not recent["complete"], recent["checked"]
        else:
            rows, more = await self.client.page(
                "health_recent", f"{base}/runs", "workflow_runs", compact_run, 1
            )
        latest, branches, other = {}, {}, {}
        complete = not more
        if complete:
            for row in rows:
                if row["head_branch"] == branch:
                    latest.setdefault(row["workflow_id"], row)
        else:
            endpoint = f"{base}/runs?branch={quote(branch, safe='')}"
            default_runs = await self.client.pages("health_runs", endpoint, "workflow_runs", compact_run)
            for row in default_runs:
                if row["head_branch"] == branch:
                    latest.setdefault(row["workflow_id"], row)
        cutoff = time.time() - 86400
        page = 1
        seen = set()
        while True:
            older = False
            for row in rows:
                seen.add(row["workflow_id"])
                created = datetime.fromisoformat(row["created_at"].replace("Z", "+00:00")).timestamp()
                if created < cutoff:
                    older = True
                elif row["head_branch"] != branch:
                    branches.setdefault((row["workflow_id"], row["head_branch"]), row)
            if older or not more:
                break
            page += 1
            rows, more = await self.client.page(
                "health_recent", f"{base}/runs", "workflow_runs", compact_run, page
            )
        for workflow in workflows:
            wid = workflow["id"]
            if workflow["state"] != "active" or wid in latest:
                continue
            found = wid in seen
            if not found and not complete:
                history, _ = await self.client.page(
                    "health_workflow_history",
                    f"{base}/workflows/{wid}/runs",
                    "workflow_runs",
                    lambda r: r["id"],
                    1,
                )
                found = bool(history)
            other[str(wid)] = found
        return dict(
            checked=checked,
            ok=True,
            more=False,
            runs=list(latest.values()),
            workflows=workflows,
            other_runs=other,
            recent_branches=list(branches.values()),
        )

    async def health_sweep(self):
        async def check(repo):
            name = repo["name"]
            branch = (repo.get("defaultBranchRef") or {}).get("name")
            health = self.state.setdefault("health_runs", {})
            try:
                async with self.discovery_slots:
                    health[name] = await self.health_record(name, branch)
            except ERRORS:
                health.setdefault(name, {})["ok"] = False
            self.publish()

        while True:
            start = time.monotonic()
            try:
                repos = await self.account_inventory()
            except ERRORS:
                self.state.update(health_inventory_ok=False, pr_inventory_ok=False)
                repos = self.state.get("health_repos", [])
            self.publish()
            await asyncio.gather(*(check(repo) for repo in repos))
            self.publish()
            delay = max(0, 300 - (time.monotonic() - start))
            await asyncio.sleep(delay if self.state.get("health_inventory_checked") else 60)

    async def sweep(self):
        while True:
            start = time.monotonic()
            try:
                _, body = await self.client.request(
                    "repositories", "graphql", "-f", "query=" + QUERY, "-f", "owner=" + self.owner
                )
                repos = body["data"]["repositoryOwner"]["repositories"]["nodes"]
                self.state.update(repos=repos, discovery_ok=True, discovered=time.time())
            except ERRORS:
                self.state["discovery_ok"] = False
            names = {r["name"] for r in self.state.get("repos", [])}
            for key in list(self.runs):
                if key.split("/")[0] not in names and key not in self.local:
                    self.forget(key)
            await asyncio.gather(self.inventory(), *(self.discover_repo(n) for n in sorted(names)))
            for repo in self.coverage.keys() - names:
                del self.coverage[repo]
            recent = self.state.setdefault("recent_runs", {})
            for repo in recent.keys() - names:
                del recent[repo]
            for key in list(self.client.cache):
                kind, path = key
                if kind == "discovery" and path.split("/")[2] not in names:
                    del self.client.cache[key]
            self.publish()
            delay = max(0, 120 - (time.monotonic() - start))
            await asyncio.sleep(delay if self.state.get("discovered") else 60)

    async def serve(self):
        for key, run in list(self.runs.items()):
            self.watch(key.split("/")[0], run.copy())
        sweep = asyncio.create_task(self.sweep())
        health = asyncio.create_task(self.health_sweep())
        while True:
            if sweep.done():
                sweep.result()
            if health.done():
                health.result()
            try:
                slots = await asyncio.to_thread(occupied)
                remember_reservations(self.state, slots)
                self.local = {run_key(r, j) for r, j in slots}
                terminals = await asyncio.to_thread(terminal_slots, self.runs.copy()) if self.runs else []
                if (
                    not self.state.get("slots_ok")
                    or slots != self.state.get("slots")
                    or terminals != self.state.get("terminal_slots")
                ):
                    self.state.update(slots=slots, terminal_slots=terminals, slots_ok=True)
                    self.dirty = True
                for repo, job in slots:
                    self.watch(
                        repo,
                        {k: job.get(k) for k in ("run_id", "run_attempt", "workflow_name", "head_branch")},
                    )
            except (sqlite3.Error, *ERRORS):
                self.dirty |= bool(self.state.get("slots_ok"))
                self.state["slots_ok"] = False
            self.publish(heartbeat=True)
            await asyncio.sleep(2)


if __name__ == "__main__":
    asyncio.run(Collector().serve())
