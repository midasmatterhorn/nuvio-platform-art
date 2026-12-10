#!/usr/bin/env python3
"""Shim so the package can be run from its own directory."""
from editorial_live_refresh.cli import main

if __name__ == "__main__":
    raise SystemExit(main())
