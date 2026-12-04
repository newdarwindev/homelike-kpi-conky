"""Discover repositories every two minutes and poll each watched attempt independently."""
import asyncio
import json
import os
import sqlite3
import tempfile
import time
from collections import Counter
from email.parser import Parser

from live_actions import ACTIVE, FLEET_CONFIG, SNAPSHOT, occupied, project, read_snapshot, run_key, terminal_slots

QUERY = """query($owner:String!) { repositoryOwner(login:$owner) {
  repositories(first:30,ownerAffiliations:[OWNER],orderBy:{field:PUSHED_AT,direction:DESC}) {
    nodes { name pushedAt pullRequests(states:OPEN){totalCount} issues(states:OPEN){totalCount}
    defaultBranchRef { name target { ... on Commit { oid committedDate messageHeadline } } } }
  } } }"""
ERRORS = (OSError, ValueError, TypeError, KeyError, TimeoutError, RuntimeError)
GH_BIN = os.environ.get("GH_BIN", "gh")


class Client:
    def __init__(self, until, counts):
        self.until = until
        self.counts = counts
        self.cache = {}

    async def request(self, kind, path, *args):
        if time.time() < self.until:
            raise RuntimeError("GitHub backoff")
        bucket = self.counts.setdefault(str(int(time.time()) // 60), {})
        bucket[kind] = bucket.get(kind, 0) + 1
        proc = await asyncio.create_subprocess_exec(
            GH_BIN, "api", "--hostname", "github.com", "--include", path, *args,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        try:
            out, err = await asyncio.wait_for(proc.communicate(), 18)
        except (TimeoutError, asyncio.CancelledError):
            if proc.returncode is None:
                proc.kill()
            await proc.wait()
            raise
        head, _, body = out.replace(b"\r\n", b"\n").partition(b"\n\n")
        first, _, rest = head.partition(b"\n")
        if not first.startswith(b"HTTP/"):
            raise RuntimeError("GitHub transport unavailable")
        status = int(first.split()[1])
        headers = Parser().parsestr(rest.decode())
        if headers.get("X-RateLimit-Remaining") == "0":
            self.until = max(self.until, int(headers["X-RateLimit-Reset"]) + 1)
        if status == 429 or (status == 403 and (headers.get("Retry-After") or b"rate limit" in (body + err).lower())):
            self.until = max(self.until, time.time() + int(headers.get("Retry-After", "60")))
        if status == 304:
            return headers, None
        if proc.returncode or status != 200:
            raise RuntimeError(f"GitHub HTTP {status}")
        value = json.loads(body)
        if not isinstance(value, dict) or "errors" in value:
            raise RuntimeError("Invalid GitHub response")
        return headers, value

    async def page(self, kind, endpoint, field, compact, number):
        sep = "&" if "?" in endpoint else "?"
        path = f"{endpoint}{sep}per_page=100&page={number}"
        cached = self.cache.get(path)
        args = ("-H", f"If-None-Match: {cached[0]}") if cached else ()
        headers, body = await self.request(kind, path, *args)
        if body is None:
            if not cached:
                raise RuntimeError("304 without cached page")
            return cached[1], cached[2]
        rows = [row for item in body[field] if (row := compact(item)) is not None]
        more = 'rel="next"' in headers.get("Link", "")
        self.cache.pop(path, None)
        if headers.get("ETag"):
            self.cache[path] = headers["ETag"], rows, more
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


def run_info(run):
    if run["status"] not in ACTIVE:
        return None
    return {"run_id": run["id"], "run_attempt": run["run_attempt"], "workflow_name": run["name"],
            "head_branch": run.get("head_branch"), "pr": next((p["number"] for p in run.get("pull_requests", [])), None)}


class Collector:
    def __init__(self):
        self.config = json.loads(FLEET_CONFIG.read_text())
        self.owner = self.config["owner"]
        self.state = read_snapshot()
        self.state.update(owner=self.owner, config={k: self.config[k] for k in ("queue_timeout_seconds", "job_timeout_seconds")})
        self.runs = self.state.setdefault("runs", {})
        self.coverage = self.state.setdefault("coverage", {})
        self.client = Client(self.state.get("backoff_until", 0), self.state.setdefault("request_minutes", {}))
        self.started = time.time()
        self.large_repos = set()
        self.local = set()
        self.workers = {}
        self.discovery_slots = asyncio.Semaphore(5)

    def publish(self):
        now = time.time()
        counts = Counter()
        for minute, buckets in list(self.client.counts.items()):
            if int(minute) <= int(now) // 60 - 60:
                del self.client.counts[minute]
            else:
                counts.update(buckets)
        self.state.update(published=now, started=self.started, backoff_until=self.client.until,
                          requests_last_hour=dict(counts))
        with tempfile.NamedTemporaryFile(dir=SNAPSHOT.parent, delete=False, mode="w") as f:
            json.dump(self.state, f, separators=(",", ":"))
        os.replace(f.name, SNAPSHOT)

    def watch(self, repo, info):
        key = run_key(repo, info)
        if key not in self.runs:
            self.runs[key] = {"jobs": [], "checked": 0, "discovered": time.time()}
        self.runs[key].update({k: v for k, v in info.items() if v is not None})
        if key not in self.workers:
            self.workers[key] = asyncio.create_task(self.poll(repo, self.runs[key]))

    def forget(self, key):
        task = self.workers.pop(key, None)
        if task:
            task.cancel()
        del self.runs[key]
        repo, rid, attempt = key.rsplit("/", 2)
        prefix = f"repos/{self.owner}/{repo}/actions/runs/{rid}/attempts/{attempt}/jobs?"
        for path in list(self.client.cache):
            if path.startswith(prefix):
                del self.client.cache[path]

    async def poll(self, repo, run):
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
                active = []
                for job in jobs:
                    if job["status"] in ACTIVE:
                        job = dict(job, first_seen=prior.get(job["id"], now), checked=now, pr=run.get("pr"))
                        for k in ("workflow_name", "head_branch"):
                            job[k] = job[k] or run.get(k)
                        active.append(job)
                run.update(jobs=active, checked=now, failed=False,
                           inactive_jobs=[job["id"] for job in jobs if job["status"] not in ACTIVE])
            except ERRORS:
                run["failed"] = True
            self.publish()
            await asyncio.sleep(max(0, 15 - (time.monotonic() - start)))

    async def active_runs(self, repo):
        endpoint = f"repos/{self.owner}/{repo}/actions/runs"
        if repo not in self.large_repos:
            rows, more = await self.client.page("discovery", endpoint, "workflow_runs", run_info, 1)
            if not more:
                return rows
            self.large_repos.add(repo)
        # Older queued or approval-gated runs may sit beyond the first page.
        found = []
        for status in sorted(ACTIVE):
            rows = await self.client.pages("discovery", f"{endpoint}?status={status}", "workflow_runs", run_info)
            found.extend(rows)
        return found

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
                    rows = await self.client.pages("inventory", f"repos/{self.owner}/{repo}/actions/runners", "runners",
                        lambda r: (r["name"], ("busy" if r["busy"] else "idle") if r["status"] == "online" else r["status"]))
                inventory[repo] = {"ok": True, "checked": time.time(), "names": dict(rows)}
            except ERRORS:
                inventory.setdefault(repo, {})["ok"] = False
        await asyncio.gather(*(check(repo) for repo in self.config["repositories"]))

    async def sweep(self):
        while True:
            start = time.monotonic()
            try:
                _, body = await self.client.request("repositories", "graphql", "-f", "query="+QUERY, "-f", "owner="+self.owner)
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
            self.large_repos.intersection_update(names)
            for path in list(self.client.cache):
                repo = path.split("/")[2]
                if "/actions/runs?" in path and repo not in names:
                    del self.client.cache[path]
            self.publish()
            await asyncio.sleep(max(0, 120 - (time.monotonic() - start)))

    async def serve(self):
        for key, run in list(self.runs.items()):
            self.watch(key.split("/")[0], run.copy())
        sweep = asyncio.create_task(self.sweep())
        while True:
            if sweep.done():
                sweep.result()
            try:
                slots = occupied()
                self.local = {run_key(r, j) for r, j in slots}
                self.state["terminal_slots"] = terminal_slots(self.runs)
                self.state["slots"] = slots
                self.state["slots_ok"] = True
                for repo, job in slots:
                    self.watch(repo, {k: job.get(k) for k in ("run_id", "run_attempt", "workflow_name", "head_branch")})
            except (sqlite3.Error, *ERRORS):
                self.state["slots_ok"] = False
            self.publish()
            await asyncio.sleep(2)


if __name__ == "__main__":
    asyncio.run(Collector().serve())
