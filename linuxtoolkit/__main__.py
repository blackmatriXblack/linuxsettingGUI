#!/usr/bin/env python3
"""Entry point: ``python3 -m linuxtoolkit`` (or run this file directly)."""

import sys

from linuxtoolkit.ui import main

if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
