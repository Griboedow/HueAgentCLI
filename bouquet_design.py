"""Passing the Rose: a one-shot, seven-voice CIE 1931 xy target score."""

FRAME = 5.0
WELCOME_SECONDS = 20.0

_IVORY = (0.370, 0.369)
_PEACH = (0.449, 0.367)
_CORAL = (0.485, 0.343)
_BLUSH = (0.405, 0.303)
_LILAC = (0.319, 0.241)
_FUCHSIA = (0.393, 0.236)
_ROSE = (0.435, 0.288)
_RASPBERRY = (0.489, 0.263)

# Read seven adjacent petals, starting at offsets 6, 4, 2, then 0.
# The raspberry heart travels right; the ivory tips only touch the ends.
_RIBBON = (
    _IVORY, _BLUSH, _PEACH, _LILAC, _CORAL, _ROSE,
    _RASPBERRY,
    _FUCHSIA, _BLUSH, _LILAC, _CORAL, _BLUSH, _IVORY,
)


def palette(seconds, index=0):
    """Return an (x, y) target for voice 0..6, holding both ends without looping."""
    if not 0 <= index < 7:
        raise IndexError("bouquet voice must be in 0..6")

    phase = min(max(seconds, 0.0), WELCOME_SECONDS - FRAME) / FRAME
    beat = int(phase)
    start = 6 - 2 * beat + index
    a = _RIBBON[start]
    t = phase - beat
    if t == 0.0:
        return a

    # Ease off-grid queries only. The four scheduled targets need no extra fade.
    b = _RIBBON[start - 2]
    w = t**3 * (10 - 15*t + 6*t*t)
    return a[0] + w * (b[0] - a[0]), a[1] + w * (b[1] - a[1])
