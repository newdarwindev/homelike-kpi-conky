"""Compare all three drawing streams without a display, a GitHub client or a running collector."""

import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import dashboard_fixture as fixture

ROOT = Path(__file__).resolve().parents[1]
GOLDEN = ROOT / "tests" / "fixtures" / "dashboard"
SOURCE = ROOT / ".config" / "conky"
sys.path.insert(0, str(SOURCE))

import desktop_metrics  # noqa: E402
import kpi_render  # noqa: E402


def render():
    snapshot = fixture.actions()
    model = {name: fixture.project(name) for name in (fixture.ROOT, fixture.CAMERA)}
    # The desktop formats pushes, commits and runner timestamps in local time.
    try:
        with (
            patch.dict(os.environ, TZ="EST5"),
            patch.object(kpi_render.time, "time", return_value=fixture.NOW),
        ):
            time.tzset()
            with patch.object(kpi_render, "publish") as publish:
                kpi_render.render(model, snapshot)
                publish.assert_called_once()
            return {
                "conky-repos.tsv": desktop_metrics.repos.render(snapshot, fixture.NOW).stream(),
                "conky-clock.tsv": desktop_metrics.clock_panel(fixture.clock(), fixture.NOW).stream(),
                "conky-kpi/panel.tsv": publish.call_args.args[1],
            }
    finally:
        time.tzset()


class DashboardGolden(unittest.TestCase):
    def test_drawing_streams(self):
        for name, stream in render().items():
            with self.subTest(panel=name):
                self.assertEqual((GOLDEN / name).read_text(encoding="utf-8"), stream)


def preview(update):
    """Render from new outputs in isolation. Only --update may replace the references."""
    with tempfile.TemporaryDirectory() as directory:
        tmp = Path(directory)
        streams = render()
        for name, stream in streams.items():
            (tmp / name).parent.mkdir(exist_ok=True)
            (tmp / name).write_text(stream, encoding="utf-8")
        env = dict(
            PATH=os.environ["PATH"],
            HOME=directory,
            LANG="C.UTF-8",
            TZ="EST5",
            XDG_STATE_HOME=directory,
            XDG_RUNTIME_DIR=directory,
            CONKY_DIR=str(SOURCE),
            CONKY_LOCAL_DESKTOP="1",
            DASHBOARD_TIME=str(fixture.NOW),
        )
        subprocess.run(["conky", "-c", GOLDEN / "preview.conf"], env=env, cwd=ROOT, check=True, timeout=20)
        png = "dashboard.png"
        if not (tmp / png).is_file():
            raise SystemExit("Conky did not produce a preview. Check Lua and Cairo support.")
        for name in [*streams, png]:
            result = (tmp / name).read_bytes()
            expected = GOLDEN / name
            if update:
                expected.parent.mkdir(exist_ok=True)
                expected.write_bytes(result)
            elif name == png:
                # A different PNG encoder can produce identical pixels.
                from cairo import ImageSurface

                actual = ImageSurface.create_from_png(str(tmp / name))
                reference = ImageSurface.create_from_png(str(expected))
                if (actual.get_width(), actual.get_height()) != (
                    reference.get_width(),
                    reference.get_height(),
                ) or actual.get_data() != reference.get_data():
                    raise SystemExit("Dashboard pixels changed. Check the drawing code, Cairo and fonts.")
            elif expected.read_bytes() != result:
                raise SystemExit(f"{name} differs from the dashboard reference")


if __name__ == "__main__":
    if sys.argv[1:] in (["--update"], ["--check-image"]):
        preview(sys.argv[1] == "--update")
    else:
        unittest.main()
