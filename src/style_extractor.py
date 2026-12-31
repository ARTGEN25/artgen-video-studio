#!/usr/bin/env python3
"""style_extractor.py -- deterministic Phase V2 Style Extractor.

Analyses reference MP4s / frame images and emits a versioned style pack:

    style.json   strict, 10-key locked palette + stroke/shading/camera/cuts
    estilo.md    human-readable Portuguese spec with the numeric values

The ``toon-explainer`` preset ships as a starter style pack under
``styles/toon-explainer/``.  Packs can be synchronised through the adapter
contract with :func:`save_style_pack` and :func:`load_style_pack` using the
``video_styles`` workspace (``ARTGEN_VIDEO_OS/02_STYLES``).

All extraction steps are deterministic: fixed sampling grid, fixed bucket
quantisation and stable ordering (no randomness, no timestamps in output).
"""

from __future__ import annotations

import argparse
import json
import math
import re
import shutil
import struct
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

# Locked palette keys, kept in the exact order used by cpp_engine/palette.hpp.
PALETTE_KEYS: Tuple[str, ...] = (
    "bg_top",
    "bg_bottom",
    "midground",
    "ground",
    "primary",
    "secondary",
    "accent",
    "skin",
    "outline",
    "shadow",
)

STYLE_SCHEMA_VERSION = 2
SAMPLE_FPS = 2.0
ANALYSIS_W = 96
ANALYSIS_H = 54
STROKE_W = 320
STROKE_H = 180

VIDEO_SUFFIXES = {".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v"}
IMAGE_SUFFIXES = {".ppm", ".pgm", ".png", ".jpg", ".jpeg", ".bmp", ".webp"}

# Starter "vibrant 2D Toon-on-3D Explainer" preset.
PRESETS: Dict[str, Dict[str, Any]] = {
    "toon-explainer": {
        "name": "Toon Explainer",
        "palette": {
            "bg_top": "#7EC8E3",
            "bg_bottom": "#F7D9A8",
            "midground": "#5DA9A6",
            "ground": "#3F6B57",
            "primary": "#F26B4E",
            "secondary": "#2E4057",
            "accent": "#FFD166",
            "skin": "#F2B48C",
            "outline": "#1B1B24",
            "shadow": "#24313F",
        },
        "stroke": {
            "outer_stroke_px": 6.0,
            "inner_stroke_px": 2.0,
            "ratio": 3.0,
        },
        "shading": {
            "light_angle_deg": 49.0,
            "toon_tones": 3,
            "floor_shadow": True,
        },
        "camera": {"pan_pct_sec": 1.2, "zoom_pct_sec": 3.5},
        "cuts": {
            "hook_cut_sec": 1.2,
            "median_cut_sec": 2.4,
            "cuts_detected": 0,
            "median_cut_len_sec": 2.4,
        },
        "typography": {
            "font_family": "DejaVu Sans",
            "caption_case": "uppercase",
            "max_chars_per_line": 28,
            "caption_stroke_px": 4,
            "caption_plate": True,
        },
        "pacing": {
            "target_scene_sec": 4.0,
            "hook_sec": 1.2,
            "words_per_sec": 2.6,
            "bounce_pop_sec": 0.35,
        },
    }
}


class StyleExtractionError(RuntimeError):
    """Raised when references cannot be analysed into a valid style pack."""


def _clamp(value: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, value))


def _clamp_int(value: int, lo: int, hi: int) -> int:
    return max(lo, min(hi, value))


def _slug(value: str) -> str:
    cleaned = re.sub(r"[^a-z0-9]+", "-", str(value or "").strip().lower())
    cleaned = cleaned.strip("-")
    return cleaned or "style"


def _rgb_hex(rgb: Sequence[float]) -> str:
    r, g, b = (int(round(_clamp(float(c), 0.0, 255.0))) for c in rgb[:3])
    return "#%02X%02X%02X" % (r, g, b)


def _hex_rgb(value: str) -> Tuple[int, int, int]:
    m = re.fullmatch(r"#([0-9a-fA-F]{6})", str(value or ""))
    if not m:
        raise ValueError("invalid hex color: %r" % (value,))
    raw = m.group(1)
    return (int(raw[0:2], 16), int(raw[2:4], 16), int(raw[4:6], 16))


def _luma(r: float, g: float, b: float) -> float:
    return 0.299 * r + 0.587 * g + 0.114 * b


def _saturation(r: float, g: float, b: float) -> float:
    mx = max(r, g, b)
    mn = min(r, g, b)
    return 0.0 if mx <= 1e-6 else (mx - mn) / mx


def _adjust_hex(value: str, delta: int) -> str:
    r, g, b = _hex_rgb(value)
    return _rgb_hex((r + delta, g + delta, b + delta))


# ---------------------------------------------------------------------------
# Image / video decoding
# ---------------------------------------------------------------------------


def _parse_pnm(data: bytes) -> Tuple[int, int, bytes, int]:
    """Parse binary PPM (P6) / PGM (P5) into (w, h, rgb_bytes, channels)."""
    tokens: List[bytes] = []
    i = 0
    n = len(data)
    while len(tokens) < 4 and i < n:
        c = data[i : i + 1]
        if c.isspace():
            i += 1
            continue
        if c == b"#":
            while i < n and data[i : i + 1] not in (b"\n", b"\r"):
                i += 1
            continue
        start = i
        while i < n and not data[i : i + 1].isspace() and data[i : i + 1] != b"#":
            i += 1
        tokens.append(data[start:i])
    if len(tokens) < 4:
        raise StyleExtractionError("truncated PNM header")
    magic = tokens[0]
    if magic not in (b"P5", b"P6"):
        raise StyleExtractionError("unsupported PNM magic %r" % (magic,))
    w, h, maxval = int(tokens[1]), int(tokens[2]), int(tokens[3])
    if w <= 0 or h <= 0 or maxval <= 0 or maxval > 255:
        raise StyleExtractionError("unsupported PNM geometry/maxval")
    # Skip exactly one whitespace byte after the maxval token.
    if i < n and data[i : i + 1].isspace():
        i += 1
    channels = 3 if magic == b"P6" else 1
    expected = w * h * channels
    payload = data[i : i + expected]
    if len(payload) != expected:
        raise StyleExtractionError("truncated PNM payload")
    return w, h, payload, channels


def _pnm_to_rgb(w: int, h: int, payload: bytes, channels: int) -> bytes:
    if channels == 3:
        return payload
    out = bytearray(w * h * 3)
    for idx, value in enumerate(payload):
        base = idx * 3
        out[base] = value
        out[base + 1] = value
        out[base + 2] = value
    return bytes(out)


def _resize_nearest(rgb: bytes, w: int, h: int, nw: int, nh: int) -> bytes:
    if w == nw and h == nh:
        return rgb
    out = bytearray(nw * nh * 3)
    for y in range(nh):
        sy = min(h - 1, (y * h) // nh)
        for x in range(nw):
            sx = min(w - 1, (x * w) // nw)
            src = (sy * w + sx) * 3
            dst = (y * nw + x) * 3
            out[dst : dst + 3] = rgb[src : src + 3]
    return bytes(out)


def _ffmpeg_bin() -> str:
    return shutil.which("ffmpeg") or "ffmpeg"


def _ffmpeg_frames(
    path: Path, fps: Optional[float], width: int, height: int, frames: int = 0
) -> List[bytes]:
    """Decode a video/image through ffmpeg into fixed-size rgb24 frames."""
    cmd = [_ffmpeg_bin(), "-v", "error"]
    if frames:
        cmd += ["-frames:v", str(frames)]
    cmd += ["-i", str(path)]
    filters = []
    if fps is not None:
        filters.append("fps=%g" % fps)
    filters.append("scale=%d:%d:flags=area" % (width, height))
    cmd += ["-vf", ",".join(filters), "-f", "rawvideo", "-pix_fmt", "rgb24", "-"]
    try:
        res = subprocess.run(cmd, capture_output=True)
    except FileNotFoundError as exc:
        raise StyleExtractionError(
            "ffmpeg is required to decode %s" % path
        ) from exc
    if res.returncode != 0 or not res.stdout:
        detail = (res.stderr or b"").decode("utf-8", "replace").strip()
        raise StyleExtractionError("ffmpeg failed for %s: %s" % (path, detail))
    frame_bytes = width * height * 3
    raw = res.stdout
    count = len(raw) // frame_bytes
    if count <= 0:
        raise StyleExtractionError("no frames decoded from %s" % path)
    return [raw[i * frame_bytes : (i + 1) * frame_bytes] for i in range(count)]


def _decode_image_analysis(path: Path) -> List[bytes]:
    suffix = path.suffix.lower()
    if suffix in (".ppm", ".pgm"):
        w, h, payload, channels = _parse_pnm(path.read_bytes())
        rgb = _pnm_to_rgb(w, h, payload, channels)
        return [_resize_nearest(rgb, w, h, ANALYSIS_W, ANALYSIS_H)]
    return _ffmpeg_frames(path, None, ANALYSIS_W, ANALYSIS_H, frames=1)


def _decode_image_stroke(path: Path) -> Optional[bytes]:
    suffix = path.suffix.lower()
    if suffix in (".ppm", ".pgm"):
        w, h, payload, channels = _parse_pnm(path.read_bytes())
        rgb = _pnm_to_rgb(w, h, payload, channels)
        return _resize_nearest(rgb, w, h, STROKE_W, STROKE_H)
    if shutil.which("ffmpeg"):
        try:
            return _ffmpeg_frames(path, None, STROKE_W, STROKE_H, frames=1)[0]
        except StyleExtractionError:
            return None
    return None


def _decode_video_analysis(path: Path) -> List[bytes]:
    return _ffmpeg_frames(path, SAMPLE_FPS, ANALYSIS_W, ANALYSIS_H)


def _decode_video_stroke(path: Path) -> Optional[bytes]:
    if not shutil.which("ffmpeg"):
        return None
    try:
        return _ffmpeg_frames(path, None, STROKE_W, STROKE_H, frames=1)[0]
    except StyleExtractionError:
        return None


# ---------------------------------------------------------------------------
# Analysis primitives
# ---------------------------------------------------------------------------


def _frame_gray(rgb: bytes, w: int, h: int) -> List[float]:
    out = [0.0] * (w * h)
    for idx in range(w * h):
        base = idx * 3
        out[idx] = _luma(rgb[base], rgb[base + 1], rgb[base + 2])
    return out


def _frame_mad(a: List[float], b: List[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    return sum(abs(x - y) for x, y in zip(a, b)) / (255.0 * len(a))


def _detect_cuts(gray_frames: List[List[float]], dt: float) -> List[float]:
    """Detect shot cuts from inter-frame mean absolute difference."""
    if len(gray_frames) < 2:
        return []
    deltas = [
        _frame_mad(gray_frames[i], gray_frames[i + 1])
        for i in range(len(gray_frames) - 1)
    ]
    ordered = sorted(deltas)
    median = ordered[len(ordered) // 2]
    robust = max(0.085, median * 3.2)
    floor = max(0.06, robust)
    cuts: List[float] = []
    for i, delta in enumerate(deltas):
        if delta >= floor:
            # Require the cut to be a local peak over its neighbours.
            prev_d = deltas[i - 1] if i > 0 else 0.0
            next_d = deltas[i + 1] if i + 1 < len(deltas) else 0.0
            if delta >= prev_d and delta >= next_d:
                cuts.append(round((i + 1) * dt, 3))
    return cuts


def _detect_camera(gray_frames: List[List[float]], w: int, h: int, dt: float) -> Tuple[float, float]:
    """Estimate pan and zoom drift percentages per second."""
    if len(gray_frames) < 2 or dt <= 0.0:
        return 0.0, 0.0
    pan_vals: List[float] = []
    zoom_vals: List[float] = []
    cx0, cx1 = w // 4, (3 * w) // 4
    cy0, cy1 = h // 4, (3 * h) // 4
    for i in range(len(gray_frames) - 1):
        a, b = gray_frames[i], gray_frames[i + 1]
        if _frame_mad(a, b) >= 0.085:
            continue  # cut boundary, not camera motion
        best_dx = best_dy = 0
        best_score = float("inf")
        for dy in (-2, -1, 0, 1, 2):
            for dx in (-2, -1, 0, 1, 2):
                total = 0.0
                count = 0
                y0 = max(0, -dy)
                y1 = min(h, h - dy)
                x0 = max(0, -dx)
                x1 = min(w, w - dx)
                for y in range(y0, y1):
                    row_a = y * w
                    row_b = (y + dy) * w
                    for x in range(x0, x1):
                        total += abs(a[row_a + x] - b[row_b + x + dx])
                        count += 1
                score = total / max(1, count)
                if score < best_score - 1e-9:
                    best_score = score
                    best_dx, best_dy = dx, dy
        pan_pct = (math.hypot(best_dx, best_dy) / max(1, w)) * 100.0 / dt
        pan_vals.append(pan_pct)
        # Zoom proxy: relative expansion of centre vs. border difference.
        center_diff = 0.0
        center_n = 0
        border_diff = 0.0
        border_n = 0
        for y in range(h):
            for x in range(w):
                d = abs(a[y * w + x] - b[y * w + x])
                if cx0 <= x < cx1 and cy0 <= y < cy1:
                    center_diff += d
                    center_n += 1
                elif y < h // 5 or y >= (4 * h) // 5 or x < w // 5 or x >= (4 * w) // 5:
                    border_diff += d
                    border_n += 1
        c_mean = center_diff / max(1, center_n)
        b_mean = border_diff / max(1, border_n)
        zoom_pct = (abs(c_mean - b_mean) / 255.0) * 100.0 / dt * 0.5
        zoom_vals.append(zoom_pct)
    pan = sum(pan_vals) / len(pan_vals) if pan_vals else 0.0
    zoom = sum(zoom_vals) / len(zoom_vals) if zoom_vals else 0.0
    return round(_clamp(pan, 0.0, 12.0), 2), round(_clamp(zoom, 0.0, 8.0), 2)


def _extract_palette(
    frames: List[bytes], w: int, h: int
) -> Tuple[Dict[str, str], Dict[str, Any]]:
    """Deterministically derive the 10 locked palette keys from frames."""
    if not frames:
        raise StyleExtractionError("no frames available for palette extraction")
    frame_count = len(frames)
    # Band means (top/bottom/midground/ground).
    bands = {
        "bg_top": (0.0, 0.18),
        "bg_bottom": (0.82, 1.0),
        "midground": (0.30, 0.55),
        "ground": (0.72, 0.88),
    }
    band_sums = {k: [0.0, 0.0, 0.0, 0] for k in bands}
    pixels: List[Tuple[int, int, int]] = []
    luma_samples: List[Tuple[float, Tuple[int, int, int]]] = []
    buckets: Dict[Tuple[int, int, int], List[float]] = {}

    for frame in frames:
        for y in range(h):
            fy = (y + 0.5) / h
            row = y * w
            for x in range(w):
                base = (row + x) * 3
                r, g, b = frame[base], frame[base + 1], frame[base + 2]
                for name, (lo, hi) in bands.items():
                    if lo <= fy < hi:
                        acc = band_sums[name]
                        acc[0] += r
                        acc[1] += g
                        acc[2] += b
                        acc[3] += 1
                if (x + y) % 2 == 0:
                    pixels.append((r, g, b))
                    luma_samples.append((_luma(r, g, b), (r, g, b)))
                    key = (r >> 4, g >> 4, b >> 4)
                    acc = buckets.get(key)
                    if acc is None:
                        buckets[key] = [1.0, float(r), float(g), float(b)]
                    else:
                        acc[0] += 1.0
                        acc[1] += r
                        acc[2] += g
                        acc[3] += b

    if not pixels:
        raise StyleExtractionError("empty analysis pixels")

    def band_mean(name: str, fallback: Tuple[int, int, int]) -> str:
        acc = band_sums[name]
        if acc[3] <= 0:
            return _rgb_hex(fallback)
        return _rgb_hex((acc[0] / acc[3], acc[1] / acc[3], acc[2] / acc[3]))

    # Cluster centroids sorted by frequency (stable tie-break on bucket key).
    clusters: List[Tuple[int, float, Tuple[float, float, float]]] = []
    for key in sorted(buckets.keys()):
        count, sr, sg, sb = buckets[key]
        clusters.append((int(count), float(count), (sr / count, sg / count, sb / count)))
    clusters.sort(key=lambda item: (-item[0], item[2]))

    luma_samples.sort(key=lambda item: (item[0], item[1]))
    total_l = len(luma_samples)
    dark_lo = luma_samples[max(0, int(total_l * 0.02)) : max(1, int(total_l * 0.08))]
    dark_mid = luma_samples[max(0, int(total_l * 0.08)) : max(1, int(total_l * 0.18))]

    def avg_rgb(samples: List[Tuple[float, Tuple[int, int, int]]]) -> Optional[Tuple[float, float, float]]:
        if not samples:
            return None
        r = sum(s[1][0] for s in samples) / len(samples)
        g = sum(s[1][1] for s in samples) / len(samples)
        b = sum(s[1][2] for s in samples) / len(samples)
        return (r, g, b)

    dist = lambda a, b: math.sqrt(sum((x - y) ** 2 for x, y in zip(a, b)))

    palette: Dict[str, str] = {}
    palette["bg_top"] = band_mean("bg_top", (126, 200, 227))
    palette["bg_bottom"] = band_mean("bg_bottom", (247, 217, 168))
    palette["midground"] = band_mean("midground", (93, 169, 166))
    palette["ground"] = band_mean("ground", (63, 107, 87))

    outline_rgb = avg_rgb(dark_lo) or (27, 27, 36)
    palette["outline"] = _rgb_hex(outline_rgb)
    shadow_rgb = avg_rgb(dark_mid) or (
        outline_rgb[0] + 9,
        outline_rgb[1] + 10,
        outline_rgb[2] + 15,
    )
    palette["shadow"] = _rgb_hex(shadow_rgb)

    used: List[Tuple[float, float, float]] = [
        _hex_rgb(palette["bg_top"]),
        _hex_rgb(palette["bg_bottom"]),
        _hex_rgb(palette["midground"]),
        _hex_rgb(palette["ground"]),
        outline_rgb,
        shadow_rgb,
    ]

    def pick_cluster(
        predicate, scorer, allow_used: bool = False
    ) -> Optional[Tuple[float, float, float]]:
        candidates = []
        for rank, (_count, weight, rgb) in enumerate(clusters):
            if not predicate(rgb):
                continue
            if not allow_used and any(dist(rgb, u) < 26.0 for u in used):
                continue
            candidates.append((scorer(weight, rgb), -rank, rgb))
        if not candidates:
            return None
        candidates.sort(key=lambda item: (-item[0], -item[1], item[2]))
        return candidates[0][2]

    # primary: most frequent saturated cluster not already assigned.
    primary_rgb = pick_cluster(
        lambda rgb: _saturation(*rgb) > 0.25 and 50 < _luma(*rgb) < 225,
        lambda w, rgb: w * (0.4 + _saturation(*rgb)),
    )
    if primary_rgb is None:
        primary_rgb = pick_cluster(
            lambda rgb: _luma(*rgb) > 40,
            lambda w, rgb: w,
            allow_used=True,
        ) or (242, 107, 78)
    palette["primary"] = _rgb_hex(primary_rgb)
    used.append(primary_rgb)

    # accent: highest saturation cluster distinct from primary.
    accent_rgb = pick_cluster(
        lambda rgb: _saturation(*rgb) > 0.35 and _luma(*rgb) > 60,
        lambda w, rgb: _saturation(*rgb) * 1000.0 + math.log1p(w),
    )
    if accent_rgb is None:
        accent_rgb = (255, 209, 102)
    palette["accent"] = _rgb_hex(accent_rgb)
    used.append(accent_rgb)

    # secondary: most frequent remaining distinct cluster.
    secondary_rgb = pick_cluster(
        lambda rgb: _luma(*rgb) > 25,
        lambda w, rgb: w,
    )
    if secondary_rgb is None:
        secondary_rgb = (46, 64, 87)
    palette["secondary"] = _rgb_hex(secondary_rgb)
    used.append(secondary_rgb)

    # skin: cluster closest to a warm mid-tone skin target.
    skin_target = (242.0, 180.0, 140.0)
    skin_candidates = []
    for rank, (_count, weight, rgb) in enumerate(clusters):
        r, g, b = rgb
        if not (r >= g >= b and r > 80 and _saturation(*rgb) < 0.65):
            continue
        # Yellowish/warm hue constraint (avoid orange-red primary).
        if g < b + 15:
            continue
        skin_candidates.append((dist(rgb, skin_target), -rank, rgb))
    if skin_candidates:
        skin_candidates.sort(key=lambda item: (item[0], item[1]))
        skin_rgb = skin_candidates[0][2]
    else:
        skin_rgb = pick_cluster(
            lambda rgb: 90 < _luma(*rgb) < 245,
            lambda w, rgb: w,
            allow_used=True,
        ) or skin_target
    palette["skin"] = _rgb_hex(skin_rgb)
    used.append(tuple(float(c) for c in _hex_rgb(palette["skin"])))

    # Guarantee distinct locked values (deterministic small nudges).
    seen: Dict[str, str] = {}
    for key in PALETTE_KEYS:
        color = palette[key]
        delta = 8
        while color in seen.values():
            color = _adjust_hex(color, delta)
            delta = -delta if delta > 0 else (-delta + 8)
            if delta == 0:
                delta = 8
        palette[key] = color
        seen[key] = color

    meta = {
        "sample_frames": frame_count,
        "sample_pixels": len(pixels),
        "buckets": len(buckets),
    }
    return {k: palette[k] for k in PALETTE_KEYS}, meta


def _extract_stroke(stroke_frames: List[bytes]) -> Dict[str, float]:
    """Estimate outer/inner stroke weights from dark line run lengths."""
    runs: List[int] = []
    for rgb in stroke_frames:
        w, h = STROKE_W, STROKE_H
        gray = _frame_gray(rgb, w, h)
        ordered = sorted(gray)
        threshold = ordered[max(0, int(len(ordered) * 0.12))] * 0.8
        threshold = _clamp(threshold, 18.0, 120.0)
        for y in range(h):
            run = 0
            row = y * w
            for x in range(w):
                if gray[row + x] <= threshold:
                    run += 1
                else:
                    if 1 <= run <= 16:
                        runs.append(run)
                    run = 0
            if 1 <= run <= 16:
                runs.append(run)
    runs.sort()
    if runs:
        median_run = float(runs[len(runs) // 2])
        raw_outer = _clamp_int(int(round(median_run)), 5, 8)
    else:
        raw_outer = 6
    # Valid pairs keep outer/inner in the 2.5x-3.0x range.
    pair_table = {5: 2, 6: 2, 8: 3}
    outer = min((5, 6, 8), key=lambda o: (abs(o - raw_outer), o))
    inner = pair_table[outer]
    ratio = round(outer / inner, 2)
    return {
        "outer_stroke_px": float(outer),
        "inner_stroke_px": float(inner),
        "ratio": ratio,
    }


def _extract_light_angle(frames: List[bytes]) -> float:
    if not frames:
        return 49.0
    w, h = ANALYSIS_W, ANALYSIS_H
    # Mean luminance field across frames.
    acc = [0.0] * (w * h)
    for rgb in frames:
        for idx in range(w * h):
            base = idx * 3
            acc[idx] += _luma(rgb[base], rgb[base + 1], rgb[base + 2])
    n = float(len(frames))
    mean = [v / n for v in acc]
    gx = 0.0
    gy = 0.0
    for y in range(h - 1):
        for x in range(w - 1):
            gx += mean[y * w + x + 1] - mean[y * w + x]
            gy += mean[(y + 1) * w + x] - mean[y * w + x]
    mag = math.hypot(gx, gy)
    if mag < 1e-6:
        return 49.0
    # Brighter side direction (light comes from bright to dark gradient side).
    angle = math.degrees(math.atan2(-gy, gx)) % 360.0
    if angle > 180.0:
        angle -= 360.0
    # Fold to a 15..75 degree key-light range and keep 1 decimal.
    folded = abs(angle)
    if folded > 90.0:
        folded = 180.0 - folded
    result = _clamp(folded, 15.0, 75.0)
    return round(result, 1)


def _extract_cuts(cuts: List[float]) -> Dict[str, Any]:
    if not cuts:
        return {
            "hook_cut_sec": 1.2,
            "median_cut_sec": 2.4,
            "cuts_detected": 0,
            "median_cut_len_sec": 2.4,
        }
    hook = _clamp(cuts[0], 0.8, 1.8)
    intervals = [
        cuts[i + 1] - cuts[i] for i in range(len(cuts) - 1) if cuts[i + 1] > cuts[i]
    ]
    if intervals:
        intervals.sort()
        mid = len(intervals) // 2
        if len(intervals) % 2 == 0:
            median = (intervals[mid - 1] + intervals[mid]) / 2.0
        else:
            median = intervals[mid]
        median = _clamp(median, 2.0, 2.8)
    else:
        median = 2.4
    return {
        "hook_cut_sec": round(hook, 2),
        "median_cut_sec": round(median, 2),
        "cuts_detected": len(cuts),
        "median_cut_len_sec": round(median, 2),
    }


def _collect_refs(refs: Sequence[str]) -> List[Path]:
    found: List[Path] = []
    for raw in refs:
        path = Path(raw)
        if path.is_dir():
            candidates = sorted(p for p in path.iterdir() if p.is_file())
            found.extend(candidates)
        elif path.is_file():
            found.append(path)
        else:
            raise StyleExtractionError("reference path not found: %s" % raw)
    filtered = [p for p in found if p.suffix.lower() in VIDEO_SUFFIXES | IMAGE_SUFFIXES]
    if not filtered and not refs:
        return []
    if not filtered:
        raise StyleExtractionError("no supported reference videos/images found")
    return filtered


def _analyse_refs(ref_paths: Sequence[Path]) -> Dict[str, Any]:
    analysis_frames: List[bytes] = []
    stroke_frames: List[bytes] = []
    gray_frames: List[List[float]] = []
    dt = 1.0 / SAMPLE_FPS
    for path in ref_paths:
        suffix = path.suffix.lower()
        if suffix in VIDEO_SUFFIXES:
            frames = _decode_video_analysis(path)
            stroke = _decode_video_stroke(path)
        else:
            frames = _decode_image_analysis(path)
            stroke = _decode_image_stroke(path)
        for frame in frames:
            analysis_frames.append(frame)
            gray_frames.append(_frame_gray(frame, ANALYSIS_W, ANALYSIS_H))
        if stroke is not None:
            stroke_frames.append(stroke)

    cuts = _detect_cuts(gray_frames, dt)
    pan, zoom = _detect_camera(gray_frames, ANALYSIS_W, ANALYSIS_H, dt)
    palette, meta = _extract_palette(analysis_frames, ANALYSIS_W, ANALYSIS_H)
    stroke = _extract_stroke(stroke_frames)
    light = _extract_light_angle(analysis_frames)
    cut_info = _extract_cuts(cuts)
    return {
        "palette": palette,
        "stroke": stroke,
        "shading": {
            "light_angle_deg": light,
            "toon_tones": 3,
            "floor_shadow": True,
        },
        "camera": {"pan_pct_sec": pan, "zoom_pct_sec": zoom},
        "cuts": cut_info,
        "meta": meta,
    }


# ---------------------------------------------------------------------------
# Style packs
# ---------------------------------------------------------------------------


@dataclass
class StylePack:
    style_id: str = "toon-explainer"
    name: str = "Toon Explainer"
    palette: Dict[str, str] = field(default_factory=dict)
    stroke: Dict[str, Any] = field(default_factory=dict)
    shading: Dict[str, Any] = field(default_factory=dict)
    camera: Dict[str, Any] = field(default_factory=dict)
    cuts: Dict[str, Any] = field(default_factory=dict)
    typography: Dict[str, Any] = field(default_factory=dict)
    pacing: Dict[str, Any] = field(default_factory=dict)
    source: str = ""
    schema_version: int = STYLE_SCHEMA_VERSION
    version: int = STYLE_SCHEMA_VERSION

    def to_dict(self) -> Dict[str, Any]:
        return {
            "style_id": self.style_id,
            "name": self.name,
            "schema_version": self.schema_version,
            "source": self.source,
            "palette": {k: self.palette[k] for k in PALETTE_KEYS if k in self.palette},
            "stroke": dict(self.stroke),
            "shading": dict(self.shading),
            "camera": dict(self.camera),
            "cuts": dict(self.cuts),
            "typography": dict(self.typography),
            "pacing": dict(self.pacing),
            "version": self.version,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "StylePack":
        return cls(
            style_id=str(data.get("style_id") or "style"),
            name=str(data.get("name") or "Style"),
            palette=dict(data.get("palette") or {}),
            stroke=dict(data.get("stroke") or {}),
            shading=dict(data.get("shading") or {}),
            camera=dict(data.get("camera") or {}),
            cuts=dict(data.get("cuts") or {}),
            typography=dict(data.get("typography") or {}),
            pacing=dict(data.get("pacing") or {}),
            source=str(data.get("source") or ""),
            schema_version=int(data.get("schema_version") or STYLE_SCHEMA_VERSION),
            version=int(data.get("version") or STYLE_SCHEMA_VERSION),
        )


def validate_style_dict(data: Dict[str, Any]) -> None:
    """Validate the strict style.json contract (raises ValueError)."""
    if not isinstance(data, dict):
        raise ValueError("style.json must be a JSON object")
    palette = data.get("palette")
    if not isinstance(palette, dict):
        raise ValueError("style.json missing 'palette' object")
    if set(palette.keys()) != set(PALETTE_KEYS):
        missing = sorted(set(PALETTE_KEYS) - set(palette.keys()))
        extra = sorted(set(palette.keys()) - set(PALETTE_KEYS))
        raise ValueError(
            "palette must contain the 10 locked keys (missing=%s extra=%s)"
            % (missing, extra)
        )
    for key in PALETTE_KEYS:
        _hex_rgb(palette[key])
    stroke = data.get("stroke") or {}
    outer = float(stroke.get("outer_stroke_px", 6))
    inner = float(stroke.get("inner_stroke_px", 2))
    if outer <= 0 or inner <= 0:
        raise ValueError("stroke weights must be positive")
    ratio = outer / inner
    if not (2.0 <= ratio <= 4.0):
        raise ValueError("stroke outer/inner ratio out of range: %.2f" % ratio)
    shading = data.get("shading") or {}
    if int(shading.get("toon_tones", 0)) not in (2, 3, 4):
        raise ValueError("shading.toon_tones must be 2, 3 or 4")
    if not isinstance(shading.get("floor_shadow"), bool):
        raise ValueError("shading.floor_shadow must be boolean")
    for section in ("camera", "cuts"):
        if not isinstance(data.get(section), dict):
            raise ValueError("style.json missing '%s' object" % section)


def preset_style(style_id: str = "toon-explainer", preset: str = "toon-explainer") -> StylePack:
    if preset not in PRESETS:
        raise StyleExtractionError("unknown preset: %s" % preset)
    base = json.loads(json.dumps(PRESETS[preset]))
    pack = StylePack(
        style_id=_slug(style_id),
        name=base["name"],
        palette=dict(base["palette"]),
        stroke=dict(base["stroke"]),
        shading=dict(base["shading"]),
        camera=dict(base["camera"]),
        cuts=dict(base["cuts"]),
        typography=dict(base["typography"]),
        pacing=dict(base["pacing"]),
        source="preset:%s" % preset,
    )
    validate_style_dict(pack.to_dict())
    return pack


def extract_style(
    refs: Optional[Sequence[str]] = None,
    style_id: str = "toon-explainer",
    preset: Optional[str] = None,
    name: Optional[str] = None,
) -> StylePack:
    """Extract a deterministic StylePack from reference videos/images."""
    style_id = _slug(style_id)
    if not refs:
        if preset is None:
            preset = "toon-explainer"
        pack = preset_style(style_id, preset)
        if name:
            pack.name = name
        validate_style_dict(pack.to_dict())
        return pack

    ref_paths = _collect_refs(list(refs))
    analysed = _analyse_refs(ref_paths)
    base_preset = PRESETS.get(preset or "toon-explainer", PRESETS["toon-explainer"])
    pack = StylePack(
        style_id=style_id,
        name=name or (base_preset["name"] if preset else style_id.replace("-", " ").title()),
        palette=analysed["palette"],
        stroke=analysed["stroke"],
        shading=analysed["shading"],
        camera=analysed["camera"],
        cuts=analysed["cuts"],
        typography=dict(base_preset["typography"]),
        pacing=dict(base_preset["pacing"]),
        source="refs:%d" % len(ref_paths),
    )
    validate_style_dict(pack.to_dict())
    return pack


def render_estilo_md(pack: StylePack) -> str:
    """Render the human-readable Portuguese style guide (estilo.md)."""
    pal = pack.palette
    stroke = pack.stroke
    shading = pack.shading
    camera = pack.camera
    cuts = pack.cuts
    lines = [
        "# Estilo %s" % pack.name,
        "",
        "`style_id`: `%s` · schema v%d · fonte: `%s`" % (
            pack.style_id, pack.schema_version, pack.source or "preset"),
        "",
        "## Cores",
        "",
        "Paleta travada de 10 cores (mesmas chaves de `palette.hpp`):",
        "",
        "| Chave | Cor | Uso |",
        "| --- | --- | --- |",
    ]
    usage = {
        "bg_top": "fundo (topo do gradiente)",
        "bg_bottom": "fundo (base do gradiente)",
        "midground": "cenário intermediário",
        "ground": "chão / piso",
        "primary": "cor primária de personagens e objetos",
        "secondary": "cor secundária / roupas",
        "accent": "destaque, energia e chamadas",
        "skin": "pele dos personagens",
        "outline": "contorno e texto principal",
        "shadow": "sombra de chão e profundidade",
    }
    for key in PALETTE_KEYS:
        lines.append("| `%s` | `%s` | %s |" % (key, pal.get(key, "#000000"), usage[key]))
    lines += [
        "",
        "## Traço",
        "",
        "- Contorno externo: **%s px** (`outer_stroke_px`)" % _fmt_num(stroke.get("outer_stroke_px", 6)),
        "- Traço interno: **%s px** (`inner_stroke_px`)" % _fmt_num(stroke.get("inner_stroke_px", 2)),
        "- Proporção externo/interno: **%s×** (`ratio`)" % _fmt_num(stroke.get("ratio", 3.0)),
        "",
        "## Luz",
        "",
        "- Ângulo da luz: **%s°** (`light_angle_deg`)" % _fmt_num(shading.get("light_angle_deg", 49)),
        "- Tons de toon shading: **%s** (`toon_tones`)" % _fmt_num(shading.get("toon_tones", 3)),
        "- Sombra de chão: **%s** (`floor_shadow`)" % (
            "ativa" if shading.get("floor_shadow", True) else "desativada"),
        "",
        "## Câmera",
        "",
        "- Pan: **%s%%/s** (`pan_pct_sec`)" % _fmt_num(camera.get("pan_pct_sec", 0)),
        "- Zoom: **%s%%/s** (`zoom_pct_sec`)" % _fmt_num(camera.get("zoom_pct_sec", 0)),
        "",
        "## Cortes",
        "",
        "- Corte do gancho: **%s s** (`hook_cut_sec`)" % _fmt_num(cuts.get("hook_cut_sec", 1.2)),
        "- Corte mediano: **%s s** (`median_cut_sec`)" % _fmt_num(cuts.get("median_cut_sec", 2.4)),
        "- Cortes detectados: **%s**" % cuts.get("cuts_detected", 0),
        "",
        "## Tipografia e ritmo",
        "",
        "- Fonte: `%s` · caixa: `%s` · máx. %s caracteres/linha" % (
            pack.typography.get("font_family", "DejaVu Sans"),
            pack.typography.get("caption_case", "uppercase"),
            pack.typography.get("max_chars_per_line", 28),
        ),
        "- Cena alvo: %s s · ritmo: %s palavras/s" % (
            _fmt_num(pack.pacing.get("target_scene_sec", 4.0)),
            _fmt_num(pack.pacing.get("words_per_sec", 2.6)),
        ),
        "",
    ]
    return "\n".join(lines)


def _fmt_num(value: Any) -> str:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return str(value)
    if abs(number - round(number)) < 1e-9:
        return str(int(round(number)))
    return ("%.2f" % number).rstrip("0").rstrip(".")


def write_style_pack(pack: StylePack, out_dir: str | Path) -> Dict[str, str]:
    """Write strict style.json + estilo.md into out_dir."""
    directory = Path(out_dir)
    directory.mkdir(parents=True, exist_ok=True)
    data = pack.to_dict()
    validate_style_dict(data)
    style_path = directory / "style.json"
    md_path = directory / "estilo.md"
    style_path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    md_path.write_text(render_estilo_md(pack), encoding="utf-8")
    return {"style_json": str(style_path), "estilo_md": str(md_path)}


def load_style_pack_file(style_dir: str | Path) -> StylePack:
    path = Path(style_dir) / "style.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    validate_style_dict(data)
    return StylePack.from_dict(data)


# ---------------------------------------------------------------------------
# Adapter synchronisation
# ---------------------------------------------------------------------------


def style_remote_names(style_id: str) -> Tuple[str, str]:
    sid = _slug(style_id)
    return sid + "_style.json", sid + "_estilo.md"


def save_style_pack(style_id: str, style_dir: str | Path, adapter: Any) -> Dict[str, Any]:
    """Upload a local style pack into the ``video_styles`` workspace."""
    directory = Path(style_dir)
    style_path = directory / "style.json"
    md_path = directory / "estilo.md"
    if not style_path.is_file():
        raise FileNotFoundError("style.json not found in %s" % directory)
    if not md_path.is_file():
        pack = load_style_pack_file(directory)
        md_path.write_text(render_estilo_md(pack), encoding="utf-8")
    validate_style_dict(json.loads(style_path.read_text(encoding="utf-8")))
    json_remote, md_remote = style_remote_names(style_id)
    up_json = adapter.upload_file(
        "video_styles", str(style_path), json_remote, "application/json"
    )
    up_md = adapter.upload_file(
        "video_styles", str(md_path), md_remote, "text/markdown"
    )
    if not (isinstance(up_json, dict) and up_json.get("ok", True)):
        raise RuntimeError("style.json upload failed: %r" % (up_json,))
    if not (isinstance(up_md, dict) and up_md.get("ok", True)):
        raise RuntimeError("estilo.md upload failed: %r" % (up_md,))
    return {
        "style_id": _slug(style_id),
        "workspace": "video_styles",
        "style_json": up_json,
        "estilo_md": up_md,
    }


def load_style_pack(style_id: str, out_dir: str | Path, adapter: Any) -> Dict[str, Any]:
    """Download a style pack from ``video_styles`` into out_dir."""
    directory = Path(out_dir)
    directory.mkdir(parents=True, exist_ok=True)
    json_remote, md_remote = style_remote_names(style_id)
    style_path = directory / "style.json"
    md_path = directory / "estilo.md"
    dl_json = adapter.download_file("video_styles", json_remote, str(style_path))
    if not isinstance(dl_json, dict) or not dl_json.get("found", True):
        raise FileNotFoundError("style pack not found in video_styles: %s" % json_remote)
    dl_md = adapter.download_file("video_styles", md_remote, str(md_path))
    if not isinstance(dl_md, dict) or not dl_md.get("found", True):
        pack = load_style_pack_file(directory)
        md_path.write_text(render_estilo_md(pack), encoding="utf-8")
        dl_md = {"found": False, "generated": True}
    validate_style_dict(json.loads(style_path.read_text(encoding="utf-8")))
    return {
        "style_id": _slug(style_id),
        "workspace": "video_styles",
        "out_dir": str(directory),
        "style_json": str(style_path),
        "estilo_md": str(md_path),
        "downloads": {"style_json": dl_json, "estilo_md": dl_md},
    }


def main(argv: Optional[list] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Extract a deterministic style pack from reference videos/images."
    )
    parser.add_argument("--refs", nargs="*", default=[], help="Reference MP4s/frame images or directories")
    parser.add_argument("--style-id", default=None, help="Style slug")
    parser.add_argument("--out-dir", default=None, help="Output style directory")
    parser.add_argument("--preset", default=None, help="Preset name (toon-explainer)")
    parser.add_argument("--name", default="", help="Human-readable style name")
    args = parser.parse_args(argv)
    try:
        preset = args.preset
        if preset and preset not in PRESETS:
            raise StyleExtractionError("unknown preset: %s" % preset)
        style_id = args.style_id or preset or "style"
        pack = extract_style(
            refs=args.refs or None,
            style_id=style_id,
            preset=preset,
            name=args.name or None,
        )
        out_dir = Path(args.out_dir) if args.out_dir else Path("styles") / pack.style_id
        paths = write_style_pack(pack, out_dir)
    except (StyleExtractionError, ValueError, OSError, json.JSONDecodeError) as exc:
        print("STYLE_EXTRACTOR_FAIL: %s" % exc, file=sys.stderr)
        return 1
    print(
        "STYLE_EXTRACTOR_OK style_id=%s palette=%d outer=%s inner=%s ratio=%s "
        "light_angle=%s hook=%s median=%s out=%s"
        % (
            pack.style_id,
            len(pack.palette),
            _fmt_num(pack.stroke.get("outer_stroke_px")),
            _fmt_num(pack.stroke.get("inner_stroke_px")),
            _fmt_num(pack.stroke.get("ratio")),
            _fmt_num(pack.shading.get("light_angle_deg")),
            _fmt_num(pack.cuts.get("hook_cut_sec")),
            _fmt_num(pack.cuts.get("median_cut_sec")),
            paths["style_json"],
        )
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
