"""Draw comparable GitHub receipts, always scoped to the displayed PR head."""

import time

from kpi_collector import OWNER, PROJECTS, PURPOSES, publish
from live_actions import UNKNOWN_PULLS, pr_summaries
from panel import BG, BLUE, BODY, DIM, GOLD, GREEN, INK, LILAC, MUTED, RED, SURFACE, TONES, TRACK, Panel

COLORS = (BLUE, LILAC, GREEN, GOLD, "ff9b78", "8f9eb4")
OUTCOMES = {
    "passed": GREEN,
    "failed": RED,
    "errored": "ff9b78",
    "skipped": GOLD,
    "expected_failure": LILAC,
    "unexpected_success": BLUE,
}
W = 1896


def secs(value):
    return "—" if value is None else f"{value:g} s"


def select_attempt(project):
    pr = project.get("pr", {})
    if not pr.get("head") or not pr.get("run") or not pr.get("attempt") or pr.get("ci") != "completed":
        return None
    matches = []
    for row in project.get("attempts", []):
        if str(row["run_id"]) != str(pr["run"]) or int(row["attempt"]) != int(pr["attempt"]):
            continue
        if (row["cohort"][2] == "pull_request") != bool(pr.get("measurement")):
            continue
        if row["cohort"][2] == "push":
            same = row["checked_out_sha"] == pr["head"]
        else:
            # Older compact PR receipts store the head only in the changes.
            same = any(n == pr["number"] and c["pr_head"] == pr["head"] for n, c in row["changes"])
            if not same and not row["changes"]:
                same = row.get("pr_head") == pr["head"]
        if same and (not pr.get("result") or pr["result"] == row["status"]):
            matches.append(row)
    return max(
        matches, key=lambda r: (r["cohort"][2] == "push", int(r["run_id"]), int(r["attempt"])), default=None
    )


def changes(p, y, project):
    x, width = 246, 291
    pr = project.get("pr", {})
    history = sorted(project.get("changes", []), key=lambda r: r["observed_at"])
    current = next(
        (
            c
            for c in reversed(history)
            if c["pr_head"] == pr.get("head")
            and c["pr"] == pr.get("number")
            and (not c.get("base_tip") or c["base_tip"] == pr.get("base"))
        ),
        None,
    )
    if not current:
        p.text(x, y + 26, "Awaiting line counts", 16, MUTED, True)
        return
    totals = current["totals"]
    sums = {key: sum(t[key] for t in totals.values()) for key in ("added", "removed", "files", "unavailable")}
    p.text(x, y + 25, f"+{sums['added']:,}", 20, GREEN, True, 137)
    p.text(x + 144, y + 25, f"−{sums['removed']:,}", 20, RED, True, 144)
    file_label = "file" if sums["files"] == 1 else "files"
    p.text(
        x,
        y + 45,
        f"{sums['files']} {file_label}   ·   {sums['added'] - sums['removed']:+,} net   ·   {sums['unavailable']} uncountable",
        13,
        BODY,
        False,
        width,
    )
    p.bar(
        x, y + 55, width, [(totals[k]["added"] + totals[k]["removed"], c) for k, c in zip(PURPOSES, COLORS)]
    )
    labels = ("Prod", "Tool", "Test", "Docs", "Review", "Excl")
    for offset, label, key, color in zip((0, 46, 90, 134, 183, 247), labels, PURPOSES, COLORS):
        p.text(
            x + offset,
            y + 76,
            f"{label} {totals[key]['files']}",
            11.5,
            color,
            True,
            61 if label == "Review" else 44,
        )
    net = [sum(t["added"] - t["removed"] for t in r["totals"].values()) for r in history[-18:]]
    p.graph(x, y + 84, width, net, LILAC)


def timing(p, y, row, peer, pr, months):
    x, width = 568, 316
    status = pr.get("result") or pr.get("ci")
    if not row:
        draft = pr.get("draft") is True and pr.get("state") == "open"
        label = (
            status.replace("_", " ").capitalize() if status else "No matching run" if draft else "Awaiting CI"
        )
        tone = GREEN if status == "success" else RED if status in {"failure", "timed_out"} else GOLD
        p.text(x, y + 25, label, 19, tone, True, width)
        if pr.get("attempt"):
            active = pr.get("active_jobs")
            caption = (
                "No matching timing receipt"
                if pr.get("ci") == "completed"
                else "Job count unverified"
                if active is None
                else f"{active} active jobs"
            )
            p.text(x, y + 46, f"Attempt {pr['attempt']}   ·   {caption}", 13, BODY, False, width)
        return
    p.text(x, y + 25, secs(row["elapsed_seconds"]), 20, INK, True, 106)
    status = row["status"]
    tone = GREEN if status == "success" else RED if status in {"failure", "timed_out"} else GOLD
    scope = "KPI PR" if row["cohort"][2] == "pull_request" else "CI"
    p.text(
        x + width,
        y + 24,
        f"{scope}  ·  {status}  ·  attempt {row['attempt']}",
        12.5,
        tone,
        True,
        209,
        "right",
    )
    jobs = row["jobs"]
    waits = [j["wait_seconds"] for j in jobs if j["wait_seconds"] is not None]
    runners = [j["runner_seconds"] for j in jobs if j["runner_seconds"] is not None]
    p.text(
        x,
        y + 44,
        f"Span {secs(row['job_span_seconds'])}   ·   Queue {secs(max(waits, default=None))}   ·   Runner {secs(max(runners, default=None))}",
        12.5,
        BODY,
        False,
        width,
    )
    maximum = max([r[k] or 0 for r in peer for k in ("elapsed_seconds", "job_span_seconds")], default=1)
    p.graph(x, y + 50, 153, [r["elapsed_seconds"] for r in peer], BLUE, (0, maximum))
    p.graph(x, y + 50, 153, [r["job_span_seconds"] for r in peer], GREEN, (0, maximum))
    phase_colors = {"hosted_setup": LILAC, "checkout": BLUE, "dependency_setup": GOLD, "tests": GREEN}
    phases = [
        (step["seconds"], phase_colors.get(step["phase"], DIM))
        for job in jobs
        for step in job["steps"]
        if step["seconds"] is not None
    ]
    if phases:
        p.bar(x + 166, y + 51, 150, phases)
        p.text(x + 166, y + 69, "Setup / deps / tests", 11.5, MUTED)
    cohort = row["cohort"]
    month_cohort = [cohort[0], cohort[1], cohort[2], cohort[4], cohort[3]]
    groups = [
        (month, g)
        for month, m in sorted(months.items())
        for g in m["groups"]
        if g["metric"] == "elapsed_seconds"
        and g["outcome"] == row["status"]
        and g["cohort"] == month_cohort
        and g["n"]
    ]
    if groups:
        month, g = groups[-1]
        caption = f"{month}  ·  p50 {g['p50']:g} / p90 {g['p90']:g} / p95 {g['p95']:g}s  ·  n={g['n']}, missing={g['missing']}"
    else:
        caption = f"{len(peer)} comparable attempts   ·   {cohort[3]} cache"
    p.text(x, y + 86, caption, 12, MUTED, False, width)
    start = row["started_at"][:16].replace("T", " ")
    to_jobs = secs(row["submission_to_last_job_seconds"])
    to_end = secs(row["submission_to_terminal_seconds"])
    p.text(x, y + 102, f"Start {start}Z", 11.5, MUTED, False, 137)
    p.text(x + width, y + 102, f"Submit → jobs {to_jobs} / end {to_end}", 11.5, MUTED, False, 172, "right")


def tests(p, y, row, peer, project):
    x, width = 915, 320
    current = row and row["tests"]
    if not current:
        p.text(x, y + 26, "No native test receipt", 16, MUTED, True)
        p.text(
            x,
            y + 47,
            "PR measurement only"
            if row and row["cohort"][2] == "pull_request"
            else "Awaiting evidence for this attempt",
            13,
            BODY,
        )
        prior = next(
            (
                r
                for r in reversed(project.get("attempts", []))
                if r["cohort"][2] == "push"
                and r["tests"]
                and r["checked_out_sha"] != project.get("pr", {}).get("head")
            ),
            None,
        )
        if prior:
            sample = prior["tests"]
            result = (
                f"{sample['outcomes'].get('passed', 0):,} passed"
                if sample["outcomes"]
                else f"{sample['native']:,} native ran"
            )
            p.text(
                x,
                y + 81,
                f"Prior push   ·   {prior['checked_out_sha'][:7]}   ·   {prior['started_at'][:10]}",
                12,
                MUTED,
                False,
                width,
            )
            p.text(x, y + 100, f"{result}   ·   {prior['status']}", 13, BODY, False, width)
        return
    outcome = current["outcomes"]
    headline = f"{outcome.get('passed', 0):,} passed" if outcome else f"{current['native']:,} native ran"
    tone = RED if outcome.get("failed") or outcome.get("errored") else GREEN
    p.text(x, y + 25, headline, 19, tone, True, 156)
    if current["native"]:
        p.text(
            x + width,
            y + 24,
            f"{current['native']} native / {current['skipped']} skipped",
            12,
            MUTED,
            False,
            163,
            "right",
        )
    p.text(
        x,
        y + 45,
        "  /  ".join(
            f"{outcome.get(k, 0)} {label}"
            for k, label in (
                ("failed", "fail"),
                ("errored", "error"),
                ("skipped", "skip"),
                ("expected_failure", "xfail"),
                ("unexpected_success", "xpass"),
            )
        ),
        12.5,
        BODY,
        False,
        width,
    )
    p.bar(x, y + 55, width, [(outcome.get(k, 0), color) for k, color in OUTCOMES.items()])
    p.text(
        x,
        y + 76,
        f"{current['discovered']} found  ·  {current['started']} started  ·  {current['changed']} changed  ·  {current['reused']} reused",
        12,
        MUTED,
        False,
        width,
    )
    upper = max((sum(r["tests"]["outcomes"].values()) for r in peer if r["tests"]), default=1)
    for key, color in OUTCOMES.items():
        stats = [
            r["tests"]["outcomes"].get(key, 0) if r["tests"] and r["tests"]["outcomes"] else None
            for r in peer
        ]
        if any(stats):
            p.graph(x, y + 84, width, stats, color, (0, upper))


def coverage(p, y, row, peer):
    x, width = 1266, 231
    current = row and row["coverage"]
    if not current or not current["eligible"]:
        p.text(x, y + 26, "No coverage receipt" if not current else "No eligible lines", 16, MUTED, True)
        p.text(x, y + 47, "For this attempt" if row else "Awaiting evidence", 13, BODY)
        return
    n, d = current["covered"], current["eligible"]
    p.text(x, y + 25, f"{n / d:.1%}", 20, INK, True)
    p.text(x + width, y + 24, f"{d - n:,} uncovered", 12, MUTED, False, 132, "right")
    p.text(x, y + 45, f"{n:,} / {d:,} eligible lines", 13, BODY)
    p.bar(x, y + 55, width, [(n, BLUE)], d)
    values = [
        c["covered"] / d
        if (c := r["coverage"]) and c["scope"] == current["scope"] and c["eligible"] == d
        else None
        for r in peer
    ]
    p.graph(x, y + 65, width, values, BLUE, (0, 1))
    p.text(x, y + 102, f"{current['scope'][0]} {current['scope'][1]}   ·   0–100%", 12, MUTED, False, width)


def latency(p, y, name, project):
    x, width = 1528, 349
    deposit = name == "runspindle"
    limit = 120 if deposit else 60
    p.text(x, y + 25, "Deposit recovery" if deposit else "A → B teach-back", 18, INK, True)
    rows = project.get("latency", [])
    issue = project.get("pr", {}).get("staffed_issue", "unverified")
    for i, (scope, color) in enumerate((("synthetic", BLUE), ("live", GREEN))):
        series = [r for r in rows if r["scope"] == scope]
        label = (
            "Fixture   ·   no timing receipt"
            if i == 0
            else "Integrated product   ·   awaiting evidence"
            if deposit
            else f"Staffed call   ·   #94 {issue}"
        )
        if series:
            last = series[-1]
            value = secs(last["seconds"]) if last["seconds"] is not None else last["verdict"]
            label = f"{scope.capitalize()}   {value}   ·   n={sum(r['seconds'] is not None for r in series)}"
            p.graph(x + 208, y + 32 + i * 25, 141, [r["seconds"] for r in series], color, (0, limit), False)
        p.text(x, y + 49 + i * 25, label, 13, color if series else BODY, False, 203 if series else width)
    p.text(x, y + 100, f"Fixture deadline   {limit} s", 12, MUTED)


def open_prs(p, y, overview):
    p.rect(17, y + 61, 197, 1, TRACK)
    if overview.ready == "?":
        p.text(17, y + 44, "Open PRs unverified", 12.5, GOLD)
        return
    total = overview.ready + overview.drafts
    if not total:
        p.text(17, y + 44, "No open PRs", 13, MUTED)
        return
    drafts = f"{overview.drafts} draft{'s' if overview.drafts != 1 else ''}"
    p.text(17, y + 39, f"{total} open", 12.5, BODY, True, 60)
    p.text(85, y + 39, f"{overview.ready} ready", 12.5, BLUE, True, 62)
    p.text(214, y + 39, drafts, 12.5, LILAC, True, 66, "right")
    p.text(17, y + 55, "PR checks", 12, MUTED)
    p.text(214, y + 55, overview.checks, 12, TONES[overview.tone], True, 137, "right")


def render(model, snapshot=None):
    # The standalone SVG has no desktop inventory. Never mix owners.
    pulls = {}
    if snapshot and snapshot.get("owner") == OWNER:
        pulls = pr_summaries(snapshot, time.time())[0]
    p = Panel()
    p.rect(0, 0, W, 270, BG, 13)
    p.rect(0, 0, W, 40, SURFACE, 13)
    p.rect(0, 24, W, 16, SURFACE)
    for i, h in enumerate((7, 17, 12)):
        p.rect(18 + i * 6, 29 - h, 4, h, GREEN, 1)
    p.text(46, 27, "Engineering KPIs", 18, INK, True)
    for x, label in (
        (246, "LATEST PR CHANGES"),
        (568, "CI TIMING"),
        (915, "NATIVE TESTS"),
        (1266, "LINE COVERAGE"),
        (1528, "WITNESSED LATENCY"),
    ):
        p.text(x, 25, label, 11.5, MUTED, True)
        p.rect(x - 16, 10, 1, 250, TRACK)
    p.text(1877, 25, "GitHub   /   Every 5 min", 12, GREEN, True, 173, "right")
    p.rect(16, 154, W - 32, 1, TRACK)
    for y, name in zip((40, 155), PROJECTS):
        project = model.get(name, {})
        pr = project.get("pr", {})
        attempts = project.get("attempts", [])
        row = select_attempt(project)
        overview = pulls.get(name)
        if overview and pr:
            # A promotion or push can land between the two collectors' reads.
            current = snapshot.get("pr_checks", {}).get(f"{name}#{pr['number']}")
            if (pr["state"] == "open") != bool(current) or (
                current and (current.get("head") != pr["head"] or current.get("draft") != pr.get("draft"))
            ):
                overview = UNKNOWN_PULLS
        checked = project.get("checked") or 0
        p.text(17, y + 21, "Runspindle" if name == "runspindle" else "Camera Lab", 18, INK, True)
        p.text(
            214,
            y + 20,
            "Syncing history" if project.get("backfilling") else f"{len(attempts)} saved",
            11.5,
            MUTED,
            False,
            81,
            "right",
        )
        if overview:
            open_prs(p, y, overview)
            if overview.ready != "?":
                checked = min(checked, snapshot["pr_inventory_checked"])
        run_y = y + (92 if overview else 67)
        if pr:
            state = pr["state"]
            if state == "open" and isinstance(pr.get("draft"), bool):
                state = "draft" if pr["draft"] else "ready"
            p.text(
                17,
                y + 76 if overview else y + 46,
                f"#{pr['number']}   ·   {pr['head'][:7]}   ·   {state}",
                13.5,
                BLUE if state == "ready" else LILAC,
                True,
                205,
            )
        if row:
            workflow = row["cohort"][0].rsplit("/", 1)[-1]
            jobs = len(row["jobs"])
            p.text(
                17,
                run_y,
                f"{workflow}  ·  {jobs} job{'s' if jobs != 1 else ''}  ·  {row['run_id']}",
                12,
                BODY,
                False,
                208,
            )
        elif pr.get("run"):
            p.text(17, run_y, f"Run {pr['run']}   ·   attempt {pr['attempt']}", 12, MUTED, False, 208)
        offline = project.get("offline")
        p.add(
            "age",
            GOLD if offline else MUTED,
            17,
            y + 107 if overview else y + 102,
            12,
            checked,
            "Offline" if offline else "Checked",
        )
        peer = [
            r
            for r in attempts
            if row
            and (r["cohort"], r["status"], int(r["attempt"]) == 1)
            == (row["cohort"], row["status"], int(row["attempt"]) == 1)
        ][-24:]
        changes(p, y, project)
        timing(p, y, row, peer, pr, project.get("months", {}))
        tests(p, y, row, peer, project)
        coverage(p, y, row, peer)
        latency(p, y, name, project)
    publish("panel.tsv", p.stream())
