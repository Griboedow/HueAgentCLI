# Holiday melody

Run manually in the foreground with an already paired Hue Agent. Use **seven**
distinct exact light names or IDs, in the order you want the color to travel.
Matching is case-insensitive; use an ID for an ambiguous name. No room, scene,
printer configuration or scheduled launch is involved.

```text
python holiday_melody.py --light A --light B --light C --light D --light E --light F --light G
```

Replace Aâ€“G locally. The default **dry run** reads Hue and prints only a plan:
brightness by position (`null` means off and skipped), timing and no identifiers.
Append `--apply` to loop for **20 minutes**, or `--apply --minutes 8` for a
shorter ambient run (positive, at most 60 minutes). For a distinct one-shot
welcome, append `--preset welcome --apply` instead (20-second paired blossom score with peach/coral, lilac/pink, raspberry, fuchsia and ivory accents
melody, then gradual restoration; no repeat). `--allow-off` explicitly includes
initially off lamps. If Hue hides their remembered brightness, power and color
can be restored but the hidden level cannot be verified.

The dynamic score drives two fixture groups: four foreground voices followed
by three companion voices. Both participate on each beat. Seven selected
lights begin with a positive dim baseline; only changed accents and tails
receive writes on subsequent beats. Color and dimming use gentle sub-second
fades, not flashes, and a light is never intentionally switched off during
playback. The command brightness never exceeds 15%, or a lower initial lit
level. The exact visual score and timing are in `MOTION_DESIGN.md`.

Every write has a persisted baseline and expected state. A transient mismatch
gets a bounded exact-fingerprint re-check before relinquishing ownership;
real external changes are not overridden. A verified persistent TLS connection
reduces network latency; ambiguous PUT outcomes are never retried automatically.
Diagnostic counts distinguish pre-command changes, post-fade changes and unexpected
off states without recording names or IDs.

## Live control, without restarting playback

While a supported melody is active, issue a separate local command:

```text
python holiday_melody.py --status
python holiday_melody.py --adjust --brightness 18
python holiday_melody.py --adjust --tempo 1.15 --smoothness 0.8
python holiday_melody.py --adjust --fade-ms 1014
python holiday_melody.py --adjust --reset
```

The brightness value is an explicit ceiling (1â€“30%). An explicit live setting
may raise an initially dimmer lamp, but never changes the printer cue's 15%
limit. Without an explicit adjustment each melody preserves the normal 15%
ceiling and initially dimmer levels. Tempo is a multiplier (0.5â€“1.5); smoothness
is the fraction of a beat spent fading (0.55â€“0.90). A fade is bounded below
and leaves a settling margin. An explicit `--fade-ms` (400â€“2500 ms) stretches the beat minimally when needed;
a subsequent `--smoothness` returns to proportional fading. The same tuning
flags can be supplied with an explicit `--apply` command to start a new
melody with those settings from its first beat. Existing brightness, tempo and smoothness
settings are independent and unchanged unless supplied. Reset returns to the
original score defaults, including the initial-level protection.

The adjustment command does not touch Hue, does not stop or restart a run,
and only records an atomic request for that unique active session. The
playing process reads a revision at the next settled beat. `--status` shows
both requested and actually applied settings; old processes report that
live adjustment is unsupported until restarted once. No values are inherited
by the next session. The Bell retains its variable note durations and uses the nominal short-note duration for the displayed timing. No changing printer, room or other effect settings.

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
lifetime lock. The watcher keeps listening. During either melody, a fresh verified successful daytime completion can
request priority. The current effect waits for its frame to settle, yields
its lock, preserves its original baseline journal, and resumes its next beat
after the printer cue restores the settled island state, provided it has not
expired. Otherwise, it restores the baseline and ends. Quiet hours, stale
events, failed handoffs and other busy conditions still suppress without replay.
A pending restoration blocks competing writes; a cross-effect receipt only
updates a fingerprint if both the prior expected state and the actual restored
readback match exactly. Genuine external changes are not reclaimed.
An older watcher already loaded in memory cannot honor the new lock.

Mock tests: `python -m unittest -v test_holiday_melody` (no bridge or printer).
