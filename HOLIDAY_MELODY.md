# Holiday melody

Run manually in the foreground with an already paired Hue Agent. Use **seven**
distinct exact light names or IDs, in the order you want the color to travel.
Matching is case-insensitive; use an ID for an ambiguous name. No room, scene,
printer configuration or scheduled launch is involved.

```text
python holiday_melody.py --light A --light B --light C --light D --light E --light F --light G
```

Replace A–G locally. The default **dry run** reads Hue and prints only a plan:
brightness by position (`null` means off and skipped), timing and no identifiers.
Append `--apply` to loop for **20 minutes**, or `--apply --minutes 8` for a
shorter ambient run (positive, at most 60 minutes). For a distinct one-shot
welcome, append `--preset welcome --apply` instead (20-second travelling raspberry rose with peach/coral, blush, lilac, fuchsia and two ivory accents
melody, then gradual restoration; no repeat). `--allow-off` explicitly includes
initially off lamps. If Hue hides their remembered brightness, power and color
can be restored but the hidden level cannot be verified.

The seven spatial voices form a saturated festive garland, with honey/amber and glowing
ember at the ends, emerald, raspberry, turquoise/ice, garnet and iris/violet
in between. Each moves gently within its own hue family, and the 180-second
ensemble repeats seamlessly. Four-second fades start about five seconds apart. Brightness stays
at 15% or the lamp's minimum, never above 20% or an initially dimmer lit
level. Participating lights need restorable state and an advertised xy gamut.

**Stop:** press Ctrl-C or run `python holiday_melody.py --stop` separately.
This command only touches the melody marker, not the bridge or watcher. An
unused marker cancels the next launch once. Allow the current fade and bounded bridge settling polls (two consecutive
matching fingerprints), then several seconds per light for gradual, verified restoration. The time
limit ends new frames, not cleanup; restoration can return to a brighter
original level. A changed light drops out permanently for this run. Hue has
no atomic compare-and-set: identical edits and changes racing a PUT may be
indistinguishable.

**Recovery:** after a crash or pending restore, repeat the seven-selector
command with `--recover` **instead of** `--apply`. This only conditionally
restores journaled lights; it never resumes playback. Keep the per-user
`holiday-melody-restore.json` private: it contains resource IDs and snapshots,
not names or keys. Don't delete it to start another run.

Both scripts must use the updated `print_signal.py` and the same Hue Agent
user directory. The shared nonblocking lock is separate from the watcher's
lifetime lock. The watcher keeps listening. During an ambient loop only, a fresh verified
successful daytime completion can request priority. The ambient waits for
its current frame to settle, yields its lock, preserves its original baseline
journal, and resumes its elapsed phase after the printer cue restores the
settled island state. A short welcome is not interrupted. Quiet hours, stale
events, failed handoffs and other busy conditions still suppress without replay.
A pending restoration blocks competing writes; a cross-effect receipt only
updates a fingerprint if both the prior expected state and the actual restored
readback match exactly. Genuine external changes are not reclaimed.
An older watcher already loaded in memory cannot honor the new lock.

Mock tests: `python -m unittest -v test_holiday_melody` (no bridge or printer).
