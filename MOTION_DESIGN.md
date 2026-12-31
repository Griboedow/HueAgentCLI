# Paired chandelier motion scores

The refined original score lives in `motion_score.py`. It drives seven
positive dim voices as two distinct fixture groups (positions 0..3 and 4..6).
Every beat raises the next accent and lets its predecessor soften to a new
hue. The other five or fewer voices hold their colored background; none are
intentionally switched off while owned.

- **Ambient:** 36 beats, nominal 39.6 seconds; a gold/emerald/raspberry/ice/
  tangerine/violet sweep answered one beat later around the ceiling. The color
  sequence rotates each phrase and the complete two-fixture score wraps exactly.
- **Welcome:** 18 beats, up to 20 seconds; peach/coral, lilac/pink, raspberry,
  fuchsia and ivory/foliage accents. The foreground alternates outer and inner
  petals, while the ceiling rocks in response. The final target holds rather
  than wrapping. Slow device/network responses can shorten the passage; the
  wall-clock limit takes precedence.

Nominal beat: **1.10 s**, fade **780 ms**, steady background 55% of the
selected lamp's allowed 15% cap (or its lower original level). One leading and
one trailing voice per group change on each beat, at most four writes. The
pairing is a visual composition, not a simultaneous flash. No catch-up bursts.
Actual timing depends on bridge latency and safe settlement; the playback
uses a verified persistent TLS connection. If a lamp's state is genuinely
changed externally, it is relinquished instead of fought.

Both effects cooperatively yield to a fresh verified printer-completion cue
within permitted hours and resume the next beat only when still within their
wall-clock allowance. The original lighting baseline remains journaled.
