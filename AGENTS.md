# Agent use

Use this repository as a local lighting tool, not a sensor or surveillance service.

- Read `status`, `list rooms`, `list lights`, or `list scenes` to resolve exact targets.
- Use `set --light NAME ...` or `set --room NAME ...` without `--apply` to produce the dry-run plan. Ambiguity must be resolved by asking or selecting a known exact resource ID.
- Add `--apply` only when the user explicitly authorized that particular target and state, then inspect acknowledgement and observed readback.
- Do not infer consent to change unrelated lights or rooms. Do not retry failed writes repeatedly, flash lights, run rapid color loops, change security, or activate extra scenes.
- Never inspect, copy, transmit or log an actual application key or local credential file. Pair only when the user confirms the physical Bridge button.
- `list motion-areas` exposes configuration/capabilities only. Use solely for Hue lighting automation; do not collect presence or motion data, history, security data or event streams.
- `python -m unittest -v` is read-only and uses mocks; avoid a live `--apply` test unless authorized.
