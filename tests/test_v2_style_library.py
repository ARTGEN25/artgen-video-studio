#!/usr/bin/env python3
"""Phase V2 tests for Style Extractor + Reusable Character & Prop Library.

Covers:
  1. Deterministic style extraction from synthetic reference frames / MP4
     (10-key locked palette, stroke ratio, shading, cuts, camera drift),
     estilo.md generation, and save/load through ``video_styles`` with
     LocalAdapter.
  2. Library builder: starter 3 characters + 4 props, 7 brows x 8 mouths = 56
     combinable emotions, off-palette color rejection, real non-flat 1600x1200
     turnaround sheet PNG + side-by-side compare PNG via bin/scene_render, and
     deterministic tar.gz pack/restore through ``video_library``.
  3. 2-scene animated MP4 rendered via render_pipeline.py using library
     characters (inventor + guard), procedural props and the villain combo
     (angry brow + smile mouth), verified by ffprobe + frame analysis.
"""

from __future__ import annotations

import copy
import hashlib
import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import time
from fractions import Fraction
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
CPP = ROOT / "cpp_engine"
SCENE_RENDER = CPP / "bin" / "scene_render"
PIPELINE = ROOT / "src" / "render_pipeline.py"
STYLE_DIR = ROOT / "styles" / "toon-explainer"
LIB_DIR = ROOT / "library" / "toon-explainer"
STYLE_ID = "toon-explainer"

sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "src"))

import library_builder as lb  # noqa: E402
import style_extractor as se  # noqa: E402
from adapters.local_adapter import LocalAdapter  # noqa: E402

PNG_SIG = b"\x89PNG\r\n\x1a\n"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _has_ffmpeg() -> bool:
    return bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))


def _run(cmd, **kwargs):
    return subprocess.run(cmd, capture_output=True, text=True, **kwargs)


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _read_png_stored(path: Path):
    """Decode a stored-deflate PNG written by png.hpp / write_png_stored."""
    data = path.read_bytes()
    assert data[:8] == PNG_SIG, "invalid PNG signature: %s" % path
    pos = 8
    idat = bytearray()
    w = h = ct = None
    while pos < len(data):
        length = struct.unpack(">I", data[pos:pos + 4])[0]
        kind = data[pos + 4:pos + 8]
        body = data[pos + 8:pos + 8 + length]
        pos += 12 + length
        if kind == b"IHDR":
            w, h, depth, ct, comp, filt, interlace = struct.unpack(">IIBBBBB", body)
            assert depth == 8 and ct in (2, 6), (depth, ct)
            assert comp == 0 and filt == 0 and interlace == 0
        elif kind == b"IDAT":
            idat.extend(body)
        elif kind == b"IEND":
            break
    assert w and h and idat, "missing PNG chunks"
    assert idat[0] == 0x78, "unexpected zlib header"
    i = 2
    raw = bytearray()
    while True:
        head = idat[i]
        i += 1
        final = head & 1
        btype = (head >> 1) & 3
        assert btype == 0, "expected stored deflate block"
        ln, nln = struct.unpack("<HH", idat[i:i + 4])
        i += 4
        assert (ln ^ nln) == 0xFFFF
        raw.extend(idat[i:i + ln])
        i += ln
        if final:
            break
    bpp = 3 if ct == 2 else 4
    stride = 1 + w * bpp
    assert len(raw) == stride * h, (len(raw), stride * h)
    rgb = bytearray(w * h * 3)
    for y in range(h):
        start = y * stride
        assert raw[start] == 0, "expected filter 0 scanline"
        src = start + 1
        if ct == 2:
            rgb[y * w * 3:(y + 1) * w * 3] = raw[src:src + w * 3]
        else:
            for x in range(w):
                di = (y * w + x) * 3
                si = src + x * 4
                rgb[di:di + 3] = raw[si:si + 3]
    return w, h, bytes(rgb)


def _variance(rgb: bytes, step: int = 1) -> float:
    vals = rgb[::step]
    n = len(vals)
    mean = sum(vals) / n
    return sum((v - mean) ** 2 for v in vals) / n


def _mad(a: bytes, b: bytes, approx: int = 60000) -> float:
    assert len(a) == len(b), (len(a), len(b))
    step = max(1, len(a) // approx)
    n = 0
    total = 0
    for i in range(0, len(a), step):
        total += abs(a[i] - b[i])
        n += 1
    return total / max(1, n)


def _crop_cell(rgb: bytes, w: int, h: int, col: int, row: int,
               cols: int = 4, rows: int = 3) -> bytes:
    cw = w // cols
    ch = h // rows
    x0, y0 = col * cw, row * ch
    out = bytearray()
    for y in range(y0, y0 + ch):
        start = (y * w + x0) * 3
        out.extend(rgb[start:start + cw * 3])
    return bytes(out)


# ---- synthetic reference frames -------------------------------------------


def _fill_rect(buf, w, h, x0, y0, x1, y1, color):
    r, g, b = color
    for y in range(max(0, y0), min(h, y1)):
        row = y * w * 3
        for x in range(max(0, x0), min(w, x1)):
            i = row + x * 3
            buf[i] = r
            buf[i + 1] = g
            buf[i + 2] = b


def _fill_circle(buf, w, h, cx, cy, radius, color):
    r, g, b = color
    r2 = radius * radius
    for y in range(max(0, cy - radius), min(h, cy + radius + 1)):
        for x in range(max(0, cx - radius), min(w, cx + radius + 1)):
            if (x - cx) ** 2 + (y - cy) ** 2 <= r2:
                i = (y * w + x) * 3
                buf[i] = r
                buf[i + 1] = g
                buf[i + 2] = b


def _stroke_rect(buf, w, h, x0, y0, x1, y1, thickness, color):
    _fill_rect(buf, w, h, x0, y0, x1, y0 + thickness, color)
    _fill_rect(buf, w, h, x0, y1 - thickness, x1, y1, color)
    _fill_rect(buf, w, h, x0, y0, x0 + thickness, y1, color)
    _fill_rect(buf, w, h, x1 - thickness, y0, x1, y1, color)


SHOTS = [
    {"top": (111, 195, 232), "bot": (247, 217, 168), "accent": (255, 209, 102),
     "mg": (93, 169, 166)},
    {"top": (63, 167, 160), "bot": (244, 201, 93), "accent": (242, 107, 78),
     "mg": (46, 64, 87)},
    {"top": (242, 140, 107), "bot": (126, 200, 227), "accent": (255, 209, 102),
     "mg": (63, 107, 87)},
    {"top": (46, 64, 87), "bot": (247, 217, 168), "accent": (242, 107, 78),
     "mg": (93, 169, 166)},
]
SHOT_RANGES = [(0, 4), (4, 12), (12, 20), (20, 24)]
SKIN = (242, 180, 140)
PRIMARY = (242, 107, 78)
SECONDARY = (46, 64, 87)
OUTLINE = (27, 27, 36)
SHADOW = (36, 49, 63)


def _synthetic_frame(index: int, w: int = 128, h: int = 72) -> bytes:
    shot = 0
    for s, (lo, hi) in enumerate(SHOT_RANGES):
        if lo <= index < hi:
            shot = s
            break
    theme = SHOTS[shot]
    buf = bytearray(w * h * 3)
    top = theme["top"]
    bot = theme["bot"]
    for y in range(h):
        t = y / max(1, h - 1)
        row_color = tuple(int(round(top[c] + (bot[c] - top[c]) * t)) for c in range(3))
        for x in range(w):
            i = (y * w + x) * 3
            buf[i:i + 3] = bytes(row_color)
    # Midground block + shadow band.
    _fill_rect(buf, w, h, 0, h - 10, w, h, SHADOW)
    _fill_rect(buf, w, h, 4, 40, 38, 62, theme["mg"])
    # Accent sun and primary body block.
    wobble = (index % 4) * 3
    _fill_circle(buf, w, h, 20 + wobble, 18, 10, theme["accent"])
    _fill_rect(buf, w, h, 52, 40, 86, 66, PRIMARY)
    # Skin head + secondary hair/prop + thick dark outlines (stroke study).
    _fill_circle(buf, w, h, 68, 28, 14, SKIN)
    _fill_rect(buf, w, h, 56, 20, 80, 26, SECONDARY)
    _stroke_rect(buf, w, h, 36, 8, 100, 68, 3, OUTLINE)
    _fill_rect(buf, w, h, 92, 46, 108, 58, theme["accent"])
    # Moving light patch so frame deltas stay non-zero inside a shot.
    _fill_rect(buf, w, h, 10 + wobble * 2, 62, 30 + wobble * 2, 68, OUTLINE)
    return bytes(buf)


def _write_ppm(path: Path, w: int, h: int, rgb: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"P6\n%d %d\n255\n" % (w, h) + rgb)


# ---------------------------------------------------------------------------
# Test 1: style extractor + adapter style sync
# ---------------------------------------------------------------------------


def test_style_extractor_mp4_and_adapter():
    tmp = Path(tempfile.mkdtemp(prefix="v2_style_"))
    try:
        frames_dir = tmp / "frames"
        for idx in range(24):
            _write_ppm(frames_dir / ("frame_%03d.ppm" % idx), 128, 72,
                       _synthetic_frame(idx))

        refs = None
        ref_kind = "images"
        if _has_ffmpeg():
            mp4 = tmp / "ref.mp4"
            make = _run([
                "ffmpeg", "-y", "-v", "error", "-framerate", "4",
                "-i", str(frames_dir / "frame_%03d.ppm"),
                "-c:v", "libx264", "-pix_fmt", "yuv420p", "-r", "24", str(mp4),
            ])
            assert make.returncode == 0, make.stderr
            assert mp4.is_file() and mp4.stat().st_size > 1000
            refs = str(mp4)
            ref_kind = "synthetic-mp4"
        else:
            refs = str(frames_dir)
            ref_kind = "synthetic-images(no-ffmpeg)"

        style_dir = tmp / "clip-demo"
        cmd = [
            sys.executable, str(ROOT / "src" / "style_extractor.py"),
            "--refs", refs, "--style-id", "clip-demo",
            "--out-dir", str(style_dir), "--preset", "toon-explainer",
        ]
        res = _run(cmd)
        assert res.returncode == 0, res.stdout + res.stderr
        assert "STYLE_EXTRACTOR_OK" in res.stdout, res.stdout
        style_path = style_dir / "style.json"
        md_path = style_dir / "estilo.md"
        assert style_path.is_file() and md_path.is_file()

        data = json.loads(style_path.read_text(encoding="utf-8"))
        se.validate_style_dict(data)
        assert data["style_id"] == "clip-demo"
        assert data["schema_version"] == 2
        assert set(data["palette"].keys()) == set(se.PALETTE_KEYS)
        assert len(data["palette"]) == 10
        for key, color in data["palette"].items():
            assert isinstance(color, str) and len(color) == 7 and color[0] == "#", (key, color)
            int(color[1:], 16)
        stroke = data["stroke"]
        ratio = float(stroke["outer_stroke_px"]) / float(stroke["inner_stroke_px"])
        assert 2.4 <= ratio <= 3.05, stroke
        assert abs(float(stroke["ratio"]) - ratio) < 0.01, stroke
        shading = data["shading"]
        assert shading["toon_tones"] == 3, shading
        assert shading["floor_shadow"] is True, shading
        assert 0.0 <= float(shading["light_angle_deg"]) <= 90.0, shading
        camera = data["camera"]
        assert float(camera["pan_pct_sec"]) >= 0.0
        assert float(camera["zoom_pct_sec"]) >= 0.0
        cuts = data["cuts"]
        assert 0.8 <= float(cuts["hook_cut_sec"]) <= 1.8, cuts
        assert 2.0 <= float(cuts["median_cut_sec"]) <= 2.8, cuts
        if ref_kind == "synthetic-mp4":
            assert int(cuts["cuts_detected"]) >= 2, cuts

        md = md_path.read_text(encoding="utf-8")
        for section in ("## Cores", "## Traço", "## Luz", "## Câmera", "## Cortes"):
            assert section in md, (section, md)
        for key in se.PALETTE_KEYS:
            assert key in md and data["palette"][key] in md, key
        for token in ("outer_stroke_px", "inner_stroke_px", "light_angle_deg",
                      "toon_tones", "floor_shadow", "hook_cut_sec",
                      "median_cut_sec"):
            assert token in md, token
        assert str(int(round(float(stroke["outer_stroke_px"])))) in md
        assert str(int(round(float(stroke["inner_stroke_px"])))) in md
        assert str(shading["toon_tones"]) in md

        # Adapter save/load through video_styles workspace.
        adapter = LocalAdapter(str(tmp / "adapter"))
        saved = se.save_style_pack("clip-demo", style_dir, adapter)
        assert saved["workspace"] == "video_styles"
        styles_folder = tmp / "adapter" / "02_STYLES"
        assert (styles_folder / "clip-demo_style.json").is_file()
        assert (styles_folder / "clip-demo_estilo.md").is_file()
        assert saved["style_json"]["ok"] is True
        reloaded = tmp / "reloaded_style"
        loaded = se.load_style_pack("clip-demo", reloaded, adapter)
        assert loaded["workspace"] == "video_styles"
        assert json.loads((reloaded / "style.json").read_text(encoding="utf-8")) == data
        assert (reloaded / "estilo.md").read_text(encoding="utf-8") == md
        print("PASS style_extractor_and_adapter refs=%s palette=10 ratio=%.2f "
              "cuts=%s" % (ref_kind, ratio, cuts.get("cuts_detected")))

        # Starter preset check.
        starter = se.load_style_pack_file(STYLE_DIR)
        sdata = starter.to_dict()
        se.validate_style_dict(sdata)
        assert sdata["palette"] == se.PRESETS["toon-explainer"]["palette"]
        assert sdata["stroke"]["outer_stroke_px"] == 6
        assert sdata["stroke"]["inner_stroke_px"] == 2
        assert sdata["stroke"]["ratio"] == 3.0
        assert sdata["shading"]["light_angle_deg"] == 49
        assert sdata["shading"]["toon_tones"] == 3
        assert sdata["shading"]["floor_shadow"] is True
        assert sdata["cuts"]["hook_cut_sec"] == 1.2
        assert sdata["cuts"]["median_cut_sec"] == 2.4
        starter_md = (STYLE_DIR / "estilo.md").read_text(encoding="utf-8")
        for section in ("## Cores", "## Traço", "## Luz", "## Câmera", "## Cortes"):
            assert section in starter_md
        assert "49" in starter_md and "1.2" in starter_md and "2.4" in starter_md
        print("PASS starter_style_pack style_id=%s" % sdata["style_id"])
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ---------------------------------------------------------------------------
# Test 2: library builder, validation, sheets, compare, adapter library sync
# ---------------------------------------------------------------------------


def test_library_builder_sheets_compare_and_adapter():
    tmp = Path(tempfile.mkdtemp(prefix="v2_library_"))
    try:
        # Build binary if needed.
        build = _run(["make", "-C", str(CPP), "bin/scene_render"])
        assert build.returncode == 0, build.stdout + build.stderr
        style = lb.load_style_definition(STYLE_DIR)
        assert style["style_id"] == STYLE_ID
        assert len(lb.BROW_CONTROLS) == 7, lb.BROW_CONTROLS
        assert len(lb.MOUTH_CONTROLS) == 8, lb.MOUTH_CONTROLS
        assert len(lb.BROW_CONTROLS) * len(lb.MOUTH_CONTROLS) == 56 >= 30

        # Committed starter pack validates and ships all 3 sheets.
        starter_check = lb.validate_library(LIB_DIR, style, require_sheets=True)
        assert sorted(starter_check["characters"]) == ["guard", "inventor", "narrator_host"]
        assert sorted(starter_check["props"]) == [
            "briefcase", "chart_card", "coin", "magnifying_glass"]

        # Build fresh starter library + real sheet PNGs via bin/scene_render.
        lib = tmp / "library"
        started = time.perf_counter()
        result = lb.build_starter_library(
            lib, STYLE_DIR, style_id=STYLE_ID, render_sheets=True)
        elapsed = time.perf_counter() - started
        assert result["characters"] == ["guard", "inventor", "narrator_host"], result
        assert result["props"] == [
            "briefcase", "chart_card", "coin", "magnifying_glass"], result
        assert result["sheets"] == {
            "guard": "sheets/guard_sheet.png",
            "inventor": "sheets/inventor_sheet.png",
            "narrator_host": "sheets/narrator_host_sheet.png",
        }, result["sheets"]
        manifest = json.loads((lib / "manifest.json").read_text(encoding="utf-8"))
        assert manifest["schema_version"] == 2
        assert manifest["combos"]["combinable_emotions"] == 56
        assert manifest["combos"]["brow_count"] == 7
        assert manifest["combos"]["mouth_count"] == 8
        assert manifest["combos"]["villain_combo"] == {"brow": "angry", "mouth": "smile"}
        assert manifest["palette"] == style["palette"]
        validation = lb.validate_library(lib, style, require_sheets=True)
        assert len(validation["characters"]) == 3
        assert len(validation["props"]) == 4
        print("BENCHMARK library_sheets 3x1600x1200 elapsed=%.2fs" % elapsed)

        # Sheet PNG: 1600x1200, non-flat, villain combo cell differs from happy.
        sheet_path = lib / "sheets" / "inventor_sheet.png"
        w, h, sheet_rgb = _read_png_stored(sheet_path)
        assert (w, h) == (1600, 1200), (w, h)
        assert sheet_path.stat().st_size > 100000
        assert _variance(sheet_rgb, step=17) > 200.0, _variance(sheet_rgb)
        print("PASS sheet_png dims=%dx%d bytes=%d variance=%.1f"
              % (w, h, sheet_path.stat().st_size, _variance(sheet_rgb, step=17)))
        happy_cell = _crop_cell(sheet_rgb, w, h, 1, 0)        # FRONT HAPPY
        villain_cell = _crop_cell(sheet_rgb, w, h, 2, 1)      # VILLAIN COMBO
        assert _variance(villain_cell, step=7) > 150.0
        assert _mad(happy_cell, villain_cell) > 1.5, _mad(happy_cell, villain_cell)
        print("PASS villain_combo_visual happy_vs_villain_mad=%.2f"
              % _mad(happy_cell, villain_cell, approx=200000))

        # Side-by-side compare PNG: reference left, generated frame right.
        ref_w, ref_h = 540, 960
        ref_rgb = bytearray(ref_w * ref_h * 3)
        for y in range(ref_h):
            for x in range(ref_w):
                i = (y * ref_w + x) * 3
                ref_rgb[i] = (x * 255) // ref_w
                ref_rgb[i + 1] = (y * 255) // ref_h
                ref_rgb[i + 2] = 120 if (x // 45 + y // 60) % 2 == 0 else 40
        ref_path = tmp / "ref.png"
        lb.write_png_stored(ref_path, ref_w, ref_h, bytes(ref_rgb))
        compare_path = tmp / "compare.png"
        compare_res = lb.render_character_sheet(
            "inventor", lib, STYLE_DIR, compare_path,
            compare_ref=str(ref_path), compare_out=str(compare_path))
        assert compare_res["mode"] == "compare"
        cw, ch, combo_rgb = _read_png_stored(compare_path)
        assert (cw, ch) == (1080, 960), (cw, ch)
        left = bytearray(ref_w * ref_h * 3)
        right = bytearray(ref_w * ref_h * 3)
        for y in range(ref_h):
            row = combo_rgb[y * cw * 3:(y + 1) * cw * 3]
            left[y * ref_w * 3:(y + 1) * ref_w * 3] = row[:ref_w * 3]
            right[y * ref_w * 3:(y + 1) * ref_w * 3] = row[ref_w * 3:ref_w * 6]
        assert bytes(left) == bytes(ref_rgb), "reference must be placed left at 1:1"
        assert _variance(bytes(right), step=11) > 100.0, _variance(bytes(right))
        assert _mad(bytes(left), bytes(right)) > 5.0
        print("PASS compare_png dims=%dx%d left_matches_ref=true right_variance=%.1f"
              % (cw, ch, _variance(bytes(right), step=11)))

        # Off-palette colors are rejected strictly.
        chars = lb.starter_characters(STYLE_ID)
        props = lb.starter_props(STYLE_ID)
        bad_char = copy.deepcopy(chars["guard"])
        bad_char["traits"]["primary_color"] = "#00FF00"
        try:
            lb.validate_character(bad_char, style, props.keys())
            raise AssertionError("off-palette character color was accepted")
        except ValueError as exc:
            assert "off-palette" in str(exc), str(exc)
        bad_char2 = copy.deepcopy(chars["inventor"])
        bad_char2["traits"]["accent_color"] = "neon"
        try:
            lb.validate_character(bad_char2, style, props.keys())
            raise AssertionError("unknown character palette key was accepted")
        except ValueError as exc:
            assert "off-palette" in str(exc), str(exc)
        bad_prop = copy.deepcopy(props["coin"])
        bad_prop["color"] = "#123456"
        try:
            lb.validate_prop(bad_prop, style)
            raise AssertionError("off-palette prop color was accepted")
        except ValueError as exc:
            assert "off-palette" in str(exc), str(exc)
        bad_keys = copy.deepcopy(props["chart_card"])
        bad_keys["palette_keys"] = ["primary", "not_a_key"]
        try:
            lb.validate_prop(bad_keys, style)
            raise AssertionError("unlocked prop palette key was accepted")
        except ValueError as exc:
            assert "locked" in str(exc), str(exc)
        # Exact locked palette hex values remain valid.
        assert lb.validate_color_ref("#2E4057", style["palette"], "test") == "#2E4057"
        print("PASS off_palette_rejection")

        # Deterministic archive + adapter pack/restore through video_library.
        tar_a = tmp / "a.tar.gz"
        tar_b = tmp / "b.tar.gz"
        lb.pack_library(STYLE_ID, lib, tar_a)
        lb.pack_library(STYLE_ID, lib, tar_b)
        assert _sha256(tar_a) == _sha256(tar_b), "library archive is not deterministic"
        adapter = LocalAdapter(str(tmp / "adapter"))
        saved = lb.save_library_pack(STYLE_ID, lib, adapter)
        assert saved["archive_name"] == "toon-explainer_library.tar.gz"
        folder = tmp / "adapter" / "03_LIBRARY"
        assert (folder / "toon-explainer_library.tar.gz").is_file()
        assert (folder / "toon-explainer_manifest.json").is_file()
        assert (folder / "manifest.json").is_file()
        restored = tmp / "restored_library"
        loaded = lb.load_library_pack(STYLE_ID, restored, adapter)
        assert loaded["workspace"] == "video_library"
        restored_manifest = json.loads(
            (restored / "manifest.json").read_text(encoding="utf-8"))
        assert restored_manifest == manifest
        restored_check = lb.validate_library(restored, style, require_sheets=True)
        assert sorted(restored_check["characters"]) == ["guard", "inventor", "narrator_host"]
        for rel in ("manifest.json", "characters/inventor.json",
                    "characters/guard.json", "characters/narrator_host.json",
                    "props/briefcase.json", "props/magnifying_glass.json",
                    "props/coin.json", "props/chart_card.json",
                    "sheets/inventor_sheet.png", "sheets/guard_sheet.png",
                    "sheets/narrator_host_sheet.png"):
            assert (restored / rel).is_file(), rel
            assert (restored / rel).read_bytes() == (lib / rel).read_bytes(), rel
        print("PASS library_adapter_sync archive_sha256=%s" % _sha256(tar_a)[:16])
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ---------------------------------------------------------------------------
# Test 3: 2-scene animated MP4 via render_pipeline with custom library assets
# ---------------------------------------------------------------------------


def _ffprobe(path: Path) -> dict:
    probe = _run([
        "ffprobe", "-v", "error", "-print_format", "json",
        "-show_format", "-show_streams", str(path),
    ])
    assert probe.returncode == 0, probe.stderr
    return json.loads(probe.stdout)


def _rate_value(text):
    if not text or text in ("N/A", "0/0"):
        return None
    try:
        return float(Fraction(text))
    except (ValueError, ZeroDivisionError):
        return None


def _check_video(path: Path, width: int, height: int, fps: int,
                 expected_duration: float) -> float:
    assert path.is_file() and path.stat().st_size > 0, path
    info = _ffprobe(path)
    streams = [s for s in info.get("streams", []) if s.get("codec_type") == "video"]
    assert len(streams) == 1, info.get("streams")
    video = streams[0]
    assert video.get("codec_name") == "h264", video
    assert int(video.get("width")) == width, video
    assert int(video.get("height")) == height, video
    assert video.get("pix_fmt") == "yuv420p", video
    r_rate = _rate_value(video.get("r_frame_rate"))
    assert r_rate is not None and abs(r_rate - float(fps)) < 0.01, video
    duration = float((info.get("format") or {}).get("duration") or 0)
    assert abs(duration - expected_duration) <= 0.12, (duration, expected_duration)
    return duration


def _extract_frames(path: Path, w: int = 54, h: int = 96) -> list[bytes]:
    cmd = [
        "ffmpeg", "-v", "error", "-i", str(path),
        "-vf", "scale=%d:%d" % (w, h), "-f", "rawvideo", "-pix_fmt", "rgb24", "-",
    ]
    res = subprocess.run(cmd, capture_output=True)
    assert res.returncode == 0, res.stderr.decode("utf-8", "replace")
    frame_size = w * h * 3
    assert len(res.stdout) >= frame_size * 2, len(res.stdout)
    assert len(res.stdout) % frame_size == 0, (len(res.stdout), frame_size)
    return [res.stdout[i:i + frame_size]
            for i in range(0, len(res.stdout), frame_size)]


def test_pipeline_v2_library_animation():
    if not _has_ffmpeg():
        print("SKIP pipeline_v2_library_animation (ffmpeg/ffprobe not installed)")
        return
    tmp = Path(tempfile.mkdtemp(prefix="v2_pipeline_"))
    try:
        style_file = STYLE_DIR / "style.json"
        lib = tmp / "lib"
        lb.build_starter_library(lib, STYLE_DIR, style_id=STYLE_ID,
                                 render_sheets=False)
        scenes = {
            "library": "lib",
            "scenes": [
                {
                    "id": "1",
                    "duration": 1.5,
                    "background": "studio",
                    "ground": True,
                    "caption": "V2 INVENTOR",
                    "subtitle": "VILLAIN COMBO",
                    "transition": "slide",
                    "transition_sec": 0.20,
                    "camera": {"zoom": 1.03, "pan_x": 0.015, "pan_y": 0.0},
                    "characters": [
                        {
                            "character": "inventor",
                            "x": 0.34, "y": 0.82, "scale": 0.82,
                            "expression": "neutral",
                            "brow": "angry", "mouth": "smile", "gaze": "right",
                            "expressions": [
                                {"at": 0.0, "expression": "neutral",
                                 "brow": "angry", "mouth": "smile", "gaze": "right"},
                                {"at": 0.70, "expression": "neutral",
                                 "brow": "angry", "mouth": "talk_o", "gaze": "left"},
                            ],
                        },
                        {
                            "character": "guard",
                            "x": 0.68, "y": 0.82, "scale": 0.80,
                            "expression": "angry",
                            "expressions": [
                                {"at": 0.45, "expression": "suspicious",
                                 "gaze": "left"},
                            ],
                        },
                    ],
                    "props": [
                        {"name": "coin", "x": 0.50, "y": 0.34, "scale": 0.85},
                        {"name": "chart_card", "x": 0.84, "y": 0.58, "scale": 0.72},
                    ],
                    "motion_graphics": [
                        {"shape": "star", "x": 0.16, "y": 0.20, "size": 28,
                         "color": "accent", "layer": 0.62, "phase": 0.2},
                    ],
                },
                {
                    "id": "2",
                    "duration": 1.0,
                    "background": "city",
                    "ground": True,
                    "caption": "V2 GUARD",
                    "subtitle": "REUSABLE PROPS",
                    "transition": "fade",
                    "transition_sec": 0.20,
                    "camera": {"zoom": 1.01, "pan_x": -0.01, "pan_y": 0.0},
                    "characters": [
                        {
                            "character": "guard",
                            "x": 0.40, "y": 0.82, "scale": 0.84,
                            "expression": "neutral",
                            "brow": "angry", "mouth": "smile", "gaze": "center",
                        },
                        {
                            "character": "inventor",
                            "x": 0.68, "y": 0.82, "scale": 0.80,
                            "expression": "happy",
                            "expressions": [
                                {"at": 0.40, "expression": "neutral",
                                 "brow": "angry", "mouth": "smile"},
                            ],
                        },
                    ],
                    "props": [
                        {"name": "briefcase", "x": 0.50, "y": 0.88, "scale": 0.75},
                        {"name": "magnifying_glass", "x": 0.86, "y": 0.66,
                         "scale": 0.80},
                    ],
                },
            ],
        }
        scenes_path = tmp / "scenes.json"
        scenes_path.write_text(json.dumps(scenes), encoding="utf-8")
        work = tmp / "work"
        final = tmp / "final.mp4"
        started = time.perf_counter()
        res = _run([
            sys.executable, str(PIPELINE),
            "--scenes", str(scenes_path),
            "--work-dir", str(work),
            "--final-out", str(final),
            "--style", str(style_file),
            "--library", str(lib),
            "--width", "540", "--height", "960",
            "--fps", "24",
        ])
        elapsed = time.perf_counter() - started
        assert res.returncode == 0, res.stdout + res.stderr
        assert "PIPELINE_RENDER_OK" in res.stdout, res.stdout
        summary = json.loads(
            res.stdout.split("PIPELINE_RENDER_OK", 1)[1].strip().splitlines()[0])
        assert summary["status"] == "ok", summary
        assert summary["rendered_scenes"] == ["1", "2"], summary
        assert len(summary["tasks"]) == 2, summary
        assert abs(float(summary["expected_duration_sec"]) - 2.5) < 1e-6, summary
        for sid in ("1", "2"):
            assert (work / "final" / ("scene_%s.mp4" % sid)).is_file()
        print("BENCHMARK v2_pipeline 2 scenes elapsed=%.2fs" % elapsed)

        duration = _check_video(final, 540, 960, 24, 2.5)
        print("PASS v2_pipeline_ffprobe duration=%.3fs" % duration)

        frames = _extract_frames(final)
        assert len(frames) >= 58, len(frames)
        variances = [_variance(f) for f in frames]
        med_var = sorted(variances)[len(variances) // 2]
        assert med_var > 120.0, med_var
        assert sum(v > 80.0 for v in variances) >= len(frames) - 12, variances
        # Scene boundary at frame 36 (1.5s @ 24fps): big visual change.
        diffs = [_mad(frames[i], frames[i + 1]) for i in range(len(frames) - 1)]
        cut_idx = 36
        window = diffs[cut_idx - 8:cut_idx + 8]
        assert max(window) > 4.0, window
        interior = [diffs[i] for i in range(len(diffs))
                    if abs(i + 0.5 - cut_idx) > 10]
        med_diff = sorted(interior)[len(interior) // 2]
        assert max(window) > max(1.0, med_diff * 1.5), (window, med_diff)
        # Independent expressiveness inside scene 1 (villain -> talk_o pop).
        assert _mad(frames[6], frames[24]) > 1.0, _mad(frames[6], frames[24])
        # Distinct scenes (characters/props/background swapped).
        assert _mad(frames[14], frames[48]) > 5.0, _mad(frames[14], frames[48])
        print("PASS v2_pipeline_frames count=%d median_var=%.1f cut_mad=%.2f "
              "in_scene_mad=%.2f cross_scene_mad=%.2f"
              % (len(frames), med_var, max(window), _mad(frames[6], frames[24]),
                 _mad(frames[14], frames[48])))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def main():
    tests = [
        ("style extractor MP4 + adapter style sync",
         test_style_extractor_mp4_and_adapter),
        ("library builder sheets + compare + adapter library sync",
         test_library_builder_sheets_compare_and_adapter),
        ("pipeline V2 library animation",
         test_pipeline_v2_library_animation),
    ]
    passed = 0
    failed = 0
    for name, fn in tests:
        try:
            fn()
            passed += 1
        except Exception as exc:  # noqa: BLE001 - test runner boundary
            failed += 1
            print("FAIL %s: %s" % (name, exc))
    print("\nRESULT pass=%d fail=%d" % (passed, failed))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
