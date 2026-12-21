#!/usr/bin/env python3
"""Compatibility entry point: Warren was called "Agent Social Tunnel" (`ast`).

The installed `ast.exe` / `wrn.exe` launchers run this file, so it stays here and hands over to warren.py.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

if __name__ == "__main__":
    import warren
    raise SystemExit(warren.main())
