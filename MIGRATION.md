# Clean-room migration record

- Destination: `newdarwindev/homelike-kpi-conky`
- Source scope: the KPI collector, renderer, Conky configuration/launcher,
  GitHub polling helpers, and publication workflow observed in the local home
  checkout.
- Access date: 2026-12-04
- Excluded: credentials, tokens, runtime state, logs, caches, and unrelated
  home-directory files.
- Review date: 2027-01-04
- Rollback: the original local checkout remains untouched and is blacklisted;
  no deletion or overwrite is authorized by this record.
