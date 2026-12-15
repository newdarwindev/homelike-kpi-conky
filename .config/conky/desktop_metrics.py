"""Sample the host once for all displays. Conky never waits for a subprocess."""

import argparse
import asyncio
import heapq
import logging
import os
import sqlite3
import subprocess
import tempfile
import time
from datetime import datetime
from importlib import import_module

import actions_health
from live_actions import SNAPSHOT, read_snapshot
from panel import BLUE, BODY, DIM, GOLD, GREEN, INK, LILAC, MUTED, RED, SURFACE, TONES, TRACK, Panel

repos = import_module("github-repos")
runners = import_module("github-runners")
workloads = import_module("workload-status")
disks = import_module("disk-status")
RUNTIME = SNAPSHOT.parent
PAGE_SIZE = os.sysconf("SC_PAGE_SIZE")
ERRORS = (OSError, ValueError, TypeError, LookupError, sqlite3.Error, subprocess.SubprocessError)


def publish(name, panel):
    with tempfile.NamedTemporaryFile(dir=RUNTIME, mode="w", encoding="utf-8", delete=False) as f:
        f.write(panel.stream())
    os.replace(f.name, RUNTIME / f"conky-{name}.tsv")


class Processes:
    """PID plus start time protects deltas when Linux recycles a PID."""

    def __init__(self):
        self.previous = {}
        self.total = 0

    def sample(self):
        with open("/proc/stat") as source:
            # guest + guest_nice are already included in user + nice.
            total = sum(map(int, source.readline().split()[1:9]))
        elapsed = total - self.total
        previous = self.previous
        current = {}
        cpu, memory = [], []
        running = 0
        for item in os.scandir("/proc"):
            if not item.name.isdigit():
                continue
            try:
                with open(item.path + "/stat", "rb") as source:
                    head, tail = source.read().rsplit(b")", 1)
                fields = tail.split()
                identity = (item.name, fields[19])
                ticks = int(fields[11]) + int(fields[12])
                rss = int(fields[21]) * PAGE_SIZE
            except (OSError, ValueError, IndexError):
                continue  # A process can exit mid-sample.
            current[identity] = ticks
            running += fields[0] == b"R"
            name = head.partition(b"(")[2].decode("utf-8", "replace")
            if identity in previous and elapsed > 0:
                cpu.append((max(0, ticks - previous[identity]) * 100 / elapsed, name))
            if rss > 0:
                memory.append((rss, name))
        self.previous = current
        self.total = total
        return len(current), running, heapq.nlargest(3, cpu), heapq.nlargest(3, memory)


def runner_data(snapshot):
    try:
        view = runners.pool_reading()
        if view:
            runners.live_rows(view, time.time())
            state, profile, slots = view["service"], "continuous", view
        else:
            state = runners.dispatcher_state()
            profile, slots = runners.slot_inventory(snapshot)
    except (*ERRORS, AttributeError, OverflowError):
        state, profile, slots = "unknown", "unavailable", []
    summary = runners.github_summary(snapshot)
    stamps = [s.get("checked", 0) for s in snapshot.get("inventory", {}).values() if s.get("ok")]
    return state, profile, slots, summary, min(stamps, default=0)


def workload_data():
    return workloads.guests(), *workloads.container_inventory()


def storage_data():
    pool = disks.pool_usage()
    try:
        entries = disks.volumes()
    except ERRORS:
        entries = []
    return pool, entries


def page_of(rows, count, now, seconds=10):
    pages = max(1, (len(rows) + count - 1) // count)
    page = int(now // seconds) % pages
    # Spread the remainder over the pages instead of orphaning a final item.
    start, end = page * len(rows) // pages, (page + 1) * len(rows) // pages
    return rows[start:end], f"{page + 1}/{pages}" if pages > 1 else ""


def section(p, y, title, color):
    p.rect(0, y, 508, 1, TRACK)
    p.rect(16, y + 10, 3, 12, color, 1.5)
    p.text(26, y + 21, title, 14, INK, True)


def draw_pool(p, view, now, summary, stamp):
    try:
        header, rows, detail = runners.live_rows(view, now)
    except ERRORS:
        p.text(492, 125, "Strix observation stale", 12, GOLD, True, 301, "right")
        return
    p.text(492, 125, header, 12.5, GREEN if view["service"] == "active" else GOLD, True, 308, "right")
    for index, status, job, runner, memory in rows:
        y = 143 + 16 * index
        tone = {
            "running": GREEN,
            "idle": DIM,
            "registered": BLUE,
            "preparing": BLUE,
            "preflight": BLUE,
            "starting": BLUE,
            "cleanup": MUTED,
            "finishing": MUTED,
        }
        p.text(16, y, f"Slot {index}", 12, LILAC, True, 45)
        p.text(67, y, status, 12, tone.get(status, GOLD), True, 83)
        p.text(152, y, job, 12.5, BODY, False, 205)
        p.text(415, y, runner, 12, MUTED, False, 55, "right")
        p.text(492, y, memory, 12, MUTED, False, 72, "right")
    p.text(16, 206, detail, 11.5, BODY, False, 382)
    p.text(492, 206, "GitHub ≤30s", 11.5, MUTED, False, 99, "right")
    checked = datetime.fromtimestamp(stamp).strftime("%H:%M:%S") if stamp else "unknown"
    tone = GOLD if "unavailable" in summary or "incomplete" in summary else MUTED
    p.text(16, 220, summary, 11, tone, False, 364)
    p.text(492, 220, "fleet scan " + checked, 11, DIM, False, 109, "right")


def draw_runners(p, reading, now):
    section(p, 104, "Actions runners", LILAC)
    if not reading:
        p.text(16, 157, "Runner observation unavailable", 13, GOLD)
        return
    state, profile, slots, summary, stamp = reading
    if profile == "continuous":
        draw_pool(p, slots, now, summary, stamp)
        return
    if profile == "unavailable":
        p.text(492, 125, "Strix slot observation unavailable", 12, GOLD, True, 301, "right")
    else:
        label = f"Strix dispatcher {state}   ·   {len(slots)} {profile} slots"
        p.text(492, 125, label, 12.5, GREEN if state == "active" else GOLD, True, 313, "right")
    # Keep every line for a busy slot together, including VM, peak, step and last check.
    groups = []
    for index, lines in enumerate(slots):
        for start in range(1, max(2, len(lines)), 3):
            groups.append((index, [lines[0], *lines[start : start + 3]]))
    pages = [[]]
    for index, lines in groups:
        if len(pages[-1]) + len(lines) > 4:
            pages.append([])
        pages[-1].extend((index, i, line.strip()) for i, line in enumerate(lines))
    page = int(now // 10) % len(pages)
    for row, (index, sub, line) in enumerate(pages[page]):
        y = 144 + row * 17
        if sub == 0:
            p.text(16, y, f"Slot {index}", 12.5, LILAC, True, 47)
            info = line.removeprefix(f"Strix slot {index} · ")
            tone = (
                GOLD if any(k in info for k in ("unavailable", "unverified", "uncertain", "failed")) else BODY
            )
            p.text(69, y, info, 12.5, tone, False, 422)
        else:
            detail, _, result = line.rpartition(" · ")
            if result in runners.JOB_TONES:
                p.text(30, y, detail, 12, MUTED, False, 356)
                p.text(
                    492, y, result.replace("_", " "), 12, TONES[runners.JOB_TONES[result]], True, 100, "right"
                )
            else:
                p.text(
                    30, y, line, 12, GOLD if "unverified" in line or "stale" in line else MUTED, False, 460
                )
    footer = datetime.fromtimestamp(stamp).strftime("%H:%M:%S") if stamp else ""
    if len(pages) > 1:
        footer += f"    {page + 1}/{len(pages)}"
    p.text(
        16,
        216,
        summary,
        12,
        GOLD if "unavailable" in summary or "incomplete" in summary else BODY,
        False,
        387,
    )
    p.text(492, 216, footer, 11.5, DIM, False, 88, "right")


def draw_health(p, reading, now):
    section(p, 226, "Actions health", BLUE)
    if reading is None:
        p.text(492, 247, "Monitoring unavailable", 12, GOLD, True, 245, "right")
        return
    issues, checked = reading
    if not issues:
        p.text(492, 247, f"{checked} repositories checked", 12.5, GREEN, True, 290, "right")
        p.text(16, 281, "No failing checks or monitoring gaps", 14, BODY)
        return
    ordered = sorted(issues, key=lambda row: row[1] != "error")
    errors = sum(tone == "error" for _, tone in ordered)
    rows, page = page_of(ordered, 6, now)
    p.text(
        264,
        247,
        f"{errors} error{'s' if errors != 1 else ''}",
        12.5,
        RED if errors else MUTED,
        True,
        74,
        "right",
    )
    p.text(
        363,
        247,
        f"{len(ordered) - errors} warning{'s' if len(ordered) - errors != 1 else ''}",
        12.5,
        GOLD,
        True,
        96,
        "right",
    )
    p.text(
        492,
        247,
        f"{checked} repos  ·  {page}" if page else f"{checked} checked",
        12,
        MUTED,
        False,
        115,
        "right",
    )
    for i, (message, tone) in enumerate(rows):
        y = 266 + i * 16
        color = TONES[tone]
        p.dot(20, y - 4, 2.6, color)
        # Reserve room for status and evidence before fitting a long title.
        parts = message.rsplit(" · ", 3)
        if len(parts) == 4 and parts[-1].isdigit():
            detail, result, date, identifier = parts
            p.text(31, y, detail, 12.5, BODY, False, 238)
            p.text(350, y, result.replace("_", " "), 12, color, True, 78, "right")
            p.text(399, y, date, 11.5, MUTED, False, 46, "right")
            p.text(492, y, identifier, 12, MUTED, False, 89, "right", "mono")
        elif message.endswith((" has no runs", " disabled")):
            status = "has no runs" if message.endswith(" has no runs") else "disabled"
            p.text(31, y, message.removesuffix(" " + status), 12.5, BODY, False, 380)
            p.text(492, y, status, 12, color, True, 77, "right")
        else:
            p.text(31, y, message, 12.5, BODY, False, 460)


def draw_workloads(p, reading, processes, now):
    section(p, 355, "Workloads", GREEN)
    details = []
    if reading is None:
        p.text(492, 376, "Inventory unavailable", 12, GOLD, True, 260, "right")
    else:
        guests, containers, pods, affected = reading
        p.text(
            199,
            376,
            "VMs  ?" if guests is None else f"VMs  {len(guests)}",
            12.5,
            GOLD if guests is None else BODY,
            True,
            73,
            "right",
        )
        p.text(
            307,
            376,
            "Docker  ?" if containers is None else f"Docker  {len(containers)}",
            12.5,
            GOLD if containers is None else BODY,
            True,
            95,
            "right",
        )
        p.text(492, 376, pods, 12.5, GOLD if affected or "unavailable" in pods else GREEN, True, 177, "right")
        if affected:
            details.append(("Unready   " + affected, GOLD))
        if containers:
            details.append(("Containers   " + workloads.names_preview(containers), BLUE))
        for name, pid, rss, stopped in guests or []:
            detail = f"{name}  ·  PID {pid}  ·  {rss / 1024:,.0f} MiB RSS"
            details.append((detail + ("  ·  stopped" if stopped else ""), GOLD if stopped else MUTED))
    if details:
        rows, page = page_of(details, 1, now, 5)
        p.text(16, 392, rows[0][0], 12, rows[0][1], False, 435)
        p.text(492, 392, page, 11.5, DIM, False, 36, "right")
    if not processes:
        p.text(16, 422, "Process table unavailable", 12, GOLD)
        return
    count, running, cpu, memory = processes
    p.text(16, 758, f"{count} processes   ·   {running} running", 12, BODY, False, 245)
    for x, label, top, accent in [
        (16, "TOP CPU   /   HOST SHARE", cpu, BLUE),
        (261, "TOP MEMORY   /   RSS", memory, GREEN),
    ]:
        p.text(x, 406 if details else 397, label, 11, accent, True)
        for i, (value, name) in enumerate(top):
            y = 422 + i * 15 if details else 415 + i * 17
            amount = (
                f"{value:.2f}%"
                if top is cpu
                else f"{value / 1024**3:.2f} GiB"
                if value >= 1024**3
                else f"{value / 1024**2:.0f} MiB"
            )
            p.text(x, y, name, 12.5, BODY, False, 155)
            p.text(x + 230, y, amount, 12.5, accent, True, 74, "right")


def draw_storage(p, reading, now):
    section(p, 556, "Storage", GOLD)
    if not reading:
        p.text(16, 604, "Storage inventory unavailable", 13, GOLD)
        return
    (pool, tone), entries = reading
    rows, page = page_of(entries, 12, now)
    p.text(132, 577, page or "FREE   /   USED", 10.5, DIM, True, 94)
    p.text(492, 577, pool, 12, TONES[tone], False, 263, "right")
    if not rows:
        p.text(16, 604, "Storage inventory unavailable", 13, GOLD)
    for i, (label, detail, percent, tone) in enumerate(rows):
        x, y = (16 if i % 2 == 0 else 261), 596 + (i // 2) * 18
        p.text(x, y, label, 12.5, BODY, False, 97 if percent is not None else 116)
        if percent is None:
            p.text(x + 231, y, detail, 12, TONES[tone], False, 110, "right")
        else:
            p.text(x + 136, y, detail, 12.5, TONES[tone] if label == "/" else BODY, True, 50, "right")
            p.text(x + 177, y, f"{percent}%", 12, MUTED, False, 36, "right")
            p.rect(x + 186, y - 7, 45, 4, TRACK, 2)
            if percent:
                p.rect(x + 186, y - 7, max(1, min(45, 0.45 * percent)), 4, TONES[tone], 2)


def clock_panel(state, now):
    p = Panel()
    p.add("stamp", now)
    p.rect(0, 104, 508, 122, SURFACE)
    p.rect(0, 355, 508, 105, SURFACE)
    p.rect(0, 460, 508, 1, TRACK)
    draw_runners(p, state.get("runners"), now)
    draw_health(p, state.get("health"), now)
    draw_workloads(p, state.get("workloads"), state.get("processes"), now)
    draw_storage(p, state.get("storage"), now)
    return p


def actions_data():
    snapshot = read_snapshot()
    now = time.time()
    publish("repos", repos.render(snapshot, now))
    return actions_health.lines(snapshot, now), len(snapshot.get("health_repos", []))


async def collect(state, name, period, function, once=False):
    failed = False
    while True:
        start = time.monotonic()
        try:
            state[name] = await asyncio.to_thread(function)
            failed = False
        except ERRORS:
            if not failed:
                logging.exception("%s observation failed", name)
            failed = True
            state[name] = None
        if once:
            return
        await asyncio.sleep(max(0.2, period - (time.monotonic() - start)))


async def main(once=False):
    state = {}
    top = Processes()
    sensors = [
        ("runners", 5, lambda: runner_data(read_snapshot())),
        ("health", 5, actions_data),
        ("storage", 60, storage_data),
        ("workloads", 15, workload_data),
    ]
    tasks = [asyncio.create_task(collect(state, *sensor, once=once)) for sensor in sensors]
    if once:
        await asyncio.gather(*tasks)
    while True:
        start = time.monotonic()
        for task in tasks:
            if task.done():
                task.result()
        state["processes"] = top.sample()
        publish("clock", clock_panel(state, time.time()))
        if once:
            return
        await asyncio.sleep(max(0.1, 1 - (time.monotonic() - start)))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--once", action="store_true")
    asyncio.run(main(parser.parse_args().once))
