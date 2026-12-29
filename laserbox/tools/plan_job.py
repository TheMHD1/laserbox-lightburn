#!/usr/bin/env python3
"""Plan a Laserbox quality job without contacting a machine.

The command emits canonical JSON. It never imports the HTTP client and never
performs a write. A non-zero exit means the profile binding or job validation
failed, while the error remains visible on stderr.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

# Running this file directly puts ``tools`` on sys.path rather than the
# repository root. Keep the CLI dependency-free and make direct execution
# behave like ``python -m`` from the checkout root.
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from laserbox.quality_profiles import QualityProfile, QualityProfileError, deterministic_report, plan_job


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", required=True, type=Path, help="quality profile JSON")
    parser.add_argument("--input", required=True, type=Path, help="G-code file to plan")
    parser.add_argument("--machine-identity-hash", required=True)
    parser.add_argument("--calibration-hash", required=True)
    parser.add_argument("--frame-only", action="store_true", help="plan a laser-disabled frame around the job")
    args = parser.parse_args(argv)
    try:
        profile = QualityProfile.from_dict(json.loads(args.profile.read_text(encoding="utf-8")))
        lines = args.input.read_text(encoding="utf-8").splitlines()
        job = plan_job(
            lines,
            profile,
            machine_identity_hash=args.machine_identity_hash,
            calibration_hash=args.calibration_hash,
            frame_only=args.frame_only,
        )
        sys.stdout.write(deterministic_report(job))
        return 0
    except (OSError, UnicodeError, json.JSONDecodeError, QualityProfileError) as exc:
        print(f"plan_job: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
