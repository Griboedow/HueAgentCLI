# Optional print-completion signal

This independent watcher connects to a Bambu printer from the same LAN using
the already-authorized LAN access code, subscribes to its exact status report
topic over TLS, and sends a small wave through **only four explicitly selected
Hue lights** when it observes a real successful new print completion. It
does not send any MQTT PUBLISH packet or printer control/print command.

## Setup

This optional component currently supports Windows, a paired Hue Agent CLI,
a compatible Bambu printer's local authenticated MQTT report channel, and
its manufacturer's trusted printer certificate bundle, shipped with Bambu
Studio (typically `C:/Program Files/Bambu Studio/resources/cert/printer.cer`).
It was checked read-only on a P2S. It does not depend on Bambu Studio running.

After pairing Hue Agent CLI:

```powershell
# Examples only. Substitute your own private LAN IP, printer serial and four exact lamp names/IDs.
python print_signal.py --configure --printer-host 192.168.1.55 --printer-serial EXAMPLE01234567 --printer-ca "C:/Program Files/Bambu Studio/resources/cert/printer.cer" --light "Island A" --light "Island B" --light "Island C" --light "Island D"
python print_signal.py --check-config
```

Setup asks for your already-authorized LAN access code through a hidden
prompt. A valid manufacturer TLS chain and exact configured printer serial
certificate CN are required before sending credentials. It verifies a real
status report and stores the access code encrypted with Windows current-user
DPAPI in a private per-user file outside the repository. No code, serial,
addresses, lamp IDs, raw print reports or file names should be put in Git.

The default mode is observe-only. Run it in the foreground to verify it
watches real activity and does not change any light:

```powershell
python print_signal.py
```

Only once the owner has approved the four exact lamps and the signal, use

```powershell
python print_signal.py --apply
```

### Optional background startup (Windows)

This is opt-in. The watcher runs in the current user's session, with no
administrator rights needed. No credentials in process arguments. To start
a hidden instance now using PowerShell (replace the Python path if needed):

```powershell
$pythonw = "C:/path/to/your/pythonw.exe"
$repo = "C:/path/to/HueAgentCLI"
$private = Join-Path $env:LOCALAPPDATA "HueAgentCLI"
$stop = Join-Path $private "print-signal-stop"
if (Test-Path -LiteralPath $stop) { Remove-Item -LiteralPath $stop }
Start-Process -FilePath $pythonw -ArgumentList ('"' + (Join-Path $repo 'print_signal.py') + '" --apply') -WorkingDirectory $repo -WindowStyle Hidden
```

For automatic start after Windows sign-in, create a shortcut in
`shell:startup` (current Windows user) targeting `pythonw.exe`, with the full
path to `print_signal.py` and `--apply` as arguments, and this repository as
the working directory. Alternatively use Task Scheduler, current user,
logon trigger, limited privileges, ignore multiple instances, and no
unnecessary elevated permissions. Only start the actual mode after owner
approval. A per-mode process lock prevents duplicate simultaneous watchers.

Keep the computer running and connected to the LAN. Changing IP addresses
may require updating local configuration. Stop gracefully rather than
terminating during the wave:

```powershell
$private = Join-Path $env:LOCALAPPDATA "HueAgentCLI"
New-Item -ItemType File -Path (Join-Path $private 'print-signal-stop') -Force | Out-Null
```

The marker suppresses future starts until you intentionally remove it. The
running watcher finishes conditional restoration, closes its MQTT connection,
and records `state: stopped` in `print-signal-status.json`. Remove or disable
the Startup shortcut/scheduled task to make deactivation permanent. If the
process was interrupted unexpectedly, start the watcher again with the same
config to attempt guarded restoration; it will not replay a completion.
For observe-only mode, use a separate `print-signal-stop-observe` marker.

Read private per-user `print-signal-status.json` for current state and
`print-signal-history.json` for the latest bounded completion summaries.
Nothing is appended indefinitely. Observation mode has its own similarly named
status/history files. The write-ahead restore journal is private and normally
empty after a signal. Do not copy these files into Git.

## Signal behavior

- No initial `FINISH` or retained packet produces a signal. It requires a newly
  observed RUNNING/PREPARE/PAUSE report with a real job identity, then a fresh
  matching FINISH report, no known terminal failure/cancel or nonzero final
  print error. Missing or ambiguous job IDs fail closed. Duplicate completions
  are suppressed with a bounded persistent history of hashed job IDs; there
  is no replay on restart or delayed morning queue.
- Strict local Europe/Prague time: 09:00 inclusive to 23:00 exclusive.
  The watcher suppresses starts in the last 30 seconds before 23:00,
  and checks that the actual completion is fresh. On Windows without an
  IANA timezone database, it validates the Prague Windows timezone setting;
  if it cannot verify Prague time, it suppresses the signal.
- One gentle sequential wave through the configured four lights. Each filament
  color becomes a traveling accent (at most 15%) while the previous note
  fades to a colored trail (about 3% or lower). An original four-note bell-like
  cadence holds the first accent longer, then three shorter responses; a second
  pass repeats that cadence for extra mapped colors. 350 ms fades, no strobe or
  pre-lighting unused lamps; never above the existing on lamp's level. If a lamp's minimum level
  prevents this, the operation fails safely. If a switched-off lamp reports
  0 brightness, its hidden retained level may be unobservable; strict default
  suppresses the signal rather than invent a restoration value. If and only if
  the owner explicitly agrees, add `--allow-off-cue` during `--configure`
  (or set `allow_off_cue: true` explicitly in the private configuration).
  This permits a gentle 15% temporary cue from off. It restores the actual
  previous color mode and off state, optionally using the last observed actual
  on-level from a recent on→off pair of local state reads. Hidden-level restoration
  remains unverified and is explicitly labeled as such. Only the latest level
  is kept in memory per target, no status timeline or occupancy inference.
  Prefer the task-level AMS slot mapping and corresponding tray colors, captured during the same print. If unavailable, use observed active-tray colors during printed layers. Enhance saturation for non-neutral filament hues and mix in only 5% white; neutral colors remain neutral. One to four colors repeat across four lights; five to eight use a second pass through the same four lights. The palette indicates assigned/observed filaments, not exact extrusion coordinates. Otherwise use gentle green and warm white.
- Bounded settled-read verification treats small Hue quantization changes as
  compatible only when both the requested color/brightness and the observed
  fingerprint agree. A still-moving/unstable bridge read remains conditionally
  pending, rather than being mistaken for a manual override; conflicting known
  states or external effects are not overwritten. Power and color restoration
  are verified; an unobservable hidden off brightness is reported unverified.
- Snapshot each lamp's power, dimming and active color mode. A private write-ahead
  restoration journal supports recovery after a crash. Restore only if the
  light still matches our temporary state; if an external user or Hue automation
  changes a light, that change wins. Active dynamic scenes/effects are not
  overwritten. Hue has no atomic compare-and-set, so state change detection
  is best-effort and identical concurrent commands are indistinguishable.
  If connectivity is interrupted, guarded restoration is retried, even if
  the quiet window closed, solely to remove a previously emitted temporary
  signal, never to initiate an effect during quiet hours.
- One watcher per mode, heartbeat + bounded retry backoff. Compact private
  status JSON and last 64 completion records only. No raw job filenames,
  real names, keys, or continuous sensor event/print report logs.

This is a convenience lighting feature, not a safety alert, print-control
application, or surveillance tool. It may decline a signal after a connection
failure, uncertain job identity, active scene, or hardware state change.

## Tests

`python -m unittest -v` includes fake MQTT frame parsing, transition/dedup,
time-window, color and wave limits, manual conflict protection and recovery
tests. Tests never change real lamps or printers. The read-only
`--check-config` command verifies your actual LAN status source and selected
lighting capabilities without applying a signal.

Protocol notes and manufacturer references: [Bambu printer network ports](https://wiki.bambulab.com/en/general/printer-network-ports),
[Bambu Studio source](https://github.com/bambulab/BambuStudio),
[Philips Hue HTTPS API guidance](https://developers.meethue.com/develop/application-design-guidance/using-https/).
The custom MQTT subset implements only session establishment, exact topic
subscription, disconnect and protocol acknowledgments/keepalive.


