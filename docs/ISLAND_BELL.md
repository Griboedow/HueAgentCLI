# Island Bell

Silent manual color rhythm on the four printer-cue lights. Requires paired Hue and private printer configuration with explicit off-state cue approval. No audio or automatic launch.

```powershell
python island_bell.py                        # dry-run
python island_bell.py --apply                # eight-note phrase pair
python island_bell.py --apply --loop --minutes 3 --brightness 22.5
python island_bell.py --adjust --brightness 40
python island_bell.py --status
python island_bell.py --stop
python island_bell.py --recover
```

Default 15% accent/3% tail; explicit manual brightness 1–40% with tail 20% of peak. Variable note durations remain rhythmic; live timing status uses the nominal short-note duration. [Session controls and guarded restoration](HOLIDAY_MELODY.md) also apply: changes on the next settled note, original baseline preserved, no replay, manual overrides win. This mode does not start with stale printer status or active printing; it yields when printing starts or a permitted completion requests priority. Loop maximum 20 minutes, no auto-restart. The automatic print cue remains capped at 15%.
