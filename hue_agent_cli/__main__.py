"""Package entrypoint for the local Hue CLI."""
from .hue_agent import main

if __name__ == "__main__":
    raise SystemExit(main())
