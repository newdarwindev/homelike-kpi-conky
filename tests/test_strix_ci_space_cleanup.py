import importlib.util
import os
from pathlib import Path
import subprocess
import tempfile
import time
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location(
    "cleanup", Path(__file__).resolve().parents[1] / "tools/strix-ci-space-cleanup.py")
c = importlib.util.module_from_spec(spec)
spec.loader.exec_module(c)


class SafeCleanup(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name)
        self.p = self.home / "Projects/runspindle-test/.mypy_cache"
        self.p.mkdir(parents=True)
        (self.p / "CACHEDIR.TAG").write_bytes(c.TAG + b"\n")
        (self.p / "cache.json").write_text("{}")
        self.now = time.time()
        self.uid, self.dev = os.getuid(), self.p.stat().st_dev
        self.old()

    def old(self):
        age = self.now - c.AGE - 120
        for path in (self.p, *self.p.rglob("*")):
            os.utime(path, (age, age), follow_symlinks=False)

    def validate(self, mounts=()):
        return c.validate(self.home, self.p, "mypy", self.uid, self.dev, self.now, mounts)

    def apply(self, expected):
        return c.apply_one(self.home, self.p, "mypy", expected, self.uid, self.dev, self.now)

    def test_valid_cache_only_is_removed(self):
        adjacent = self.p.parent / "receipt.json"
        adjacent.write_text("keep")
        with patch.object(c, "occupied", return_value=set()):
            self.apply(self.validate())
        self.assertFalse(self.p.exists())
        self.assertEqual(adjacent.read_text(), "keep")

    def test_recent_entry_rejected(self):
        (self.p / "receipt.json").write_text("keep")
        with self.assertRaises(ValueError):
            self.validate()

    def test_wrong_path_or_mount_rejected(self):
        self.assertFalse(c.allowed(self.home, self.p.parent, "mypy"))
        with self.assertRaises(ValueError):
            self.validate([self.p / "submount"])

    def test_symlink_rejected(self):
        (self.p / "symlink").symlink_to(Path("/"))
        self.old()
        with self.assertRaises(ValueError):
            self.validate()

    def test_busy_rejected(self):
        with patch.object(c, "occupied", return_value={self.p}):
            with self.assertRaises(ValueError):
                self.apply(self.validate())
        self.assertTrue(self.p.exists())

    def test_raced_writer_after_quarantine_restores_original(self):
        with patch.object(c, "occupied", side_effect=[set(), {self.p}]):
            with self.assertRaises(ValueError):
                self.apply(self.validate())
        self.assertTrue(self.p.exists())

    def test_real_same_user_worker_fd_detected(self):
        cmd = "import os,sys,time; f=open(sys.argv[1]); print('ready', flush=True); time.sleep(10)"
        with subprocess.Popen([os.sys.executable, "-c", cmd, self.p / "cache.json"],
                              stdout=subprocess.PIPE, text=True) as proc:
            try:
                self.assertEqual(proc.stdout.readline().strip(), "ready")
                self.assertIn(self.p, c.occupied([self.p], self.uid))
            finally:
                proc.terminate()

    def test_required_opt_in_candidates_are_strict(self):
        self.assertTrue(c.allowed(self.home, self.home / ".cache/strix-review.X01234/target", "cargo"))
        self.assertFalse(c.allowed(self.home, self.home / "Projects/runspindle-test/target", "cargo"))
        base = ".codex/safe-review.A123/stage-desktop/.cache/codex-runtimes/codex-primary-runtime"
        self.assertTrue(c.allowed(self.home, self.home / base / "dependencies", "review-dependencies"))
        self.assertFalse(c.allowed(self.home, self.home / base / "sessions", "review-dependencies"))


if __name__ == "__main__":
    unittest.main()
