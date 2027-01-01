# Optional print-completion signal

Windows-only watcher for a paired Hue Bridge and compatible Bambu LAN MQTT status channel (tested read-only on P2S). It subscribes to the printer's exact report topic over verified TLS, never sends MQTT PUBLISH/control commands, and needs no running Bambu Studio.

## Setup and stop

Use the manufacturer's installed printer CA bundle (typically in Bambu Studio). Replace example address, serial and four explicit light selectors:

```powershell
python print_signal.py --configure --printer-host 192.168.1.55 --printer-serial EXAMPLE01234567 --printer-ca "C:/Program Files/Bambu Studio/resources/cert/printer.cer" --light "Island A" --light "Island B" --light "Island C" --light "Island D"
python print_signal.py --check-config   # real read-only status + lamp capabilities
python print_signal.py                  # observe-only (default)
python print_signal.py --apply          # owner-approved signal only
```

Setup prompts for the authorized LAN access code (hidden). It verifies the manufacturer TLS chain and exact configured printer serial CN before authentication, then stores the key with current-user DPAPI outside Git. Never publish credentials, local IPs, serials, resource IDs, filenames or raw reports.

Optional Windows startup: use current-user Task Scheduler (logon trigger, limited privileges, ignore multiple instances) or a `shell:startup` shortcut to `pythonw.exe` with full path to root `print_signal.py`, `--apply`, and the repository working directory. No elevation or secrets in arguments. Start hidden manually only after owner approval:

```powershell
$pythonw = "C:/path/to/your/pythonw.exe"
$repo = "C:/path/to/HueAgentCLI"
$private = Join-Path $env:LOCALAPPDATA "HueAgentCLI"
$stop = Join-Path $private "print-signal-stop"
if (Test-Path -LiteralPath $stop) { Remove-Item -LiteralPath $stop }
Start-Process -FilePath $pythonw -ArgumentList ('"' + (Join-Path $repo 'print_signal.py') + '" --apply') -WorkingDirectory $repo -WindowStyle Hidden
```

Stop gracefully: create `%LOCALAPPDATA%/HueAgentCLI/print-signal-stop` (or `print-signal-stop-observe` for observe mode), wait for `state: stopped` in the matching status JSON, then disable startup if desired. The marker prevents restart until removed. Restart after a crash only with the same configuration to attempt guarded restoration, never replay a completion. A per-mode process lock prevents duplicate watchers; network errors retry with bounded backoff.

## Trigger and lighting rules

- A fresh RUNNING/PREPARE/PAUSE report with real job identity must precede matching successful FINISH (same live connection). Retained/stale packets, ambiguous ID, failed/cancelled or nonzero final error, duplicate jobs and restart replays are suppressed. History persists only 64 hashed completions.
- Europe/Prague 09:00 inclusive to 23:00 exclusive; no new cue in the final 30 seconds. On Windows without IANA zone data, the validated Prague timezone setting is required. No morning queue; restoration alone may finish outside quiet hours.
- Four selected lamps only. A 350 ms fading accent travels in a four-note bell cadence with a 3% or lower colored trail. Cue cap 15% (never above a dimmer existing lit level). Five to eight filament colors reuse the same four lamps in a second pass. No pre-lighting unused lamps, no strobe. Prefer same-job AMS mapping/tray colors, else active-tray colors during printed layers, otherwise green/warm white. Non-neutral hues are enhanced with 5% white; neutral colors stay neutral. Assignments/observations are not extrusion coordinates.
- Off lamps with hidden brightness are skipped by default. Explicit owner-approved `--allow-off-cue` at `--configure` (or private `allow_off_cue: true`) permits a temporary cue. Restore off/color; a recent actual on-to-off pair can supply a remembered level, but unobservable hidden brightness remains unverified. Only latest on-level is kept, no occupancy/history tracking.
- Snapshot power, dimming and active color mode before writes. Conditional journal recovery and bounded settled reads distinguish plausible quantization/transition from real changes; unstable state remains pending and external/manual changes win. Hue has no atomic compare-and-set. Active effects/scenes are not overwritten. Shared lock arbitrates other lighting effects; fresh daytime completion can request priority, without queuing a replay if busy. See [holiday recovery](HOLIDAY_MELODY.md).

Before the first write, a transport interruption during the four initial light reads permits one extra GET in total, after 200 ms and a fresh time check. The watcher never retries a PUT or replays FINISH. A `signal_error` history record can include a fixed `error_code` for interrupted reads (`preflight_transport`), other initial read failures (`preflight_read`), incompatible light state (`preflight_state`) or other failures (`signal_other`). No raw exceptions are stored.

Private `print-signal-status.json`, `print-signal-history.json` and `print-signal-restore.json` stay in `%LOCALAPPDATA%/HueAgentCLI` (normally empty restore journal). Observe mode has separate `print-signal-observe-*` status/history. No continuous raw printer/sensor logs. This is convenience lighting, not a safety alert or printer-control tool. `python -m unittest -v` tests MQTT parsing, dedup, quiet hours, cap and recovery offline.

References: [Bambu network ports](https://wiki.bambulab.com/en/general/printer-network-ports), [Studio source](https://github.com/bambulab/BambuStudio), [Hue HTTPS](https://developers.meethue.com/develop/application-design-guidance/using-https/). MQTT subset: session, exact-topic subscription, acknowledgments, keepalive, disconnect only.
