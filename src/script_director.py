#!/usr/bin/env python3
"""script_director.py - V3 stub: topic + style pack -> script + storyboard.

Foundation placeholder for the V3 director. It produces a minimal,
deterministic storyboard document so the V0 pipeline and workflow contract can
exercise the full dispatch/report path before the LLM-backed director lands.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, Optional


def direct_script(topic: str, fmt: str = "9:16",
                  style_pack: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Return a minimal deterministic storyboard skeleton for *topic*."""
    clean_topic = " ".join(str(topic or "").split())
    if not clean_topic:
        raise ValueError("topic is required")
    orientation = "vertical" if str(fmt).strip() == "9:16" else "horizontal"
    return {
        "schema_version": 1,
        "title": clean_topic[:80],
        "topic": clean_topic,
        "format": str(fmt or "9:16"),
        "orientation": orientation,
        "style": dict(style_pack or {}),
        "scenes": [
            {
                "id": 1,
                "kicker": "V0",
                "text": clean_topic[:120],
                "layout": "card",
                "duration_ms": 1000,
            }
        ],
        "stage": "v0_foundation_stub",
    }


def main(argv: Optional[list] = None) -> int:
    parser = argparse.ArgumentParser(description="Topic -> storyboard.json (V3 stub)")
    parser.add_argument("--topic", required=True)
    parser.add_argument("--format", default="9:16")
    parser.add_argument("--out", default="storyboard.json")
    args = parser.parse_args(argv)
    storyboard = direct_script(args.topic, args.format)
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(storyboard, indent=2) + "\n", encoding="utf-8")
    print("DIRECTOR_OK out=%s scenes=%d" % (out, len(storyboard["scenes"])))
    return 0


if __name__ == "__main__":
    sys.exit(main())
