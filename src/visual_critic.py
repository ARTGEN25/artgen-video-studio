#!/usr/bin/env python3
"""visual_critic.py - V4 stub: contact-sheet critic for rendered frames.

Planned behaviour (V4): extract frames from a preview/final MP4, compose a
contact sheet, score readability (contrast, text safe area, visual hierarchy)
and return a pass/fail verdict before final upload to ``06_FINALS``.
"""

from __future__ import annotations

import argparse
import sys
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional


@dataclass
class CriticVerdict:
    passed: bool
    score: float = 0.0
    reasons: List[str] = field(default_factory=list)
    metrics: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "passed": self.passed,
            "score": self.score,
            "reasons": list(self.reasons),
            "metrics": dict(self.metrics),
        }


def critique(video_path: str, contact_sheet: Optional[str] = None) -> CriticVerdict:
    """Critique a rendered video via contact sheet (not implemented until V4)."""
    raise NotImplementedError(
        "V4 milestone: visual_critic.critique(%r, %r)" % (
            video_path, contact_sheet))


def main(argv: Optional[list] = None) -> int:
    parser = argparse.ArgumentParser(description="Critique rendered frames (V4 stub)")
    parser.add_argument("--video", required=True)
    args = parser.parse_args(argv)
    try:
        critique(args.video)
    except NotImplementedError as exc:
        print("VISUAL_CRITIC_STUB: %s" % exc, file=sys.stderr)
        return 2
    print("VISUAL_CRITIC_OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
