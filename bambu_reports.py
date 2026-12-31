"""Backward-compatible entrypoint; implementation in hue_agent_cli.printer.bambu_reports."""
import sys
from hue_agent_cli.printer import bambu_reports as _impl

def __getattr__(name):
    return getattr(_impl, name)


def __dir__():
    return sorted(set(globals()) | set(dir(_impl)))


if __name__ != "__main__":
    sys.modules[__name__] = _impl
