"""``python -m claudedive`` (also what Claude Code runs for ``claudedive mcp``)."""

import sys

from claudedive.cli import main

if __name__ == "__main__":
    sys.exit(main())
