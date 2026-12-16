import asyncio
import io
import stat
import runpy
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

from actions_collector import Client, Collector
from live_actions import choose, merged, project, reservation_job, timing


def job(job_id, attempt=1, status="in_progress"):
    return dict(id=job_id, run_id=30, run_attempt=attempt, name="test", status=status)


class Observations(unittest.TestCase):
    def test_reused_slot_rejects_old_reservation_and_old_step(self):
        resource = dict(requested_job=2, runner_name="runner", reserved_at=12)
        details = dict(run_id=30, job_observation=dict(job(1), step={"name": "old"}, observed_at=20))
        self.assertIsNone(reservation_job(resource, job(1), details))
        self.assertIsNone(reservation_job(resource, job(2), details)["step"])

    def test_outside_top_30_and_reruns_merge_by_attempt_and_job(self):
        old = dict(project(job(1)), checked=10)
        new = dict(project(job(2, 2)), checked=14)
        snap = {"runs": {"repo/30/1": {"jobs": [old], "checked": 12}}}
        self.assertEqual(len(merged(snap, [("repo", old), ("repo", new), ("outside", new)])), 3)
        terminal = dict(old, status="completed", checked=8)
        self.assertEqual(merged(dict(snap, terminal_slots=[("repo", terminal)]), []), [])
        self.assertIsNone(choose(None, old, 12))
        self.assertIsNone(choose(old, dict(old, status="completed", checked=15), 12))

    def test_queue_and_step_clocks_are_independent_of_freshness(self):
        j = dict(job(1), checked=1095, started_at=20)
        self.assertEqual(timing(j, {}, 1100), ("running 18m", True, "checked 5s ago", False))
        j.update(status="queued", first_seen=1000)
        self.assertEqual(timing(j, {}, 1200), ("seen queued 3m", False, "stale · checked 1m ago", True))


class SlotProfiles(unittest.TestCase):
    def test_panel_reads_mixed_and_ordinary_profile_flags(self):
        configured_profile = runpy.run_path(str(Path(__file__).with_name("github-runners.py")))[
            "configured_profile"
        ]
        active = set()

        def lstat(path):
            if path.name not in active:
                raise FileNotFoundError
            return SimpleNamespace(st_mode=stat.S_IFREG | 0o644, st_uid=0)

        with patch.object(Path, "lstat", lstat):
            self.assertEqual(configured_profile(2), (2, "standard"))
            active.add("enable-third-ordinary-slot")
            self.assertEqual(configured_profile(2), (3, "ordinary"))
            active.add("enable-four-mixed-slots")
            with self.assertRaisesRegex(ValueError, "conflicting"):
                configured_profile(2)
            active.remove("enable-third-ordinary-slot")
            self.assertEqual(configured_profile(2), (4, "mixed"))


class RepositoryLayout(unittest.TestCase):
    def test_workflow_header_counts_exact_queue_states_and_local_completion(self):
        def row(job_id, status):
            return dict(job(job_id, status=status), checked=1000, first_seen=999)

        terminal = row(2, "completed")
        snap = {
            "runs": {
                "repo/30/1": {
                    "checked": 999,
                    "discovered": 999,
                    "inactive_jobs": [5, 6],
                    "jobs": [row(1, "in_progress"), row(2, "queued"), row(3, "queued"), row(4, "waiting")],
                }
            },
            "terminal_slots": [("repo", terminal)],
        }
        render = runpy.run_path(str(Path(__file__).with_name("github-repos.py")))["display"]
        output = io.StringIO()
        with redirect_stdout(output):
            render(snap, slots=[("repo", terminal)], now=1000)
        header = next(line for line in output.getvalue().splitlines() if "WORKFLOW / JOB" in line)
        heading = next(line for line in output.getvalue().splitlines() if line.startswith("REPOSITORY"))
        self.assertEqual(header.index("▶1"), heading.index("PRS"))
        self.assertIn("▶1 ◷1 ○4  BRANCH / PR", header)
        self.assertNotIn("TOTAL", header)
        self.assertIn("waiting 1s", output.getvalue())

    def test_all_jobs_follow_their_repository_with_running_jobs_first(self):
        def repo(name):
            return dict(
                name=name,
                pushedAt=None,
                defaultBranchRef=None,
                pullRequests={"totalCount": 0},
                issues={"totalCount": 0},
            )

        def run(repo_name, count, status):
            rows = [
                dict(
                    job(i, status=status),
                    checked=1000,
                    first_seen=999,
                    workflow_name="CI",
                    name=f"{repo_name} job {i}",
                )
                for i in range(count)
            ]
            return dict(jobs=rows, checked=1000)

        snap = dict(
            repos=[repo("First"), repo("Second")],
            owner="owner",
            discovered=1000,
            discovery_ok=True,
            slots_ok=True,
            coverage={"First": {"ok": True, "checked": 1000}, "Second": {"ok": True, "checked": 1000}},
            runs={
                "First/30/1": dict(
                    jobs=run("First", 12, "queued")["jobs"][:-1]
                    + run("First running", 12, "in_progress")["jobs"][-1:],
                    checked=1000,
                ),
                "Second/30/1": run("Second", 1, "in_progress"),
                "Outside/30/1": run("Outside", 1, "in_progress"),
            },
        )
        output = io.StringIO()
        render = runpy.run_path(str(Path(__file__).with_name("github-repos.py")))["display"]
        with redirect_stdout(output):
            render(snap, slots=[], now=1000)
        lines = output.getvalue().splitlines()
        self.assertEqual(sum(line.startswith("    ") and "LAST CHECK" not in line for line in lines), 14)
        self.assertNotIn(" more", output.getvalue())
        first = next(i for i, line in enumerate(lines) if line.startswith("First "))
        self.assertIn("First running job 11", lines[first + 1])
        header = next(line for line in lines if "LAST CHECK" in line)
        self.assertEqual(
            lines[first + 1].index("running", header.index("STATUS / AGE")), header.index("STATUS / AGE")
        )
        self.assertEqual(lines[first + 2].index("seen queued"), header.index("STATUS / AGE"))
        self.assertEqual(lines[first + 1].index("checked"), header.index("LAST CHECK"))
        self.assertIn("First job 10", lines[first + 12])
        for name in ("First", "Second", "Outside"):
            index = next(i for i, line in enumerate(lines) if line.startswith(name + " "))
            self.assertIn(name, lines[index + 1])
        self.assertIn("Running · step pending", next(line for line in lines if "Second job" in line))


class Collection(unittest.IsolatedAsyncioTestCase):
    async def test_discovery_keeps_recent_runs_missing_from_filtered_pages(self):
        c = Collector.__new__(Collector)
        c.owner = "example"
        c.state = {}
        c.client = Mock()
        recent = [
            dict(id=1, run_attempt=1, name="recent", status="queued"),
            dict(id=2, run_attempt=2, name="both", status="in_progress"),
            dict(id=3, run_attempt=1, name="terminal", status="completed"),
        ]
        c.client.page = AsyncMock(return_value=(recent, True))

        async def filtered(kind, path, field, compact):
            if path.endswith("status=in_progress"):
                return [compact(recent[1])]
            if path.endswith("status=queued"):
                return [compact(dict(id=4, run_attempt=1, name="older", status="queued"))]
            return []

        c.client.pages = AsyncMock(side_effect=filtered)
        rows = await c.active_runs("repo")
        self.assertCountEqual([(r["run_id"], r["run_attempt"]) for r in rows], [(1, 1), (2, 2), (4, 1)])
        self.assertEqual(c.client.pages.await_count, 5)
        self.assertEqual(c.state["recent_runs"]["repo"]["runs"], recent)

    async def test_complete_first_page_needs_no_filtered_reads(self):
        c = Collector.__new__(Collector)
        c.owner = "example"
        c.state = {}
        c.client = Mock()
        rows = [dict(id=1, run_attempt=2, name="recent", status="pending")]
        c.client.page = AsyncMock(return_value=(rows, False))
        c.client.pages = AsyncMock()
        self.assertEqual([r["run_attempt"] for r in await c.active_runs("repo")], [2])
        c.client.pages.assert_not_awaited()

    async def test_discovery_includes_approval_gates_beyond_first_page(self):
        c = Collector.__new__(Collector)
        c.owner = "example"
        c.state = {}
        c.client = Mock()
        c.client.page = AsyncMock(return_value=([], True))

        async def filtered(kind, path, field, compact):
            if path.endswith("status=waiting"):
                return [compact(dict(id=2, run_attempt=1, name="approval", status="waiting"))]
            return []

        c.client.pages = AsyncMock(side_effect=filtered)
        rows = await c.active_runs("repo")
        self.assertEqual([r["run_id"] for r in rows], [2])
        self.assertEqual(c.client.pages.await_count, 5)

    async def test_conditional_pages_keep_later_page_changes_and_empty_result(self):
        client = Client(0, {})
        client.request = AsyncMock(
            side_effect=[
                ({"ETag": '"1"', "Link": '<page2>; rel="next"'}, {"jobs": [job(1)]}),
                ({"ETag": '"2"'}, {"jobs": [job(2)]}),
                ({}, None),
                ({}, {"jobs": [job(2, status="completed")]}),
                ({}, {"jobs": []}),
            ]
        )

        def pages():
            return client.pages("jobs", "repo/jobs", "jobs", project)

        self.assertEqual(len(await pages()), 2)
        self.assertEqual((await pages())[1]["status"], "completed")
        self.assertEqual(await pages(), [])
        self.assertIn('If-None-Match: "1"', client.request.call_args_list[2].args)

    async def test_matrix_shared_poll_failure_retains_rows_then_cancellation_clears(self):
        c = Collector.__new__(Collector)
        c.owner = "example"
        c.publish = Mock()
        c.client = Mock()
        c.client.pages = AsyncMock(
            side_effect=[
                [project(job(1)), project(job(2))],
                OSError("offline"),
                [project(job(1, status="completed")), project(job(2, status="completed"))],
            ]
        )
        run = dict(run_id=30, run_attempt=1, jobs=[], checked=0)

        async def once():
            with (
                patch("asyncio.sleep", side_effect=asyncio.CancelledError),
                self.assertRaises(asyncio.CancelledError),
            ):
                await c.poll("repo", run)

        await once()
        checked = run["checked"]
        await once()
        self.assertEqual((len(run["jobs"]), run["checked"], run["failed"]), (2, checked, True))
        await once()
        self.assertEqual(run["jobs"], [])
        self.assertEqual(run["inactive_jobs"], [1, 2])
        self.assertEqual(c.client.pages.await_count, 3)
        self.assertIn("/runs/30/attempts/1/jobs", c.client.pages.call_args.args[1])

    async def test_retry_after_suppresses_further_requests(self):
        client = Client(0, {})
        proc = Mock(returncode=1)
        proc.communicate = AsyncMock(
            return_value=(b"HTTP/2.0 429 Too Many Requests\nRetry-After: 80\n\n{}", b"")
        )
        with patch("asyncio.create_subprocess_exec", new=AsyncMock(return_value=proc)) as launch:
            with self.assertRaises(RuntimeError):
                await client.request("jobs", "repo/jobs")
            with self.assertRaisesRegex(RuntimeError, "backoff"):
                await client.request("discovery", "repo/runs")
            self.assertEqual(launch.await_count, 1)


if __name__ == "__main__":
    unittest.main()
