#!/usr/bin/env python3
import sys
import os

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "src"))

# A piped stdout on Windows defaults to cp1252, which cannot encode much
# beyond Latin-1 — one "⚠" in a message raised UnicodeEncodeError and killed
# a whole run (and its error handler, which logged the same text). UTF-8 is
# what the console decodes the stream as; "replace" makes any stray glyph
# cosmetic rather than fatal on a terminal that still can't show it.
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass

from setup_tab import main

if __name__ == "__main__":
    main()
