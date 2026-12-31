# Hue Agent CLI

A tiny, local-first Philips Hue controller for Windows and AI agents. Use it from scripts, or open the small desktop control panel. No cloud API, background service, account sign-in, or Python package dependencies. It is not affiliated with or supported by Philips or Signify.

## What makes this agent-friendly?

- Every successful CLI operation produces structured JSON; operation errors use JSON on stderr.
- Changes are plans by default. A command without `--apply` never changes the lights.
- Select an exact, case-insensitive name or full resource ID; ambiguous names are rejected and there is no wildcard or implicit whole-home operation.
- Turning on/off, dimming, white temperature, and recalling existing scenes use the Bridge's local V2 API.
- Read-only status, lights, rooms, scenes, and MotionAware **configuration/capabilities** (not motion readings or event history).
- After an explicit setting change, report the actual Bridge acknowledgment and observed readback. Acknowledgment/readback is not a guarantee of instantaneous physical illumination.
- The GUI uses the same validated client and only changes a selected resource on a deliberate button click.

## Requirements

- Python 3.10+ (tested with Python 3.14 on Windows); tkinter for the optional GUI.
- A supported Philips Hue Bridge on the same local network using current vendor-signed firmware (tested with Bridge Pro). Bridge v1 and Bluetooth-only setups are not supported.
- The Bridge's local IP address and its 16-hex-digit Bridge ID. Look in the Hue app/router or use standard mDNS `_hue._tcp.local` discovery. Philips also documents `https://discovery.meethue.com/`, but no cloud discovery endpoint is required or called by this program.

Clone/download the source, then run from that directory. There is no installer requirement.

## Pair once (Windows)

First verify the Bridge certificate chain against the bundled vendor roots and the exact Bridge ID. The following address and ID are **illustrative only**; substitute your own:

```powershell
python hue_agent.py certificate --host 192.168.1.50 --bridge-id 0011223344556677
```

Press the physical link button on your Bridge, then immediately:

```powershell
python hue_agent.py pair --host 192.168.1.50 --bridge-id 0011223344556677
python hue_agent.py status
```

The application key is encrypted for the current Windows user with DPAPI and stored outside the repository in `%LOCALAPPDATA%/HueAgentCLI/bridge.json`. It is never printed. Removing/replacing your local config does not revoke the existing Bridge authorization; remove revoked/unused apps in the official Hue app/account settings ([Hue whitelist guidance](https://developers.meethue.com/hue-whitelist-security-update/)).

On non-Windows systems, automatic pairing/key storage is not implemented. Run `configure --host IP --bridge-id ID` to validate and save non-secret connection parameters, then provide an existing authorized application key through the private `HUE_APP_KEY` environment variable via your credential manager. Do not paste credentials into shell history, chat, source code, or Git.

### Basic controls

```powershell
python hue_agent.py list lights
python hue_agent.py list rooms
python hue_agent.py list scenes

# Dry-run: inspect target and requested update, no change to physical lighting.
python hue_agent.py set --light "Desk" --brightness 40
python hue_agent.py set --room "Study" --off --dry-run

# Apply only after inspecting the plan.
python hue_agent.py set --light "Desk" --on --brightness 40 --apply
python hue_agent.py set --light "Desk" --kelvin 3000 --apply
python hue_agent.py set --room "Study" --off --apply
python hue_agent.py recall --scene "Relax" --room "Study" --apply
```

Use a full resource ID instead of a name when duplicates exist. Brightness is 1â€“100%, temperature 2000â€“6500 K, further limited by the target's advertised capability. A brightness/temperature update alone never implicitly turns a light on. Room temperature is only supported when the Bridge's grouped-light resource advertises that capability. No flashing or entertainment streaming is implemented. Avoid light combinations that cause discomfort (including rapid changes); immediately stop using any uncomfortable feature.

### Bulk color and group control

```powershell
# One bridge command for an existing room or native Hue zone.
python hue_agent.py set --room "Study" --color "#D55F82" --brightness 40 --apply
python hue_agent.py list zones
python hue_agent.py set --zone "Reading lights" --color "#D55F82" --apply

# Explicit arbitrary collection: exact native room/zone is used automatically
# if it matches all selected members; otherwise a bounded parallel batch.
python hue_agent.py set --light "Desk" --light "Shelf" --color "#C04888" --brightness 30 --apply

# Save a recurring collection as a real native Hue zone, without changing
# lamp state. Preview first; --apply is required for persistent zone creation.
python hue_agent.py create-zone --name "Reading lights" --light "Desk" --light "Shelf"
python hue_agent.py create-zone --name "Reading lights" --light "Desk" --light "Shelf" --apply
```

All selectors are exact names or IDs. Every explicit light is validated before
any batch write. Color is sRGB hex converted to CIE xy; actual color depends
on each lamp's gamut (the bridge may clip it). Use `--off` for black. There
is no implicit power-on. Native grouping sends one grouped-light PUT; arbitrary
sets without a native group use up to four concurrent PUTs in bounded batches.
They are **not atomic** or guaranteed physically simultaneous. Each response
and fresh readback is returned; a partial/uncertain result is flagged and
never automatically retried. Zone creation is explicit, never implicit, and
will not replace an existing differently configured zone. See [Hue developer
guidance](https://developers.meethue.com/explore/support/).

### Desktop panel

```powershell
python hue_gui.py
```

The UI lists lights, rooms and scenes. Select an item and explicitly press On, Off, Set level, Set temperature or Activate scene. Clicking a row does not send an update. The temperature control is available for compatible individual lights. The desktop app does not create, delete or alter Hue automations.

On Windows, a shortcut can target your installed `pythonw.exe` with the full path to `hue_gui.py` as its argument and this directory as its working directory. To use the CLI from PowerShell, invoke your installed Python executable and the full path to `hue_agent.py`.

### MotionAware lighting configuration

```powershell
python hue_agent.py list motion-areas
```

On compatible Bridge Pro firmware this reports the number of eligible motion-area candidates and the metadata of configured motion areas (name, room, enabled, participant count and health). It intentionally does not read current presence, security motion, occupancy history or event streams, create areas, or enable/disable sensing. Configure areas through the official Hue app. Use such functionality only for control/automation of Hue lighting, never for surveillance, security, presence/event tracking, or paid sensing functionality. See [Philips Hue developer terms](https://developers.meethue.com/terms-of-use-and-conditions/).

## Trust and limits

- All API connections use TLS 1.2 or newer. Certificate chains are validated against the two Hue Bridge vendor roots in `hue-roots.pem`, and the leaf certificate CN is matched to the user-supplied Bridge ID before sending HTTP requests (including application-key headers). No unverified/insecure TLS mode, fallback to HTTP, redirects, proxy transport, or cloud control.
- The included public CA certificates originate from the [Philips Hue HTTPS guidance](https://developers.meethue.com/develop/application-design-guidance/using-https/) and were obtained from its public mirror in [OpenHue Go's certs.go](https://github.com/openhue/openhue-go/blob/main/certs.go). The PEMs are public trust anchors, not application keys. Refresh them from the vendor's trusted source if the vendor changes certificates; do not disable verification.
- The trust boundary is the Windows user account. Programs running as that user may be able to decrypt its DPAPI data. The command-line tool only accepts local/private IPs, uses an explicit Bridge ID and never logs credentials or arbitrary raw response bodies.
- A light might be unreachable or still transitioning. Inspect observed readback and retry only if appropriate. There are no automatic repeated writes. Do not use the CLI in rapid update loops; see [vendor guidance](https://developers.meethue.com/explore/support/).
- Application source is independent of Signify; API use is subject to applicable Hue terms.
- More complete projects exist (e.g. [OpenHue CLI](https://github.com/openhue/openhue-cli)); this project deliberately focuses on a small command surface, dry-run planning, understandable readback and a lightweight desktop panel.

## Tests

```powershell
python -m unittest -v
```

The default tests use fake resources or isolated temporary configuration. They do not connect to your Bridge or change any light. On Windows they also check DPAPI encryption and non-plaintext storage. Test against a real Bridge with the read-only commands first; only use `--apply` on a target authorized for a real change.

## Optional Bambu print-completion wave

See [PRINT_SIGNAL.md](PRINT_SIGNAL.md) for a separate, opt-in, read-only printer watcher and a slow four-light signal during Prague daytime hours.

- [Island Bell](ISLAND_BELL.md): short or looping rhythmic light-only effect on four configured lamps.
