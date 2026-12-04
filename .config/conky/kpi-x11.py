"""Launch the KPI window and give it an empty X11 input region."""
import ctypes as C
import os
import signal
import subprocess
import time
from pathlib import Path


def click_through(window):
    x11 = C.CDLL("libX11.so.6")
    shape = C.CDLL("libXext.so.6")
    x11.XOpenDisplay.argtypes = [C.c_char_p]
    x11.XOpenDisplay.restype = C.c_void_p
    x11.XCloseDisplay.argtypes = [C.c_void_p]
    shape.XShapeCombineRectangles.argtypes = [
        C.c_void_p, C.c_ulong, C.c_int, C.c_int, C.c_int, C.c_void_p,
        C.c_int, C.c_int, C.c_int]
    display = x11.XOpenDisplay(None)
    if not display:
        raise RuntimeError("X11 display unavailable")
    try:
        shape.XShapeCombineRectangles(display, window, 2, 0, 0, None, 0, 0, 0)
    finally:
        x11.XCloseDisplay(display)


def main():
    if os.environ.get("XRDP_SESSION") or not os.environ.get("DISPLAY"):
        return
    from fcntl import LOCK_EX, LOCK_NB, flock
    runtime = Path(os.environ["XDG_RUNTIME_DIR"])
    with (runtime / "conky-kpi-window.lock").open("w") as lock:
        try:
            flock(lock, LOCK_EX | LOCK_NB)
        except BlockingIOError:
            return
        config = Path(__file__).with_name("kpi.conf")
        with subprocess.Popen(["conky", "-c", str(config)]) as conky:
            signal.signal(signal.SIGTERM, lambda *_: conky.terminate())
            window = None
            while conky.poll() is None:
                windows = subprocess.check_output(["wmctrl", "-lx"], text=True)
                current = next((int(row.split()[0], 16) for row in windows.splitlines()
                                if "conkykpi.conkykpi" in row.lower() and row.endswith("Conky Engineering KPIs")), None)
                if current and current != window:
                    subprocess.run(["wmctrl", "-ir", hex(current), "-e", "0,0,810,1920,270"], check=True)
                    click_through(current)
                    window = current
                time.sleep(2)


if __name__ == "__main__":
    main()
