"""PyInstaller GUI entry point for subtranslate desktop app."""

from __future__ import annotations

import multiprocessing
import sys

from subtranslate.desktop import main

if __name__ == "__main__":
    multiprocessing.freeze_support()
    raise SystemExit(main())
