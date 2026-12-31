# Lanterns on a pine bough

Keep the warm ends of the garland in place. Between them, set a turquoise
pendant between two reds, with evergreen and violet separating those reds
from the lanterns. **The motion travels; the colors keep their seats.** This
preserves a warm dining-room frame even at the coolest point of the score.

`palette(seconds, index=0)` returns an unclipped CIE `(x, y)` pair. Positions
run from left to right. Each ornament eases from A to B and back; times are
seconds from the start, not instructions to wait before showing color.

| Position | A -> B | First A | A -> B duration |
|---:|---|---:|---:|
| 0 | Honey gold -> lantern amber | 0 | 140 |
| 1 | Evergreen -> cool emerald | 87.5 | 105 |
| 2 | Raspberry -> berry pink | 35 | 140 |
| 3 | Turquoise -> glacier blue | 52.5 | 105 |
| 4 | Garnet -> scarlet | 70 | 140 |
| 5 | Iris -> plum violet | 17.5 | 105 |
| 6 | Tangerine -> glowing ember | 105 | 140 |

The four warm voices turn left to right every 35 seconds. The three cool
voices answer right to left, half a beat later. Just one voice reaches an
endpoint every 17.5 seconds. A cosine slows into each turn without a cut,
including across the **840-second** seam (three warm cycles, four cool).
Use elapsed time, not frame count.

**Level and pace:** target a steady **15%**, never above **20%** or a lower
existing lit level. No brightness wave, flashes or compensating boosts.
Sample every 5 seconds with a 4-second fade; never shorten a fade below
2 seconds. These are playback constraints, not operations performed by
the color function. Fixed dimming cannot guarantee equal perceived light
output across pigments, shades or colors.

## Why the middle stays colorful

Contrasting hues meet **across space**, not at opposite ends of a fade.
Instead of mixing RGB or drawing a long straight line through neutral xy,
the score interpolates angle and radius separately around D65 in CIE 1976
u′v′, a more nearly uniform chromaticity diagram than xy. Each arc spans
at most 50°. Its radius is a weighted average of two positive radii, so it
never drops below **0.094** before gamut mapping. This is a chromaticity
guardrail, not a claim about perceived saturation through fabric. The
turquoise and violet bands stop short of deep blue; there is no added white.

## Offline checks

An independent numerical sweep of the score at 0.1-second intervals over
one cycle gave these pre-clipping results. Use the limits below to regression
test the Python function for all seven indices, including the wrap.

| Check | Sweep | Suggested limit |
|---|---:|---:|
| Largest xy distance between `t` and `t + 840` | 1.3e−15 or less | < 1e−12 |
| Largest xy step over 5 seconds | 0.01100 | < 0.012 |
| Closest simultaneous pair in xy | 0.04764 | > 0.045 |
| Closest point on any 5-second xy fade to D65 | 0.13564 | > 0.13 |

Use Euclidean distances. For the fade check project D65 `(0.3127, 0.3290)`
onto the segment joining successive targets, clamp the projection to the
segment, and treat identical endpoints as a point. Also check `x > 0`,
`y > 0`, `x + y < 1` and zero velocity at the listed turns. Repeat the
separation and fade checks after any gamut clipping and rounding: a narrow
gamut can collapse two distinct colors. Do not raise brightness to fix that.
