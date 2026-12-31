# Island Bell

A silent, original color rhythm on the same four lights selected by the printer cue. Requires the paired Hue CLI and private four-light printer configuration. No audio or music file, no automatic launch.

```powershell
python island_bell.py                        # read-only preview
python island_bell.py --apply                # one eight-note phrase pair
python island_bell.py --apply --loop --minutes 3 --brightness 22.5
python island_bell.py --adjust --brightness 40 # change without restarting
python island_bell.py --status                # requested and applied revision
python island_bell.py --stop                 # graceful stop of current bell only
python island_bell.py --recover              # only recover an interrupted bell
```

By default the preceding light gently dims to 3%, while the next accent rises to at most 15%. An explicit startup or live brightness is 1–40% for this manually started effect; dim accents scale to 20% of the requested peak. The same shared controller used by holiday melodies stores a token-scoped revision. The running bell reads it at the next settled note, with no reset to white, no interruption and no recapture of the original baseline. The status reports requested and applied revisions; other lamps follow as the note sequence advances. The original snapshots remain unchanged and restore only when the effect ends. Holiday melodies retain their 30% explicit ceiling and the automatic print signal retains its fixed 15% cap. A legacy process must finish before the next start has live controls. A brighter original is restored at the end; manual changes take precedence. Shared lock/journal prevent overlap with holiday and print lighting. The bell will not start if printer status is stale or printing is active, and yields if the printer starts. A loop has a bounded maximum of 20 minutes and does not auto-restart. The user must explicitly authorize the four off-state cues during printer setup.
