# Homelike KPI Conky

Clean-room home dashboard collector and widget. It polls the trusted GitHub KPI
receipts for `newdarwindev/runspindle` and `newdarwindev/meeting-camera-lab`,
renders the existing Conky panel locally, and publishes a dependency-free SVG
to GitHub Pages.

## Live widget

[![Engineering KPI Conky widget](https://newdarwindev.github.io/homelike-kpi-conky/kpi.svg)](https://newdarwindev.github.io/homelike-kpi-conky/)

The image is refreshed by the scheduled GitHub Action. The workflow also runs
manually and on pushes to `main`.

## Local use

Install Conky and GitHub CLI, authenticate `gh`, then enable the two user
services in `.config/systemd/user/`. The collector refreshes the panel about
every five minutes; Conky redraws it every four seconds.

For a one-shot render suitable for CI:

```sh
XDG_STATE_HOME="$PWD/.state" GH_TOKEN="$GH_TOKEN" \
  python3 .config/conky/kpi_collector.py --once
python3 .config/conky/kpi_svg.py \
  --panel .state/conky-kpi/panel.tsv --output docs/kpi.svg
```

## Provenance

This repository is a clean-room migration of the KPI/widget source formerly
observed in a local home checkout. Only the collector, renderer, Conky launch
files, required GitHub polling helpers, and non-secret publication metadata are
included. Tokens, runtime state, logs, and unrelated home-directory data are
not copied.
