#!/usr/bin/env python3
"""visual_critic.py -- Phase V4 contact-sheet multi-agent visual critic.

Builds ONE compact labeled contact-sheet PNG from rendered per-scene MP4s
(mid-scene keyframe + zoomed character-region crop per scene) so the optional
vision director costs only 1-2 image calls.

Layer A (deterministic, $0): ffmpeg raw-frame RGB variance (flat/blank),
start->mid->end motion MAD (frozen scene), locked-palette color distance.

Layer B (optional): when GEMINI_API_KEY is set and --vision is passed, sends
contact_sheet.png + estilo.md to Gemini Vision as a strict Animation Director;
offline/CI runs skip this layer gracefully.

Bounded repair loop (max 2 rounds): applies deterministic suggested_fixes to
the failed scenes only (expression bounce + camera boost, then fallback
preset) and invokes render_pipeline.py --scene-id <bad_id> so passing scene
MP4 segments stay byte-identical, then rebuilds contact_sheet.png.
"""

from __future__ import annotations

import argparse
import base64
import json
import math
import os
import re
import shutil
import struct
import subprocess
import sys
import time
import urllib.request
import zlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

RENDER_PIPELINE = HERE / "render_pipeline.py"
MAX_ROUNDS_DEFAULT = 2
CELL_MAX = 200
LABEL_H = 20
ZOOM_SIZE = 72
GAP = 8
ANALYSIS_SIZE = 64
FLAT_VARIANCE_THRESHOLD = 42.0
MOTION_MAD_THRESHOLD = 0.35
PALETTE_MAX_DIST = 110.0

_FONT: Dict[str, Tuple[str, ...]] = {
    "A": ("010", "101", "111", "101", "101"),
    "B": ("110", "101", "110", "101", "110"),
    "C": ("011", "100", "100", "100", "011"),
    "D": ("110", "101", "101", "101", "110"),
    "E": ("111", "100", "110", "100", "111"),
    "F": ("111", "100", "110", "100", "100"),
    "G": ("011", "100", "101", "101", "011"),
    "H": ("101", "101", "111", "101", "101"),
    "I": ("111", "010", "010", "010", "111"),
    "J": ("001", "001", "001", "101", "010"),
    "K": ("101", "101", "110", "101", "101"),
    "L": ("100", "100", "100", "100", "111"),
    "M": ("101", "111", "111", "101", "101"),
    "N": ("101", "111", "111", "111", "101"),
    "O": ("010", "101", "101", "101", "010"),
    "P": ("110", "101", "110", "100", "100"),
    "Q": ("010", "101", "101", "111", "011"),
    "R": ("110", "101", "110", "101", "101"),
    "S": ("011", "100", "010", "001", "110"),
    "T": ("111", "010", "010", "010", "010"),
    "U": ("101", "101", "101", "101", "111"),
    "V": ("101", "101", "101", "101", "010"),
    "W": ("101", "101", "111", "111", "101"),
    "X": ("101", "101", "010", "101", "101"),
    "Y": ("101", "101", "010", "010", "010"),
    "Z": ("111", "001", "010", "100", "111"),
    "0": ("111", "101", "101", "101", "111"),
    "1": ("010", "110", "010", "010", "111"),
    "2": ("110", "001", "010", "100", "111"),
    "3": ("110", "001", "010", "001", "110"),
    "4": ("101", "101", "111", "001", "001"),
    "5": ("111", "100", "110", "001", "110"),
    "6": ("011", "100", "111", "101", "111"),
    "7": ("111", "001", "010", "010", "010"),
    "8": ("111", "101", "111", "101", "111"),
    "9": ("111", "101", "111", "001", "110"),
    "-": ("000", "000", "111", "000", "000"),
    "_": ("000", "000", "000", "000", "111"),
    "#": ("101", "111", "101", "111", "101"),
    " ": ("000", "000", "000", "000", "000"),
}


class CriticError(RuntimeError):
    """Raised when the visual critic cannot inspect or repair a render."""


@dataclass
class CriticVerdict:
    passed: bool
    score: float = 0.0
    reasons: List[str] = field(default_factory=list)
    metrics: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {"passed": self.passed, "score": self.score,
                "reasons": list(self.reasons), "metrics": dict(self.metrics)}


def _ffmpeg() -> str:
    path = shutil.which("ffmpeg")
    if not path:
        raise CriticError("ffmpeg is required for visual_critic")
    return path


def _parse_rate(value: Any, fallback: float = 24.0) -> float:
    text = str(value or "").strip()
    if "/" in text:
        num_s, den_s = text.split("/", 1)
        try:
            num, den = float(num_s), float(den_s)
            if num > 0 and den > 0:
                return num / den
        except ValueError:
            pass
    try:
        val = float(text)
        return val if val > 0 else fallback
    except ValueError:
        return fallback


def _probe(path: Path) -> Dict[str, Any]:
    ffprobe = shutil.which("ffprobe")
    if not ffprobe:
        raise CriticError("ffprobe is required for visual_critic")
    res = subprocess.run([
        ffprobe, "-v", "error", "-print_format", "json",
        "-show_streams", "-show_format", str(path),
    ], capture_output=True, text=True)
    if res.returncode != 0:
        raise CriticError("ffprobe failed for %s" % path)
    data = json.loads(res.stdout or "{}")
    for st in data.get("streams", []):
        if st.get("codec_type") == "video":
            dur = 0.0
            for candidate in (st.get("duration"), (data.get("format") or {}).get("duration")):
                try:
                    dur = float(candidate)
                    if dur > 0:
                        break
                except (TypeError, ValueError):
                    continue
            fps = _parse_rate(st.get("r_frame_rate") or st.get("avg_frame_rate") or "", 24.0)
            return {"width": int(st.get("width") or 0),
                    "height": int(st.get("height") or 0), "duration": dur,
                    "fps": fps}
    raise CriticError("no video stream in %s" % path)


def _extract_rgb(path: Path, t: float, width: int, height: int,
                 vf: Optional[str] = None) -> bytes:
    vf = vf or "scale=%d:%d" % (width, height)
    cmd = [
        _ffmpeg(), "-hide_banner", "-loglevel", "error", "-ss", "%.3f" % max(0.0, t),
        "-i", str(path), "-frames:v", "1", "-vf", vf,
        "-f", "rawvideo", "-pix_fmt", "rgb24", "-",
    ]
    res = subprocess.run(cmd, capture_output=True)
    need = width * height * 3
    if res.returncode != 0 or len(res.stdout) < need:
        raise CriticError("frame extraction failed: %s (%s)" % (
            path, (res.stderr or b"").decode("utf-8", "replace")[:160]))
    return res.stdout[:need]


def _variance(frame: bytes) -> float:
    """Spatial luminance variance: any solid/flat color scores 0."""
    vals = _luma(frame)
    if not vals:
        return 0.0
    mean = sum(vals) / len(vals)
    return sum((v - mean) ** 2 for v in vals) / len(vals)


def _luma(frame: bytes) -> List[float]:
    out = []
    for i in range(0, len(frame), 3):
        out.append(0.299 * frame[i] + 0.587 * frame[i + 1] + 0.114 * frame[i + 2])
    return out


def _mad(a: bytes, b: bytes) -> float:
    la, lb = _luma(a), _luma(b)
    if not la:
        return 0.0
    return sum(abs(x - y) for x, y in zip(la, lb)) / len(la)


def _palette_rgb(style: Optional[Dict[str, Any]]) -> List[Tuple[int, int, int]]:
    palette = (style or {}).get("palette") or {}
    out: List[Tuple[int, int, int]] = []
    for value in palette.values():
        m = re.fullmatch(r"#?([0-9a-fA-F]{6})", str(value).strip())
        if m:
            h = m.group(1)
            out.append((int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)))
    return out


def _palette_distance(frame: bytes, palette: Sequence[Tuple[int, int, int]]) -> float:
    if not palette:
        return 0.0
    bins: Dict[Tuple[int, int, int], int] = {}
    for i in range(0, len(frame) - 2, 3):
        key = (frame[i] >> 4, frame[i + 1] >> 4, frame[i + 2] >> 4)
        bins[key] = bins.get(key, 0) + 1
    top = sorted(bins.items(), key=lambda kv: kv[1], reverse=True)[:10]
    total = float(sum(c for _k, c in top)) or 1.0
    acc = 0.0
    for (qr, qg, qb), count in top:
        r, g, b = qr * 16 + 8, qg * 16 + 8, qb * 16 + 8
        best = min(math.sqrt((r - pr) ** 2 + (g - pg) ** 2 + (b - pb) ** 2)
                   for pr, pg, pb in palette)
        acc += best * count
    return acc / total


def analyze_video_frames(path: Path, duration: float, style: Optional[Dict[str, Any]] = None,
                         times: Optional[Sequence[float]] = None) -> Dict[str, Any]:
    """Layer A deterministic metrics for one video/scene segment."""
    info = _probe(path)
    actual_dur = float(info.get("duration") or 0.0)
    dur = max(0.1, actual_dur if actual_dur > 0 else float(duration or 1.0))
    fps = float(info.get("fps") or 24.0)
    frame = 1.0 / fps if fps > 0 else 1.0 / 24.0
    # Keep seeks strictly before the last frame start (input -ss drops frames
    # whose pts is earlier than the target), so short scenes stay robust.
    last_safe = max(0.0, dur - 1.75 * frame)
    if times:
        picks = [max(0.0, min(float(t), last_safe)) for t in times]
    else:
        picks = [min(dur * 0.15, last_safe), min(dur * 0.5, last_safe),
                 min(dur * 0.85, last_safe)]
    frames = [_extract_rgb(path, t, ANALYSIS_SIZE, ANALYSIS_SIZE) for t in picks]
    mid = frames[len(frames) // 2]
    var = _variance(mid)
    motion = max((_mad(frames[0], frames[1]), _mad(frames[1], frames[-1])))
    palette = _palette_rgb(style)
    pdist = _palette_distance(mid, palette) if palette else 0.0
    issues: List[str] = []
    if var < FLAT_VARIANCE_THRESHOLD:
        issues.append("flat_or_blank(var=%.1f)" % var)
    if motion < MOTION_MAD_THRESHOLD:
        issues.append("missing_motion(mad=%.2f)" % motion)
    if palette and pdist > PALETTE_MAX_DIST:
        issues.append("palette_mismatch(dist=%.1f)" % pdist)
    return {
        "variance": round(var, 2),
        "motion_mad": round(motion, 3),
        "palette_distance": round(pdist, 2),
        "issues": issues,
    }


def critique(video_path: str, contact_sheet: Optional[str] = None) -> CriticVerdict:
    """Single-video deterministic critique (V4 legacy compatibility helper)."""
    path = Path(video_path)
    if not path.is_file():
        raise CriticError("video not found: %s" % path)
    info = _probe(path)
    metrics = analyze_video_frames(path, info["duration"])
    passed = not metrics["issues"]
    return CriticVerdict(
        passed=passed, score=100.0 if passed else 20.0,
        reasons=list(metrics["issues"]), metrics=metrics)


# ---------------------------------------------------------------------------
# Contact sheet (pure-Python PNG)
# ---------------------------------------------------------------------------


def _write_png(path: Path, canvas: bytearray, width: int, height: int) -> None:
    def chunk(kind: bytes, body: bytes) -> bytes:
        return (struct.pack(">I", len(body)) + kind + body +
                struct.pack(">I", zlib.crc32(kind + body) & 0xFFFFFFFF))
    raw = bytearray()
    stride = width * 3
    for y in range(height):
        raw.append(0)
        raw.extend(canvas[y * stride:(y + 1) * stride])
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    data = (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) +
            chunk(b"IDAT", zlib.compress(bytes(raw), 6)) + chunk(b"IEND", b""))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def _rect(canvas: bytearray, w: int, h: int, x0: int, y0: int, rw: int, rh: int,
          color: Tuple[int, int, int]) -> None:
    r, g, b = color
    for y in range(max(0, y0), min(h, y0 + rh)):
        base = y * w * 3
        for x in range(max(0, x0), min(w, x0 + rw)):
            i = base + x * 3
            canvas[i], canvas[i + 1], canvas[i + 2] = r, g, b


def _blit(canvas: bytearray, w: int, h: int, x0: int, y0: int,
          src: bytes, sw: int, sh: int) -> None:
    for y in range(sh):
        dy = y0 + y
        if dy < 0 or dy >= h:
            continue
        row = y * sw * 3
        for x in range(sw):
            dx = x0 + x
            if dx < 0 or dx >= w:
                continue
            si = row + x * 3
            di = (dy * w + dx) * 3
            canvas[di:di + 3] = src[si:si + 3]


def _draw_text(canvas: bytearray, w: int, h: int, x: int, y: int,
               text: str, scale: int = 2) -> None:
    cx = x
    for ch in str(text).upper():
        glyph = _FONT.get(ch, _FONT[" "])
        for gy, row in enumerate(glyph):
            for gx, bit in enumerate(row):
                if bit == "1":
                    _rect(canvas, w, h, cx + gx * scale, y + gy * scale,
                          scale, scale, (245, 245, 250))
        cx += 4 * scale


def build_contact_sheet(segments: Sequence[Dict[str, Any]], out_png: Path) -> str:
    """Stitch mid keyframes + zoomed character crops into one labeled grid."""
    if not segments:
        raise CriticError("no segments for contact sheet")
    frames: List[Dict[str, Any]] = []
    for seg in segments:
        path = Path(seg["path"])
        dur = max(0.1, float(seg.get("duration") or 1.0))
        info = seg.get("video") or _probe(path)
        actual_dur = float(info.get("duration") or dur)
        fps = float(info.get("fps") or 24.0)
        frame = 1.0 / fps if fps > 0 else 1.0 / 24.0
        safe_mid = max(0.0, actual_dur - 1.75 * frame) if actual_dur > 0 else 0.0
        mid = min(dur * 0.5, safe_mid) if safe_mid > 0 else 0.0
        w, h = max(1, int(info["width"])), max(1, int(info["height"]))
        if h >= w:
            ch = CELL_MAX
            cw = max(1, int(round(CELL_MAX * w / h)))
        else:
            cw = CELL_MAX
            ch = max(1, int(round(CELL_MAX * h / w)))
        main_vf = "scale=%d:%d" % (cw, ch)
        zoom_vf = ("crop=trunc(iw*0.54/2)*2:trunc(ih*0.42/2)*2:"
                   "trunc(iw*0.23):trunc(ih*0.58),"
                   "scale=%d:%d" % (ZOOM_SIZE, ZOOM_SIZE))
        try:
            main = _extract_rgb(path, mid, cw, ch, main_vf)
        except CriticError:
            main = bytes([20, 20, 28]) * (cw * ch)
        try:
            zoom = _extract_rgb(path, mid, ZOOM_SIZE, ZOOM_SIZE, zoom_vf)
        except CriticError:
            zoom = main[:ZOOM_SIZE * ZOOM_SIZE * 3].ljust(ZOOM_SIZE * ZOOM_SIZE * 3, b"\x14")
        frames.append({"id": str(seg["id"]), "main": main, "zoom": zoom,
                       "cw": cw, "ch": ch, "issues": seg.get("issues") or []})
    max_cols = 6
    cols = min(max_cols, len(frames))
    rows = int(math.ceil(len(frames) / float(cols)))
    cw = max(f["cw"] for f in frames)
    ch = max(f["ch"] for f in frames)
    label_w = max(70, len(max(str(f["id"]) for f in frames)) * 8 + 14)
    block_w = max(cw, label_w, ZOOM_SIZE) + GAP
    block_h = LABEL_H + ch + GAP + ZOOM_SIZE + GAP
    sheet_w = GAP + cols * block_w
    sheet_h = GAP + rows * block_h
    canvas = bytearray([18, 18, 24] * (sheet_w * sheet_h))
    for idx, fr in enumerate(frames):
        r, c = divmod(idx, cols)
        bx = GAP + c * block_w
        by = GAP + r * block_h
        status = "X" if fr["issues"] else "OK"
        _draw_text(canvas, sheet_w, sheet_h, bx + 2, by + 3,
                   "S%s %s" % (fr["id"], status), 2)
        my = by + LABEL_H
        _blit(canvas, sheet_w, sheet_h, bx, my, fr["main"], fr["cw"], fr["ch"])
        zx = bx + max(0, (cw - ZOOM_SIZE) // 2)
        _blit(canvas, sheet_w, sheet_h, zx, my + ch + GAP, fr["zoom"],
              ZOOM_SIZE, ZOOM_SIZE)
    _write_png(out_png, canvas, sheet_w, sheet_h)
    return str(out_png)


# ---------------------------------------------------------------------------
# Layer B: optional Vision Director
# ---------------------------------------------------------------------------


VISION_PROMPT_CHAR_BUDGET = 7500


def build_vision_prompt(estilo_md: str, skill_md: str = "",
                        scene_ids: Sequence[str] = ()) -> str:
    """Build a compact Animation Director prompt (estilo + SKILL.md capped)."""
    estilo = " ".join(str(estilo_md or "").split())[:3000]
    skill = " ".join(str(skill_md or "").split())[:3000]
    scene_list = ", ".join("S%s" % x for x in scene_ids)
    parts = [
        "You are a strict Animation Director. Review this contact sheet "
        "(per scene: mid-frame plus zoomed character crop, labeled S<id>). "
        "Check outline contrast, floor shadow, expression match and caption "
        "safe-zone.",
        "Scene ids: %s." % (scene_list or "(see labels)"),
        "Style guide (estilo.md): " + estilo,
    ]
    if skill:
        parts.append("Channel skill pack (SKILL.md): " + skill)
    parts.append(
        "Return strict JSON only: {\"passed\": bool, "
        "\"failed_scene_ids\": [string ids], \"suggested_fixes\": [string], "
        "\"notes\": string}.")
    prompt = "\n\n".join(parts)
    if len(prompt) > VISION_PROMPT_CHAR_BUDGET:
        prompt = prompt[:VISION_PROMPT_CHAR_BUDGET]
    return prompt


def _vision_critic(contact_sheet: Path, estilo_md: str,
                   scene_ids: Sequence[str],
                   skill_md: str = "") -> Dict[str, Any]:
    key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not key:
        return {"status": "skipped", "reason": "no GEMINI_API_KEY"}
    model = os.environ.get("ARTGEN_V4_VISION_MODEL", "gemini-2.5-flash").strip()
    prompt = build_vision_prompt(estilo_md, skill_md=skill_md, scene_ids=scene_ids)
    try:
        image_b64 = base64.b64encode(contact_sheet.read_bytes()).decode("ascii")
        body = {
            "contents": [{"parts": [
                {"text": prompt},
                {"inline_data": {"mime_type": "image/png", "data": image_b64}},
            ]}],
            "generationConfig": {"temperature": 0.0, "responseMimeType": "application/json"},
        }
        url = ("https://generativelanguage.googleapis.com/v1beta/models/"
               "%s:generateContent?key=%s" % (model, key))
        req = urllib.request.Request(
            url, data=json.dumps(body).encode("utf-8"),
            headers={"Content-Type": "application/json"}, method="POST")
        with urllib.request.urlopen(req, timeout=45) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
        texts = []
        for cand in payload.get("candidates", []) or []:
            for part in ((cand.get("content") or {}).get("parts") or []):
                if "text" in part:
                    texts.append(str(part["text"]))
        raw = "\n".join(texts).strip()
        m = re.search(r"\{.*\}", raw, re.S)
        parsed = json.loads(m.group(0)) if m else {}
        known = set(str(x) for x in scene_ids)
        failed = [str(x) for x in parsed.get("failed_scene_ids", []) if str(x) in known]
        if not parsed.get("passed", True) and not failed:
            failed = []
        return {
            "status": "ok",
            "model": model,
            "passed": bool(parsed.get("passed", not failed)),
            "failed_scene_ids": failed,
            "suggested_fixes": [str(x) for x in parsed.get("suggested_fixes", [])],
            "notes": str(parsed.get("notes", ""))[:600],
        }
    except Exception as exc:  # noqa: BLE001 - offline vision must never break CI
        return {"status": "skipped", "reason": "vision_error: %s" % str(exc)[:120]}


# ---------------------------------------------------------------------------
# Repair suggestions
# ---------------------------------------------------------------------------


def _vocab(library_dir: Optional[Path]) -> Dict[str, List[str]]:
    try:
        import script_director as sd  # local import to avoid hard dependency
        manifest = sd.load_library_manifest(library_dir)
        return sd.library_vocab(manifest)
    except Exception:
        return {
            "characters": ["inventor", "narrator_host", "guard"],
            "props": ["briefcase", "chart_card", "coin", "magnifying_glass"],
            "brows": ["raised", "happy", "angry", "neutral"],
            "mouths": ["open_shock", "smile", "talk_o", "neutral"],
            "gazes": ["center", "left", "right", "up"],
        }


def _default_expressions(dur: float, brow: str, mouth: str, gaze: str) -> List[Dict[str, Any]]:
    bounce = round(max(0.08, min(max(0.1, dur - 0.06), dur * 0.45)), 3)
    return [
        {"at": 0.0, "expression": "neutral", "brow": brow, "mouth": mouth, "gaze": gaze},
        {"at": bounce, "expression": "happy", "brow": "happy",
         "mouth": "talk_o" if mouth != "smile" else "smile", "gaze": "center"},
    ]


def apply_suggested_fixes(scenes_doc: Any, failed_ids: Sequence[str],
                          round_index: int,
                          library_dir: Optional[Path] = None) -> Dict[str, Any]:
    """Mutate failed scenes only; return per-scene applied fix descriptions."""
    scenes = scenes_doc.get("scenes") if isinstance(scenes_doc, dict) else scenes_doc
    if not isinstance(scenes, list):
        raise CriticError("scenes document missing scenes list")
    vocab = _vocab(library_dir)
    chars = vocab["characters"] or ["inventor"]
    props = vocab["props"] or ["coin"]
    targets = set(str(x) for x in failed_ids)
    applied: Dict[str, Any] = {}
    for idx, scene in enumerate(scenes):
        sid = str(scene.get("id", idx + 1))
        if sid not in targets:
            continue
        dur = max(0.2, float(scene.get("duration", 1.0) or 1.0))
        fixes: List[str] = []
        if round_index <= 0:
            cam = scene.get("camera") if isinstance(scene.get("camera"), dict) else {}
            cam["zoom"] = round(min(1.7, max(1.14, float(cam.get("zoom", 1.0)) * 1.18)), 3)
            cam["pan_x"] = round(max(-0.12, min(0.12, float(cam.get("pan_x", 0.0)) + (0.035 if idx % 2 == 0 else -0.035))), 3)
            cam["pan_y"] = round(max(-0.12, min(0.12, float(cam.get("pan_y", 0.0)) + 0.02)), 3)
            scene["camera"] = cam
            fixes.append("camera_boost(zoom=%.2f)" % cam["zoom"])
            chs = scene.get("characters")
            if not isinstance(chs, list) or not chs:
                chs = [{"character": chars[idx % len(chars)], "x": 0.5, "y": 0.82,
                        "scale": 0.86}]
                scene["characters"] = chs
            for ci, ch in enumerate(chs):
                if not isinstance(ch, dict):
                    continue
                if str(ch.get("character") or "") not in chars:
                    ch["character"] = chars[(idx + ci) % len(chars)]
                mouth = str(ch.get("mouth") or "talk_o")
                if mouth not in vocab["mouths"]:
                    mouth = "talk_o"
                brow = str(ch.get("brow") or "raised")
                if brow not in vocab["brows"]:
                    brow = "raised"
                gaze = str(ch.get("gaze") or "left")
                if gaze not in vocab["gazes"]:
                    gaze = "left"
                ch["expression"] = "neutral"
                ch["brow"], ch["mouth"], ch["gaze"] = brow, mouth, gaze
                ch["expressions"] = _default_expressions(dur, brow, mouth, gaze)
            fixes.append("expression_bounce_boost")
            if not scene.get("props"):
                scene["props"] = [{"name": props[idx % len(props)],
                                   "x": 0.78, "y": 0.56, "scale": 0.70}]
            if str(scene.get("transition") or "none") == "none":
                scene["transition"] = "slide"
                scene["transition_sec"] = 0.18
            fixes.append("prop_and_transition_ensure")
        else:
            # Round 2 fallback preset: guaranteed animatable palette-safe scene.
            cid = chars[idx % len(chars)]
            pid = props[idx % len(props)]
            back = ["studio", "stage", "city", "hills"][idx % 4]
            scene["background"] = back
            scene["ground"] = True
            scene["transition"] = "slide"
            scene["transition_sec"] = 0.2
            scene["camera"] = {"zoom": 1.28, "pan_x": 0.05 if idx % 2 == 0 else -0.05,
                               "pan_y": 0.02}
            scene["characters"] = [{
                "character": cid, "x": 0.5, "y": 0.82, "scale": 0.88,
                "expression": "neutral", "brow": "raised", "mouth": "talk_o",
                "gaze": "center",
                "expressions": _default_expressions(dur, "raised", "talk_o", "center"),
            }]
            scene["props"] = [{"name": pid, "x": 0.78, "y": 0.56, "scale": 0.72}]
            fixes.append("fallback_preset(%s,%s,%s)" % (back, cid, pid))
        applied[sid] = fixes
    return applied


# ---------------------------------------------------------------------------
# Evaluation + bounded repair loop
# ---------------------------------------------------------------------------


def _load_scenes_doc(scenes_path: Path) -> Dict[str, Any]:
    data = json.loads(scenes_path.read_text(encoding="utf-8"))
    if isinstance(data, list):
        return {"scenes": data}
    if not isinstance(data, dict) or not isinstance(data.get("scenes"), list):
        raise CriticError("scenes file must contain a scenes list: %s" % scenes_path)
    return data


def _segment_path(segments_dir: Path, sid: str) -> Path:
    for name in ("scene_%s.mp4" % sid, "segment_%s.mp4" % sid, "%s.mp4" % sid):
        p = segments_dir / name
        if p.is_file():
            return p
    return segments_dir / ("scene_%s.mp4" % sid)


def evaluate_scenes(scenes_doc: Dict[str, Any], segments_dir: Optional[Path],
                    video_path: Optional[Path], style: Optional[Dict[str, Any]],
                    vision: bool = False, contacto_sheet: Optional[Path] = None,
                    estilo_md: str = "", skill_md: str = "") -> Dict[str, Any]:
    scenes = scenes_doc.get("scenes") or []
    if not scenes:
        raise CriticError("no scenes to critique")
    seg_entries: List[Dict[str, Any]] = []
    scene_reports: Dict[str, Any] = {}
    failed: List[str] = []
    cumulative = 0.0
    for idx, scene in enumerate(scenes):
        sid = str(scene.get("id", idx + 1))
        dur = max(0.05, float(scene.get("duration", 1.0) or 1.0))
        if segments_dir is not None:
            path = _segment_path(segments_dir, sid)
            if not path.is_file():
                raise CriticError("scene segment missing: %s" % path)
            times = None
        else:
            if video_path is None or not video_path.is_file():
                raise CriticError("must provide --segments-dir or --video")
            path = video_path
            start = float(scene.get("time_start", cumulative))
            end = float(scene.get("time_end", start + dur))
            times = [start + (end - start) * 0.15, start + (end - start) * 0.5,
                     start + (end - start) * 0.85]
            cumulative += dur
        metrics = analyze_video_frames(path, dur, style, times=times)
        issues = list(metrics["issues"])
        if issues:
            failed.append(sid)
        scene_reports[sid] = {
            "scene_id": sid,
            "segment": str(path),
            "duration": round(dur, 3),
            "issues": issues,
            "metrics": metrics,
        }
        seg_entries.append({"id": sid, "path": path, "duration": dur, "issues": issues})

    sheet_path = contacto_sheet
    if sheet_path is not None:
        build_contact_sheet(seg_entries, sheet_path)

    vision_res: Dict[str, Any] = {"status": "disabled"}
    if vision:
        if sheet_path is None:
            vision_res = {"status": "skipped", "reason": "contact sheet missing"}
        else:
            vision_res = _vision_critic(sheet_path, estilo_md, list(scene_reports),
                                        skill_md=skill_md)
            if vision_res.get("status") == "ok":
                for sid in vision_res.get("failed_scene_ids", []):
                    if sid in scene_reports and sid not in failed:
                        failed.append(sid)
                        scene_reports[sid]["issues"].append(
                            "vision_failed: " + (vision_res.get("notes") or "director"))
    return {
        "passed": not failed,
        "failed_scene_ids": failed,
        "scenes": scene_reports,
        "segments": seg_entries,
        "vision": vision_res,
        "suggested_fixes": (
            [] if not failed else
            ["camera_boost+expression_bounce for scene " + s for s in failed]
        ),
    }


def _run_repair(scenes_path: Path, failed_ids: Sequence[str], round_index: int,
                work_dir: Path, repair_video: Path, width: int, height: int,
                fps: int, style_path: Optional[Path], library_dir: Optional[Path],
                audio: Optional[Path], captions: Optional[Path],
                library_for_vocab: Optional[Path]) -> List[Dict[str, Any]]:
    scenes_doc = _load_scenes_doc(scenes_path)
    applied = apply_suggested_fixes(scenes_doc, failed_ids, round_index,
                                    library_for_vocab or library_dir)
    if not applied:
        return []
    scenes_path.write_text(json.dumps(scenes_doc, indent=2) + "\n", encoding="utf-8")
    log: List[Dict[str, Any]] = []
    for sid in failed_ids:
        cmd = [
            sys.executable, str(RENDER_PIPELINE), "--scenes", str(scenes_path),
            "--work-dir", str(work_dir), "--scene-id", str(sid),
            "--final-out", str(repair_video), "--width", str(width),
            "--height", str(height), "--fps", str(fps),
        ]
        if style_path:
            cmd += ["--style", str(style_path)]
        if library_dir:
            cmd += ["--library", str(library_dir)]
        if audio:
            cmd += ["--audio", str(audio)]
        if captions:
            cmd += ["--captions", str(captions)]
        started = time.perf_counter()
        res = subprocess.run(cmd, capture_output=True, text=True)
        elapsed = round(time.perf_counter() - started, 3)
        if res.returncode != 0:
            raise CriticError("selective re-render failed for scene %s: %s" % (
                sid, (res.stderr or res.stdout or "").strip()[:300]))
        log.append({"round": round_index + 1, "scene_id": str(sid),
                    "segment": "scene_%s.mp4" % sid,
                    "fixes": applied.get(str(sid), []), "elapsed_sec": elapsed})
    return log


def run_critic(
    scenes_path: Path,
    out_dir: Path,
    segments_dir: Optional[Path] = None,
    video_path: Optional[Path] = None,
    work_dir: Optional[Path] = None,
    width: int = 1080,
    height: int = 1920,
    fps: int = 24,
    style_path: Optional[Path] = None,
    library_dir: Optional[Path] = None,
    audio: Optional[Path] = None,
    captions: Optional[Path] = None,
    repair_video: Optional[Path] = None,
    scenes_out: Optional[Path] = None,
    estilo_path: Optional[Path] = None,
    skill_md_path: Optional[Path] = None,
    max_rounds: int = MAX_ROUNDS_DEFAULT,
    vision: bool = False,
    repair: bool = True,
    update_scenes: bool = False,
) -> Dict[str, Any]:
    started = time.perf_counter()
    out_dir.mkdir(parents=True, exist_ok=True)
    style: Optional[Dict[str, Any]] = None
    if style_path and style_path.is_file():
        style = json.loads(style_path.read_text(encoding="utf-8"))
    estilo_md = ""
    if estilo_path and estilo_path.is_file():
        estilo_md = estilo_path.read_text(encoding="utf-8")
    elif style_path and (style_path.parent / "estilo.md").is_file():
        estilo_md = (style_path.parent / "estilo.md").read_text(encoding="utf-8")
    skill_md = ""
    if skill_md_path:
        sp = Path(skill_md_path)
        if sp.is_dir():
            sp = sp / "SKILL.md"
        if sp.is_file():
            skill_md = sp.read_text(encoding="utf-8")

    original_scenes = scenes_path.read_text(encoding="utf-8")
    doc = _load_scenes_doc(scenes_path)
    doc_before = json.dumps(doc, sort_keys=True)
    working_scenes = out_dir / "scenes_working.json"
    working_scenes.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
    contact_sheet = out_dir / "contact_sheet.png"
    max_rounds = max(0, min(MAX_ROUNDS_DEFAULT, int(max_rounds)))
    rounds_used = 0
    history: List[Dict[str, Any]] = []
    eval_res = evaluate_scenes(doc, segments_dir, video_path, style,
                               vision=vision, contacto_sheet=contact_sheet,
                               estilo_md=estilo_md, skill_md=skill_md)
    initial_failed = list(eval_res["failed_scene_ids"])
    can_repair = bool(repair and segments_dir is not None and
                      work_dir is not None and repair_video is not None)
    while eval_res["failed_scene_ids"] and rounds_used < max_rounds and can_repair:
        try:
            fixes_log = _run_repair(
                working_scenes, eval_res["failed_scene_ids"], rounds_used,
                work_dir, repair_video, width, height, fps,
                style_path, library_dir, audio, captions, library_dir)
        except CriticError as exc:
            history.append({"round": rounds_used + 1,
                            "error": str(exc),
                            "failed_scene_ids": list(eval_res["failed_scene_ids"])})
            raise
        rounds_used += 1
        history.append({
            "round": rounds_used,
            "failed_scene_ids": list(eval_res["failed_scene_ids"]),
            "rerendered_scene_ids": [x["scene_id"] for x in fixes_log],
            "fixes": fixes_log,
        })
        doc = _load_scenes_doc(working_scenes)
        eval_res = evaluate_scenes(doc, segments_dir, video_path, style,
                                   vision=vision, contacto_sheet=contact_sheet,
                                   estilo_md=estilo_md, skill_md=skill_md)
    elapsed = round(time.perf_counter() - started, 3)
    report: Dict[str, Any] = {
        "passed": bool(eval_res["passed"]),
        "rounds_used": rounds_used,
        "max_rounds": max_rounds,
        "failed_scene_ids": list(eval_res["failed_scene_ids"]),
        "initial_failed_scene_ids": initial_failed,
        "suggested_fixes": list(eval_res["suggested_fixes"]),
        "contact_sheet": str(contact_sheet),
        "grid": {
            "scenes": len(eval_res["scenes"]),
            "cells": "mid_keyframe+zoomed_character_crop",
            "vision_calls": 1 if eval_res["vision"].get("status") == "ok" else 0,
        },
        "layers": {
            "deterministic": {
                "flat_variance_threshold": FLAT_VARIANCE_THRESHOLD,
                "motion_mad_threshold": MOTION_MAD_THRESHOLD,
                "palette_max_dist": PALETTE_MAX_DIST,
                "scenes": eval_res["scenes"],
            },
            "vision": eval_res["vision"],
        },
        "repair_history": history,
        "scenes_changed": json.dumps(doc, sort_keys=True) != doc_before,
        "elapsed_sec": elapsed,
        "scenes_path": str(scenes_path),
    }
    (out_dir / "critic_report.json").write_text(
        json.dumps(report, indent=2) + "\n", encoding="utf-8")
    final_scenes_path = scenes_out or out_dir / "scenes_repaired.json"
    final_scenes_path.parent.mkdir(parents=True, exist_ok=True)
    final_scenes_path.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
    report["scenes_repaired"] = str(final_scenes_path)
    if update_scenes or report["scenes_changed"]:
        # Only overwrite the working scenes when requested; always keep backup.
        if update_scenes:
            backup = scenes_path.with_suffix(scenes_path.suffix + ".orig")
            if not backup.exists():
                backup.write_text(original_scenes, encoding="utf-8")
            scenes_path.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
    (out_dir / "critic_report.json").write_text(
        json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return report


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="V4 contact-sheet visual critic")
    parser.add_argument("--scenes", required=True)
    parser.add_argument("--segments-dir", default=None)
    parser.add_argument("--video", default=None)
    parser.add_argument("--out-dir", default="out/critic")
    parser.add_argument("--work-dir", default=None)
    parser.add_argument("--out-video", default=None)
    parser.add_argument("--scenes-out", default=None)
    parser.add_argument("--update-scenes", action="store_true")
    parser.add_argument("--width", type=int, default=1080)
    parser.add_argument("--height", type=int, default=1920)
    parser.add_argument("--fps", type=int, default=24)
    parser.add_argument("--style", default=None)
    parser.add_argument("--library", default=None)
    parser.add_argument("--estilo", default=None)
    parser.add_argument("--skill-md", default=None,
                        help="Compact channel SKILL.md for the Vision Director prompt")
    parser.add_argument("--audio", default=None)
    parser.add_argument("--captions", default=None)
    parser.add_argument("--max-rounds", type=int, default=MAX_ROUNDS_DEFAULT)
    parser.add_argument("--vision", action="store_true")
    parser.add_argument("--no-repair", action="store_true")
    return parser


def main(argv: Optional[list] = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        report = run_critic(
            scenes_path=Path(args.scenes),
            out_dir=Path(args.out_dir),
            segments_dir=Path(args.segments_dir) if args.segments_dir else None,
            video_path=Path(args.video) if args.video else None,
            work_dir=Path(args.work_dir) if args.work_dir else None,
            width=args.width, height=args.height, fps=args.fps,
            style_path=Path(args.style) if args.style else None,
            library_dir=Path(args.library) if args.library else None,
            audio=Path(args.audio) if args.audio else None,
            captions=Path(args.captions) if args.captions else None,
            repair_video=Path(args.out_video) if args.out_video else None,
            scenes_out=Path(args.scenes_out) if args.scenes_out else None,
            estilo_path=Path(args.estilo) if args.estilo else None,
            skill_md_path=Path(args.skill_md) if args.skill_md else None,
            max_rounds=args.max_rounds,
            vision=args.vision,
            repair=not args.no_repair,
            update_scenes=args.update_scenes,
        )
    except Exception as exc:  # noqa: BLE001 - CLI boundary
        print("VISUAL_CRITIC_FAIL: %s" % exc, file=sys.stderr)
        return 1
    print("VISUAL_CRITIC_OK " + json.dumps({
        "passed": report["passed"],
        "rounds_used": report["rounds_used"],
        "failed_scene_ids": report["failed_scene_ids"],
        "contact_sheet": report["contact_sheet"],
        "vision": report["layers"]["vision"].get("status"),
        "report": str(Path(args.out_dir) / "critic_report.json"),
    }, sort_keys=True))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
