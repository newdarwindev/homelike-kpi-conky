"""Render the repository panel from the shared Actions snapshot and local slot ledger."""

import sqlite3
import time
import unicodedata
from collections import Counter, defaultdict, namedtuple
from datetime import datetime

from panel import ALT, BG, BLUE, BODY, DIM, GOLD, GREEN, INK, LILAC, MUTED, SURFACE, TONES, TRACK, Panel
from conky_style import ICONS, STYLED, badge, literal, tint
from live_actions import age, merged, occupied, read_snapshot, step_label, terminal_slots, timing


REPOSITORY_COLUMNS = (40, 13, 4, 5, 24, 21, 6, 11, 8, 12, 60)
JOB_COLUMNS = (36, 22, 18, 3, 16, 36, 24)
Pulls = namedtuple("Pulls", "ready drafts numbers checks tone")


def pr_summaries(snapshot, now):
    """Join the five-minute PR inventory to the faster repository counts."""
    by_repo = defaultdict(list)
    fresh = (
        snapshot.get("pr_inventory_ok")
        and now - snapshot.get("pr_inventory_checked", 0) <= 660
        and snapshot.get("discovery_ok")
        and now - snapshot.get("discovered", 0) <= 165
        and now - snapshot.get("published", 0) <= 30
    )
    if fresh:
        for key, pr in snapshot.get("pr_checks", {}).items():
            name, number = key.rsplit("#", 1)
            by_repo[name].append((int(number), pr))

    result = {}
    for repo in snapshot.get("repos", []):
        name = repo["name"]
        count = repo["pullRequests"]["totalCount"]
        rows = by_repo[name]
        if len(rows) != count or any(
            not pr.get("ok") or now - pr.get("checked", 0) > 660 or not isinstance(pr.get("draft"), bool)
            for _, pr in rows
        ):
            result[name] = Pulls("?", "?", "", "?", "warning")
            continue
        drafts = sorted(n for n, pr in rows if pr["draft"])
        numbers = " ".join(f"#{n}" for n in drafts[-4:])
        if len(drafts) > 4:
            numbers += f" +{len(drafts) - 4}"
        states = Counter(pr.get("state") for _, pr in rows)
        failed = states["ERROR"] + states["FAILURE"]
        waiting = states["PENDING"] + states["EXPECTED"]
        missing = states[None]
        parts = [(failed, "failed"), (waiting, "pending"), (missing, "missing"), (states["SUCCESS"], "ok")]
        checks = " · ".join(f"{n} {label}" for n, label in parts if n)
        tone = "error" if failed else "warning" if waiting else "muted" if missing else "good"
        if missing and missing == count:
            checks = "No checks"
        if sum(n for n, _ in parts) != count:
            checks, tone = "?", "warning"
        result[name] = Pulls(count - len(drafts), len(drafts), numbers, checks, tone)
    if not fresh or any(p.ready == "?" for p in result.values()):
        return result, "?", "?"
    return result, sum(p.ready for p in result.values()), sum(p.drafts for p in result.values())


def character_width(char):
    if unicodedata.combining(char):
        return 0
    return 2 if unicodedata.east_asian_width(char) in ("W", "F") else 1


def fit(value, width):
    text = literal(" ".join(str(value).split()))
    used = sum(map(character_width, text))
    if used > width:
        used = 0
        for index, char in enumerate(text):
            next_width = used + character_width(char)
            if next_width >= width:
                text = text[:index] + "…"
                used += 1
                break
            used = next_width
    return text, used


def cell(value, width, tone=None, right=False):
    text, used = fit(value, width)
    padding = " " * (width - used)
    text = tint(text, tone) if tone else literal(text)
    return padding + text if right else text + padding


def repository_row(fields, tones):
    return "  ".join(
        cell(value, width, tone, right=index in (2, 3, 6))
        for index, (value, width, tone) in enumerate(zip(fields, REPOSITORY_COLUMNS, tones))
    ).rstrip()


# Align the first counter with the right-justified PRS heading.
WORKFLOW_COUNTER_OFFSET = (
    sum(REPOSITORY_COLUMNS[:2]) + 4 + REPOSITORY_COLUMNS[2] - len("PRS") - (4 + JOB_COLUMNS[0] + 2)
)


def job_row(fields, tones, margin="    ", *, columns=JOB_COLUMNS, counters=()):
    cells = [cell(value, width, tone) for value, width, tone in zip(fields, columns, tones)]
    if counters:
        status = cell(fields[1], WORKFLOW_COUNTER_OFFSET, tones[1])
        counter_text = " ".join(tint(label, tone) for label, tone in counters)
        cells[1] = (
            status + counter_text + " " * (columns[1] - WORKFLOW_COUNTER_OFFSET - counter_width(counters))
        )
    return (margin + "  ".join(cells)).rstrip()


def counter_width(counters):
    return len(" ".join(label for label, _ in counters))


def workflow_counters(snapshot, slots):
    counts = Counter(job["status"] for _, job in merged(snapshot, slots, include_inactive=True))
    running = counts["in_progress"]
    queued = counts["queued"]
    other = counts.total() - running - queued
    return ((f"▶{running}", "info"), (f"◷{queued}", "warning"), (f"○{other}", "muted"))


def commit_fields(ref):
    if ref is None:
        return "", "", "", "No default-branch commit"
    commit = ref["target"]
    stamp = datetime.fromisoformat(commit["committedDate"]).astimezone().strftime("%m-%d %H:%M")
    return ref["name"], commit["oid"][:8], stamp, commit["messageHeadline"]


def job_fields(job, config, now):
    duration, late, fresh, stale = timing(job, config, now)
    ref = f"PR #{job['pr']}" if job.get("pr") else job.get("head_branch")
    workflow = job.get("workflow_name")
    name = job.get("name") or str(job["id"])
    title = name.removeprefix((workflow or "") + " / ")
    if workflow:
        title = workflow + " / " + title
    running = job["status"] == "in_progress"
    runner = job.get("runner_name") if running else None
    if runner and runner.startswith("runspindle-fleet-"):
        runner = "fleet-" + runner[-8:]
    duration_tone = "warning" if late else ("info" if running else "muted")
    return (
        (
            title,
            duration,
            ref or "—",
            job["run_attempt"],
            runner or "—",
            step_label(job, now, 28) if running else "—",
            fresh,
        ),
        (
            "info" if running else "muted",
            duration_tone,
            "muted",
            "muted",
            "muted",
            None if running else "muted",
            "warning" if stale else "muted",
        ),
    )


def job_line(job, config, now, columns=JOB_COLUMNS):
    fields, tones = job_fields(job, config, now)
    margin = tint(ICONS[tones[1]], tones[1]) + "   " if STYLED else "    "
    return job_row(fields, tones, margin, columns=columns)


def repository_name(name, unknown, checked, now):
    if not unknown:
        return name
    suffix = " ? " + age(checked, now) + " ago" if checked else " ?"
    short, _ = fit(name, REPOSITORY_COLUMNS[0] - len(suffix))
    return short + suffix


def grouped(snapshot, slots, now):
    repos = snapshot.get("repos", [])
    jobs = merged(snapshot, slots)
    groups = defaultdict(list)
    for repo, job in jobs:
        groups[repo].append(job)
    for group in groups.values():
        group.sort(key=lambda job: (job["status"] != "in_progress", job["id"]))
    outside = sorted(groups.keys() - {repo["name"] for repo in repos})
    coverage = snapshot.get("coverage", {})
    unknown = {
        r["name"]
        for r in repos
        if not coverage.get(r["name"], {}).get("ok") or now - coverage[r["name"]].get("checked", 0) > 165
    }
    unknown.update(
        key.split("/")[0]
        for key, run in snapshot.get("runs", {}).items()
        if run.get("failed") or now - (run.get("checked") or run.get("discovered", 0)) > 45
    )
    unknown.update(repo for repo, job in jobs if now - (job.get("checked") or 0) > 45)
    return jobs, groups, outside, unknown


def display(snapshot=None, slots=None, now=None):
    snapshot = read_snapshot() if snapshot is None else snapshot
    now = time.time() if now is None else now
    config = snapshot.get("config", {})
    repos = snapshot.get("repos", [])
    if slots is None:
        try:
            slots = occupied() + terminal_slots(snapshot.get("runs", {}))
        except (OSError, sqlite3.Error):
            slots = snapshot.get("slots", [])
    jobs, groups, outside, unknown = grouped(snapshot, slots, now)
    pulls, ready, drafts = pr_summaries(snapshot, now)
    coverage = snapshot.get("coverage", {})
    checked = sum(r["name"] not in unknown for r in repos)
    incomplete = bool(
        unknown
        or ready == "?"
        or not snapshot.get("discovery_ok")
        or not snapshot.get("slots_ok")
        or now - snapshot.get("discovered", 0) > 165
    )
    summary = f"{snapshot.get('owner', 'GitHub')} · top {len(repos)} by latest push · {len(jobs)} active jobs · Actions {checked}/{len(repos)}"
    if not snapshot.get("discovery_ok") and snapshot.get("discovered"):
        summary += " · list checked " + age(snapshot["discovered"], now) + " ago"
    if STYLED:
        rows = len(repos) + len(outside) + len(jobs) + 4
        # Keep the normal table legible and tighten it when many jobs are active.
        size = 9 if rows <= 59 else 8 if rows <= 67 else 7
        print(f"${{font DejaVu Sans Mono:size={size}}}", end="")
    print(badge(summary + (" · ? unknown" if incomplete else ""), "warning" if incomplete else "good"))
    print(
        repository_row(
            (
                "REPOSITORY",
                "LAST PUSH",
                "PRS",
                "READY",
                "DRAFTS",
                "GITHUB CHECKS",
                "ISSUES",
                "BRANCH",
                "COMMIT",
                "COMMIT TIME",
                "SUBJECT",
            ),
            ("accent",) * len(REPOSITORY_COLUMNS),
        )
    )
    total_prs = sum(repo["pullRequests"]["totalCount"] for repo in repos)
    total_issues = sum(repo["issues"]["totalCount"] for repo in repos)
    print(
        repository_row(
            ("TOTAL", "", total_prs, ready, drafts, "", total_issues),
            ("accent", None, "warning", "info", "accent", None, "info"),
        )
    )
    counters = workflow_counters(snapshot, slots)
    columns = (
        JOB_COLUMNS[0],
        max(JOB_COLUMNS[1], WORKFLOW_COUNTER_OFFSET + counter_width(counters)),
        *JOB_COLUMNS[2:],
    )
    print(
        job_row(
            ("WORKFLOW / JOB", "STATUS / AGE", "BRANCH / PR", "ATT", "RUNNER", "CURRENT STEP", "LAST CHECK"),
            ("muted",) * len(columns),
            columns=columns,
            counters=counters,
        )
    )
    for repo in repos:
        name = repo["name"]
        label = repository_name(name, name in unknown, coverage.get(name, {}).get("checked"), now)
        pushed = repo.get("pushedAt")
        push_date = datetime.fromisoformat(pushed).astimezone().strftime("%m-%d %H:%M") if pushed else "—"
        prs = repo["pullRequests"]["totalCount"]
        pr = pulls[name]
        issues = repo["issues"]["totalCount"]
        print(
            repository_row(
                (
                    label,
                    push_date,
                    prs,
                    pr.ready,
                    f"{pr.drafts}  {pr.numbers}",
                    pr.checks,
                    issues,
                    *commit_fields(repo["defaultBranchRef"]),
                ),
                (
                    "warning" if name in unknown else "accent" if groups.get(name) else None,
                    "muted",
                    "warning" if prs else "muted",
                    "info" if pr.ready else "muted",
                    "accent" if pr.drafts else "muted",
                    pr.tone,
                    "info" if issues else "muted",
                    "muted",
                    "accent",
                    "muted",
                    None,
                ),
            )
        )
        for job in groups.get(name, ()):
            print(job_line(job, config, now, columns))

    for name in outside:
        label = repository_name(name, name in unknown, coverage.get(name, {}).get("checked"), now)
        print(repository_row((label, "Extra repo"), ("warning" if name in unknown else "accent", "muted")))
        for job in groups[name]:
            print(job_line(job, config, now, columns))
    if STYLED:
        print("${font}", end="")


def table_pages(repos, groups, outside, limit=40):
    """Repeat the parent on overflow, so even a long matrix keeps its context."""
    page = []
    for rank, repo in [*enumerate(repos, 1), *((0, {"name": n}) for n in outside)]:
        jobs = groups.get(repo["name"], [])
        if len(page) + 1 + bool(jobs) > limit:
            yield page
            page = []
        page.append((rank, repo, None))
        for job in jobs:
            if len(page) == limit:
                yield page
                page = [(rank, repo, None)]
            page.append((rank, repo, job))
    if page:
        yield page


def render(snapshot, now):
    p = Panel()
    p.add("stamp", now)
    repos = snapshot.get("repos", [])
    slots = snapshot.get("slots", [])
    jobs, groups, outside, unknown = grouped(snapshot, slots, now)
    pages = list(table_pages(repos, groups, outside)) or [[]]
    page = int(now // 12) % len(pages)
    rows = pages[page]
    counts = Counter(j["status"] for _, j in merged(snapshot, slots, include_inactive=True))
    discovered = snapshot.get("discovered")
    checked = sum(r["name"] not in unknown for r in repos)
    stale = (
        not discovered
        or not snapshot.get("discovery_ok")
        or now - discovered > 165
        or now - snapshot.get("published", 0) > 30
    )
    pulls, ready, drafts = pr_summaries(snapshot, now)
    incomplete = stale or unknown or not snapshot.get("slots_ok") or ready == "?"
    # A branching line marks the panel. All status counts have text labels.
    p.line(26, 26, 26, 49, BLUE, 2)
    p.line(26, 42, 43, 33, BLUE, 2)
    for x, y in [(26, 24), (26, 50), (43, 30)]:
        p.dot(x, y, 4.5, BLUE)
        p.dot(x, y, 2, BG)
    p.text(62, 33, "Repositories", 23, INK, True)
    p.text(
        63, 54, f"{snapshot.get('owner', 'GitHub')}   /   Top {len(repos)} by last push", 13, MUTED, width=258
    )
    totals = (
        ("OPEN PRs", sum(r["pullRequests"]["totalCount"] for r in repos), GOLD),
        ("READY", ready, BLUE),
        ("DRAFTS", drafts, LILAC),
        ("ISSUES", sum(r["issues"]["totalCount"] for r in repos), BLUE),
        ("ACTIVE JOBS", len(jobs), INK),
        ("RUNNING", counts["in_progress"], GREEN),
        ("QUEUED", counts["queued"], GOLD),
        ("OTHER", counts.total() - counts["in_progress"] - counts["queued"], MUTED),
        ("ACTIONS", f"{checked}/{len(repos)}", GOLD if incomplete else GREEN),
    )
    for i, (label, value, tone) in enumerate(totals):
        x = 342 + i * 91
        if i in (0, 4, 8):
            p.rect(x - 16, 16, 1, 38, TRACK)
        p.text(x, 28, label, 11, MUTED, True)
        p.text(x, 54, value, 22, tone if value else MUTED, True, 80)
    health = "Stale" if stale else "Partial" if incomplete else "Up to date"
    if len(pages) > 1:
        health += f"   ·   {page + 1}/{len(pages)}"
    p.text(1355, 30, health, 14, GOLD if incomplete else GREEN, True, 175, "right")
    stamp = "Awaiting GitHub"
    if discovered:
        pr_checked = snapshot.get("pr_inventory_checked")
        pr_age = age(pr_checked, now) if pr_checked and snapshot.get("pr_inventory_ok") else "?"
        stamp = f"Repos {age(discovered, now)}   ·   PRs {pr_age}"
    p.text(1355, 52, stamp, 13, MUTED, False, 175, "right")

    has_jobs = any(j for _, _, j in rows)
    y0 = 115 if has_jobs else 98
    p.rect(0, 68, 1376, y0 - 68, SURFACE)
    p.text(339, 87, "GITHUB CHECKS", 11.5, MUTED, True, 0, "right")
    for x, title in zip(
        (46, 349, 818, 899, 980, 1087),
        ("REPOSITORY", "LAST PUSH", "BRANCH", "COMMIT", "COMMITTED", "SUBJECT"),
    ):
        p.text(x, 87, title, 11.5, MUTED, True)
    for x, title in ((468, "PRs"), (520, "READY"), (582, "DRAFTS"), (778, "ISSUES")):
        p.text(x, 87, title, 11.5, MUTED, True, 0, "center")
    job_columns = (66, 349, 521, 692, 741, 899, 1187, 1365)
    if has_jobs:
        for x, title in zip(
            job_columns,
            ("WORKFLOW / JOB", "STATUS / AGE", "BRANCH / PR", "TRY", "RUNNER", "CURRENT STEP", "LAST CHECK"),
        ):
            p.text(x, 106, title, 11, BLUE, True)
    p.rect(16, y0, 1344, 1, TRACK)
    if not rows:
        p.text(
            688,
            369,
            "Repository inventory unavailable" if stale else "No repositories",
            20,
            BODY,
            True,
            0,
            "center",
        )
        p.text(
            688,
            395,
            "Waiting for a successful Actions snapshot" if stale else "No recent pushes",
            14,
            MUTED,
            False,
            0,
            "center",
        )
    height = min(22.2, (764 - y0) / max(1, len(rows)))
    size = min(14, height * 0.76)
    for index, (rank, repo, job) in enumerate(rows):
        name = repo["name"]
        top = round(y0 + index * height) + 1
        y = round(y0 + (index + 0.5) * height + size * 0.36)
        if index % 2 or job:
            p.rect(0, top, 1376, round(y0 + (index + 1) * height) - top + 1, "13293b" if job else ALT)
        if job:
            fields, tones = job_fields(job, snapshot.get("config", {}), now)
            p.line(46, y - 9, 46, y - 3, BLUE)
            p.line(46, y - 3, 55, y - 3, BLUE)
            for x, end, value, tone in zip(job_columns, job_columns[1:], fields, tones):
                p.text(x, y, value, min(size, 13), TONES.get(tone, BODY), tone == "info", end - x - 12)
            continue
        if rank:
            p.text(16, y, f"{rank:02d}", 11.5, DIM, font="mono")
        if name in unknown or name in groups:
            p.rect(5, top + 2, 3, height - 4, GOLD if name in unknown else GREEN, 1)
        checked_at = snapshot.get("coverage", {}).get(name, {}).get("checked")
        label = repository_name(name, name in unknown, checked_at, now)
        pr = pulls.get(name)
        name_width = 293 - min(137, len(pr.checks) * 7 + 8) if pr and pr.checks else 293
        p.text(
            46,
            y,
            label,
            size,
            GOLD if name in unknown else GREEN if name in groups else INK,
            True,
            name_width,
        )
        if not rank:
            p.text(349, y, "Extra repo", 12, MUTED)
            continue
        if pr.checks:
            p.text(339, y, pr.checks, 12, TONES[pr.tone], True, 129, "right")
            p.text(520, y, pr.ready, size - 0.5, BLUE if pr.ready else DIM, True, 43, "center")
            p.text(582, y, pr.drafts, size - 0.5, LILAC if pr.drafts else DIM, True, 43, "center")
            if pr.numbers:
                p.text(605, y, pr.numbers, 12, LILAC, False, 143)
        pushed = repo.get("pushedAt")
        push_date = datetime.fromisoformat(pushed).astimezone().strftime("%m-%d %H:%M") if pushed else "—"
        p.text(349, y, push_date, size - 1, BODY, False, 104, font="mono")
        for x, field, tone in [(478, "pullRequests", GOLD), (788, "issues", BLUE)]:
            count = repo[field]["totalCount"]
            if count:
                p.rect(x - 28, y - 13, 35, 16, "382f26" if field == "pullRequests" else "183047", 4)
            p.text(x - 10, y, count, size - 0.5, tone if count else DIM, bool(count), 42, "center")
        branch, sha, stamp, title = commit_fields(repo.get("defaultBranchRef"))
        p.text(818, y, branch, size - 0.5, MUTED, False, 73)
        p.text(899, y, sha, size - 1, LILAC, False, 73, font="mono")
        p.text(980, y, stamp, size - 1, MUTED, False, 99, font="mono")
        p.text(1087, y, title, size - 0.5, BODY, False, 271)
    return p


if __name__ == "__main__":
    display()
