#!/usr/bin/env python3
"""Shim so the package can be run from its own directory."""

from general_new_live_integration.cli import main

if __name__ == "__main__":
    raise SystemExit(main())
