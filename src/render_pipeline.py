#!/usr/bin/env python3
"""Per-scene parallel render orchestrator for the C++ engine (V1-V3).

Compiles cpp_engine/bin/scene_render when needed, renders each scene segment
in parallel (bounded by os.cpu_count()) into final/draft work folders, then
concatenates the segments with ffmpeg into final/draft MP4s. Phase V3 adds
optional --audio (AAC mux) and --captions (.ass burn-in) with ffprobe stream
verification (video=1 + audio=1 when audio is supplied).

Supports --scene-id for a single-scene re-render while keeping all other scene
segments untouched.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CPP_DIR = ROOT / "cpp_engine"
BINARY = CPP_DIR / "bin" / "scene_render"
SAFE_ID = re.compile(r"^[A-Za-z0-9._-]+$")


def _engine_sources() -> list[Path]:
    files = [CPP_DIR / "Makefile", CPP_DIR / "src" / "scene_render.cpp"]
    files.extend(sorted((CPP_DIR / "include").glob("*.hpp")))
    files.extend(sorted((CPP_DIR / "third_party").glob("*.hpp")))
    return [f for f in files if f.is_file()]


def ensure_binary(force: bool = False) -> Path:
    """Compile bin/scene_render if it is missing or older than its sources."""
    if not force and BINARY.is_file() and os.access(BINARY, os.X_OK):
        built = BINARY.stat().st_mtime
        newest = max((f.stat().st_mtime for f in _engine_sources()), default=0.0)
        if built >= newest:
            return BINARY
    res = subprocess.run(
        ["make", "-C", str(CPP_DIR), "bin/scene_render"],
        capture_output=True,
        text=True,
    )
    if res.returncode != 0:
        raise RuntimeError(
            "cpp_engine build failed:\n" + (res.stdout or "") + (res.stderr or "")
        )
    if not (BINARY.is_file() and os.access(BINARY, os.X_OK)):
        raise RuntimeError(f"scene_render binary missing after build: {BINARY}")
    return BINARY


def _normalize_id(raw) -> str:
    if isinstance(raw, bool):
        raise ValueError("scene id cannot be a boolean")
    if isinstance(raw, (int, float)):
        return str(int(round(raw)))
    if isinstance(raw, str):
        return raw
    raise ValueError("scene id must be a string or number")


def load_scenes(path: Path) -> list[dict]:
    """Load and minimally validate a scenes.json file."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise RuntimeError(f"scenes file not found: {path}") from exc
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"invalid scenes JSON {path}: {exc}") from exc
    if isinstance(data, dict):
        data = data.get("scenes")
    if not isinstance(data, list) or not data:
        raise RuntimeError("scenes JSON must contain a non-empty 'scenes' array")
    scenes = []
    seen: set[str] = set()
    for index, item in enumerate(data):
        if not isinstance(item, dict):
            raise RuntimeError(f"scene #{index + 1} must be an object")
        if "id" not in item:
            raise RuntimeError(f"scene #{index + 1} is missing 'id'")
        sid = _normalize_id(item["id"])
        if not sid or len(sid) > 64 or not SAFE_ID.match(sid) or sid in (".", ".."):
            raise RuntimeError(f"scene #{index + 1} has an unsafe id: {sid!r}")
        if sid in seen:
            raise RuntimeError(f"duplicate scene id: {sid}")
        seen.add(sid)
        try:
            duration = float(item.get("duration"))
        except (TypeError, ValueError) as exc:
            raise RuntimeError(f"scene {sid} has invalid duration") from exc
        if not (0.05 <= duration <= 60.0):
            raise RuntimeError(f"scene {sid} duration out of range: {duration}")
        scenes.append({"id": sid, "duration": duration})
    return scenes


def _parse_dims(width: int, height: int, label: str) -> None:
    if width < 16 or height < 16 or width > 3840 or height > 3840:
        raise RuntimeError(f"{label} dimensions out of range: {width}x{height}")
    if width % 2 or height % 2:
        raise RuntimeError(f"{label} dimensions must be even for yuv420p")


def _run_task(task: dict, env: dict) -> dict:
    out_path = Path(task["out"])
    out_path.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        str(BINARY),
        "--scene", str(task["scenes_file"]),
        "--scene-id", task["scene_id"],
        "--out", str(out_path),
        "--width", str(task["width"]),
        "--height", str(task["height"]),
        "--fps", str(task["fps"]),
    ]
    if task.get("style_file"):
        cmd += ["--style", str(task["style_file"])]
    if task.get("library_dir"):
        cmd += ["--library", str(task["library_dir"])]
    started = time.perf_counter()
    res = subprocess.run(cmd, capture_output=True, text=True, env=env)
    elapsed = time.perf_counter() - started
    if res.returncode != 0:
        detail = (res.stderr or res.stdout or "").strip()
        raise RuntimeError(
            f"scene_render failed for scene {task['scene_id']} "
            f"({task['quality']} {task['width']}x{task['height']}): {detail}"
        )
    return {
        "scene_id": task["scene_id"],
        "quality": task["quality"],
        "width": task["width"],
        "height": task["height"],
        "out": str(out_path),
        "elapsed_sec": round(elapsed, 3),
        "stdout": res.stdout.strip(),
    }


def _concat_quote(path: Path) -> str:
    return "'" + str(path.resolve()).replace("'", "'\\''") + "'"


def concat_segments(segments: list[Path], out_path: Path, fps: int,
                    work_dir: Path) -> None:
    """Concatenate per-scene MP4 segments into a single final/draft MP4."""
    if not segments:
        raise RuntimeError("no scene segments to concatenate")
    for seg in segments:
        if not seg.is_file() or seg.stat().st_size <= 0:
            raise RuntimeError(
                f"missing scene segment {seg}; render all scenes before concatenating"
            )
    if shutil.which("ffmpeg") is None:
        raise RuntimeError("ffmpeg not found on PATH")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    list_path = work_dir / f"{out_path.stem}.concat.txt"
    list_path.parent.mkdir(parents=True, exist_ok=True)
    list_path.write_text(
        "".join(f"file {_concat_quote(seg)}\n" for seg in segments),
        encoding="utf-8",
    )
    copy_cmd = [
        "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
        "-f", "concat", "-safe", "0", "-i", str(list_path),
        "-c", "copy", "-movflags", "+faststart", str(out_path),
    ]
    res = subprocess.run(copy_cmd, capture_output=True, text=True)
    if res.returncode == 0 and out_path.is_file() and out_path.stat().st_size > 0:
        return
    # Fallback: re-encode the concat if stream-copy rejects the segments.
    reencode_cmd = [
        "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
        "-f", "concat", "-safe", "0", "-i", str(list_path),
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
        "-pix_fmt", "yuv420p", "-r", str(fps), "-movflags", "+faststart",
        str(out_path),
    ]
    res2 = subprocess.run(reencode_cmd, capture_output=True, text=True)
    if res2.returncode != 0:
        raise RuntimeError(
            "ffmpeg concat failed: "
            + ((res.stderr or "") + (res2.stderr or "")).strip()
        )


def _probe_stream_counts(path: Path) -> dict:
    if shutil.which("ffprobe") is None:
        raise RuntimeError("ffprobe not found on PATH")
    res = subprocess.run([
        "ffprobe", "-v", "error", "-print_format", "json",
        "-show_format", "-show_streams", str(path),
    ], capture_output=True, text=True)
    if res.returncode != 0:
        raise RuntimeError(f"ffprobe failed for {path}: {res.stderr.strip()}")
    info = json.loads(res.stdout)
    video = [s for s in info.get("streams", []) if s.get("codec_type") == "video"]
    audio = [s for s in info.get("streams", []) if s.get("codec_type") == "audio"]
    return {
        "video": len(video),
        "audio": len(audio),
        "duration": float((info.get("format") or {}).get("duration") or 0),
        "video_codec": video[0].get("codec_name") if video else None,
        "audio_codec": audio[0].get("codec_name") if audio else None,
    }


def assemble_with_media(
    segments: list[Path],
    out_path: Path,
    fps: int,
    work_dir: Path,
    audio: Path | None = None,
    captions: Path | None = None,
) -> None:
    """Concat segments, then burn ASS captions and/or mux AAC audio."""
    if audio is not None and (not audio.is_file() or audio.stat().st_size <= 0):
        raise RuntimeError(f"audio file missing or empty: {audio}")
    if captions is not None and (not captions.is_file() or captions.stat().st_size <= 0):
        raise RuntimeError(f"captions file missing or empty: {captions}")
    if audio is None and captions is None:
        concat_segments(segments, out_path, fps, work_dir)
        return

    base_path = out_path
    temp_base = None
    if audio is not None or captions is not None:
        temp_base = work_dir / f"{out_path.stem}.base.mp4"
        concat_segments(segments, temp_base, fps, work_dir)
        base_path = temp_base

    out_path.parent.mkdir(parents=True, exist_ok=True)
    base_abs = base_path.resolve()
    out_abs = out_path.resolve()
    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", str(base_abs)]
    if audio is not None:
        cmd += ["-i", str(audio.resolve())]
    vf = None
    if captions is not None:
        # Copy the ASS next to the work dir and run from there so the filter
        # path contains no special characters needing escaping.
        work_dir.mkdir(parents=True, exist_ok=True)
        burn_ass = work_dir / "captions_burn.ass"
        shutil.copyfile(captions, burn_ass)
        vf = "ass=captions_burn.ass"
        cmd += ["-vf", vf]
    cmd += ["-map", "0:v:0"]
    if audio is not None:
        cmd += ["-map", "1:a:0", "-af", "apad"]
    if captions is not None:
        cmd += [
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
            "-pix_fmt", "yuv420p", "-r", str(fps),
        ]
    else:
        cmd += ["-c:v", "copy"]
    if audio is not None:
        cmd += ["-c:a", "aac", "-b:a", "160k", "-ar", "48000", "-shortest"]
    else:
        cmd += ["-an"]
    cmd += ["-movflags", "+faststart", str(out_abs)]

    run_cwd = str(work_dir.resolve())
    res = subprocess.run(cmd, capture_output=True, text=True, cwd=run_cwd)
    if res.returncode != 0 or not out_abs.is_file() or out_abs.stat().st_size <= 0:
        raise RuntimeError(
            "ffmpeg media mux failed: " + (res.stderr or res.stdout or "").strip()[:400]
        )
    if audio is not None:
        counts = _probe_stream_counts(out_abs)
        if counts["video"] != 1 or counts["audio"] != 1:
            raise RuntimeError(
                f"muxed output missing streams (video={counts['video']}, "
                f"audio={counts['audio']}): {out_abs}"
            )
    if temp_base is not None and temp_base.exists():
        try:
            temp_base.unlink()
        except OSError:
            pass


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Parallel per-scene renderer for ARTGEN Video Studio V1."
    )
    parser.add_argument("--scenes", required=True, help="Path to scenes.json")
    parser.add_argument("--work-dir", default="out/render",
                        help="Directory for per-scene segments and concat lists")
    parser.add_argument("--final-out", default=None,
                        help="Final 1080x1920 concatenated MP4 path")
    parser.add_argument("--draft-out", default=None,
                        help="Draft 540x960 concatenated MP4 path")
    parser.add_argument("--scene-id", default=None,
                        help="Only re-render this scene id (other segments kept)")
    parser.add_argument("--width", type=int, default=1080)
    parser.add_argument("--height", type=int, default=1920)
    parser.add_argument("--draft-width", type=int, default=540)
    parser.add_argument("--draft-height", type=int, default=960)
    parser.add_argument("--fps", type=int, default=24)
    parser.add_argument("--workers", type=int, default=0,
                        help="Max parallel scene tasks (0 = os.cpu_count())")
    parser.add_argument("--skip-compile", action="store_true",
                        help="Require an already-built bin/scene_render")
    parser.add_argument("--style", default=None,
                        help="Optional V2 style.json passed to scene_render")
    parser.add_argument("--library", default=None,
                        help="Optional V2 library directory passed to scene_render")
    parser.add_argument("--audio", default=None,
                        help="Optional V3 audio track (WAV/M4A) muxed as AAC")
    parser.add_argument("--captions", default=None,
                        help="Optional V3 .ass subtitle track burned into video")
    return parser


def run(args: argparse.Namespace) -> dict:
    started = time.perf_counter()
    scenes_file = Path(args.scenes)
    work_dir = Path(args.work_dir)
    if args.fps < 1 or args.fps > 120:
        raise RuntimeError(f"fps out of range: {args.fps}")
    _parse_dims(args.width, args.height, "final")
    scenes = load_scenes(scenes_file)

    final_out = args.final_out
    draft_out = args.draft_out
    need_final = final_out is not None
    need_draft = draft_out is not None
    if not need_final and not need_draft:
        final_out = str(work_dir / "final.mp4")
        need_final = True
    qualities: list[tuple[str, int, int]] = []
    if need_final:
        qualities.append(("final", args.width, args.height))
    if need_draft:
        _parse_dims(args.draft_width, args.draft_height, "draft")
        qualities.append(("draft", args.draft_width, args.draft_height))

    if args.skip_compile:
        if not (BINARY.is_file() and os.access(BINARY, os.X_OK)):
            raise RuntimeError(f"scene_render binary not built: {BINARY}")
    else:
        ensure_binary()

    scene_by_id = {s["id"]: s for s in scenes}
    all_ids = [s["id"] for s in scenes]
    if args.scene_id is not None:
        target_id = _normalize_id(args.scene_id)
        if target_id not in scene_by_id:
            raise RuntimeError(
                f"scene id {target_id!r} not found (available: {', '.join(all_ids)})"
            )
        target_ids = [target_id]
    else:
        target_ids = all_ids

    task_list = []
    for quality, width, height in qualities:
        seg_dir = work_dir / quality
        seg_dir.mkdir(parents=True, exist_ok=True)
        for sid in target_ids:
            task_list.append({
                "quality": quality,
                "scene_id": sid,
                "width": width,
                "height": height,
                "fps": args.fps,
                "out": seg_dir / f"scene_{sid}.mp4",
                "scenes_file": scenes_file,
                "style_file": args.style,
                "library_dir": args.library,
            })

    cpu_count = max(1, os.cpu_count() or 1)
    requested = args.workers if args.workers and args.workers > 0 else cpu_count
    max_workers = max(1, min(requested, cpu_count, len(task_list)))
    omp_threads = max(1, cpu_count // max_workers)
    env = dict(os.environ)
    env["OMP_NUM_THREADS"] = str(omp_threads)

    results = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as pool:
        futures = [pool.submit(_run_task, task, env) for task in task_list]
        for future in concurrent.futures.as_completed(futures):
            result = future.result()
            results.append(result)
            print(
                f"[render] scene={result['scene_id']} quality={result['quality']} "
                f"{result['width']}x{result['height']} elapsed={result['elapsed_sec']:.3f}s",
                flush=True,
            )

    order = {sid: i for i, sid in enumerate(all_ids)}
    results.sort(key=lambda r: (r["quality"], order[r["scene_id"]]))
    rendered_ids = sorted(
        {r["scene_id"] for r in results}, key=lambda sid: order[sid]
    )

    audio_path = Path(args.audio) if getattr(args, "audio", None) else None
    captions_path = Path(args.captions) if getattr(args, "captions", None) else None
    final_path = None
    draft_path = None
    stream_reports: dict = {}
    for quality, _w, _h in qualities:
        seg_dir = work_dir / quality
        segments = [seg_dir / f"scene_{sid}.mp4" for sid in all_ids]
        if quality == "final":
            final_path = Path(final_out)
            assemble_with_media(segments, final_path, args.fps, seg_dir,
                                audio_path, captions_path)
        else:
            draft_path = Path(draft_out)
            assemble_with_media(segments, draft_path, args.fps, seg_dir,
                                audio_path, captions_path)
        if audio_path is not None:
            target = final_path if quality == "final" else draft_path
            stream_reports[quality] = _probe_stream_counts(target)

    expected_duration = sum(
        max(1, round(s["duration"] * args.fps)) / args.fps for s in scenes
    )
    elapsed = time.perf_counter() - started
    summary = {
        "status": "ok",
        "scene_count": len(scenes),
        "rendered_scenes": rendered_ids,
        "tasks": [
            {k: r[k] for k in
             ("scene_id", "quality", "width", "height", "out", "elapsed_sec")}
            for r in results
        ],
        "workers": max_workers,
        "omp_threads_per_task": omp_threads,
        "fps": args.fps,
        "expected_duration_sec": round(expected_duration, 6),
        "elapsed_sec": round(elapsed, 3),
        "final": str(final_path) if final_path is not None else None,
        "draft": str(draft_path) if draft_path is not None else None,
        "work_dir": str(work_dir),
        "audio": str(audio_path) if audio_path is not None else None,
        "captions": str(captions_path) if captions_path is not None else None,
        "streams": stream_reports,
    }
    return summary


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        summary = run(args)
    except Exception as exc:  # noqa: BLE001 - CLI boundary
        print(f"PIPELINE_RENDER_FAIL: {exc}", file=sys.stderr)
        return 1
    print("PIPELINE_RENDER_OK " + json.dumps(summary, sort_keys=True), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
