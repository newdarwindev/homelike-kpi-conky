"""Build Cairo drawing instructions from the compact KPI snapshot."""
import math

from kpi_collector import PROJECTS, PURPOSES, publish

# Distinct warm-paper and vermilion palette, separate from the clock's cool neon colors.
INK = "fff4dc"
HEADER_INK = "fff4dc00"
MUTED = "d6b99c"
BLUE = "f4a261"
GREEN = "d1db83"
GOLD = "ffc857"
RED = "ff5964"
TRACK = "654238"
COLORS = ("f28482", BLUE, GREEN, GOLD, "deb7a4", "947568")
OUTCOMES = {"passed": GREEN, "failed": RED, "errored": "ff8066", "skipped": GOLD,
            "expected_failure": "deb7a4", "unexpected_success": BLUE}


class Panel:
    def __init__(self):
        self.commands = []

    def add(self, *items):
        self.commands.append("\t".join(str(item).replace("\t", " ").replace("\n", " ") for item in items))

    def text(self, x, y, caption, size=14, color=MUTED, bold=False):
        self.add("text", color, x, y, size, int(bold), caption)

    def rect(self, x, y, w, h, color):
        self.add("rect", color, x, y, w, h)

    def bar(self, x, y, width, values, total=None):
        self.rect(x, y, width, 5, TRACK)
        total = total or sum(v for v, _ in values)
        if not total:
            return
        for value, color in values:
            length = value * width / total
            if length > 0:
                self.rect(x, y, length, 5, color)
            x += length

    def graph(self, x, y, width, values, color=BLUE, bound=None, connected=True):
        finite = [v for v in values if isinstance(v, (float, int)) and math.isfinite(v)]
        self.rect(x, y + 20, width, 1, TRACK)
        if not finite:
            return
        low, high = bound or (min(0, min(finite)), max(finite))
        span = high - low or 1
        last = None
        for i, v in enumerate(values):
            if v is None:
                last = None
                continue
            px = x + 2 + i * (width - 4) / max(len(values) - 1, 1)
            py = y + 19 - min(1, max(0, (v - low) / span)) * 18
            if last and connected:
                self.add("line", color, *last, px, py)
            self.add("dot", color, px, py, 2.2)
            last = (px, py)


def amount(value):
    return "—" if value is None else f"{value:,.0f}"


def secs(value):
    return "—" if value is None else f"{value:g} s"


def changes(p, y, project):
    x = 238
    pr = project.get("pr", {})
    history = sorted(project.get("changes", []), key=lambda row: row["observed_at"])
    current = next((c for c in reversed(history) if c["pr_head"] == pr.get("head") and c["pr"] == pr["number"]), None)
    if not current:
        p.text(x, y+25, "Awaiting line counts", 15, MUTED, True)
        return
    totals = current["totals"]
    sums = {key: sum(t[key] for t in totals.values()) for key in ("added", "removed", "files", "unavailable")}
    p.text(x, y+27, f"+{sums['added']:,}  /  −{sums['removed']:,}", 19, INK, True)
    p.text(x, y+51, f"{sums['files']} files  ·  {sums['added']-sums['removed']:+,} net  ·  {sums['unavailable']} uncountable")
    p.bar(x, y+61, 295, [(totals[k]["added"] + totals[k]["removed"], c) for k,c in zip(PURPOSES,COLORS)])
    for i, (label, color) in enumerate(zip(("Prod", "Tool", "Test", "Docs", "Review", "Excl"), COLORS)):
        p.text(x + i*50, y+82, f"{label} {totals[PURPOSES[i]]['files']}", 12, color)
    net = [sum(t["added"]-t["removed"] for t in row["totals"].values()) for row in history[-18:]]
    p.graph(x, y+84, 295, net)


def timing(p, y, row, peer, pr, months):
    x = 570
    if not row or (pr.get("ci") and pr["ci"] != "completed"):
        status = (pr.get("ci") or "awaiting receipt").replace("_", " ").capitalize()
        p.text(x, y+27, status, 22, GOLD, True)
        if pr.get("attempt"):
            p.text(x, y+51, f"Attempt {pr['attempt']}  ·  {pr['active_jobs']} active jobs")
        return
    p.text(x, y+27, secs(row["elapsed_seconds"]), 19, INK, True)
    p.text(x+91, y+25, f"{row['status']}  ·  attempt {row['attempt']}", 14)
    jobs = row["jobs"]
    waits = [j["wait_seconds"] for j in jobs if j["wait_seconds"] is not None]
    runners = [j["runner_seconds"] for j in jobs if j["runner_seconds"] is not None]
    p.text(x, y+49, f"Span {secs(row['job_span_seconds'])}  ·  Queue {secs(max(waits, default=None))}  ·  Runner {secs(max(runners, default=None))}", 14)
    maximum = max([r[k] or 0 for r in peer for k in ("elapsed_seconds", "job_span_seconds")], default=1)
    p.graph(x, y+52, 144, [r["elapsed_seconds"] for r in peer], BLUE, (0, maximum))
    p.graph(x, y+52, 144, [r["job_span_seconds"] for r in peer], GREEN, (0, maximum))
    phases = [(step["seconds"], step["phase"]) for job in jobs for step in job["steps"]
              if step["seconds"] is not None]
    if phases:
        def phase_color(phase):
            return {"hosted_setup": COLORS[0], "checkout": BLUE, "dependency_setup": GOLD,
                    "tests": GREEN}.get(phase, COLORS[4])
        p.bar(x+152, y+59, 136, [(seconds, phase_color(phase)) for seconds, phase in phases])
        p.text(x+152, y+76, "Setup / deps / tests", 12)
    cohort = row["cohort"]
    month_cohort = [cohort[0], cohort[1], cohort[2], cohort[4], cohort[3]]
    groups = [(month, g) for month, m in sorted(months.items()) for g in m["groups"]
              if g["metric"] == "elapsed_seconds" and g["outcome"] == row["status"]
              and g["cohort"] == month_cohort and g["n"]]
    if groups:
        month, g = groups[-1]
        caption = f"{month} · p50 {g['p50']:g} / p90 {g['p90']:g} / p95 {g['p95']:g}s · n={g['n']}, missing={g['missing']}"
    else:
        caption = f"{len(peer)} comparable attempts  ·  {row['cohort'][3]} cache"
    p.text(x, y+87, caption, 13)
    p.text(x, y+100, f"Submit → jobs {secs(row['submission_to_last_job_seconds'])} / terminal {secs(row['submission_to_terminal_seconds'])}", 12)


def tests(p, y, row, peer):
    x = 895
    current = row and row["tests"]
    if not current:
        p.text(x, y+25, "Awaiting native receipt", 15, MUTED, True)
        return
    outcome = current["outcomes"]
    p.text(x, y+27, f"{amount(outcome.get('passed', 0))} passed" if outcome else f"{amount(current['native'])} native ran", 19, GREEN, True)
    items = [(outcome.get(k, 0), color) for k, color in OUTCOMES.items()]
    p.text(x, y+49, " / ".join(f"{outcome.get(k, 0)} {label}" for k,label in
           (("failed","fail"),("errored","error"),("skipped","skip"),("expected_failure","xfail"),("unexpected_success","xpass"))), 12)
    p.bar(x, y+57, 292, items)
    p.text(x, y+80, f"{current['discovered']} found · {current['started']} started · {current['changed']} changed · {current['reused']} reused", 12)
    for key, color in OUTCOMES.items():
        stats = [r["tests"]["outcomes"].get(key, 0) if r["tests"] and r["tests"]["outcomes"] else None for r in peer]
        if any(stats):
            p.graph(x, y+82, 292, stats, color,
                    (0, max((sum(r["tests"]["outcomes"].values()) for r in peer if r["tests"]), default=1)))
    if current["native"]:
        p.text(x+159, y+28, f"{current['native']} native / {current['skipped']} skipped", 13)


def coverage(p, y, row, peer):
    x = 1232
    current = row and row["coverage"]
    if not current or not current["eligible"]:
        p.text(x, y+27, "—", 25, MUTED, True)
        p.text(x, y+51, "No coverage receipt")
        return
    n, d = current["covered"], current["eligible"]
    p.text(x, y+27, f"{n/d:.1%}", 20, INK, True)
    p.text(x, y+51, f"{n:,} / {d:,} eligible lines")
    p.text(x, y+77, f"{d-n:,} uncovered lines", 12)
    p.bar(x, y+61, 240, [(n, BLUE)], d)
    values = [c["covered"]/d if (c := r["coverage"]) and
              c["scope"] == current["scope"] and c["eligible"] == d else None for r in peer]
    p.graph(x, y+80, 240, values, BLUE, (0, 1))
    p.text(x, y+112, f"{current['scope'][0]} {current['scope'][1]}  ·  0–100%", 12)


def latency(p, y, name, project):
    x = 1510
    deposit = name == "runspindle"
    limit = 120 if deposit else 60
    p.text(x, y+25, "Deposit recovery" if deposit else "A → B teach-back", 18, INK, True)
    rows = project.get("latency", [])
    for i, (scope, color) in enumerate((("synthetic", BLUE), ("live", GREEN))):
        series = [r for r in rows if r["scope"] == scope]
        label = ("Fixture verified · time unpublished" if i == 0 else
                 ("Integrated product · awaiting evidence" if deposit else f"Staffed call · #94 {project.get('pr', {}).get('staffed_issue', 'open')}"))
        if series:
            last = series[-1]
            label = f"{scope.capitalize()}  {secs(last['seconds']) if last['seconds'] is not None else last['verdict']}  ·  n={sum(r['seconds'] is not None for r in series)}"
            p.graph(x+232, y+31+i*25, 155, [r["seconds"] for r in series], color, (0, limit), False)
        p.text(x, y+51+i*25, label, 15, color)
    p.text(x, y+98, f"Fixture deadline {limit}s", 12)


def render(model):
    p = Panel()
    p.rect(0, 20, 1920, 250, "301a148c")
    p.text(18, 14, "Engineering KPIs", 10, HEADER_INK)
    for x, name in zip((238, 895), PROJECTS):
        project = model.get(name, {})
        pr = project.get("pr", {})
        label = "Runspindle" if name == "runspindle" else "Camera Lab"
        status = pr.get("result") or pr.get("ci") or "awaiting CI"
        p.text(x, 14, f"{label}  #{pr.get('number', '—')}  ·  {status}  ·  {len(project.get('attempts', []))} saved attempts", 11, "ffe4bd98")
    p.text(1510, 14, "GitHub receipts  ·  5 min refresh", 11, "ffe4bd98")
    for x, label in ((18,"PROJECT"),(238,"PR CHANGES"),(570,"CI TIMING"),(895,"NATIVE TESTS"),
                     (1232,"LINE COVERAGE"),(1510,"WITNESSED LATENCY")):
        p.text(x, 36, label, 12, MUTED, True)
        if x != 18:
            p.rect(x-14, 27, 1, 238, TRACK)
    p.rect(18, 153, 1882, 1, TRACK)
    for y, name in zip((39, 154), PROJECTS):
        project = model.get(name, {})
        pr = project.get("pr", {})
        p.text(18, y+21, "Runspindle" if name == "runspindle" else "Camera Lab", 19, INK, True)
        if pr:
            p.text(18, y+41, f"#{pr['number']}  ·  {pr['head'][:7]}  ·  {pr['state']}", 15)
        checked = project.get("checked")
        p.add("age", GOLD if project.get("offline") else MUTED, 18, y+108, 12, checked or 0,
              "Offline" if project.get("offline") else "Checked")
        attempts = [r for r in project.get("attempts", []) if r["cohort"][2] == "push"]
        current = [r for r in attempts if pr.get("head") and r["checked_out_sha"] == pr["head"]]
        row = max(current, key=lambda r: (int(r["run_id"]), int(r["attempt"])), default=None)
        if row:
            workflow = row["cohort"][0].rsplit("/", 1)[-1]
            p.text(18, y+59, f"{workflow}  ·  {len(row['jobs'])} jobs", 13)
            p.text(18, y+75, f"Run {row['run_id']}  ·  attempt {row['attempt']}", 13)
            p.text(18, y+91, f"Started {row['started_at'][:16].replace('T', ' ')} UTC", 12)
        peer = [r for r in attempts if row and
                (r["cohort"], r["status"], int(r["attempt"]) == 1) ==
                (row["cohort"], row["status"], int(row["attempt"]) == 1)][-24:]
        changes(p, y, project)
        timing(p, y, row, peer, pr, project.get("months", {}))
        tests(p, y, row, peer)
        coverage(p, y, row, peer)
        latency(p, y, name, project)
    publish("panel.tsv", "\n".join(p.commands) + "\n")
