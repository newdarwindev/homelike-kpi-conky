"""Offline behavior checks for the published widget and runner queue display."""

import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / ".config" / "conky"))

import kpi_svg  # noqa: E402
import live_actions  # noqa: E402
import actions_health  # noqa: E402


class WidgetBehaviorTests(unittest.TestCase):
    def test_svg_escapes_receipt_text_and_marks_stale_age(self):
        with tempfile.TemporaryDirectory() as directory:
            panel = Path(directory) / "panel.tsv"
            panel.write_text(
                "text\tfff4dc\t12\t24\t14\t1\tCI <failed> & retry\nage\tfff4dc\t12\t48\t14\t100\tChecked\n"
            )
            output = kpi_svg.render(panel, now=100 + 13 * 60)
        self.assertIn("CI &lt;failed&gt; &amp; retry", output)
        self.assertIn("Stale · 13m ago", output)
        self.assertIn('fill="#ffc857"', output)
        # The visible time must remain accurate if the image stays cached.
        labels = ET.fromstring(output).findall("{http://www.w3.org/2000/svg}text")
        self.assertEqual(labels[-1].text, "Stale · 1970-01-01 00:01 UTC")

    def test_completed_local_slot_replaces_stale_remote_job(self):
        key = "sample/42/2"
        remote = {"id": 7, "run_id": 42, "run_attempt": 2, "status": "in_progress", "checked": 100}
        local = {**remote, "status": "completed", "checked": 105}
        snapshot = {"runs": {key: {"jobs": [remote], "checked": 100}}, "terminal_slots": [("sample", local)]}
        self.assertEqual(live_actions.merged(snapshot, []), [])
        self.assertEqual(live_actions.merged(snapshot, [], include_inactive=True), [("sample", local)])

    def test_queue_age_and_timeout_use_observed_job_time(self):
        job = {"status": "queued", "created_at": None, "first_seen": 100, "checked": 101}
        duration, late, freshness, stale = live_actions.timing(
            job, {"queue_timeout_seconds": 1800}, now=100 + 1801
        )
        self.assertTrue(duration.startswith("seen queued"))
        self.assertTrue(late)
        self.assertTrue(stale)
        self.assertIn("stale", freshness)

    def test_queue_classes_distinguish_runnable_blocked_stale_unmatched_and_running(self):
        now = 10_000
        direct = ["runspindle-strix-direct-42-1-quality"]
        config = {
            "queue_timeout_seconds": 1800,
            "runner_workflows": [["runspindle", 417698597]],
        }
        cases = [
            (
                "runspindle",
                {"run_id": 42, "status": "queued", "workflow_id": 417698597, "run_attempt": 1, "labels": direct},
                "runnable",
            ),
            (
                "runspindle",
                {"status": "queued", "workflow_name": "system-test", "name": "acceptance-blocked", "labels": ["self-hosted"]},
                "blocked",
            ),
            (
                "runspindle",
                {"run_id": 42, "status": "queued", "workflow_id": 417698597, "run_attempt": 1, "labels": direct, "created_at": now - 1801},
                "stale",
            ),
            ("runspindle", {"status": "queued", "labels": ["self-hosted", "linux"]}, "unmatched"),
            ("runspindle", {"status": "in_progress", "labels": direct}, "running"),
        ]
        for repo, job, expected in cases:
            with self.subTest(expected=expected):
                self.assertEqual(live_actions.queue_class(repo, job, config, now), expected)
        wrong_route = {
            "run_id": 42,
            "status": "queued",
            "workflow_id": 999,
            "run_attempt": 1,
            "labels": direct,
        }
        self.assertEqual(
            live_actions.queue_class("runspindle", wrong_route, config, now), "unmatched"
        )

    def test_sustained_idle_alert_requires_runnable_wait_and_spare_slot(self):
        now = 10_000
        waiting = {
            "id": 1,
            "run_id": 42,
            "run_attempt": 1,
            "workflow_id": 417698597,
            "status": "queued",
            "labels": ["runspindle-strix-direct-42-1-quality"],
            "created_at": now - 181,
            "first_seen": now - 181,
        }
        snapshot = {
            "runs": {"runspindle/42/1": {"jobs": [waiting], "checked": now}},
            "slots": [],
            "config": {
                "queue_timeout_seconds": 1800,
                "runner_workflows": [["runspindle", 417698597]],
            },
        }
        summary = live_actions.queue_summary(snapshot, now, capacity=4)
        self.assertTrue(summary["sustained_idle"])
        self.assertEqual(summary["idle_slots"], 4)
        self.assertEqual(summary["actual_github_concurrency"], 0)
        self.assertEqual(summary["jobs"][0]["class"], "runnable")
        self.assertEqual(summary["jobs"][0]["repository"], "runspindle")
        with patch.object(actions_health, "queue_summary", return_value=summary):
            self.assertTrue(any("idle Strix slot" in message for message, _ in actions_health.lines(snapshot, now)))
        occupied = dict(
            snapshot,
            slots=[
                ("runspindle", {"id": 10 + i, "run_id": 43 + i, "run_attempt": 1, "status": "in_progress", "checked": now})
                for i in range(4)
            ],
        )
        self.assertFalse(live_actions.queue_summary(occupied, now, capacity=4)["sustained_idle"])

    def test_unmatched_exact_label_does_not_count_as_eligible_wait(self):
        now = 10_000
        job = {
            "id": 1,
            "run_id": 42,
            "run_attempt": 1,
            "workflow_id": 999,
            "status": "queued",
            "labels": ["runspindle-strix-direct-42-1-quality"],
            "created_at": now - 500,
        }
        snapshot = {
            "runs": {"runspindle/42/1": {"jobs": [job], "checked": now}},
            "slots": [],
            "config": {
                "queue_timeout_seconds": 1800,
                "runner_workflows": [["runspindle", 417698597]],
            },
        }
        summary = live_actions.queue_summary(snapshot, now, capacity=4)
        self.assertEqual(summary["counts"], {"unmatched": 1})
        self.assertFalse(summary["sustained_idle"])

    def test_recent_outcomes_report_queue_startup_throughput_and_failure_reason(self):
        now = 10_000
        snapshot = {
            "runs": {},
            "slots": [],
            "config": {},
            "recent_job_outcomes": [
                {
                    "created_at": now - 100,
                    "reserved_at": now - 60,
                    "started_at": now - 50,
                    "completed_at": now - 40,
                    "conclusion": "success",
                },
                {
                    "created_at": now - 90,
                    "reserved_at": now - 70,
                    "started_at": now - 60,
                    "completed_at": now - 50,
                    "conclusion": "startup_failure",
                },
            ],
        }
        summary = live_actions.queue_summary(snapshot, now, capacity=4)
        self.assertEqual(summary["queue_latency_median_seconds"], 40)
        self.assertEqual(summary["vm_startup_median_seconds"], 10)
        self.assertEqual(summary["jobs_completed_last_hour"], 2)
        self.assertEqual(summary["failure_reasons_last_hour"], {"startup_failure": 1})


if __name__ == "__main__":
    unittest.main()
