"""Punkt wejścia dla PyInstallera (ai-game-hub.exe)."""
import os
import sys

# Exe bez konsoli: sys.stdout/stderr to None, a print() lub logowanie do konsoli by się wysypały.
if sys.stdout is None:
    sys.stdout = open(os.devnull, "w", encoding="utf-8")
if sys.stderr is None:
    sys.stderr = open(os.devnull, "w", encoding="utf-8")

from hub.__main__ import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
