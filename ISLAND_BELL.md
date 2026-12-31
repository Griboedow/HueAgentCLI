# Island Bell

A silent, original color rhythm on the same four lights selected by the printer cue. Requires the paired Hue CLI and private four-light printer configuration. No audio or music file, no automatic launch.

```powershell
python island_bell.py                        # read-only preview
python island_bell.py --apply                # one eight-note phrase pair
python island_bell.py --apply --loop --minutes 3
python island_bell.py --stop                 # graceful stop of current bell only
python island_bell.py --recover              # only recover an interrupted bell
```

The preceding light gently dims to 3%, while the next accent rises to at most 15%. A brighter original is restored at the end; manual changes take precedence. Shared lock/journal prevent overlap with holiday and print lighting. The bell will not start if printer status is stale or printing is active, and yields if the printer starts. A loop has a bounded maximum of 20 minutes and does not auto-restart. The user must explicitly authorize the four off-state cues during printer setup.
