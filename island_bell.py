"""Backward-compatible entrypoint; implementation in hue_agent_cli.effects.island_bell."""
import sys
from hue_agent_cli.effects import island_bell as _impl

def __getattr__(name):
    return getattr(_impl, name)


def __dir__():
    return sorted(set(globals()) | set(dir(_impl)))


if __name__ == "__main__":
    raise SystemExit(_impl.main())
else:
    sys.modules[__name__] = _impl
