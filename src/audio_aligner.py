#!/usr/bin/env python3
"""audio_aligner.py - V3 stub: align words.json to scene cuts/beats.

Foundation helper keeps word timings inside the track duration and maps each
word to a scene index given scene cut timestamps. The V3 milestone adds beat
detection, caption chunking and karaoke timing through the C++ engine.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional


def align_words(words: List[Dict[str, Any]], duration_ms: int,
                scene_cuts_ms: Optional[List[int]] = None) -> List[Dict[str, Any]]:
    """Clamp word timings to *duration_ms* and annotate scene indices."""
    cuts = sorted(int(c) for c in (scene_cuts_ms or []) if int(c) > 0)
    aligned: List[Dict[str, Any]] = []
    for item in words:
        if not isinstance(item, dict):
            continue
        word = str(item.get("word") or "").strip()
        if not word:
            continue
        try:
            start = max(0, int(item.get("startMs", 0)))
            end = max(start + 1, int(item.get("endMs", start + 1)))
        except (TypeError, ValueError):
            continue
        if duration_ms > 0:
            if start >= duration_ms:
                continue
            end = min(end, duration_ms)
        scene = 0
        for idx, cut in enumerate(cuts):
            if start >= cut:
                scene = idx + 1
        aligned.append({
            "word": word,
            "startMs": start,
            "endMs": end,
            "scene": scene,
        })
    return aligned


def load_words(path: str) -> List[Dict[str, Any]]:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, list):
        raise ValueError("words.json must be a JSON list")
    return [item for item in data if isinstance(item, dict)]


def main(argv: Optional[list] = None) -> int:
    parser = argparse.ArgumentParser(description="Align words.json (V3 stub)")
    parser.add_argument("--words", required=True)
    parser.add_argument("--duration-ms", type=int, default=0)
    parser.add_argument("--scene-cuts-ms", default="")
    parser.add_argument("--out", default="")
    args = parser.parse_args(argv)
    words = load_words(args.words)
    cuts = [int(x) for x in args.scene_cuts_ms.split(",") if x.strip()]
    aligned = align_words(words, args.duration_ms, cuts)
    output = json.dumps(aligned, ensure_ascii=False, indent=1) + "\n"
    if args.out:
        Path(args.out).write_text(output, encoding="utf-8")
    else:
        sys.stdout.write(output)
    print("ALIGN_OK words=%d scenes=%d" % (
        len(aligned), (max((w["scene"] for w in aligned), default=0) + 1)),
        file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
