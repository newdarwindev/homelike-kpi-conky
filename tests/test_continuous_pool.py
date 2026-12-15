"""Local pool observations must stay distinct from the slower fleet scan."""

import hashlib
import json
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / ".config" / "conky"))

import desktop_metrics as desktop

runners = desktop.runners
NOW = 1797359960
RELEASE = "pool-2026121511-f2d4c6"


def reading():
    return dict(
        utc="2026-12-15 18:39:20Z",
        release=RELEASE,
        service="active",
        vms=4,
        waiting=9,
        history={"actions": {"seconds": [3, 5, 12, 10, 83]}},
        window=113,
        lanes=[
            dict(
                slot=i,
                repository="runspindle-core",
                name=f"auth_{i + 1}",
                vm=True,
                phase="registered",
                runner=710 + i,
                age=3,
                status="in_progress",
                current=3072,
            )
            for i in range(4)
        ],
    )


class PoolTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name)
        self.selector = root / "selection.json"
        self.manifest = root / RELEASE / "release.json"
        self.manifest.parent.mkdir()
        pool = dict(slots=list(range(4)), maximum=4, continuous=dict(slots=4))
        self.manifest.write_text(json.dumps(dict(release=RELEASE, pool=pool)))
        digest = hashlib.sha256(self.manifest.read_bytes()).hexdigest()
        self.selector.write_text(json.dumps(dict(release=RELEASE, digest=digest)))
        self.enterContext(patch.object(runners, "RELEASES", root))
        self.enterContext(patch.object(runners, "SELECTOR", self.selector))
        self.enterContext(patch.object(time, "time", return_value=NOW))
        self.output = self.enterContext(patch.object(runners.subprocess, "check_output"))
        self.output.return_value = json.dumps(reading())
        self.enterContext(patch.object(runners, "github_summary", return_value="Fleet inventory"))

    def test_every_slot_on_every_frame(self):
        observed = desktop.runner_data({})
        self.assertEqual(observed[1], "continuous")
        for elapsed in (0, 10):
            stream = desktop.clock_panel({"runners": observed}, NOW + elapsed).stream()
            for slot in range(4):
                self.assertIn(f"Slot {slot}", stream)
                self.assertIn(f"auth_{slot + 1}", stream)
                self.assertIn(f"#{710 + slot}", stream)
            for part in ("4/4 VMs", "4/4 running", "3.0 GiB", "9 waiting", "83s total", "Fleet inventory"):
                self.assertIn(part, stream)
        old = desktop.clock_panel({"runners": observed}, NOW + 13).stream()
        self.assertIn("stale", old)
        self.assertNotIn("4/4 running", old)

    def test_turnover_and_age(self):
        view = reading()
        lanes = view["lanes"]
        lanes[0].update(phase="starting", runner=None)
        lanes[1].update(age=30)
        lanes[2].update(status="completed")
        header, rows, _ = runners.live_rows(view, NOW + 1)
        self.assertIn("4/4 VMs", header)
        self.assertIn("1/4 running", header)
        self.assertEqual([row[1] for row in rows], ["starting", "stale", "finishing", "running"])
        lanes[3].update(vm=False, current=None)
        self.assertIn("0/4 running", runners.live_rows(view, NOW + 1)[0])

    def test_mismatched_samples_never_revert_to_old_capacity(self):
        invalid = reading()
        invalid["lanes"][3].update(slot=0)
        for view in (
            invalid,
            dict(reading(), release="old"),
            dict(reading(), vms=1),
            dict(reading(), utc="2026-12-15 18:28:04Z"),
        ):
            self.output.return_value = json.dumps(view)
            self.assertEqual(desktop.runner_data({})[1], "unavailable")
        self.output.return_value = json.dumps(reading())
        self.manifest.write_text("{}")
        self.assertEqual(desktop.runner_data({})[1], "unavailable")

    def test_legacy_host_uses_original_sources(self):
        self.selector.unlink()
        with (
            patch.object(runners, "dispatcher_state", return_value="active"),
            patch.object(runners, "slot_inventory", return_value=("standard", [])),
        ):
            self.assertEqual(desktop.runner_data({})[1], "standard")
        self.output.assert_not_called()
