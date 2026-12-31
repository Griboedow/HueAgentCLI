"""Motion design: seven steady-on voices, indexed island 0..3, ceiling 4..6.

Garland (39.6 s): a sweep answered one beat later around the ceiling.
Rotate the six colours each phrase so every position gets all six.
Bouquet (19.8 s): outer petals then inner petals, answered by a rocking
ceiling. Three six-beat phrases close on raspberry and creamy ivory.

Each accent trades places with its predecessor over 780 ms, leaving
320 ms to read the new colour. The outgoing note changes hue once, then
holds. Fractions multiply min(initial brightness, 15%) per voice; the
caller owns that cap. They are not absolute brightness commands.

Independent checks: diff adjacent frames including ambient 35 -> 0.
Expect two xy and level changes per fixture, one rise and one fall,
and one full accent per fixture. Check every four beats for coverage
of all seven positions, ambient repeat at 36 and welcome hold from 17.
"""

BEAT = 1.10
FADE_MS = 780
PERIOD_BEATS = 36
WELCOME_BEATS = 18
_GROUND = 0.55

# Each entry is (accent xy, sustained after-colour xy).
_GARLAND = {
    "G": ((.467, .476), (.552, .417)),  # gold -> amber
    "E": ((.190, .570), (.170, .448)),  # evergreen -> jade
    "R": ((.553, .253), (.633, .300)),  # raspberry -> garnet
    "I": ((.166, .308), (.168, .196)),  # turquoise -> ice blue
    "T": ((.615, .360), (.527, .348)),  # tangerine -> coral
    "V": ((.278, .150), (.383, .183)),  # violet -> orchid
}
_BOUQUET = {
    "P": ((.566, .356), (.500, .420)),  # coral peach -> apricot
    "L": ((.319, .208), (.412, .287)),  # lilac -> petal pink
    "R": ((.590, .265), (.497, .250)),  # raspberry -> rose
    "F": ((.428, .191), (.258, .135)),  # fuchsia -> violet fringe
    "C": ((.405, .382), (.232, .510)),  # ivory bud -> greenery
}

# Each part pairs a repeating spatial path with one note per beat.
_SWEEP = "GERITV" "ERITVG" "RITVGE" "ITVGER" "TVGERI" "VGERIT"
_AMBIENT = (
    ((0, 1, 2, 3), _SWEEP),
    ((4, 6, 5), _SWEEP[-1] + _SWEEP[:-1]),
)
_WELCOME = (
    ((0, 3, 1, 2), "PLRCFP" "LRPFCL" "RPLFPR"),
    ((4, 6, 5, 6, 4, 5), "LPLRPF" "RPCLFR" "LRPLRC"),
)


def frame(beat: int, preset: str) -> tuple:
    """Return seven ((x, y), brightness_fraction) targets in position order."""
    if preset == "ambient":
        beat %= PERIOD_BEATS
        parts, palette = _AMBIENT, _GARLAND
    elif preset == "welcome":
        beat = max(0, min(beat, WELCOME_BEATS - 1))
        parts, palette = _WELCOME, _BOUQUET
    else:
        raise ValueError("preset must be 'ambient' or 'welcome'")

    # Look back one path for each voice's most recent note. Negative
    # indices seed the opening colours without a blackout or mutable state.
    targets = [None] * 7
    for path, notes in parts:
        for age in range(len(path)):
            hit = beat - age
            voice = path[hit % len(path)]
            if targets[voice] is None:
                accent, tail = palette[notes[hit % len(notes)]]
                targets[voice] = (accent, 1.0) if age == 0 else (tail, _GROUND)
    return tuple(targets)
