"""PyInstaller console CLI entry point for subtranslate."""

from __future__ import annotations

import multiprocessing

from subtranslate.cli import main

if __name__ == "__main__":
    multiprocessing.freeze_support()
    raise SystemExit(main())
