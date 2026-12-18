import json
import os
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / ".config" / "conky"))
import desktop_metrics
import queue_observation

NOW = 1_797_613_200


def counts(rows):
    return {state:sum(row["state"] == state for row in rows) for state in queue_observation.ROW_STATES}


def exact():
    snapshot = {
        "schema_version": 1,
        "observed_at": NOW - 15,
        "generated_at": NOW - 5,
        "freshness": {"state": "fresh", "reason": None, "max_age_seconds": 90},
        "slots": {"configured": 4, "active": 1, "free": 3, "quarantined": 0},
        "runnable": 2,
        "rows": [
            {"state": "runnable", "compatible_free_slots": 1, "teardown":"not_applicable"},
            {"state": "runnable", "compatible_free_slots": 2, "teardown":"not_applicable"},
            {"state": "waiting_dependencies", "teardown": "unknown"},
            {"state": "ended_waiting_teardown", "teardown": "pending"},
        ],
    }
    snapshot["counts"] = counts(snapshot["rows"])
    return snapshot


class QueueObservationTests(unittest.TestCase):
    def test_fresh_uses_max_per_job_not_sum_or_all_free(self):
        rows = queue_observation.summary(exact(), NOW)
        self.assertIn("2 eligible", rows[0][0])
        self.assertIn("1/4 active", rows[0][0])
        self.assertIn("2 max/job", rows[0][0])
        self.assertIn("Dependency/hold 1", rows[1][0])
        self.assertIn("Teardown pending 1", rows[1][0])

    def test_stale_future_and_invalid_do_not_leak_previous_counts(self):
        for broken in (None, [], {"schema_version": True}):
            self.assertIn("counts withheld", queue_observation.summary(broken, NOW)[0][0])
        old = queue_observation.summary(exact(), NOW + 80)
        self.assertIn("stale (95s old)", old[0][0])
        self.assertNotIn("eligible", old[0][0])
        future = exact()
        future["generated_at"] = NOW + 30
        self.assertIn("invalid timestamps", queue_observation.summary(future, NOW)[0][0])

    def test_genuine_empty_and_unknown_are_distinct(self):
        snapshot = exact()
        snapshot.update(runnable=0, rows=[], counts=counts([]))
        self.assertIn("exact · 0 eligible", queue_observation.summary(snapshot, NOW)[0][0])
        self.assertIn("n/a max/job", queue_observation.summary(snapshot, NOW)[0][0])
        snapshot.update(runnable=None)
        snapshot["freshness"]["state"] = "unknown"
        self.assertIn("counts withheld", queue_observation.summary(snapshot, NOW)[0][0])

    def test_failed_workload_never_implies_teardown_passed(self):
        sample = exact()
        sample["rows"].append({"state":"workload_failed","teardown":"unknown"})
        sample["counts"] = counts(sample["rows"])
        row = queue_observation.summary(sample, NOW)[1][0]
        self.assertIn("Teardown pending ≥1", row)

    def test_unknown_local_classification_never_claims_zero(self):
        sample = exact()
        sample["rows"] = [{"state":"unknown","teardown":"unknown"}]
        sample.update(runnable=0,counts=counts(sample["rows"]))
        first, second = queue_observation.summary(sample, NOW)
        self.assertIn("partial · ? eligible", first[0])
        self.assertIn("Dependency/hold ?", second[0])
        self.assertIn("Teardown pending ?", second[0])

    def test_contract_drift_does_not_turn_missing_classification_into_zero(self):
        for field, value in (("state", "dependency_wait"), ("teardown", None), ("teardown", "unobserved")):
            sample = exact()
            sample["rows"][0][field] = value
            self.assertIn("counts withheld", queue_observation.summary(sample, NOW)[0][0])
        for mode in ("missing", "different", "extra", "bool"):
            sample = exact()
            if mode == "missing":
                sample["counts"].pop("explicit_hold")
            elif mode == "extra":
                sample["counts"]["future_disposition"] = 0
            else:
                sample["counts"]["waiting_dependencies"] = 0 if mode == "different" else True
            self.assertIn("queue counts disagree", queue_observation.summary(sample, NOW)[0][0])

    def test_impossible_slot_counts_and_mismatched_queue_are_rejected(self):
        snapshot = exact()
        snapshot["slots"]["free"] = 4
        self.assertIn("inconsistent slot totals", queue_observation.summary(snapshot, NOW)[0][0])
        snapshot = exact()
        snapshot["rows"][0]["compatible_free_slots"] = 4
        self.assertIn("invalid compatible capacity", queue_observation.summary(snapshot, NOW)[0][0])
        snapshot = exact()
        snapshot["runnable"] = 0
        self.assertIn("inconsistent eligible total", queue_observation.summary(snapshot, NOW)[0][0])

    def test_read_is_bounded_non_blocking_and_never_writes(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            valid = root / "snapshot.json"
            raw = json.dumps(exact())
            valid.write_text(raw)
            valid.chmod(0o600)
            before = valid.stat().st_mtime_ns
            self.assertEqual(queue_observation.read_snapshot(valid), exact())
            self.assertEqual(valid.stat().st_mtime_ns, before)
            sym = root / "link"
            sym.symlink_to(valid)
            self.assertIsNone(queue_observation.read_snapshot(sym))
            fifo = root / "fifo"
            os.mkfifo(fifo)
            self.assertIsNone(queue_observation.read_snapshot(fifo))
            valid.chmod(0o666)
            self.assertIsNone(queue_observation.read_snapshot(valid))
            valid.chmod(0o600)
            valid.write_bytes(b"x" * (queue_observation.MAX_BYTES + 1))
            self.assertIsNone(queue_observation.read_snapshot(valid))

    def test_desktop_preserves_runner_and_health_even_without_new_snapshot(self):
        existing = {"health": ([("Existing failing check", "error")], 4)}
        for source, expected in ((exact(), "2 eligible"), (None, "counts withheld")):
            panel = desktop_metrics.clock_panel(dict(existing, queue_observation=source), NOW).stream()
            self.assertIn(expected, panel)
            self.assertIn("Runner observation unavailable", panel)
            self.assertIn("Existing failing check", panel)
        unavailable = desktop_metrics.clock_panel({"health": None, "queue_observation": exact()}, NOW).stream()
        self.assertIn("2 eligible", unavailable)
        self.assertIn("Monitoring unavailable", unavailable)


if __name__ == "__main__":
    unittest.main()
