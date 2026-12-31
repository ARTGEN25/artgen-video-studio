#!/usr/bin/env python3
"""captions.py -- Phase V3 center-safe <=4-word phrase captions (.ass).

Builds a libass/ffmpeg subtitle track from words.json with:
  * strict <= 4 words per Dialogue caption group (sentence punctuation and
    beat/scene splits respected),
  * word-level karaoke highlight using ``{\\kf<cs>}`` with the active word
    popping in the style.json accent color (SecondaryColour override),
  * center-safe placement for Shorts/Reels UI chrome: Alignment=2 (bottom
    center), MarginV >= 500 and MarginL/R >= 120 on a 1080x1920 canvas, so
    YouTube Shorts / Instagram Reels bottom & right buttons never cover text.
"""

from __future__ import annotations

import argparse
import json
import math
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent

DEFAULT_MAX_WORDS = 4
DEFAULT_PLAY_RES_X = 1080
DEFAULT_PLAY_RES_Y = 1920
MIN_MARGIN_V_1920 = 500
MIN_MARGIN_SIDE_1080 = 120
DEFAULT_MARGIN_V = 520
DEFAULT_MARGIN_L = 140
DEFAULT_MARGIN_R = 140


class CaptionError(ValueError):
    """Raised when captions cannot be built."""


def _word_seconds(w: Dict[str, Any]) -> tuple:
    if "startMs" in w:
        start = float(w["startMs"]) / 1000.0
    else:
        start = float(w.get("start", 0.0))
    if "endMs" in w:
        end = float(w["endMs"]) / 1000.0
    else:
        end = float(w.get("end", start + 0.08))
    if start > 10_000 or end > 10_000:
        start /= 1000.0
        end /= 1000.0
    return start, max(start + 0.01, end)


def _normalize_words(words: Any) -> List[Dict[str, Any]]:
    if isinstance(words, dict):
        words = words.get("words")
    if not isinstance(words, list):
        raise CaptionError("words.json must be a JSON list")
    out: List[Dict[str, Any]] = []
    for item in words:
        if not isinstance(item, dict):
            continue
        text = str(item.get("word", "")).strip()
        if not text:
            continue
        start, end = _word_seconds(item)
        norm = {
            "word": text,
            "start": round(start, 3),
            "end": round(end, 3),
        }
        for key in ("scene", "beat_id", "beat"):
            if key in item:
                norm[key] = item[key]
        out.append(norm)
    if not out:
        raise CaptionError("no words to caption")
    out.sort(key=lambda w: (w["start"], w["end"]))
    return out


def _split_group_key(word: Dict[str, Any], index: int,
                     words: List[Dict[str, Any]]) -> Any:
    """Return a boundary key; a change forces a new caption group."""
    for key in ("beat_id", "beat", "scene"):
        if key in word:
            return (key, word[key])
    return None


def build_groups(words: Sequence[Dict[str, Any]],
                 max_words: int = DEFAULT_MAX_WORDS) -> List[Dict[str, Any]]:
    """Group words into <= max_words phrases respecting punctuation/beats."""
    if max_words < 1 or max_words > 4:
        raise CaptionError("max_words must be between 1 and 4 (center-safe)")
    norm = _normalize_words(list(words))
    groups: List[List[Dict[str, Any]]] = []
    current: List[Dict[str, Any]] = []
    last_boundary_key = None
    for idx, word in enumerate(norm):
        boundary_key = _split_group_key(word, idx, norm)
        if current:
            boundary_key_changed = (
                boundary_key != last_boundary_key and
                (boundary_key is not None or last_boundary_key is not None))
            gap = word["start"] - current[-1]["end"]
            sentence_end = bool(re.search(r"[.!?;:…][\"')\]]*$", current[-1]["word"]))
            if (len(current) >= max_words or sentence_end or
                    boundary_key_changed or gap > 0.65):
                groups.append(current)
                current = []
        current.append(word)
        last_boundary_key = boundary_key
        if len(current) >= max_words:
            groups.append(current)
            current = []
            last_boundary_key = None
    if current:
        groups.append(current)

    out: List[Dict[str, Any]] = []
    prev_end = 0.0
    for gi, grp in enumerate(groups):
        start = max(grp[0]["start"], prev_end)
        end = max(start + 0.06, grp[-1]["end"])
        # Never overlap the next group start beyond a tiny epsilon.
        out.append({
            "index": gi + 1,
            "words": grp,
            "start": round(start, 3),
            "end": round(end, 3),
        })
        prev_end = end
    # Clamp overlaps against following groups.
    for gi in range(len(out) - 1):
        next_start = out[gi + 1]["words"][0]["start"]
        if out[gi]["end"] > next_start and next_start > out[gi]["start"] + 0.04:
            out[gi]["end"] = round(max(out[gi]["start"] + 0.04, next_start), 3)
    return out


def _hex_to_ass_bgr(color: str, default: str = "FFFFFF") -> str:
    text = str(color or "").strip().lstrip("#")
    if len(text) != 6 or any(c not in "0123456789abcdefABCDEF" for c in text):
        text = default
    rr, gg, bb = text[0:2], text[2:4], text[4:6]
    return (bb + gg + rr).upper()


def _ass_time(sec: float) -> str:
    total_cs = max(0, int(round(float(sec) * 100)))
    cs = total_cs % 100
    total_s = total_cs // 100
    s = total_s % 60
    total_m = total_s // 60
    m = total_m % 60
    h = total_m // 60
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"


def _ass_escape(text: str) -> str:
    return (str(text)
            .replace("\\", "\\\\")
            .replace("{", "\\{")
            .replace("}", "\\}")
            .replace("\n", "\\N"))


def _load_style(style: Optional[Dict[str, Any] | str | Path]) -> Dict[str, Any]:
    if style is None:
        default_path = ROOT / "styles" / "toon-explainer" / "style.json"
        if default_path.is_file():
            try:
                return json.loads(default_path.read_text(encoding="utf-8"))
            except Exception:
                return {}
        return {}
    if isinstance(style, dict):
        return style
    path = Path(style)
    if not path.is_file():
        raise CaptionError(f"style file not found: {path}")
    return json.loads(path.read_text(encoding="utf-8"))


def build_ass(
    words: Any,
    style: Optional[Dict[str, Any] | str | Path] = None,
    max_words: int = DEFAULT_MAX_WORDS,
    play_res_x: int = DEFAULT_PLAY_RES_X,
    play_res_y: int = DEFAULT_PLAY_RES_Y,
    margin_v: Optional[int] = None,
    margin_l: Optional[int] = None,
    margin_r: Optional[int] = None,
    font_name: Optional[str] = None,
) -> Dict[str, Any]:
    """Return dict with ass text, groups, and layout metadata."""
    style_dict = _load_style(style)
    palette = style_dict.get("palette") or {}
    typography = style_dict.get("typography") or {}
    accent_bgr = _hex_to_ass_bgr(palette.get("accent", "#FFD166"), "66D1FF")
    outline_bgr = _hex_to_ass_bgr(palette.get("outline", "#1B1B24"), "241B1B")
    text_bgr = "FFFFFF"

    if play_res_x <= 0 or play_res_y <= 0:
        raise CaptionError("play resolution must be positive")
    min_mv = int(math.ceil(MIN_MARGIN_V_1920 * play_res_y / 1920.0))
    min_side_l = int(math.ceil(MIN_MARGIN_SIDE_1080 * play_res_x / 1080.0))
    min_side_r = int(math.ceil(MIN_MARGIN_SIDE_1080 * play_res_x / 1080.0))
    mv = max(min_mv, int(margin_v if margin_v is not None else
                         round(DEFAULT_MARGIN_V * play_res_y / 1920.0)))
    ml = max(min_side_l, int(margin_l if margin_l is not None else
                             round(DEFAULT_MARGIN_L * play_res_x / 1080.0)))
    mr = max(min_side_r, int(margin_r if margin_r is not None else
                             round(DEFAULT_MARGIN_R * play_res_x / 1080.0)))

    font = (font_name or typography.get("font_family") or "DejaVu Sans").strip()
    font = font.replace(",", " ")
    uppercase = str(typography.get("caption_case") or "uppercase").lower() == "uppercase"
    font_size = max(28, int(round(78 * play_res_y / 1920.0)))
    outline = max(2, int(round(float(typography.get("caption_stroke_px", 4)) *
                              play_res_y / 1920.0)))
    border_style = 3 if typography.get("caption_plate", True) else 1
    # SecondaryColour = accent (active karaoke word pops in accent color).
    style_line = (
        f"Style: Caption,{font},{font_size},&H00{text_bgr},&H00{accent_bgr},"
        f"&H00{outline_bgr},&H80000000,-1,0,0,0,100,100,0,0,{border_style},"
        f"{outline},0,2,{ml},{mr},{mv},1"
    )

    norm_words = _normalize_words(words)
    groups = build_groups(norm_words, max_words=max_words)
    for grp in groups:
        if len(grp["words"]) > max_words:
            raise CaptionError("caption group exceeds max words")

    lines = [
        "[Script Info]",
        "ScriptType: v4.00+",
        "WrapStyle: 2",
        "ScaledBorderAndShadow: yes",
        f"PlayResX: {play_res_x}",
        f"PlayResY: {play_res_y}",
        "",
        "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, "
        "OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, "
        "ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, "
        "Alignment, MarginL, MarginR, MarginV, Encoding",
        style_line,
        "",
        "[Events]",
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
    ]
    for grp in groups:
        parts: List[str] = [f"{{\\fad(50,50)\\2c&H00{accent_bgr}&}}"]
        for w in grp["words"]:
            dur_cs = max(1, int(round((w["end"] - w["start"]) * 100)))
            display = w["word"].upper() if uppercase else w["word"]
            parts.append(f"{{\\kf{dur_cs}}}{_ass_escape(display)}")
        text = " ".join(parts)
        # Join words with a single space outside the word tokens so stripping
        # tags yields exactly len(group) whitespace-separated words.
        lead_tag = parts[0]
        word_chunks = []
        for w in grp["words"]:
            dur_cs = max(1, int(round((w["end"] - w["start"]) * 100)))
            display = w["word"].upper() if uppercase else w["word"]
            word_chunks.append(f"{{\\kf{dur_cs}}}{_ass_escape(display)}")
        text = lead_tag + " ".join(word_chunks)
        lines.append(
            f"Dialogue: 0,{_ass_time(grp['start'])},{_ass_time(grp['end'])},"
            f"Caption,,0,0,0,,{text}"
        )
    lines.append("")
    meta = {
        "groups": len(groups),
        "max_words": max((len(g["words"]) for g in groups), default=0),
        "margin_v": mv,
        "margin_l": ml,
        "margin_r": mr,
        "alignment": 2,
        "accent_bgr": accent_bgr,
        "font": font,
        "play_res_x": play_res_x,
        "play_res_y": play_res_y,
    }
    return {"ass": "\n".join(lines), "groups": groups, "meta": meta}


def build_captions(
    words_path: str | Path,
    out_path: str | Path,
    style: Optional[Dict[str, Any] | str | Path] = None,
    max_words: int = DEFAULT_MAX_WORDS,
    play_res_x: int = DEFAULT_PLAY_RES_X,
    play_res_y: int = DEFAULT_PLAY_RES_Y,
    margin_v: Optional[int] = None,
    margin_l: Optional[int] = None,
    margin_r: Optional[int] = None,
) -> Dict[str, Any]:
    words = json.loads(Path(words_path).read_text(encoding="utf-8"))
    result = build_ass(
        words, style=style, max_words=max_words,
        play_res_x=play_res_x, play_res_y=play_res_y,
        margin_v=margin_v, margin_l=margin_l, margin_r=margin_r)
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(result["ass"], encoding="utf-8")
    meta = dict(result["meta"])
    meta["out"] = str(out)
    return meta


def main(argv: Optional[list] = None) -> int:
    parser = argparse.ArgumentParser(description="V3 center-safe <=4-word ASS captions")
    parser.add_argument("--words", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--style", default=None)
    parser.add_argument("--max-words", type=int, default=DEFAULT_MAX_WORDS)
    parser.add_argument("--play-res-x", type=int, default=DEFAULT_PLAY_RES_X)
    parser.add_argument("--play-res-y", type=int, default=DEFAULT_PLAY_RES_Y)
    parser.add_argument("--margin-v", type=int, default=None)
    parser.add_argument("--margin-l", type=int, default=None)
    parser.add_argument("--margin-r", type=int, default=None)
    args = parser.parse_args(argv)
    try:
        meta = build_captions(
            args.words, args.out, style=args.style, max_words=args.max_words,
            play_res_x=args.play_res_x, play_res_y=args.play_res_y,
            margin_v=args.margin_v, margin_l=args.margin_l, margin_r=args.margin_r)
        print(
            "CAPTIONS_OK groups=%d max_words=%d margin_v=%d margin_l=%d "
            "margin_r=%d accent=%s out=%s" % (
                meta["groups"], meta["max_words"], meta["margin_v"],
                meta["margin_l"], meta["margin_r"], meta["accent_bgr"], meta["out"]))
        return 0
    except Exception as exc:  # noqa: BLE001 - CLI boundary
        print(f"CAPTIONS_FAIL: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
