#!/usr/bin/env python3
"""Compatibility entry point for the offline rest-to-rest motion model."""
if not __package__:
    from pathlib import Path
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from laserbox.motion_lab.curve import Curve, State, main

if __name__ == "__main__":
    main()
