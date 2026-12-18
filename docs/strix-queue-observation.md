# Strix in-place queue observation

The Actions health panel consumes a local, read-only v1 snapshot at
`~/.local/state/runspindle-fleet/queue-snapshot-v1.json`. The existing GitHub
collector, dispatcher observation, per-slot detail and health rows still run
independently. The consumer does not run a command, admit work, restart a service,
rewrite queue input or fetch a remote URL. Exporter source belongs to
`newdarwindev/runspindle-platform`; the new field is unavailable until a valid
exporter readback exists.

- A fresh snapshot shows eligible jobs and active / configured slots separately.
  Compatible capacity is the highest compatible free-slot count for one eligible
  job, never the sum across jobs, and never all free capacity by inference.
- Dependency/hold counts explicit holds and exact dependency waits, once each.
  Teardown pending is a separate witness dimension; terminal-workload success
  without verified teardown remains pending. A failed workload with unknown
  teardown contributes uncertainty rather than a cleanup claim.
- Corrupt, unsupported, unavailable and stale snapshots withhold current counts.
  Mode allows owner/root-owned regular files, no group or world writes, 1 MiB
  limit, no symlink/device/FIFO; producer should publish atomically as mode 0600.
  A fresh envelope still can contain unclassified rows: those views are marked
  partial and show a known lower bound (`≥N`) or `?`, not false zero. Counts
  and slot totals must agree with the complete v1 contract before rendering.
  When exactly no eligible work exists, compatible capacity is not applicable.
- Strix has a deployed thermal/process overlay of `desktop_metrics.py`.
  Do not overwrite it with the canonical checkout: port the small import,
  independent sampler and two renderer rows into the currently deployed
  overlay, preserving its local functionality. Verify the exact overlay and
  its Python import path before separately approved activation.

Source-scope qualification:

    python3 -B -m unittest discover -s tests -p test_queue_observation.py -v
    python3 -B -m unittest discover -s tests -v
    python3 -B -m unittest discover -s .config/conky -v

A display observation is not a runner restart/reroute, a failed test's root
cause, or teardown evidence by itself.
