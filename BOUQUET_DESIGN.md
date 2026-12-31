# Passing the Rose

One raspberry rose passes along the wooden bar. Fuchsia leads it, rose pink follows, and the petals behind it soften to coral and peach. A single ivory bud opens at the far end and returns at the near end. The richer pink and lilac targets give the beige linen some color to soften.

| Target | 0 | 1 | 2 | 3 | 4 | 5 | 6 |
|---|---|---|---|---|---|---|---|
| 0 s | **Raspberry** | Fuchsia | Blush | Lilac | Coral | Blush | Ivory |
| 5 s | Coral | Rose | **Raspberry** | Fuchsia | Blush | Lilac | Coral |
| 10 s | Peach | Lilac | Coral | Rose | **Raspberry** | Fuchsia | Blush |
| 15 s | Ivory | Blush | Peach | Lilac | Coral | Rose | **Raspberry** |

If the four shades are independently addressable, give them **0, 2, 4, 6** in order from the guest’s viewpoint. Use the round diffuser for **3** and the other two voices for **1** and **5**, nearest their respective ends. This puts a rose on each shade in turn, with a lilac -> fuchsia -> rose -> lilac reply overhead.

The table gives **targets**, not instantaneous appearances. With the existing 4 s fades, look for the settled compositions around 4, 9, 14 and 19 s. Hold the last bouquet until the existing 3 s restoration starts at 20 s. No fifth color cue. The palette supplies only xy; leave gamut clipping and fixed levels to the caller (15% nominal, 20% maximum, preserving dimmer starts).

**Offline checks:** Sample all four rows. Each new row’s last five colors must equal the previous row’s first five. Check for exactly one raspberry per row and ivory only at the two indicated tips. Sweep intermediate times for valid xy (`x > 0`, `y > 0`, `x + y < 1`) and confirm the final row holds without wrapping. In a mock run, verify four unchanged-level cues per active voice followed by exact restoration.
