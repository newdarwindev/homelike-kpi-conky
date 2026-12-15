"""Public, offline reconstruction of the December 15, 2026 Conky dashboard.

Keep the PR mix and KPI contrasts. Use fictional names, subjects, identifiers,
history samples and machine readings. Never load live history or a home config.
"""

from datetime import datetime, timezone

NOW = 1797352480  # 2026-12-15 16:34:40 UTC
ROOT = "runspindle"
CAMERA = "meeting-camera-lab"

# In push order, with open issue counts and sample default-branch subjects.
REPOS = [
    ("relay-service", 4, "Keep the newest delivery on reconnect"),
    ("trace-viewer", 0, "Show queued spans in the timeline"),
    ("engine", 5, "Split the test matrix into smaller jobs"),
    ("platform", 5, "Refresh the Linux build image"),
    (CAMERA, 12, "Measure the first successful handoff"),
    (ROOT, 25, "Update component references and scenario checks"),
    ("control-room", 5, "Restore selected tab on startup"),
    ("data-pipeline", 7, "Make imports repeatable"),
    ("web-client", 9, "Keep navigation state across reloads"),
    ("demo-workspace", 0, "Add a walkthrough for new members"),
    ("runner-canary", 0, "Report queue age at startup"),
    ("registry", 0, "Sort releases by date"),
    ("portfolio", 0, "Adjust spacing on mobile"),
    ("actions-runner-pool", 0, "Document the concurrency limit"),
    ("release-explainer", 0, "Align captions with chapter breaks"),
    ("homelike-kpi-conky", 0, "Show ready and draft PRs separately"),
    ("host-agent", 3, "Group devices by volume"),
    ("demo-suite", 0, "Record the expected output for replay"),
    ("local-development-cloud-infrastructure", 6, "Add a local deployment example"),
    ("usage-meter", 0, "Separate retries from new requests"),
    ("editor-observability", 0, "Show sample age"),
    ("next-experiment", 2, "Compare the candidate with the baseline"),
    ("remote-desktop-fonts", 0, "Document font fallbacks"),
    ("test-bench", 0, "Keep the worker image reproducible"),
    ("capture-lab", 0, "Add a short recording preset"),
    ("audio-monitor", 0, "Display the input level"),
    ("design-review", 0, "Update the high contrast palette"),
    ("interface-lab", 0, "Make the sidebar resize with the window"),
    ("sample-data", 0, "Add a deterministic seed"),
    ("report-export", 6, "Keep timestamps in UTC"),
]


def iso(stamp):
    return datetime.fromtimestamp(stamp, timezone.utc).isoformat()


def actions():
    repos, checks, runs = [], {}, {}
    for i, (name, issues, subject) in enumerate(REPOS):
        pushed = iso(NOW - 600 - i * i * 960)
        commit = dict(oid=f"{0xABCD0000 + i:x}", committedDate=pushed, messageHeadline=subject)
        repos.append(
            dict(
                name=name,
                pushedAt=pushed,
                defaultBranchRef=dict(name="main", target=commit),
                issues=dict(totalCount=issues),
                pullRequests=dict(totalCount=0),
            )
        )

    def pulls(name, numbers, drafts=(), successes=()):
        for n in numbers:
            checks[f"{name}#{n}"] = dict(
                ok=True,
                checked=NOW - 180,
                draft=n in drafts,
                head=f"{n:07x}",
                state="SUCCESS" if n in successes else None,
                updated=iso(NOW - 300),
            )
        next(r for r in repos if r["name"] == name)["pullRequests"]["totalCount"] = len(numbers)

    pulls("relay-service", [11, 12])
    checks["relay-service#11"]["state"] = "PENDING"
    pulls("trace-viewer", [3], [3])
    pulls("engine", range(91, 96), [93, 94, 95])
    pulls("platform", range(106, 119), range(109, 119), [106, 107, 108])
    root_prs = [146, *range(172, 192)]
    pulls(ROOT, root_prs, [176, 179, 186], root_prs)
    checks[f"{ROOT}#172"].update(state="FAILURE", branch="validation")
    pulls("control-room", [31, 32])
    pulls("data-pipeline", [21, 22])
    pulls("web-client", [100, 101, 102], [102])
    pulls("host-agent", [52], [52])
    pulls("demo-suite", [16, 18], [16, 18])
    pulls("next-experiment", [78], [78], [78])
    for name, run, minutes, tasks in [
        ("relay-service", 101, 4, ["integration", "format"]),
        ("platform", 102, 38, ["mutation_1", "component", "mutation_4", "mutation_2", "quality"]),
    ]:
        jobs = [
            dict(
                id=run * 10 + i,
                name=task,
                workflow_name="validation",
                run_id=run,
                run_attempt=1,
                status="queued",
                created_at=NOW - minutes * 60,
                checked=NOW - 7,
                head_branch="main",
                pr=11 if run == 101 else None,
            )
            for i, task in enumerate(tasks)
        ]
        runs[f"{name}/{run}/1"] = dict(jobs=jobs, checked=NOW - 7)
    return dict(
        owner="newdarwindev",
        published=NOW,
        discovered=NOW - 7,
        discovery_ok=True,
        slots_ok=True,
        coverage={r["name"]: dict(ok=True, checked=NOW - 7) for r in repos},
        pr_inventory_ok=True,
        pr_inventory_checked=NOW - 180,
        pr_checks=checks,
        repos=repos,
        runs=runs,
    )


def project(name):
    """Keep the displayed receipt, graph density and prior-push comparison."""
    root = name == ROOT
    number, count, seconds = (191, 120, 13) if root else (108, 12, 36)
    head = f"{number:07x}"
    workflow, event = ("kpi-pr.yml", "pull_request") if root else ("ci.yml", "push")
    cohort = [workflow, None, event, "unknown", []]
    pr = dict(
        number=number,
        head=head,
        state="open" if root else "merged",
        draft=False,
        run=count,
        attempt=1,
        result="success",
        ci="completed",
        measurement=root,
    )
    steps = [("hosted_setup", 1), ("checkout", 2)]
    if not root:
        steps.extend([("dependency_setup", 7), ("tests", 15)])
    job = dict(
        wait_seconds=2 if root else 3,
        runner_seconds=9 if root else 31,
        steps=[dict(phase=phase, seconds=duration) for phase, duration in steps],
    )
    attempts = []
    for i in range(1, count + 1):
        elapsed = seconds if i == count else seconds + (i * 13 % 11) - 4
        passed = 224 + i
        tests = dict(
            outcomes={"passed": passed},
            started=passed,
            discovered=passed,
            native=0,
            skipped=0,
            changed=0,
            reused=0,
        )
        coverage = dict(scope=["coverage.py", "7.10", "sample"], covered=1180 + 3 * i, eligible=1760)
        attempts.append(
            dict(
                run_id=i,
                attempt=1,
                cohort=cohort,
                status="success",
                elapsed_seconds=elapsed,
                job_span_seconds=elapsed - 1,
                tests=None if root else tests,
                coverage=None if root else coverage,
            )
        )
    attempts[-1].update(
        checked_out_sha=head,
        changes=[(number, dict(pr_head=head))],
        jobs=[job],
        started_at="2026-12-08T15:04:29Z" if root else "2026-12-12T10:15:00Z",
        submission_to_last_job_seconds=seconds - 1,
        submission_to_terminal_seconds=seconds,
    )
    if root:
        attempts[0].update(
            cohort=["ci.yml", None, "push", "unknown", []],
            checked_out_sha="abc1234",
            started_at="2026-12-10T10:00:00Z",
            tests=dict(outcomes={"passed": 438}),
        )
    totals = {
        key: dict(added=0, removed=0, files=0, unavailable=0)
        for key in ("product", "tooling", "tests", "docs", "review", "excluded")
    }
    totals["docs"].update(added=7 if root else 12, removed=1, files=1)
    if root:
        totals["tests"].update(added=681, files=4)
        totals["excluded"].update(added=3025, files=1)
    changes = [
        dict(
            pr=number - 1,
            pr_head="aaa0001",
            totals={"docs": dict(added=42, removed=3)},
            observed_at=NOW - 3600,
        ),
        dict(pr=number, pr_head=head, totals=totals, observed_at=NOW - 90),
    ]
    group = dict(
        metric="elapsed_seconds",
        outcome="success",
        cohort=[workflow, None, event, [], "unknown"],
        n=158 if root else 12,
        missing=0,
        p50=15 if root else 36,
        p90=23 if root else 40,
        p95=24 if root else 42,
    )
    return dict(
        pr=pr, attempts=attempts, checked=NOW - 90, changes=changes, months={"2026-12": {"groups": [group]}}
    )


def clock():
    slots = [
        ["VM inactive · idle", "Last job · engine · validation / linux · success"],
        ["VM inactive · idle", "Last job · platform · validation / component · success"],
    ]
    alerts = [
        ("runspindle#172: PR checks failure · validation", "error"),
        ("platform: validation · failure · Dec 15 · 102", "error"),
        ("relay-service#12: PR checks missing", "warning"),
        ("engine#93 (draft): PR checks missing", "warning"),
        ("trace-viewer#3 (draft): PR checks missing", "warning"),
        ("demo-suite: preview has no runs", "warning"),
    ]
    cpu = [(3.52, "compiler"), (2.38, "test-worker"), (1.06, "browser")]
    memory = [
        (n * 1024**2, label) for n, label in [(2500, "editor"), (1560, "browser"), (620, "test-worker")]
    ]
    volumes = [
        ("/", "64G", 75, "good"),
        ("/data", "120G", 25, "good"),
        ("/builds", "16G", 84, "warning"),
        ("/cache", "240G", 52, "good"),
        ("/containers", "220G", 14, "good"),
        ("/cluster", "20G", 38, "good"),
        ("/shared", "9.5G", 42, "good"),
        ("Swap", "8G", 4, "good"),
    ]
    return dict(
        runners=("active", "standard", slots, "GitHub · 0 self-hosted runners · 11 repos checked", NOW - 7),
        health=(alerts, 60),
        workloads=([("preview-vm", 42, 512 * 1024**2, False)], ["preview"], "K8s 6/6 ready", ""),
        processes=(420, 3, cpu, memory),
        storage=(("Pool 54% used · metadata 3%", "good"), volumes),
    )
