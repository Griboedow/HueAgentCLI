# Holiday melodies

Manual, foreground playback on seven exact distinct lights: four foreground, then three companion voices. Paired Hue CLI required. No scheduled launch. Replace A–G with exact names/IDs; dry-run is default.

```powershell
python holiday_melody.py --light A --light B --light C --light D --light E --light F --light G
```

Append `--apply` for the ambient loop (20 minutes default, `--minutes 8`, maximum 60) or `--preset welcome --apply` for the one-shot 20-second welcome. `--allow-off` explicitly includes initially off lamps; otherwise they are skipped. Dry-run returns timing and levels (null=skipped). [Score details](MOTION_DESIGN.md).

## Live controls

```powershell
python holiday_melody.py --status
python holiday_melody.py --adjust --brightness 18
python holiday_melody.py --adjust --tempo 1.15 --smoothness 0.8
python holiday_melody.py --adjust --fade-ms 1014
python holiday_melody.py --adjust --reset
```

Default ceiling 15%, preserving lower initial lit levels; explicit manual brightness 1–30% can override that initial limit. Tempo multiplier 0.5–1.5, smoothness fraction 0.55–0.90, or absolute fade 400–2500 ms (beat stretches if needed). Smoothness replaces the absolute fade. The same tuning flags may accompany `--apply` to start with them; reset returns defaults. No change to printer cap. Each atomic request belongs to one active session; next settled beat applies it. Status distinguishes requested/applied, legacy processes need one restart, and settings never leak into a later session.

## Stop, recovery and priority

Ctrl-C or `python holiday_melody.py --stop` requests a graceful stop; an unused marker cancels the next launch once. Allow the last fade to settle and original states to restore (possibly brighter). After a crash, repeat the seven selectors with `--recover` instead of `--apply`; never delete the private restore journal to force a new run.

Baseline and expected state are persisted before writes. A verified persistent TLS connection reduces latency; ambiguous PUT outcomes are not replayed. Bounded exact-fingerprint rechecks/two matching settled reads avoid treating a transient as a manual change. Actual external changes win and affected lamps permanently drop out. Hidden off-level restoration is explicitly unverified when unavailable. No atomic compare-and-set; identical racing commands cannot be distinguished. Status includes compact reason counts, not identifiers.

Shared lock and the same per-user config coordinate [printer cue](PRINT_SIGNAL.md) and [bell](ISLAND_BELL.md). A fresh daytime completion may interrupt either melody at a settled beat, retain the original journal, and resume the next beat only if time remains. Verified before/after receipts are adopted only if exact current readback agrees. Pending restoration blocks competing writes; stale/quiet/failed handoffs suppress without replay. Older running watchers must be reloaded once to honor the current lock.

Offline tests: `python -m unittest -v tests.test_holiday_melody`.
