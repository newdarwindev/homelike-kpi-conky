"""Offline checks for freshness, job identity, bounded layouts and missing data."""

import asyncio
import io
import json
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / ".config" / "conky"))

import actions_collector as collector
import actions_health as health
import desktop_metrics as desktop
import kpi_collector as kpi
import kpi_render
import kpi_svg
import live_actions
from panel import Panel


def repository(name):
    return dict(
        name=name,
        pushedAt=None,
        defaultBranchRef=None,
        pullRequests={"totalCount": 0},
        issues={"totalCount": 0},
    )


def active(name, index, now):
    return dict(
        name=f"{name} task {index}",
        id=index,
        run_id=42,
        run_attempt=2,
        status="in_progress",
        checked=now - 2,
        first_seen=now - 70,
        started_at=now - 45,
        workflow_name="CI",
        runner_name="runner-a",
        pr=37,
        step={"name": "Build", "started_at": now - 8},
    )


def snapshot(now=10000):
    return dict(
        discovery_ok=True,
        slots_ok=True,
        discovered=now,
        published=now,
        health_inventory_ok=True,
        health_inventory_checked=now,
        pr_inventory_ok=True,
        pr_inventory_checked=now,
        coverage={},
        owner="test",
        repos=[],
        runs={},
    )


class DesktopBehavior(unittest.TestCase):
    def test_reservation_timing_survives_slot_teardown(self):
        job = {"id": 7, "run_id": 42, "run_attempt": 2, "first_seen": 9_900}
        state = {"slots": [("runspindle", job)]}

        live_actions.remember_reservations(state, state["slots"])
        state["slots"] = []

        self.assertEqual(live_actions.reservation_for(state, "runspindle", job), 9_900)

    def test_reservation_history_isolated_by_run_attempt(self):
        first = {"id": 7, "run_id": 42, "run_attempt": 1, "first_seen": 9_900}
        second = {"id": 7, "run_id": 42, "run_attempt": 2, "first_seen": 9_950}
        state = {}

        live_actions.remember_reservations(state, [("runspindle", first), ("runspindle", second)])

        self.assertEqual(live_actions.reservation_for(state, "runspindle", first), 9_900)
        self.assertEqual(live_actions.reservation_for(state, "runspindle", second), 9_950)

    def test_project_keeps_job_completion_time_for_throughput_metrics(self):
        completed = "2026-12-16T02:39:12Z"
        row = collector.project(
            {
                "id": 7,
                "run_id": 42,
                "run_attempt": 2,
                "status": "completed",
                "completed_at": completed,
                "steps": [],
            }
        )
        self.assertEqual(row["completed_at"], completed)

    def test_route_inventory_requires_a_private_local_symlink(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            state = root / "state"
            state.mkdir()
            source = state / "direct-routes.json"
            source.write_text(
                '[{"repository":"newdarwindev/runspindle","workflow_id":417698597}]'
            )
            source.chmod(0o600)
            active = state / "direct-routes-active.json"
            active.symlink_to(source.name)
            with patch.object(live_actions, "FLEET_ROUTES", active):
                self.assertEqual(live_actions.runner_workflows(), [["runspindle", 417698597]])
            source.chmod(0o640)
            with patch.object(live_actions, "FLEET_ROUTES", active):
                self.assertIsNone(live_actions.runner_workflows())

    def test_ready_drafts_and_github_checks_are_independent(self):
        s = snapshot()
        s["repos"] = [dict(repository("root"), pullRequests={"totalCount": 4}), repository("empty")]
        s["coverage"] = {name: dict(ok=True, checked=10000) for name in ("root", "empty")}
        s["pr_checks"] = {
            f"root#{number}": dict(ok=True, checked=10000, draft=draft, state=state)
            for number, draft, state in [
                (1, False, "FAILURE"),
                (3, True, "SUCCESS"),
                (2, True, None),
                (4, False, "EXPECTED"),
            ]
        }
        pulls, ready, drafts = desktop.repos.pr_summaries(s, 10000)
        self.assertEqual((ready, drafts), (2, 2))
        self.assertEqual(pulls["root"].numbers, "#2 #3")
        self.assertEqual(pulls["root"].checks, "1 failed · 1 pending · 1 missing · 1 ok")
        self.assertEqual((pulls["empty"].ready, pulls["empty"].drafts), (0, 0))
        view = desktop.repos.render(s, 10000).stream()
        output = io.StringIO()
        with redirect_stdout(output):
            desktop.repos.display(s, [], 10000)
        for label in ("READY", "DRAFTS", "GITHUB CHECKS", "#2 #3", pulls["root"].checks):
            self.assertIn(label, view)
            self.assertIn(label, output.getvalue())
        self.assertIn("root#2 (draft): PR checks missing", str(health.lines(s, 10000)))
        s["pr_checks"]["root#3"].update(state="ERROR")
        self.assertIn(("root#3 (draft): PR checks error · ?", "error"), health.lines(s, 10000))
        s["pr_checks"]["root#2"]["draft"] = False
        self.assertEqual(desktop.repos.pr_summaries(s, 10000)[1:], (3, 1))

    def test_draft_overflow_and_outside_repos_keep_totals_scoped(self):
        s = snapshot()
        s["repos"] = [dict(repository("app"), pullRequests={"totalCount": 6})]
        s["pr_checks"] = {
            key: dict(ok=True, checked=9900, draft=True, state=None)
            for key in ["app#10", "app#11", "app#9", "app#8", "app#7", "app#6", "other#12"]
        }
        s["pr_inventory_checked"] = 9900
        pulls, ready, drafts = desktop.repos.pr_summaries(s, 10000)
        self.assertEqual((ready, drafts), (0, 6))
        self.assertEqual(pulls["app"].numbers, "#8 #9 #10 #11 +2")
        self.assertEqual(pulls["app"].checks, "No checks")
        self.assertIn("Repos 0s   ·   PRs 1m", desktop.repos.render(s, 10000).stream())
        output = io.StringIO()
        with redirect_stdout(output):
            desktop.repos.display(s, [], 10000)
        self.assertIn("6 #8 #9 #10 #11 +2", output.getvalue())

    def test_incomplete_or_old_pr_inventory_never_infers_ready(self):
        s = snapshot()
        s["repos"] = [dict(repository("root"), pullRequests={"totalCount": 1})]
        pr = dict(ok=True, checked=10000, draft=True, state="SUCCESS")
        s["pr_checks"] = {"root#42": pr}
        for change in [
            dict(pr_inventory_ok=False),
            dict(pr_inventory_checked=9339),
            dict(published=9969),
            dict(discovery_ok=False),
            dict(discovered=9834),
            dict(pr_checks={}),
            *(
                dict(pr_checks={"root#42": {**pr, **p}})
                for p in [dict(checked=9339), dict(ok=False), dict(draft=None), dict(draft="false")]
            ),
        ]:
            with self.subTest(change=change):
                pulls, ready, drafts = desktop.repos.pr_summaries({**s, **change}, 10000)
                self.assertEqual((ready, drafts), ("?", "?"))
                self.assertEqual(
                    (pulls["root"].ready, pulls["root"].drafts, pulls["root"].numbers), ("?", "?", "")
                )

    def test_healthy_stale_missing_and_backoff(self):
        s = snapshot()
        self.assertEqual(health.lines(s, 10000), [])
        s.update(backoff_until=20000, slots_ok=False, repos=[repository("new")])
        messages = str(health.lines(s, 10800))
        for label in [
            "stale",
            "discovery unavailable",
            "inventory unavailable",
            "rate limited",
            "ledger unavailable",
            "new: active runs unverified",
        ]:
            self.assertIn(label, messages)
        view = desktop.repos.render(s, 10800).stream()
        self.assertIn("Stale", view)
        self.assertIn("new ?", view)
        self.assertNotIn("Up to date", view)
        self.assertIn("Waiting for a successful", desktop.repos.render({}, 10000).stream())

    def test_only_current_default_and_recent_branch_failures(self):
        s = snapshot()
        s["health_repos"] = [{"name": "one", "defaultBranchRef": {"name": "main"}}]
        first = dict(workflow_id=42, id=45, conclusion="success", head_branch="main")
        older = dict(first, id=21, conclusion="failure")
        branch = dict(older, head_branch="branch", id=82, created_at="2026-12-04T15:05:00Z")
        s["health_runs"] = {
            "one": dict(ok=True, checked=10000, runs=[first, older], recent_branches=[branch])
        }
        issues = health.lines(s, 10000)
        self.assertEqual(len(issues), 1)
        self.assertEqual(issues[0][1], "error")
        self.assertIn("Dec 04", issues[0][0])
        self.assertIn("82", issues[0][0])

    def test_terminal_slot_suppresses_queue_warning(self):
        s = snapshot()
        job = dict(active("one", 1, 10000), status="queued", created_at=None, first_seen=9050)
        s.update(config={"queue_timeout_seconds": 900}, runs={"one/42/2": dict(checked=10000, jobs=[job])})
        with patch.object(health.subprocess, "run", return_value=Mock(stdout="unknown")):
            self.assertIn("1 job queued", str(health.lines(s, 10000)))
            s["terminal_slots"] = [("one", dict(job, status="completed"))]
            self.assertEqual(health.lines(s, 10000), [])

    def test_every_matrix_job_visible_with_parent_on_a_page(self):
        s = snapshot()
        s["repos"] = [repository(f"repo{i}") for i in range(30)]
        s["coverage"] = {r["name"]: dict(checked=10000, ok=True) for r in s["repos"]}
        for repo, n in [("repo12", 94), ("extra", 7)]:
            s["runs"][f"{repo}/42/2"] = dict(checked=10000, jobs=[active(repo, i, 10000) for i in range(n)])
        _, groups, extra, _ = desktop.repos.grouped(s, [], 10000)
        pages = list(desktop.repos.table_pages(s["repos"], groups, extra))
        seen = set()
        for page in pages:
            self.assertLessEqual(len(page), 40)
            current = None
            for _, repo, job in page:
                if job is None:
                    current = repo["name"]
                else:
                    self.assertEqual(current, repo["name"])
                    seen.add((current, job["id"]))
        self.assertEqual(len(seen), 101)
        streams = [desktop.repos.render(s, 10000 + i * 12).stream() for i in range(len(pages))]
        for value in [
            "CI / repo12 task 93",
            "CI / extra task 6",
            "PR #37",
            "runner-a",
            "Build",
            "WORKFLOW / JOB",
            "STATUS / AGE",
            "BRANCH / PR",
            "TRY",
            "RUNNER",
            "CURRENT STEP",
            "LAST CHECK",
            "Extra repo",
        ]:
            self.assertIn(value, "".join(streams))
        for stream in streams:
            for line in stream.splitlines():
                fields = line.split("\t")
                if fields[0] == "text":
                    self.assertLess(float(fields[3]), 774)

    def test_all_alerts_and_slots_rotate(self):
        slots = [[f"Strix slot {i} · VM active", f"job{i}", f"step{i}", f"peak{i}"] for i in range(4)]
        issues = [(f"warning-{i:03}", "warning") for i in range(49)]
        state = {"runners": ("active", "mixed", slots, "GitHub", 0), "health": (issues, 60)}
        pages = [desktop.clock_panel(state, i * 10).stream() for i in range(9)]
        for i in range(4):
            for value in (f"Slot {i}", f"job{i}", f"step{i}", f"peak{i}"):
                self.assertIn(value, "".join(pages))
        for warning, _ in issues:
            self.assertEqual(sum(warning in p for p in pages), 1)

    def test_workload_states_and_disk_pressure(self):
        pods = {
            "items": [
                {"metadata": {"name": "pending", "namespace": "demo"}, "status": {"phase": "Running"}},
                {"metadata": {"name": "done", "namespace": "demo"}, "status": {"phase": "Succeeded"}},
                {
                    "metadata": {"name": "ok", "namespace": "demo"},
                    "status": {"conditions": [{"type": "Ready", "status": "True"}]},
                },
            ]
        }
        self.assertEqual(desktop.workloads.pod_summary([json.dumps(pods)]), ("K8s 1/2 ready", "demo/pending"))
        self.assertIn("unavailable", desktop.workloads.pod_summary(None)[0])
        stats = Mock(f_blocks=100, f_bfree=20, f_bavail=19, f_frsize=1024**3)
        with patch.object(desktop.disks.os, "statvfs", return_value=stats):
            self.assertEqual(desktop.disks.mounted("/"), ("/", "19.0G", 81, "error"))
        with patch.object(desktop.disks.os, "statvfs", side_effect=OSError):
            self.assertEqual(desktop.disks.mounted("/")[3], "warning")

    def test_process_sampling_rejects_reused_pids(self):
        top = desktop.Processes()

        def proc_read(name, *_):
            from io import BytesIO, StringIO

            if name == "/proc/stat":
                return StringIO("cpu 1000 0 0 0 0 0 0 0 50 50")
            fields = ["S"] + ["0"] * 21
            fields[11], fields[19], fields[21] = "42", "900", "10"
            return BytesIO(("44 (task) " + " ".join(fields)).encode())

        with (
            patch("builtins.open", side_effect=proc_read),
            patch("os.scandir", return_value=[type("Entry", (), {"name": "44", "path": "/proc/44"})()]),
        ):
            top.total = 900
            top.previous = {("44", b"899"): 17}
            self.assertEqual(top.sample()[2], [])
            top.total = 900
            top.previous = {("44", b"900"): 40}
            self.assertEqual(top.sample()[2], [(2.0, "task")])

    def test_delimiters_and_markup_are_data(self):
        p = Panel()
        p.text(10, 20, "line\nrect\t${exec invalid}\0#42")
        self.assertEqual(len(p.commands[0].split("\t")), 7)
        self.assertEqual(len(p.stream().splitlines()), 1)
        self.assertIn("#42", p.stream())


class DataCollection(unittest.IsolatedAsyncioTestCase):
    def collector(self):
        c = collector.Collector.__new__(collector.Collector)
        c.state = snapshot()
        c.owner = "owner"
        c.client = Mock()
        return c

    async def test_active_job_snapshot_preserves_workflow_and_runner_labels(self):
        run = {
            "id": 42,
            "workflow_id": 417,
            "run_attempt": 2,
            "name": "validation",
            "status": "queued",
            "head_branch": "ci/strix-pr-1",
        }
        info = collector.run_info(run)
        self.assertEqual(info["workflow_id"], 417)
        job = collector.project(
            {
                "id": 7,
                "run_id": 42,
                "run_attempt": 2,
                "workflow_id": 417,
                "status": "queued",
                "labels": ["runspindle-strix-direct-42-2-quality"],
            }
        )
        self.assertEqual(job["workflow_id"], 417)
        self.assertEqual(job["labels"], ["runspindle-strix-direct-42-2-quality"])

    async def test_brief_gateway_error_retries_once_and_counts_both_reads(self):
        client = collector.Client(0, {})
        gateway = Mock(returncode=1, communicate=AsyncMock(return_value=(b"HTTP/2.0 502\n\n", b"")))
        ok = Mock(returncode=0, communicate=AsyncMock(return_value=(b'HTTP/2.0 200\n\n{"jobs":[]}', b"")))
        with (
            patch("asyncio.create_subprocess_exec", side_effect=[gateway, ok, gateway]) as launch,
            patch("asyncio.sleep") as delay,
        ):
            _, body = await client.request("jobs", "repo/jobs")
            self.assertEqual(body, {"jobs": []})
            self.assertEqual(sum(bucket["jobs"] for bucket in client.counts.values()), 2)
            with self.assertRaises(collector.TransientFailure):
                await client.request("jobs", "repo/jobs")
            self.assertEqual(launch.await_count, 3)
            delay.assert_awaited_once()

    async def test_server_retry_after_blocks_even_the_first_retry(self):
        self.assertEqual(collector.retry_at("Thu, 01 Jan 1970 00:02:00 GMT", 10), 120)
        client = collector.Client(0, {})
        unavailable = Mock(
            returncode=1, communicate=AsyncMock(return_value=(b"HTTP/2.0 503\nRetry-After: 90\n\n", b""))
        )
        with patch("asyncio.create_subprocess_exec", return_value=unavailable) as launch:
            with self.assertRaises(collector.TransientFailure):
                await client.request("inventory", "repo")
            with self.assertRaisesRegex(RuntimeError, "backoff"):
                await client.request("discovery", "other")
            self.assertEqual(launch.await_count, 1)

    @staticmethod
    def response(status, headers="", body=None):
        data = json.dumps(body or {}).encode()
        raw = f"HTTP/2.0 {status}\r\n{headers}\r\n\r\n".encode() + data
        return Mock(returncode=int(status >= 400), communicate=AsyncMock(return_value=(raw, b"")))

    @staticmethod
    def start_collector(state):
        config = Mock()
        config.read_text.return_value = json.dumps(
            dict(owner="owner", repositories=[], queue_timeout_seconds=1800, job_timeout_seconds=900)
        )
        with (
            patch.object(collector, "FLEET_CONFIG", config),
            patch.object(collector, "read_snapshot", return_value=state),
        ):
            return collector.Collector()

    async def test_login_recovers_cold_repository_and_pr_inventories(self):
        # The user service can start before the desktop unlocks the keyring.
        anonymous = self.response(
            403,
            "X-Ratelimit-Limit: 0\r\nX-Ratelimit-Remaining: 0\r\nX-Ratelimit-Reset: 13600",
            {"message": "API rate limit exceeded"},
        )
        repo = repository("app")
        repo["pullRequests"].update(nodes=[], pageInfo={"hasNextPage": False})
        page = {"nodes": [repo], "pageInfo": {"hasNextPage": False}}
        ok = self.response(
            200, "X-RateLimit-Remaining: 4999", {"data": {"repositoryOwner": {"repositories": page}}}
        )
        c = self.start_collector({})
        c.discover_repo = AsyncMock()
        c.publish = Mock()
        with (
            patch("asyncio.create_subprocess_exec", side_effect=[anonymous, ok, ok]) as launch,
            patch("asyncio.sleep", side_effect=asyncio.CancelledError) as delay,
            patch.object(collector.time, "time", return_value=10000) as now,
        ):
            with self.assertLogs(level="WARNING") as log:
                for sweep in (c.sweep, c.health_sweep):
                    with self.assertRaises(asyncio.CancelledError):
                        await sweep()
                    delay.assert_awaited_with(60)
            self.assertIn("zero quota", log.output[0])
            self.assertEqual(launch.await_count, 1)
            self.assertFalse(c.state["discovery_ok"])
            self.assertFalse(c.state["pr_inventory_ok"])
            self.assertEqual(c.client.until, 10060)
            now.return_value = 10060
            c.health_record = AsyncMock(return_value={"ok": True})
            for sweep, interval in [(c.sweep, 120), (c.health_sweep, 300)]:
                with self.assertRaises(asyncio.CancelledError):
                    await sweep()
                self.assertAlmostEqual(delay.await_args.args[0], interval, delta=1)
            self.assertEqual(launch.await_count, 3)
            self.assertTrue(c.state["discovery_ok"])
            self.assertTrue(c.state["pr_inventory_ok"])
            self.assertEqual(c.state["repos"], [repo])
            c.discover_repo.assert_awaited_once_with("app")

    async def test_primary_limits_only_pause_the_exhausted_api_across_restart(self):
        exhausted = self.response(
            403,
            "X-RateLimit-Limit: 5000\r\nX-RateLimit-Remaining: 0\r\nX-RateLimit-Reset: 13600",
            {"message": "API rate limit exceeded"},
        )
        ok = self.response(200, "X-RateLimit-Remaining: 500")
        for limited, available in [("graphql", "repos/app/runs"), ("repos/app/runs", "graphql")]:
            with (
                self.subTest(limited=limited),
                tempfile.TemporaryDirectory() as directory,
                patch.object(collector, "SNAPSHOT", Path(directory) / "snapshot") as path,
                patch("asyncio.create_subprocess_exec", side_effect=[exhausted, ok, ok]) as launch,
                patch.object(collector.time, "time", return_value=10000) as now,
            ):
                c = self.start_collector({})
                with self.assertRaisesRegex(RuntimeError, "HTTP 403"):
                    await c.client.request("test", limited)
                c.publish()
                state = json.loads(path.read_text())
                self.assertEqual(state["backoff_until"], 13601)
                client = self.start_collector(state).client
                await client.request("test", available)
                now.return_value = 13600
                with self.assertRaisesRegex(RuntimeError, "backoff"):
                    await client.request("test", limited)
                self.assertEqual(launch.await_count, 2)
                now.return_value = 13601
                await client.request("test", limited)

    def test_overlapping_anonymous_responses_do_not_delay_the_first_retry(self):
        client = collector.Client(0, {})
        headers = {"X-RateLimit-Limit": "0", "X-RateLimit-Remaining": "0", "X-RateLimit-Reset": "13600"}
        with (
            patch.object(collector.time, "time", return_value=10000) as now,
            self.assertLogs(level="WARNING"),
        ):
            client.observe_limits("graphql", 403, headers, b"", b"")
            now.return_value += 0.6
            client.observe_limits("graphql", 403, headers, b"", b"")
            now.return_value = 10060
            self.assertFalse(client.blocked("graphql"))

    def test_legacy_and_secondary_limits_remain_shared(self):
        client = self.start_collector({"backoff_until": 10100}).client
        with patch.object(collector.time, "time", return_value=10000) as now:
            for path in ("graphql", "repos/app/runs"):
                self.assertTrue(client.blocked(path))
            now.return_value = 10100
            client.observe_limits(
                "graphql", 403, {"X-RateLimit-Remaining": "85"}, b"secondary rate limit", b""
            )
            for path in ("graphql", "repos/app/runs"):
                self.assertTrue(client.blocked(path))
            self.assertEqual(client.until, 10160)

    async def test_zero_quota_still_obeys_explicit_retry_after(self):
        client = collector.Client(0, {})
        response = self.response(
            403,
            "X-RateLimit-Limit: 0\r\nX-RateLimit-Remaining: 0\r\n"
            "X-RateLimit-Reset: 13600\r\nRetry-After: 180",
        )
        with (
            patch("asyncio.create_subprocess_exec", return_value=response) as launch,
            patch.object(collector.time, "time", return_value=10000) as now,
        ):
            with self.assertLogs(level="WARNING"), self.assertRaisesRegex(RuntimeError, "HTTP 403"):
                await client.request("repositories", "graphql")
            self.assertEqual(client.until, 10180)
            now.return_value = 10120
            with self.assertRaisesRegex(RuntimeError, "backoff"):
                await client.request("jobs", "repos/app/runs")
            self.assertEqual(launch.await_count, 1)

    async def test_pr_pages_and_changed_head(self):
        c = self.collector()

        def page(nodes, after=None):
            return {"nodes": nodes, "pageInfo": {"hasNextPage": bool(after), "endCursor": after}}

        def pr(n, head):
            return dict(
                number=n,
                isDraft=n == 2,
                updatedAt="2026-01-01T00:00:00Z",
                headRefName="fix",
                headRefOid=head,
                commits=page([{"commit": {"oid": "abc", "statusCheckRollup": {"state": "SUCCESS"}}}]),
            )

        one = dict(name="lib", defaultBranchRef={"name": "main"}, pullRequests=page([pr(1, "abc")], "next"))
        two = dict(name="app", defaultBranchRef=None, pullRequests=page([]))
        c.client.request = AsyncMock(
            side_effect=[
                ({}, {"data": {"repositoryOwner": {"repositories": page([one], "last")}}}),
                ({}, {"data": {"repository": {"pullRequests": page([pr(2, "moved")])}}}),
                ({}, {"data": {"repositoryOwner": {"repositories": page([two])}}}),
            ]
        )
        c.state["pr_checks"] = {"lib#0": {}}
        self.assertEqual(len(await c.account_inventory()), 2)
        self.assertEqual(set(c.state["pr_checks"]), {"lib#1", "lib#2"})
        self.assertTrue(c.state["pr_checks"]["lib#1"]["ok"])
        self.assertFalse(c.state["pr_checks"]["lib#2"]["ok"])
        self.assertIs(c.state["pr_checks"]["lib#1"]["draft"], False)
        self.assertIs(c.state["pr_checks"]["lib#2"]["draft"], True)
        self.assertEqual(c.client.request.await_count, 3)
        for call in c.client.request.call_args_list:
            self.assertIn("isDraft", call.args[3])
        self.assertIn("after=next", c.client.request.call_args_list[1].args)

    async def test_incomplete_fetch_preserves_last_complete_set(self):
        c = self.collector()
        c.state["pr_checks"] = {"lib#0": {}}
        c.client.request = AsyncMock(side_effect=RuntimeError("offline"))
        with self.assertRaises(RuntimeError):
            await c.account_inventory()
        self.assertEqual(c.state["pr_checks"], {"lib#0": {}})

    async def test_health_reuses_complete_page_with_no_extra_requests(self):
        c = self.collector()
        now = time.time()
        row = dict(id=7, workflow_id=5, head_branch="main", created_at="2026-01-01T00:00:00Z")
        c.state["recent_runs"] = {"lib": dict(runs=[row], complete=True, checked=now)}
        c.client.pages = AsyncMock(return_value=[{"id": 5, "state": "active"}, {"id": 6, "state": "active"}])
        record = await c.health_record("lib", "main")
        self.assertEqual(record["checked"], now)
        self.assertEqual(record["runs"], [row])
        self.assertEqual(record["other_runs"], {"6": False})
        self.assertEqual(c.client.pages.await_count, 1)
        c.client.page.assert_not_called()

    async def test_etags_cannot_mix_health_and_discovery_shapes(self):
        client = collector.Client(0, {})
        body = {"workflow_runs": [{"id": 3, "run_attempt": 2}]}
        client.request = AsyncMock(return_value=({"ETag": "x"}, body))
        await client.page("health_recent", "url", "workflow_runs", lambda r: r["id"], 1)
        rows, _ = await client.page("discovery", "url", "workflow_runs", collector.compact_run, 1)
        self.assertEqual(rows[0]["run_attempt"], 2)
        self.assertNotIn("If-None-Match: x", client.request.call_args.args)

    async def test_publication_coalesces_and_heartbeats(self):
        c = self.collector()
        c.client = collector.Client(0, {})
        c.started = 1
        c.last_write = 0
        c.dirty = True
        with tempfile.TemporaryDirectory() as d, patch.object(collector, "SNAPSHOT", Path(d) / "s") as path:
            with patch.object(collector.time, "monotonic", return_value=11):
                c.publish()
                self.assertEqual(path.stat().st_mode & 0o777, 0o600)
                c.state["changed"] = True
                c.publish()
                self.assertNotIn("changed", json.loads(path.read_text()))
            with patch.object(collector.time, "monotonic", return_value=13):
                c.publish(heartbeat=True)
                self.assertTrue(json.loads(path.read_text())["changed"])
            with patch.object(collector.time, "monotonic", return_value=18):
                c.publish(heartbeat=True)
                self.assertEqual(c.last_write, 13)
            with patch.object(collector.time, "monotonic", return_value=23):
                c.publish(heartbeat=True)
                self.assertEqual(c.last_write, 23)


class ReceiptCollection(unittest.IsolatedAsyncioTestCase):
    async def test_cold_start_finds_an_older_artifact_and_checks_its_publisher(self):
        name = "meeting-camera-lab"
        repo = f"{kpi.OWNER}/{name}"
        head = "b" * 40
        pull = dict(
            number=111,
            draft=False,
            head={"sha": head},
            base={"sha": "c" * 40, "repo": {"default_branch": "main"}},
            merged_at="2026-11-02T11:00:00Z",
            state="closed",
        )
        run = dict(
            id=51,
            run_attempt=2,
            head_sha=head,
            path=".github/workflows/ci.yml",
            head_repository={"full_name": repo},
            status="completed",
            conclusion="success",
        )
        item = dict(name="kpi-attempt-51-2", expired=False, id=23, workflow_run={"id": 72})
        publisher = dict(
            id=72,
            head_branch="main",
            path=".github/workflows/kpi-report.yml",
            event="workflow_run",
            conclusion="success",
            head_repository={"full_name": repo},
        )
        receipt = dict(
            schema_version=1,
            repository=repo,
            run_id=51,
            attempt=2,
            checked_out_sha=head,
            event="push",
            workflow_path=run["path"],
            status="success",
            cache="cold",
            observations=[],
            jobs=[],
            started_at="2026-11-02T10:00:00Z",
        )
        replies = {
            "pulls?state=all&sort=created&direction=desc&per_page=1": [pull],
            "actions/artifacts?per_page=100": {"artifacts": []},
            "actions/workflows/kpi-report.yml/runs?per_page=100": {"workflow_runs": []},
            f"actions/workflows/ci.yml/runs?head_sha={head}&event=push&per_page=5": {"workflow_runs": [run]},
            "actions/artifacts?name=kpi-attempt-51-2&per_page=10": {"artifacts": [item]},
            "actions/runs/72": publisher,
            "issues/94": {"state": "open"},
        }
        client = Mock()
        client.get = AsyncMock(side_effect=lambda url: replies[url.removeprefix(f"repos/{repo}/")])
        client.archive = AsyncMock(return_value=receipt)
        with (
            patch.object(kpi, "read_snapshot", return_value={}),
            patch.object(kpi, "fixture_rows", return_value=[]),
        ):
            data = await kpi.collect(client, name, {}, current_only=True)
            self.assertIs(data["pr"]["draft"], False)
            self.assertTrue(data["backfilling"])
            self.assertEqual(kpi_render.select_attempt(data)["run_id"], 51)
            client.archive.assert_awaited_once_with(repo, item, "attempt.json")
            client.archive.reset_mock()
            publisher["conclusion"] = "failure"
            rejected = await kpi.collect(client, name, {}, current_only=True)
            client.archive.assert_not_awaited()
            self.assertIsNone(kpi_render.select_attempt(rejected))

    async def test_pr_measurement_matches_pr_and_head_when_validation_is_missing(self):
        client = Mock()
        pr = dict(number=2, head="b" * 40, state="open")
        run = dict(
            id=91,
            head_sha=pr["head"],
            path=".github/workflows/kpi-pr.yml",
            event="pull_request",
            head_repository={"full_name": "org/app"},
            pull_requests=[{"number": 2}],
        )
        client.get = AsyncMock(
            side_effect=[
                {"workflow_runs": []},
                {"check_runs": []},
                {
                    "workflow_runs": [
                        dict(run, id=93, head_sha="a" * 40),
                        dict(run, id=92, pull_requests=[{"number": 1}]),
                        run,
                    ]
                },
            ]
        )
        self.assertIs(await kpi.current_run(client, "org/app", "validation.yml", pr), run)


class ReceiptSelection(unittest.TestCase):
    def test_kpi_project_totals_keep_latest_pr_and_use_oldest_observation(self):
        s = snapshot()
        s.update(
            owner=kpi.OWNER,
            pr_inventory_checked=9850,
            repos=[
                dict(repository("runspindle"), pullRequests={"totalCount": 2}),
                repository("meeting-camera-lab"),
            ],
            pr_checks={
                "runspindle#42": dict(ok=True, checked=9850, draft=True, state="SUCCESS", head="123456789"),
                "runspindle#41": dict(ok=True, checked=9850, draft=False, state="FAILURE"),
            },
        )
        pr = dict(number=42, head="123456789", state="open", draft=True)
        model = {"runspindle": dict(pr=pr, checked=9999)}
        with (
            patch.object(kpi_render, "publish") as publish,
            patch.object(kpi_render.time, "time", return_value=10000),
        ):
            kpi_render.render(model, s)
            stream = publish.call_args.args[1]
            for label in (
                "2 open",
                "1 ready",
                "1 draft",
                "1 failed · 1 ok",
                "No open PRs",
                "#42   ·   1234567   ·   draft",
                "No matching run",
                "9850\tChecked",
            ):
                self.assertIn(label, stream)
            self.assertNotIn("1 drafts", stream)
            kpi_render.render(model, dict(s, pr_inventory_ok=False))
            self.assertIn("Open PRs unverified", publish.call_args.args[1])
            self.assertNotIn("2 open", publish.call_args.args[1])
            for changed in [dict(draft=False), dict(head="different"), dict(state="merged")]:
                kpi_render.render({"runspindle": dict(pr={**pr, **changed}, checked=9999)}, s)
                self.assertIn("Open PRs unverified", publish.call_args.args[1])
                self.assertNotIn("2 open", publish.call_args.args[1])
            for other in (None, {}, dict(s, owner="different")):
                kpi_render.render(model, other)
                self.assertNotIn("2 open", publish.call_args.args[1])
                self.assertNotIn("No open PRs", publish.call_args.args[1])
                self.assertIn("#42   ·   1234567   ·   draft", publish.call_args.args[1])

    def test_latest_pr_distinguishes_draft_ready_and_merged(self):
        for state, draft, expected in [
            ("open", True, "draft"),
            ("open", False, "ready"),
            ("open", None, "open"),
            ("closed", True, "closed"),
            ("merged", False, "merged"),
        ]:
            with self.subTest(expected=expected), patch.object(kpi_render, "publish") as publish:
                pr = dict(number=10, head="123456789", draft=draft, state=state)
                kpi_render.render({"runspindle": {"pr": pr}})
                stream = publish.call_args.args[1]
                self.assertIn(f"#10   ·   1234567   ·   {expected}", stream)
                self.assertEqual("No matching run" in stream, expected == "draft")

    def test_attempt_identity_and_pr_fallback(self):
        pr = dict(number=3, head="abc", run=12, attempt=2, result="success", ci="completed", measurement=True)
        row = dict(
            run_id=12,
            attempt=2,
            status="success",
            cohort=["kpi-pr", None, "pull_request"],
            changes=[[3, {"pr_head": "abc"}]],
        )
        project = dict(pr=pr, attempts=[row, dict(row, run_id=19), dict(row, attempt=1)])
        self.assertIs(kpi_render.select_attempt(project), row)
        for update in [
            dict(attempt=4),
            dict(attempt=None),
            dict(run=None),
            dict(measurement=False),
            dict(ci=None),
            dict(ci="in_progress"),
            dict(head="old"),
            dict(number=4),
            dict(result="failure"),
        ]:
            self.assertIsNone(kpi_render.select_attempt(dict(project, pr={**pr, **update})))
        self.assertIsNone(
            kpi_render.select_attempt(
                dict(project, pr={**pr, "number": 4}, attempts=[dict(row, pr_head="abc")])
            )
        )

    def test_publisher_must_be_repository_owned_and_successful(self):
        run = dict(
            head_branch="main",
            path=".github/workflows/kpi-report.yml",
            event="schedule",
            conclusion="success",
            head_repository={"full_name": "org/app"},
        )
        self.assertTrue(kpi.trusted_publisher(run, "org/app", "main"))
        for update in [
            dict(path="unrelated"),
            dict(event="pull_request"),
            dict(conclusion="failure"),
            dict(head_repository={"full_name": "somefork/app"}),
            dict(head_branch="feature"),
        ]:
            self.assertFalse(kpi.trusted_publisher({**run, **update}, "org/app", "main"))

    def test_missing_receipts_and_svg_markers(self):
        with patch.object(kpi_render, "publish") as publish:
            kpi_render.render({})
        stream = publish.call_args.args[1]
        self.assertNotIn("Fixture verified", stream)
        self.assertNotIn("#94 open", stream)
        self.assertIn("no timing receipt", stream)
        p = Panel()
        p.dot(5, 8, 1.5, "ffffff")
        p.text(15, 18, "foo & bar", 12, width=42, align="right")
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "p.tsv"
            path.write_text(p.stream())
            svg = kpi_svg.render(path)
        self.assertIn("<circle", svg)
        self.assertIn("foo &amp; bar", svg)
        self.assertIn('text-anchor="end"', svg)

    def test_published_snapshot_has_absolute_observation_times(self):
        p = Panel()
        p.add("age", "fafafa", 17, 140, 12, 3600, "Checked")
        p.add("age", "fafafa", 17, 260, 12, 0, "Checked")
        with tempfile.TemporaryDirectory() as d:
            panel = Path(d) / "panel.tsv"
            panel.write_text(p.stream())
            svg = kpi_svg.render(panel, now=3615)
        self.assertIn("Checked · 1970-01-01 01:00 UTC", svg)
        self.assertIn("Waiting for GitHub", svg)
        self.assertNotIn("0m ago", svg)


if __name__ == "__main__":
    unittest.main()
