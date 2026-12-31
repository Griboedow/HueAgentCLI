# Light scores

Current [`motion_score.py`](../hue_agent_cli/effects/motion_score.py) uses two groups (four foreground, three companion lights), one leading and one fading voice per group per beat. Every voice stays positively lit while owned. Nominal beat 1.10 s, fade 780 ms, background 55% of the permitted peak. At most four changed targets after baseline, no catch-up bursts; actual timing depends on bridge latency/settling.

- Ambient: 36 beats, 39.6 s seamless loop; gold/emerald/raspberry/ice/tangerine/violet, rotating phrases and answering ceiling accents.
- Welcome: 18 beats, up to 20 s; peach/coral, lilac/pink, raspberry, fuchsia, ivory/foliage. Outer/inner petals alternate and ceiling answers; final target holds. Wall-clock deadline takes precedence over late notes.

## Earlier reference palettes (still tested)

[`ambient_design.py`](../hue_agent_cli/effects/ambient_design.py), *Lanterns on a pine bough*: 180 s loop with warm 60 s / cool 45 s cosine turns, seven fixed hue families. Interpolates polar angle/radius in CIE 1976 u′v′ about D65 (arcs ≤50°, radius ≥0.094), avoiding a neutral crossing. Offline pre-gamut limits: seam <1e-12 xy, 5 s step <0.06, simultaneous separation >0.045, fade distance from D65 >0.10. Exact bands/phase offsets are in source. Gamut clipping/fabric can reduce perceived contrast; do not compensate with brightness.

[`bouquet_design.py`](../hue_agent_cli/effects/bouquet_design.py), *Passing the Rose*: 20 s, four 5 s targets; raspberry moves through foreground positions 0,2,4,6, with fuchsia/blush/lilac/coral companions and ivory tips. Final target holds. Check one raspberry per row, shifted five-color overlap, valid xy and no wrap. Reference fades were 4 s; current score above is faster and uses both groups every beat.
