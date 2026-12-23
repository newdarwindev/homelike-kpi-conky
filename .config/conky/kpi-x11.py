"""Launch Conky once per X display, relayout on resize and pass clicks through."""

import argparse
import fcntl
import os
import re
import signal
import subprocess
import sys
from pathlib import Path


def supervise(names):
    import cairo
    import gi

    gi.require_version("Gdk", "3.0")
    gi.require_foreign("cairo")
    from gi.repository import Gdk, GdkX11, Gio, GLib, GLibUnix

    screen = Gdk.Screen.get_default()
    if not screen:
        raise RuntimeError("X11 display unavailable")
    display = screen.get_display()
    loop = GLib.MainLoop()
    directory = Path(__file__).resolve().parent
    os.environ["CONKY_DIR"] = str(directory)
    # 1.24.2 on this X server gives conky_surface() the front drawable
    # even with XDBE enabled. Scope the compatibility path to this build.
    version = subprocess.check_output(["conky", "-V"], text=True, timeout=4).strip()
    xlib = Path("/usr/lib/conky/libcairo_xlib.so")
    os.environ["CONKY_X11_BACK_BUFFER"] = "1" if version == "1.24.2" and xlib.exists() else "0"
    children = {}
    restarting = set()
    stopping = False
    failed = False
    resize_timer = None

    def stop():
        nonlocal stopping
        stopping = True
        for child in children.values():
            child.send_signal(signal.SIGTERM)
        if not children:
            loop.quit()
        return False

    def launch(name):
        child = Gio.Subprocess.new(["conky", "-c", str(directory / f"{name}.conf")], Gio.SubprocessFlags.NONE)
        children[name] = child
        child.wait_async(None, exited, name)

    def exited(child, result, name):
        nonlocal failed
        child.wait_finish(result)
        del children[name]
        if not stopping and name in restarting:
            restarting.remove(name)
            launch(name)
            if not restarting:
                GLib.timeout_add(200, inputs)
        elif not stopping:
            print(f"Conky {name} exited unexpectedly", file=sys.stderr)
            failed = True
            stop()
        elif not children:
            loop.quit()

    def inputs(attempt=0):
        # Only inspect the three known classes at startup or after a resize.
        if stopping:
            return False
        ids = subprocess.run(
            ["xdotool", "search", "--onlyvisible", "--class", "^Conky(" + "|".join(names) + ")$"],
            capture_output=True,
            text=True,
        ).stdout.split()
        found = 0
        for identifier in ids:
            window = GdkX11.X11Window.foreign_new_for_display(display, int(identifier))
            if window is not None:
                window.input_shape_combine_region(cairo.Region(), 0, 0)
                found += 1
        display.flush()
        if found < len(names):
            if attempt < 12:
                GLib.timeout_add(350, inputs, attempt + 1)
            else:
                print("Conky window discovery incomplete", file=sys.stderr)
        return False

    def relayout():
        nonlocal resize_timer
        resize_timer = None
        if stopping:
            return False
        # A USR1 reload leaves the larger windows at 1x1 until their next
        # normal update. Fresh children paint immediately at the new size.
        restarting.update(children)
        for child in children.values():
            child.send_signal(signal.SIGTERM)
        return False

    def resize(*_):
        nonlocal resize_timer
        if resize_timer:
            GLib.source_remove(resize_timer)
        resize_timer = GLib.timeout_add(450, relayout)

    screen.connect("size-changed", resize)
    for sig in (signal.SIGTERM, signal.SIGINT):
        GLibUnix.signal_add(GLib.PRIORITY_DEFAULT, sig, stop)
    for name in names:
        launch(name)
    GLib.timeout_add(200, inputs)
    loop.run()
    return int(failed)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--session", action="store_true", help="run all panels for this session")
    parser.add_argument(
        "--autostart", action="store_true", help="use the main display service when available"
    )
    args = parser.parse_args()
    display = os.environ.get("DISPLAY")
    remote = bool(os.environ.get("XRDP_SESSION"))
    if not display or (remote and not (args.session or args.autostart)):
        return 0
    display = display.removesuffix(".0")
    if args.autostart and display == ":0" and not remote:
        # XFCE does not necessarily activate graphical-session.target.
        started = subprocess.run(["systemctl", "--user", "start", "conky-kpi-window.service"])
        if started.returncode == 0:
            return 0
    local_desktop = not remote and (args.session or args.autostart)
    names = ["clock", "repos", "kpi"] if local_desktop else ["clock" if remote else "kpi"]
    # Only the full local desktop opts in. Other consumers load kpi.lua directly.
    os.environ["CONKY_LOCAL_DESKTOP"] = "1" if local_desktop else "0"
    runtime = Path(os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}"))
    key = re.sub(r"[^a-zA-Z0-9_.-]", "_", display)
    with (runtime / f"conky-desktop-{key}.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return 0
        return supervise(names)


if __name__ == "__main__":
    sys.exit(main())
