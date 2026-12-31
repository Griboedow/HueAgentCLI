# Hue Agent CLI

Local Philips Hue control for scripts, agents and a small desktop panel. Python 3.10+; no package dependencies, cloud API or account sign-in. Tested on Windows/Python 3.14 and Hue Bridge Pro. Not affiliated with Signify.

## Setup

Use a current, vendor-signed Hue Bridge on your LAN (not Bridge v1 or Bluetooth-only). Find its IP and 16-digit hex Bridge ID in the Hue app/router or via mDNS `_hue._tcp.local`. No cloud discovery is required.

From the cloned repository, verify the certificate, press the Bridge's physical link button, then pair. Example values only:

```powershell
python hue_agent.py certificate --host 192.168.1.50 --bridge-id 0011223344556677
python hue_agent.py pair --host 192.168.1.50 --bridge-id 0011223344556677
python hue_agent.py status
```

Windows stores the key encrypted for the current user (DPAPI) in `%LOCALAPPDATA%/HueAgentCLI/bridge.json`, outside Git. On other systems, `configure --host IP --bridge-id ID` saves connection parameters; supply an existing authorized key through private `HUE_APP_KEY`. Removing local settings does not revoke the Bridge's authorization: use official Hue settings ([guidance](https://developers.meethue.com/hue-whitelist-security-update/)). Never paste keys into source, chat or shell history.

## Commands

```powershell
python hue_agent.py list lights
python hue_agent.py list rooms
python hue_agent.py list zones
python hue_agent.py list scenes
python hue_agent.py set --light "Desk" --brightness 40  # dry-run
python hue_agent.py set --light "Desk" --on --brightness 40 --apply
python hue_agent.py set --light "Desk" --kelvin 3000 --apply
python hue_agent.py set --room "Study" --off --apply
python hue_agent.py set --zone "Reading lights" --color "#D55F82" --apply
python hue_agent.py set --light "Desk" --light "Shelf" --color "#C04888" --brightness 30 --apply
python hue_agent.py create-zone --name "Reading lights" --light "Desk" --light "Shelf"  # dry-run
python hue_agent.py recall --scene "Relax" --room "Study" --apply
```

Commands return JSON (errors on stderr). Exact case-insensitive names or IDs only; ambiguous names, wildcard and implicit whole-home writes are rejected. `--apply` is required for changes, including persistent zone creation. Brightness 1–100%, temperature 2000–6500 K and color sRGB hex are subject to advertised capabilities and gamut. Use `--off` for black; color/dimming alone never turns lights on. Zones are not silently replaced.

A native room/zone or matching exact collection uses one grouped-light PUT; other explicit collections use bounded batches of up to four concurrent PUTs. All targets are validated before writes. Batches are not atomic or guaranteed simultaneous. Inspect acknowledgement and observed readback; partial/uncertain writes are flagged and not automatically repeated.

### Desktop and MotionAware

`python hue_gui.py` opens the optional tkinter panel. Selecting a row makes no change; use its explicit buttons. Existing Windows shortcuts may keep targeting `pythonw.exe` plus the full path to `hue_gui.py`.

`python hue_agent.py list motion-areas` reads only configuration/capabilities (candidate count, configured areas, health), not presence, history or event streams. Configure sensing in the official Hue app; use it solely for lighting automation, never surveillance/security/paid sensing ([Hue terms](https://developers.meethue.com/terms-of-use-and-conditions/)).

## Optional automations

- [Print-completion signal](docs/PRINT_SIGNAL.md): read-only Bambu status; four selected lights, daytime only.
- [Holiday melodies](docs/HOLIDAY_MELODY.md): seven-light ambient/welcome effects and live controls.
- [Island Bell](docs/ISLAND_BELL.md): manual four-light visual rhythm.
- [Score design](docs/MOTION_DESIGN.md): current and reference compositions.

## Trust and limits

Vendor CA chains (public PEM in `hue_agent_cli/assets/`) and the exact Bridge-ID certificate CN are verified with TLS 1.2+ before credentials are sent. Local/private IPs only; no insecure mode, HTTP fallback, redirects or proxies. The public roots originate from [Hue HTTPS guidance](https://developers.meethue.com/develop/application-design-guidance/using-https/) and its [OpenHue mirror](https://github.com/openhue/openhue-go/blob/main/certs.go); refresh only from a trusted vendor source. DPAPI protects against other accounts, not programs running as your user. Keys and raw responses are never logged. Avoid uncomfortable rapid changes; stop if lighting causes discomfort. See [Hue developer guidance](https://developers.meethue.com/explore/support/).

## Source and tests

```text
hue_agent_cli/       implementation
  effects/          light scores, playback, live controls
  printer/          read-only reports, completion watcher
  assets/           public vendor certificates
tests/              offline/mock tests
docs/               setup and design notes
```

Root Python launchers preserve existing shortcuts, scheduled tasks and imports. Alternatively `python -m hue_agent_cli` runs the main CLI. No installation needed. `python -m unittest -v` runs offline/mocked tests (including Windows DPAPI); no real lamps or printers are changed.
