"""Lanterns on a pine bough: a pure seven-position CIE xy score."""

from math import cos, isfinite, radians, sin, tau


FRAME = 5.0
FADE_MS = 4000
BRIGHTNESS = 15.0
CAP = 20.0

_BEAT = 17.5  # Seconds between successive solo turnarounds.
_WARM = 16 * _BEAT
_COOL = 12 * _BEAT
PERIOD = 3 * _WARM  # Also 4 * _COOL: the whole arrangement repeats in 14 min.

# Polar coordinates around D65 in CIE 1976 u'v', not HSV. Each row is
# (angle A in degrees, radius A, angle B in degrees, radius B).
# Angles are unwrapped within each band; no arc spans more than 50 degrees.
_BANDS = (
    (  45, .106,   28, .148),  # honey gold -> lantern amber
    ( 142, .136,  161, .116),  # evergreen -> cool emerald
    ( -20, .187,  -46, .171),  # raspberry -> berry pink
    (-178, .094, -128, .114),  # turquoise -> glacier blue
    ( -10, .220,    5, .249),  # garnet -> scarlet
    ( -86, .180,  -62, .165),  # iris -> plum violet
    (  21, .184,   14, .239),  # tangerine -> glowing ember
)
COUNT = len(_BANDS)

_D = 3 - 2 * .3127 + 12 * .3290
_U0, _V0 = 4 * .3127 / _D, 9 * .3290 / _D


def palette(seconds: float, index: int = 0) -> tuple[float, float]:
    """Return unclipped (x, y) at elapsed seconds, in garland order 0..6."""
    if not 0 <= index < COUNT:
        raise IndexError("Expected a garland position from 0 to 6")
    if not isfinite(seconds):
        raise ValueError("Elapsed seconds must be finite")

    # Warm ornaments turn left to right, cool ones right to left.
    # Reduce time before applying the offset so long runs need no state.
    if index % 2:
        cycle, delay = _COOL, (COUNT - 1 - index) * _BEAT
    else:
        cycle, delay = _WARM, index * _BEAT
    phase = (seconds % cycle - delay) / cycle
    blend = (1 - cos(tau * phase)) / 2

    h0, r0, h1, r1 = _BANDS[index]
    angle = radians(h0 + (h1 - h0) * blend)
    radius = r0 + (r1 - r0) * blend
    u = _U0 + radius * cos(angle)
    v = _V0 + radius * sin(angle)

    # Inverse CIE 1976 UCS transform. No white component or level envelope.
    denominator = 6 * u - 16 * v + 12
    return 9 * u / denominator, 4 * v / denominator
