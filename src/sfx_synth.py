#!/usr/bin/env python3
"""sfx_synth.py - V3 stub: procedural SFX and sound beds.

Planned behaviour (V3): synthesise whooshes, transitions and ambient beds with
ffmpeg (like video_audio.py's procedural branch) and mix them under narration
via the ducking/loudnorm path. Outputs land in the work dir and are tracked in
``07_LOGS`` telemetry.
"""

from __future__ import annotations

import argparse
import sys
from typing import Any, Dict, List, Optional


def synth_bed(duration_ms: int, cuts_ms: Optional[List[int]] = None,
              ambient: bool = True) -> Dict[str, Any]:
    """Synthesise an SFX/ambient bed (not implemented until V3)."""
    raise NotImplementedError(
        "V3 milestone: sfx_synth.synth_bed(%r, %r, ambient=%r)" % (
            duration_ms, cuts_ms, ambient))


def main(argv: Optional[list] = None) -> int:
    parser = argparse.ArgumentParser(description="Synthesise SFX beds (V3 stub)")
    parser.add_argument("--duration-ms", type=int, required=True)
    parser.add_argument("--scene-cuts-ms", default="")
    args = parser.parse_args(argv)
    cuts = [int(x) for x in args.scene_cuts_ms.split(",") if x.strip()]
    try:
        synth_bed(args.duration_ms, cuts)
    except NotImplementedError as exc:
        print("SFX_SYNTH_STUB: %s" % exc, file=sys.stderr)
        return 2
    print("SFX_SYNTH_OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
