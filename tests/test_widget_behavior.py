"""Offline behavior checks for the published widget and runner queue display."""

import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / ".config" / "conky"))

import kpi_svg  # noqa: E402
import live_actions  # noqa: E402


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


if __name__ == "__main__":
    unittest.main()
