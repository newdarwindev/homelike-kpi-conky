"""Exercise the actual Conky launch and Cairo paint path on private X servers."""

import ctypes as c
import importlib.util
import itertools
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

SOURCE = Path(__file__).resolve().parents[1] / ".config" / "conky"
TOOLS = ("Xvfb", "xvfb-run", "xauth", "xwininfo", "xdotool", "xdpyinfo", "conky")
SIZES = {"Clock": (508, 774), "Repos": (1376, 774), "KPI": (1896, 270)}
WINDOW = re.compile(
    r'^\s*(0x[0-9a-f]+).*?\("Conky(Clock|Repos|KPI)" .*?(\d+)x(\d+)\S*\s+([+-]\d+)([+-]\d+)',
    re.MULTILINE,
)


def windows():
    listing = subprocess.check_output(["xwininfo", "-root", "-tree"], text=True, timeout=3)
    return [(name, int(wid, 16), *map(int, bounds)) for wid, name, *bounds in WINDOW.findall(listing)]


def painted_and_click_through(screen, width, height):
    """Check a known patch inside each panel, not just the X window background."""
    x11, ext = c.CDLL("libX11.so.6"), c.CDLL("libXext.so.6")
    x11.XOpenDisplay.restype = x11.XGetImage.restype = ext.XShapeGetRectangles.restype = c.c_void_p
    x11.XGetPixel.restype = c.c_ulong
    display = c.c_void_p(x11.XOpenDisplay(None))
    assert display
    try:
        for name, wid, w, h, x, y in screen:
            assert 0 < x < x + w < width and 0 < y < y + h < height, screen
            count = c.c_int()
            region = ext.XShapeGetRectangles(display, wid, 2, c.byref(count), c.byref(c.c_int()))
            if region:
                x11.XFree(c.c_void_p(region))
            if count.value:
                return False
            base_w, base_h = SIZES[name]
            pixel = c.c_void_p(
                x11.XGetImage(display, wid, w * 125 // base_w, h * 200 // base_h, 1, 1, c.c_ulong(-1), 2)
            )
            assert pixel
            value = x11.XGetPixel(pixel, 0, 0) & 0xFFFFFF
            x11.XDestroyImage(pixel)
            if value != 0x61E2BD:
                return False
        return True
    finally:
        x11.XCloseDisplay(display)


def exercise(width, height):
    expected = ["Clock"] if os.getenv("XRDP_SESSION") else sorted(SIZES)
    command = [sys.executable, "-B", str(SOURCE / "kpi-x11.py"), "--session"]

    def settled(wanted_width, wanted_height):
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            assert child.poll() is None, "Supervisor exited during startup"
            screen = windows()
            if (
                sorted(row[0] for row in screen) == expected
                and all(w > 10 and h > 10 for _, _, w, h, _, _ in screen)
                and all(
                    abs(w - wanted_width) < wanted_width * 0.03 for name, _, w, *_ in screen if name == "KPI"
                )
                and painted_and_click_through(screen, wanted_width, wanted_height)
            ):
                break
            time.sleep(0.15)
        else:
            raise AssertionError(
                f"Missing, blank or input-blocking panel on {wanted_width}x{wanted_height}: {screen}"
            )
        for (_, _, w, h, x, y), (_, _, b, d, u, v) in itertools.combinations(screen, 2):
            assert x + w < u or u + b < x or y + h < v or v + d < y, screen
        return screen

    child = subprocess.Popen(command)
    try:
        screen = settled(width, height)
        subprocess.run(command, timeout=3, check=True)
        assert windows() == screen, "Duplicate launch changed the window set"
        # Only change the simulated output created by xvfb-run.
        private = Path(os.environ.get("XAUTHORITY", "")).parent.name.startswith("xvfb-run.")
        if private and "KPI" in expected and width == 1920 and shutil.which("xrandr"):

            def randr(*args):
                subprocess.run(["xrandr", *args], check=True, timeout=3)

            randr("--newmode", "compact", "85.25", "1366", "1436", "1579", "1792", "768", "771", "781", "798")
            randr("--addmode", "screen", "compact")
            randr("--output", "screen", "--mode", "compact")
            settled(1366, 768)
            randr("--output", "screen", "--mode", f"{width}x{height}")
            settled(width, height)
    finally:
        child.terminate()
        child.wait(timeout=4)
    assert child.returncode == 0 and not windows(), "Unclean session shutdown"


@unittest.skipUnless(
    all(shutil.which(tool) for tool in TOOLS)
    and all(importlib.util.find_spec(name) for name in ("gi", "cairo")),
    "Requires Conky, PyGObject, Cairo and Xvfb",
)
class X11Smoke(unittest.TestCase):
    def verify(self, width, height, remote=False, dpi=96):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            env = dict(os.environ, HOME=directory, GDK_BACKEND="x11", NO_AT_BRIDGE="1")
            for key in (
                "DISPLAY",
                "WAYLAND_DISPLAY",
                "XAUTHORITY",
                "XRDP_SESSION",
                "DBUS_SESSION_BUS_ADDRESS",
            ):
                env.pop(key, None)
            for label in ("RUNTIME_DIR", "STATE_HOME", "CONFIG_HOME", "CACHE_HOME", "DATA_HOME"):
                path = root / label
                path.mkdir(mode=0o700)
                env["XDG_" + label] = str(path)
            if remote:
                env["XRDP_SESSION"] = "test"
            kpi = root / "STATE_HOME" / "conky-kpi"
            kpi.mkdir()
            for panel in [
                kpi / "panel.tsv",
                *(root / "RUNTIME_DIR" / f"conky-{p}.tsv" for p in ("clock", "repos")),
            ]:
                panel.write_text(f"stamp\t{time.time()}\nrect\t61e2bd\t100\t175\t50\t50\t0\n")
            options = f"-dpi {dpi} -screen 0 {width}x{height}x24 -nolisten tcp +extension DOUBLE-BUFFER"
            result = subprocess.run(
                [
                    "xvfb-run",
                    "-a",
                    "-s",
                    options,
                    sys.executable,
                    "-B",
                    __file__,
                    "--probe",
                    str(width),
                    str(height),
                ],
                env=env,
                text=True,
                capture_output=True,
                timeout=20,
            )
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_all_three_desktop_panels(self):
        self.verify(1920, 1080)

    def test_high_dpi_margins_dont_overlap(self):
        self.verify(3840, 2160, dpi=192)

    def test_remote_clock_only(self):
        self.verify(956, 860, remote=True)


if __name__ == "__main__":
    if sys.argv[1:2] == ["--probe"]:
        exercise(int(sys.argv[2]), int(sys.argv[3]))
    else:
        unittest.main()
