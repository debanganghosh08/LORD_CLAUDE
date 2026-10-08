"""`python -m forge.cli`: the headless entry point."""

from __future__ import annotations

import sys

from forge.cli import main

if __name__ == "__main__":
    sys.exit(main())
