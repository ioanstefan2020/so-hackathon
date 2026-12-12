"""Allow running `python3 -m pitwall ...`."""

from pitwall.cli import main

if __name__ == "__main__":
    raise SystemExit(main())
