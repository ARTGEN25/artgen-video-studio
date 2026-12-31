#!/usr/bin/env python3
"""Phase V1 tests for the ARTGEN procedural C++ scene engine.

Covers:
  1. Build of bin/scene_render + bin/engine_selftest and all easing curves
     (bounce overshoot, continuous_camera non-zero velocity, palette strictness,
     rasterizer, captions, 7 expression presets, blink period).
  2. Strict JSON/palette validation and CLI error handling (no ffmpeg needed).
  3. Per-scene parallel pipeline rendering at 540x960 draft AND 1080x1920@24fps
     final, ffprobe validation (h264 / dimensions / 24fps / exact duration),
     non-flat frames and multiple scene transitions.
  4. Single-scene --scene-id re-render of scene 2 without touching scenes 1/3.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from fractions import Fraction
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
CPP = ROOT / "cpp_engine"
BIN = CPP / "bin"
SCENE_RENDER = BIN / "scene_render"
SELFTEST = BIN / "engine_selftest"
PIPELINE = ROOT / "src" / "render_pipeline.py"

LOCKED_PALETTE_1 = {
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
}


def _palette(n: int) -> dict:
    base = dict(LOCKED_PALETTE_1)
    if n == 2:
        base.update({
            "bg_top": "#2E4057",
            "bg_bottom": "#F26B4E",
            "midground": "#5DA9A6",
            "ground": "#24313F",
            "primary": "#FFD166",
            "accent": "#7EC8E3",
        })
    elif n == 3:
        base.update({
            "bg_top": "#1B1B24",
            "bg_bottom": "#5DA9A6",
            "midground": "#3F6B57",
            "ground": "#24313F",
            "primary": "#FFD166",
            "secondary": "#F26B4E",
            "accent": "#F2B48C",
        })
    return base


def _sample_scenes() -> dict:
    return {
        "fps": 24,
        "scenes": [
            {
                "id": "1",
                "duration": 1.0,
                "palette": _palette(1),
                "background": "city",
                "midground": "buildings",
                "caption": "SCENE ONE",
                "subtitle": "CITY HOOK",
                "transition": "fade",
                "transition_sec": 0.20,
                "camera": {"zoom": 1.02, "pan_x": 0.0, "pan_y": 0.0},
                "characters": [
                    {
                        "x": 0.52, "y": 0.80, "scale": 0.92, "yaw": 0.18,
                        "expression": "happy", "props": ["coat", "tie", "hat"],
                        "expressions": [
                            {"at": 0.15, "expression": "neutral"},
                            {"at": 0.45, "expression": "happy"},
                            {"at": 0.78, "expression": "shocked"},
                        ],
                    }
                ],
                "motion_graphics": [
                    {"shape": "star", "x": 0.18, "y": 0.22, "size": 34,
                     "color": "accent", "layer": 0.60, "phase": 0.3,
                     "drift": 0.03, "spin": 1.0},
                    {"shape": "circle", "x": 0.83, "y": 0.30, "size": 22,
                     "color": "primary", "layer": 0.80, "phase": 1.0,
                     "drift": 0.04, "spin": 0.5},
                ],
            },
            {
                "id": "2",
                "duration": 1.0,
                "palette": _palette(2),
                "background": "studio",
                "midground": "curtains",
                "caption": "SCENE TWO",
                "subtitle": "STUDIO LOOP",
                "transition": "slide",
                "transition_sec": 0.20,
                "camera": {"zoom": 1.03, "pan_x": 0.01, "pan_y": 0.0},
                "characters": [
                    {
                        "x": 0.48, "y": 0.80, "scale": 0.94, "yaw": -0.24,
                        "expression": "suspicious",
                        "props": ["coat", "tie", "hat"],
                        "expressions": [
                            {"at": 0.20, "expression": "happy"},
                            {"at": 0.58, "expression": "villain"},
                        ],
                    }
                ],
                "motion_graphics": [
                    {"shape": "triangle", "x": 0.80, "y": 0.24, "size": 30,
                     "color": "accent", "layer": 0.55, "phase": 0.0,
                     "drift": 0.03, "spin": -0.9},
                    {"shape": "ring", "x": 0.17, "y": 0.32, "size": 26,
                     "color": "primary", "layer": 0.90, "phase": 0.7,
                     "drift": 0.02, "spin": 0.4},
                ],
            },
            {
                "id": "3",
                "duration": 1.0,
                "palette": _palette(3),
                "background": "stage",
                "midground": "stage",
                "caption": "SCENE THREE",
                "subtitle": "STAGE FINALE",
                "transition": "zoom",
                "transition_sec": 0.20,
                "camera": {"zoom": 1.01, "pan_x": -0.01, "pan_y": 0.0},
                "characters": [
                    {
                        "x": 0.54, "y": 0.80, "scale": 0.95, "yaw": 0.30,
                        "expression": "angry", "props": ["coat", "tie"],
                        "expressions": [
                            {"at": 0.18, "expression": "sad"},
                            {"at": 0.55, "expression": "happy"},
                        ],
                    }
                ],
                "motion_graphics": [
                    {"shape": "star", "x": 0.20, "y": 0.26, "size": 32,
                     "color": "primary", "layer": 0.65, "phase": 1.2,
                     "drift": 0.025, "spin": 1.1},
                    {"shape": "bar", "x": 0.80, "y": 0.36, "size": 34,
                     "color": "accent", "layer": 0.75, "phase": 0.4,
                     "drift": 0.03, "spin": 0.6},
                ],
            },
        ],
    }


def _has_ffmpeg() -> bool:
    return bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))


def _run(cmd, **kwargs):
    return subprocess.run(cmd, capture_output=True, text=True, **kwargs)


def test_build_and_engine_selftest():
    res = _run(["make", "-C", str(CPP)])
    assert res.returncode == 0, res.stdout + res.stderr
    for binary in (BIN / "video_probe", SCENE_RENDER, SELFTEST):
        assert binary.is_file() and os.access(binary, os.X_OK), binary
    run = _run([str(SELFTEST)])
    assert run.returncode == 0, run.stdout + run.stderr
    assert "SELFTEST_OK" in run.stdout and "failures=0" in run.stdout, run.stdout
    m = re.search(r"SELFTEST_OK checks=(\d+)", run.stdout)
    assert m and int(m.group(1)) >= 40, run.stdout
    assert "render_1080p_ms=" in run.stdout, run.stdout
    # Bounce overshoot + continuous camera velocity are asserted in-selftest;
    # also verify the easing source exposes the required curve names.
    for name in ("easeLinear", "easeInOutCubic", "easePicoSuave",
                 "easeBounce", "easeSpring", "continuous_camera"):
        text = (CPP / "include" / "easing.hpp").read_text(encoding="utf-8")
        assert name in text, name
    print("PASS build_and_engine_selftest (%s)" % m.group(0))


def test_palette_and_cli_validation():
    tmp = Path(tempfile.mkdtemp(prefix="v1_validate_"))
    try:
        scenes = _sample_scenes()

        def write_case(data, name):
            path = tmp / name
            path.write_text(json.dumps(data), encoding="utf-8")
            return path

        missing = json.loads(json.dumps(scenes))
        del missing["scenes"][0]["palette"]["shadow"]
        p_missing = write_case(missing, "missing.json")
        bad_extra = json.loads(json.dumps(scenes))
        bad_extra["scenes"][0]["palette"]["neon"] = "#FFFFFF"
        p_extra = write_case(bad_extra, "extra.json")
        bad_hex = json.loads(json.dumps(scenes))
        bad_hex["scenes"][0]["palette"]["bg_top"] = "#12345"
        p_hex = write_case(bad_hex, "hex.json")
        malformed = tmp / "malformed.json"
        malformed.write_text("{not json", encoding="utf-8")

        for label, scene_path, expected in [
            ("missing key", p_missing, "palette"),
            ("extra key", p_extra, "palette"),
            ("bad hex", p_hex, "bg_top"),
            ("malformed JSON", malformed, "JSON"),
        ]:
            out = tmp / ("out_%s.mp4" % label.replace(" ", "_"))
            run = _run([
                str(SCENE_RENDER), "--scene", str(scene_path),
                "--scene-id", "1", "--out", str(out),
                "--width", "180", "--height", "320", "--fps", "24",
            ])
            combined = run.stdout + run.stderr
            assert run.returncode != 0, (label, combined)
            assert "SCENE_RENDER_FAIL" in combined, (label, combined)
            assert expected.lower() in combined.lower(), (label, combined)
            assert not out.exists(), (label, out)

        valid_path = write_case(scenes, "valid.json")
        run = _run([
            str(SCENE_RENDER), "--scene", str(valid_path),
            "--scene-id", "does-not-exist", "--out", str(tmp / "x.mp4"),
        ])
        assert run.returncode != 0, run.stdout + run.stderr
        assert "not found" in (run.stdout + run.stderr), run.stdout + run.stderr
        run2 = _run([str(SCENE_RENDER), "--scene", str(valid_path),
                     "--scene-id", "1", "--out", str(tmp / "x.mp4"),
                     "--width", "181", "--height", "320"])
        assert run2.returncode != 0, run2.stdout + run2.stderr
        # Pipeline rejects duplicate scene ids before invoking ffmpeg.
        dup = json.loads(json.dumps(scenes))
        dup["scenes"][1]["id"] = "1"
        p_dup = write_case(dup, "dup.json")
        run3 = _run([sys.executable, str(PIPELINE), "--scenes", str(p_dup),
                     "--work-dir", str(tmp / "w"),
                     "--final-out", str(tmp / "dup.mp4")])
        assert run3.returncode != 0, run3.stdout + run3.stderr
        assert "duplicate scene id" in (run3.stdout + run3.stderr), run3.stdout + run3.stderr
        print("PASS palette_and_cli_validation")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _ffprobe(path: Path) -> dict:
    probe = _run([
        "ffprobe", "-v", "error", "-print_format", "json",
        "-show_format", "-show_streams", str(path),
    ])
    assert probe.returncode == 0, probe.stderr
    return json.loads(probe.stdout)


def _rate_value(text: str | None):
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
    avg_rate = _rate_value(video.get("avg_frame_rate"))
    assert r_rate is not None and abs(r_rate - float(fps)) < 0.01, video
    if avg_rate is not None:
        assert abs(avg_rate - float(fps)) < 0.01, video
    duration = float((info.get("format") or {}).get("duration") or 0)
    assert abs(duration - expected_duration) <= 0.12, (
        duration, expected_duration, info.get("format"))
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


def _frame_variance(frame: bytes) -> float:
    n = len(frame)
    mean = sum(frame) / n
    return sum((b - mean) ** 2 for b in frame) / n


def _frame_mad(a: bytes, b: bytes) -> float:
    return sum(abs(x - y) for x, y in zip(a, b)) / len(a)


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_pipeline_render_and_single_scene_rerender():
    if not _has_ffmpeg():
        print("SKIP pipeline_render_and_single_scene_rerender (ffmpeg/ffprobe not installed)")
        return
    tmp = Path(tempfile.mkdtemp(prefix="v1_pipeline_"))
    try:
        scenes_path = tmp / "scenes.json"
        scenes_path.write_text(json.dumps(_sample_scenes()), encoding="utf-8")
        work = tmp / "work"
        final = tmp / "final.mp4"
        draft = tmp / "draft.mp4"
        cmd = [
            sys.executable, str(PIPELINE),
            "--scenes", str(scenes_path),
            "--work-dir", str(work),
            "--final-out", str(final),
            "--draft-out", str(draft),
            "--fps", "24",
        ]
        started = time.perf_counter()
        run = _run(cmd)
        elapsed = time.perf_counter() - started
        assert run.returncode == 0, run.stdout + run.stderr
        assert "PIPELINE_RENDER_OK" in run.stdout, run.stdout
        summary = json.loads(
            run.stdout.split("PIPELINE_RENDER_OK", 1)[1].strip().splitlines()[0]
        )
        assert summary["status"] == "ok", summary
        assert summary["rendered_scenes"] == ["1", "2", "3"], summary
        assert summary["scene_count"] == 3, summary
        assert len(summary["tasks"]) == 6, summary  # 3 scenes x final + draft
        assert abs(float(summary["expected_duration_sec"]) - 3.0) < 1e-6, summary
        assert summary["workers"] <= (os.cpu_count() or 1), summary
        for sid in ("1", "2", "3"):
            assert (work / "final" / ("scene_%s.mp4" % sid)).is_file()
            assert (work / "draft" / ("scene_%s.mp4" % sid)).is_file()
        print("BENCHMARK pipeline_render final+draft 3x1s elapsed=%.2fs" % elapsed)

        final_duration = _check_video(final, 1080, 1920, 24, 3.0)
        draft_duration = _check_video(draft, 540, 960, 24, 3.0)
        print("PASS draft_540x960 duration=%.3fs and final_1080x1920 duration=%.3fs"
              % (draft_duration, final_duration))

        # Non-flat frames + multiple scene transitions across the 3 scenes.
        frames = _extract_frames(final)
        assert len(frames) == 72, len(frames)
        variances = [_frame_variance(f) for f in frames]
        med_var = sorted(variances)[len(variances) // 2]
        assert med_var > 150.0, med_var
        assert sum(v > 100.0 for v in variances) >= 50, variances
        for mid_idx in (12, 36, 60):
            assert variances[mid_idx] > 150.0, (mid_idx, variances[mid_idx])
        for a, b in ((12, 36), (36, 60), (12, 60)):
            assert _frame_mad(frames[a], frames[b]) > 5.0, (a, b)
        diffs = [_frame_mad(frames[i], frames[i + 1])
                 for i in range(len(frames) - 1)]
        cuts = (24, 48)
        boundary_max = []
        for cut in cuts:
            window = diffs[max(0, cut - 8):min(len(diffs), cut + 8)]
            boundary_max.append(max(window))
        assert all(v > 2.0 for v in boundary_max), boundary_max
        interior = [diffs[i] for i in range(len(diffs))
                    if all(abs(i + 0.5 - c) > 10 for c in cuts)]
        med_diff = sorted(interior)[len(interior) // 2]
        assert max(boundary_max) > max(1.0, med_diff * 1.5), (boundary_max, med_diff)
        transition_hits = sum(d > max(1.0, med_diff * 1.5) for d in diffs)
        assert transition_hits >= 2, (transition_hits, med_diff)
        print("PASS non_flat_and_transitions median_var=%.1f median_mad=%.3f "
              "boundary_mad=%s" % (med_var, med_diff,
                                   ["%.2f" % v for v in boundary_max]))

        # Single-scene rerender of scene 2 without touching scenes 1/3.
        final_seg = {sid: work / "final" / ("scene_%s.mp4" % sid)
                     for sid in ("1", "2", "3")}
        draft_seg = {sid: work / "draft" / ("scene_%s.mp4" % sid)
                     for sid in ("1", "2", "3")}
        before = {}
        for sid in ("1", "3"):
            before[sid] = (
                final_seg[sid].stat().st_mtime_ns, _sha256(final_seg[sid]),
                draft_seg[sid].stat().st_mtime_ns, _sha256(draft_seg[sid]),
            )
        final_seg["2"].unlink()
        rerender_final = tmp / "final_rerender.mp4"
        rerun = _run([
            sys.executable, str(PIPELINE),
            "--scenes", str(scenes_path),
            "--work-dir", str(work),
            "--final-out", str(rerender_final),
            "--scene-id", "2",
            "--fps", "24",
        ])
        assert rerun.returncode == 0, rerun.stdout + rerun.stderr
        summary2 = json.loads(
            rerun.stdout.split("PIPELINE_RENDER_OK", 1)[1].strip().splitlines()[0]
        )
        assert summary2["rendered_scenes"] == ["2"], summary2
        assert len(summary2["tasks"]) == 1, summary2
        assert summary2["tasks"][0]["scene_id"] == "2", summary2
        assert summary2["tasks"][0]["quality"] == "final", summary2
        assert final_seg["2"].is_file(), final_seg["2"]
        for sid in ("1", "3"):
            after = (
                final_seg[sid].stat().st_mtime_ns, _sha256(final_seg[sid]),
                draft_seg[sid].stat().st_mtime_ns, _sha256(draft_seg[sid]),
            )
            assert after == before[sid], ("scene %s was unexpectedly touched" % sid)
        _check_video(rerender_final, 1080, 1920, 24, 3.0)
        print("PASS single_scene_rerender scene=2 untouched=1,3")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def main():
    tests = [
        ("build and engine selftest", test_build_and_engine_selftest),
        ("palette and CLI validation", test_palette_and_cli_validation),
        ("pipeline render and single-scene rerender",
         test_pipeline_render_and_single_scene_rerender),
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
