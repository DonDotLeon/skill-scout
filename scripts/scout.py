#!/usr/bin/env python3
"""Entry point: python3 scripts/scout.py <command>. Standard library only."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from skill_scout.cli import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
