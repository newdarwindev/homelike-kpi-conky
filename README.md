# Homelike KPI Conky

Three click-through Conky panels share local observations on the X11 desktop.
The top left lists 30 repositories by last push, current jobs and their steps.
The right column shows New York and Tbilisi time, runners, Actions health,
workloads, processes, host vitals and storage. The bottom strip compares
engineering KPIs for `newdarwindev/runspindle` and `newdarwindev/meeting-camera-lab`.
The full local session uses translucent navy panels on every workspace.
The background lets the wallpaper show through while text and status markers
stay opaque. XRDP sessions keep the original right column only. Standalone
KPI windows and the published SVG keep their original styling.

**Ready** counts open PRs marked ready for review on GitHub. **Drafts**
shows the count and up to four recent PR numbers per repository. A `+N`
counts older drafts. The header totals cover the same 30 repositories.
**GitHub checks** shows the latest commit's check rollup for each open PR,
including drafts. A green check can come from a measurement alone. It says
nothing about local tests, component pins or scenario verification.

The five-minute PR inventory includes GitHub's draft flag on every page.
Rendering uses the local snapshot with no extra API requests. Repository
and PR ages are separate. A `?` marks stale or incomplete data, including
a PR count that changed between refreshes. **No checks** means GitHub
returned no check rollup. Drafts also have explicit labels in Actions
alerts and the latest PR strip.

In Engineering KPIs, the counts and check results above the divider cover
all open PRs for that project. The row age reflects the older of the PR
inventory and the KPI observation. Standalone exports without the desktop
inventory show only the latest PR. CI Timing includes the run start in UTC
and the intervals from submission to job completion and to the final result.

The strip follows the newest PR by creation time in each project. It matches
the head, workflow type, run ID, attempt and result against receipts from
successful, repository-owned report runs on the default branch. A PR
measurement, a prior push and full validation have distinct labels. Missing
tests, coverage or latency measurements stay visibly unavailable. The
existing fixture importer accepts a local receipt via
`kpi_collector.py --import-fixture RECEIPT.json`.

## Dashboard reference

[![Three-panel Conky dashboard with repository readiness, Actions health and engineering KPIs](tests/fixtures/dashboard/dashboard.png)](tests/fixtures/dashboard/dashboard.png)

This 1920 × 1080 test fixture shows the local theme with a transparent
background and the December 15, 2026 layout.
It freezes 53 open PRs across 30 repositories, with 31 ready, 22 drafts
and seven queued jobs. Runspindle has 18 ready and three drafts. All
three drafts have green GitHub checks, while a ready PR has a failure.
The KPI strip contrasts a PR timing measurement with a merged change
that has test and coverage results.

[Sample inputs](tests/dashboard_fixture.py) preserve those distinctions
using fictional commit subjects, identifiers, machine readings and private
project metrics. Only the offline fixture feeds this preview.

## Live widget

[![Engineering KPI Conky widget](https://newdarwindev.github.io/homelike-kpi-conky/kpi.svg)](https://newdarwindev.github.io/homelike-kpi-conky/)

The GitHub Action requests a refresh every five minutes and also runs
manually and on pushes to `main`. The exported SVG shows absolute UTC
observation times so missed schedules or caches cannot hide the age of a
snapshot.

## Desktop setup

Use Python 3.11 or later, Conky with Lua/Cairo and X11 support, PyGObject
with GTK 3, GLibUnix and Cairo bindings, `xdpyinfo`, `xdotool`, systemd user
services and an authenticated `gh`. The local service targets display `:0`
and the desktop entries use the installed home path `/home/standard`.

Enable X11 compositing for translucency. Install Lato (including Medium,
Bold and Heavy) and Fira Code for the local dashboard. Lato distinguishes
headings from small labels. Fira Code keeps clocks, timestamps and commit
IDs aligned. Other renderers still use Lato and Liberation Mono. The
non-Latin font fallbacks are shared.

The launcher selects the local theme for the three-panel session only.
After updating the window files, restart `conky-kpi-window.service` with
`systemctl --user restart conky-kpi-window.service`. Collectors can keep
running. When a local clock stream includes GPU and thermal graphs, CPU
and memory share the left half of the row to leave those readings visible.

The Actions collector reads the configured owner and runner repositories
from `/opt/runspindle-fleet/fleet/config.json`. Slot associations use the
read-only fleet database in `~/.local/state/runspindle-fleet/`. Host-specific
readings use the existing VM observer, Docker, kubectl, lsblk, findmnt and
the read-only LVM report. Missing observations are flagged. The standalone
KPI widget works without these services.

Back up the existing configuration, then install the matching
`.config/conky/`, `.config/systemd/user/conky-*.service` and
`.config/autostart/conky-*.desktop` files under the user's home. On a fresh
installation, start the services from the local graphical session.

```sh
systemctl --user daemon-reload
systemctl --user enable --now conky-actions.service conky-metrics.service conky-kpi-collector.service
systemctl --user enable --now conky-kpi-window.service
```

On a migration, re-enable the window unit to move its target from
`default.target` to `graphical-session.target`. Restart the affected units
after updating their Python modules. The clock autostart entry runs
`kpi-x11.py --autostart` for XFCE and XRDP. The other two entries are
disabled to prevent duplicates. The supervisor holds one lock per X display,
renews the layout on resize and makes the input regions empty. Conky 1.24.2
with the Xlib module uses a version-specific double-buffered Cairo surface
to avoid blank frames. It emits one deprecation warning per window. Other
versions use `conky_surface()`.

## Refresh and diagnostics

| Observation | Normal interval |
| --- | --- |
| Clocks, CPU and memory histories, top processes | 1 second |
| Local slot ledger | 2 seconds |
| Repository and runner panels | 5 seconds |
| Watched job attempts, VMs, Docker and Kubernetes | 15 seconds |
| Storage and thin pool | 60 seconds |
| Repository discovery and GitHub runner inventories | 2 minutes |
| Account-wide workflows, open PR checks and KPI collection | 5 minutes |
| KPI panel redraw | 4 seconds |

If the Actions collector starts before the desktop keyring unlocks, GitHub
can report zero GraphQL quota for an anonymous request. The collector retries
missing inventories every minute until each succeeds. When an authenticated
quota runs out, only the affected API (REST or GraphQL) pauses until reset.
Explicit retry delays and secondary limits apply to both APIs and survive
collector restarts.

Job rows wrap onto further pages with their parent repository, rotating
every 12 seconds. Runner details, health alerts and extra volumes rotate
every 10 seconds. Workload details rotate every 5 seconds. Unverified
observations, rate limits and stale data are shown explicitly. An Actions
heartbeat older than 30 seconds or a desktop stream older than 20 seconds
triggers a warning. KPI rows show their own age and turn stale at 12 minutes.

The Actions snapshot and the clock and repository drawing streams are
published atomically under `$XDG_RUNTIME_DIR`. KPI history and its drawing
stream live in `$XDG_STATE_HOME/conky-kpi` (normally
`~/.local/state/conky-kpi`). The renderers read these files locally.
Use `journalctl --user -u conky-actions -u conky-metrics -u conky-kpi-collector -u conky-kpi-window`
for diagnostics. The text views in `github-repos.py`, `github-runners.py`,
`actions_health.py`, `workload-status.py` and `disk-status.py` remain available.

## Checks and standalone rendering

Run both offline test suites from the repository root. With Xvfb, xauth,
xwininfo and the desktop dependencies installed, the display tests run
on private virtual servers. They check the local window alpha, opaque
status markers, click-through input and unchanged XRDP and standalone
backgrounds. With xrandr they also exercise a resize.

```sh
python3 -B -m unittest discover -s tests
python3 -B -m unittest discover -s .config/conky
```

The [golden test](tests/test_dashboard_golden.py) compares all three drawing
streams in [the fixture directory](tests/fixtures/dashboard) with fixed
time and data. It needs no desktop, GitHub access or collector services.
For a pixel comparison, the headless preview runs the actual Lua layout
and Cairo renderer. The reference used Conky 1.24.2, Cairo 1.18.4, Lato
2.015 and Fira Code 6.2. Pixel comparison also requires Pycairo.

```sh
python3 -B tests/test_dashboard_golden.py --check-image
```

After an intentional design change, run
`python3 -B tests/test_dashboard_golden.py --update` and review the PNG
and drawing stream diffs together. The command only writes test fixtures.
Keep private screenshots and live collector output out of this directory.

To collect and render the same KPI data once in a separate state directory,
use the authenticated GitHub CLI and run the following from the project root.

```sh
XDG_STATE_HOME="$PWD/.state" python3 -B .config/conky/kpi_collector.py --once
python3 -B .config/conky/kpi_svg.py \
  --panel .state/conky-kpi/panel.tsv --output .state/kpi.svg
```

## Provenance

This clean-room project contains dashboard collectors, drawing code, launch
files, tests and publication metadata. Keep runtime observations, credentials,
logs and private desktop captures outside source control.
