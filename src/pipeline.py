#!/usr/bin/env python3
"""pipeline.py -- Phase V4 full async Video Studio orchestrator.

Two-stage lifecycle wired to the 7-input ``video-studio.yml`` contract:

  edit_only:   style+script -> voice align -> SFX -> captions -> 540x960
               (or 960x540) draft render -> visual_critic (max 2 repair
               rounds) -> preview + ckpt + contact_sheet/cenas upload ->
               TASK_RESULT awaiting_approval (unless auto_approve=true).
  build_only:  restore ckpt from video_checkpoints -> script_director
               --parse-cenas (zero LLM tokens, honors manual cenas.md edits)
               -> snap to words -> final 1080x1920@24fps (or 1920x1080@24fps)
               render + audio/captions mux -> ffprobe (video=1, audio=1) ->
               final contact-sheet sanity check -> upload final + run log ->
               TASK_RESULT DONE (gpu_route=cpp_procedural).
  all / auto_approve=true: runs edit -> build seamlessly in one pass.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tarfile
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

SRC_DIR = Path(__file__).resolve().parent
REPO_ROOT = SRC_DIR.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

import audio_aligner as aa  # noqa: E402
import script_director  # noqa: E402
from adapters import AdapterError, get_adapter  # noqa: E402

VIDEO_STAGES = ("edit_only", "build_only", "all")
DEFAULT_STYLE_ID = "toon-explainer"
DEFAULT_FPS = 24
PY = sys.executable


def _parse_bool(value: Any) -> bool:
    return str(value if value is not None else "").strip().lower() in ("1", "true", "yes", "on")


def _safe_task(value: Any) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_-]+", "_", str(value or "")).strip("._-")
    return cleaned[:60] or "manual"


def _scrub(text: Any) -> str:
    out = str(text if text is not None else "")
    for key in ("APPS_SCRIPT_TOKEN", "APPS_SCRIPT_URL", "GEMINI_API_KEY"):
        secret = os.environ.get(key, "").strip()
        if secret:
            out = out.replace(secret, "<masked>")
    return out


def _dims(fmt: str, draft: bool = False) -> Tuple[int, int]:
    if fmt == "9:16":
        return (540, 960) if draft else (1080, 1920)
    return (960, 540) if draft else (1920, 1080)


class _Run:
    """Collects run log lines and scrubbed console progress."""

    def __init__(self, work_dir: Path):
        self.work_dir = work_dir
        self.lines: List[str] = []

    def log(self, text: Any) -> None:
        line = _scrub(text)
        self.lines.append(line)
        print(line, flush=True)

    def cmd(self, cmd: List[str], check: bool = True) -> subprocess.CompletedProcess:
        self.lines.append("$ " + _scrub(" ".join(str(c) for c in cmd)))
        res = subprocess.run(cmd, capture_output=True, text=True, env=dict(os.environ))
        for stream in (res.stdout, res.stderr):
            for line in (stream or "").splitlines():
                if line.strip():
                    self.log("  " + line.rstrip()[:500])
        if check and res.returncode != 0:
            tail = _scrub((res.stderr or res.stdout or "").strip())[-500:]
            raise RuntimeError("command failed (%d): %s" % (res.returncode, tail))
        return res

    def emit_stage(self, adapter, base: Dict[str, Any], phase: str,
                   extra: Optional[Dict[str, Any]] = None) -> None:
        print("PROGRESS " + phase, flush=True)
        payload = dict(base)
        payload.update({"status": "running", "phase": phase, "progress": phase})
        if extra:
            payload.update(extra)
        res = adapter.emit_stage(payload)
        if str(res.get("status") or "").lower() == "error":
            raise RuntimeError("VIDEO_STAGE failed: %s" % res.get("message", ""))


# ---------------------------------------------------------------------------
# Asset loading / preparation
# ---------------------------------------------------------------------------


def _copy_library_minimal(src: Path, dst: Path) -> None:
    dst.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(src / "manifest.json", dst / "manifest.json")
    for sub in ("characters", "props"):
        if (src / sub).is_dir():
            shutil.copytree(src / sub, dst / sub, dirs_exist_ok=True)


def _load_style_library(adapter, style_id: str, work_dir: Path,
                        run: _Run) -> Tuple[Path, Path]:
    style_dir = work_dir / "style"
    lib_dir = work_dir / "library"
    style_ok = False
    try:
        import style_extractor as se
        se.load_style_pack(style_id, style_dir, adapter)
        style_ok = (style_dir / "style.json").is_file()
    except Exception as exc:  # noqa: BLE001 - fall back to bundled starter
        run.lines.append("style adapter load skipped: %s" % _scrub(str(exc))[:180])
    if not style_ok:
        starter = REPO_ROOT / "styles" / style_id
        if not (starter / "style.json").is_file():
            raise RuntimeError("unknown style_id '%s' (no starter or adapter pack)" % style_id)
        style_dir.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(starter / "style.json", style_dir / "style.json")
        if (starter / "estilo.md").is_file():
            shutil.copyfile(starter / "estilo.md", style_dir / "estilo.md")
        run.log("STYLE starter=%s" % style_id)
    lib_ok = False
    try:
        import library_builder as lb
        lb.load_library_pack(style_id, lib_dir, adapter)
        lib_ok = (lib_dir / "manifest.json").is_file()
    except Exception as exc:  # noqa: BLE001 - fall back to bundled starter
        run.lines.append("library adapter load skipped: %s" % _scrub(str(exc))[:180])
    if not lib_ok:
        starter = REPO_ROOT / "library" / style_id
        if not (starter / "manifest.json").is_file():
            raise RuntimeError("unknown library for style_id '%s'" % style_id)
        _copy_library_minimal(starter, lib_dir)
        run.log("LIBRARY starter=%s" % style_id)
    return style_dir, lib_dir


def _pull_raw_voice(adapter, raw_folder: str, work_dir: Path, run: _Run) -> Optional[Path]:
    if not raw_folder:
        return None
    dest = work_dir / "raw" / "voz.wav"
    dest.parent.mkdir(parents=True, exist_ok=True)
    local = Path(raw_folder)
    if local.is_dir():
        for name in ("voz.wav", "voice.wav"):
            src = local / name
            if src.is_file():
                shutil.copyfile(src, dest)
                run.log("RAW_FOLDER source=local file=%s" % src)
                return dest
        wavs = sorted(local.glob("*.wav"))
        if wavs:
            shutil.copyfile(wavs[0], dest)
            run.log("RAW_FOLDER source=local file=%s" % wavs[0])
            return dest
        return None
    for remote in ("%s/voz.wav" % raw_folder, "voz.wav"):
        try:
            dl = adapter.download_file("video_references", remote, str(dest))
        except Exception:  # noqa: BLE001 - optional raw folder
            continue
        if (isinstance(dl, dict) and dl.get("ok", False) and
                dl.get("found", True) and dest.is_file() and dest.stat().st_size > 0):
            run.log("RAW_FOLDER source=adapter remote=%s" % remote)
            return dest
    return None


def _synthetic_voice(text: str, out_path: Path) -> float:
    """Deterministic offline narration-like WAV used only as a fallback."""
    words = text.split()
    chunks: List[List[str]] = []
    cur: List[str] = []
    for w in words:
        cur.append(w)
        if len(cur) >= 5 or w.endswith((".", "!", "?")):
            chunks.append(cur)
            cur = []
    if cur:
        chunks.append(cur)
    sr = 16000
    samples: List[float] = [0.0] * int(sr * 0.05)
    for idx, chunk in enumerate(chunks):
        dur = max(0.32, len(chunk) / 2.85)
        n = int(sr * dur)
        freq = 185.0 + (idx % 5) * 22.0
        for i in range(n):
            t = i / float(sr)
            mod = 0.62 + 0.38 * math.sin(2.0 * math.pi * 3.1 * t + idx)
            samples.append(0.32 * mod * (
                math.sin(2.0 * math.pi * freq * t) +
                0.22 * math.sin(2.0 * math.pi * 2.0 * freq * t)))
        samples.extend([0.0] * int(sr * 0.08))
    samples.extend([0.0] * int(sr * 0.05))
    aa.write_wav(out_path, samples, sr)
    return len(samples) / float(sr)


def _prepare_assets(adapter, base: Dict[str, Any], task_id: str, topic: str,
                    fmt: str, style_id: str, raw_folder: str, work_dir: Path,
                    run: _Run, emit_stages: bool = True) -> Dict[str, Any]:
    if emit_stages:
        run.emit_stage(adapter, base, "1/4: style_and_script")
    style_dir, lib_dir = _load_style_library(adapter, style_id, work_dir, run)
    raw_voice = _pull_raw_voice(adapter, raw_folder, work_dir, run)

    script_dir = work_dir / "script"
    cmd = [
        PY, str(SRC_DIR / "script_director.py"),
        "--topic", topic, "--format", fmt, "--style-id", style_id,
        "--library", str(lib_dir), "--out-dir", str(script_dir),
    ]
    use_llm = bool(
        os.environ.get("GEMINI_API_KEY", "").strip() and
        (os.environ.get("ARTGEN_V3_LLM_CMD", "").strip() or
         _parse_bool(os.environ.get("ARTGEN_V3_USE_LLM")) or
         shutil.which("opencode") or shutil.which("gemini")))
    if use_llm:
        cmd.append("--use-llm")
    script_res = run.cmd(cmd)
    if "SCRIPT_DIRECTOR_OK" not in (script_res.stdout or ""):
        raise RuntimeError("script_director did not report success")
    for name in ("historia.md", "cenas.md"):
        src = script_dir / name
        if not src.is_file():
            raise RuntimeError("script_director output missing: %s" % src)
        shutil.copyfile(src, work_dir / name)
    scenes_initial = script_dir / "scenes.json"
    scenes_doc = json.loads(scenes_initial.read_text(encoding="utf-8"))
    scenes = scenes_doc.get("scenes") or []
    narration = " ".join(str(s.get("spoken_text") or "").strip() for s in scenes).strip()
    if not narration:
        raise RuntimeError("script produced empty narration")

    audio_dir = work_dir / "audio"
    snapped = work_dir / "scenes_snapped.json"
    align_cmd = [
        PY, str(SRC_DIR / "audio_aligner.py"),
        "--text", narration, "--out-dir", str(audio_dir),
        "--max-pause-ms", "120", "--no-whisper",
        "--scenes", str(scenes_initial), "--scenes-out", str(snapped),
    ]
    audio_mode = "custom_voice" if raw_voice else "edge_tts"
    if raw_voice is not None:
        align_res = run.cmd(align_cmd + ["--voice-file", str(raw_voice)])
    else:
        align_res = run.cmd(align_cmd, check=False)
        if align_res.returncode != 0:
            run.log("AUDIO_FALLBACK edge-tts unavailable; using deterministic synthetic voice")
            synth = work_dir / "raw" / "synthetic_voz.wav"
            synth.parent.mkdir(parents=True, exist_ok=True)
            _synthetic_voice(narration, synth)
            for stale in (audio_dir / "voice.wav", audio_dir / "words.json"):
                if stale.exists():
                    stale.unlink()
            audio_mode = "synthetic_fallback"
            align_res = run.cmd(align_cmd + ["--voice-file", str(synth)])
    if "AUDIO_ALIGNER_OK" not in (align_res.stdout or ""):
        raise RuntimeError("audio_aligner did not report success")
    align_report = json.loads((audio_dir / "align_report.json").read_text(encoding="utf-8"))
    audio_duration = float(align_report["duration_sec"])
    shutil.copyfile(snapped, work_dir / "scenes.json")
    words_root = work_dir / "words.json"
    shutil.copyfile(audio_dir / "words.json", words_root)

    run.cmd([
        PY, str(SRC_DIR / "sfx_synth.py"),
        "--voice", str(audio_dir / "voice.wav"),
        "--scenes", str(work_dir / "scenes.json"),
        "--out-dir", str(audio_dir), "--no-m4a",
    ])
    final_audio = work_dir / "final_audio.wav"
    shutil.copyfile(audio_dir / "final_audio.wav", final_audio)

    final_w, final_h = _dims(fmt, draft=False)
    captions_ass = work_dir / "captions.ass"
    run.cmd([
        PY, str(SRC_DIR / "captions.py"),
        "--words", str(words_root),
        "--style", str(style_dir / "style.json"),
        "--out", str(captions_ass),
        "--play-res-x", str(final_w), "--play-res-y", str(final_h),
    ])
    meta = {
        "task_id": task_id, "topic": topic, "format": fmt,
        "style_id": style_id, "fps": DEFAULT_FPS,
        "audio_duration_sec": round(audio_duration, 4),
        "audio_mode": audio_mode, "words_count": int(align_report.get("words", 0)),
        "scene_count": len(scenes),
    }
    (work_dir / "audio_meta.json").write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")
    return {
        "work_dir": work_dir, "style_dir": style_dir, "lib_dir": lib_dir,
        "script_dir": script_dir,
        "historia_md": work_dir / "historia.md",
        "cenas_md": work_dir / "cenas.md",
        "scenes_json": work_dir / "scenes.json",
        "final_audio": final_audio,
        "captions_ass": captions_ass,
        "words_json": words_root,
        "audio_duration_sec": audio_duration,
        "audio_mode": audio_mode,
        "words_count": int(align_report.get("words", 0)),
        "scene_count": len(scenes),
    }


# ---------------------------------------------------------------------------
# Render + critic
# ---------------------------------------------------------------------------


def _parse_prefixed_json(stdout: str, prefix: str) -> Dict[str, Any]:
    for line in (stdout or "").splitlines():
        if line.startswith(prefix):
            try:
                return json.loads(line[len(prefix):].strip())
            except Exception:  # noqa: BLE001
                continue
    return {}


def _render_and_critique(adapter, base: Dict[str, Any], assets: Dict[str, Any],
                         work_dir: Path, fmt: str, stage_label: str,
                         draft: bool, use_vision: bool, run: _Run) -> Dict[str, Any]:
    phase = "2/4: draft_and_critic" if draft else "4/4: final_render"
    run.emit_stage(adapter, base, phase)
    w, h = _dims(fmt, draft=draft)
    render_dir = work_dir / ("draft_render" if draft else "final_render")
    out_mp4 = work_dir / ("draft_mux.mp4" if draft else "final.mp4")
    style_json = assets["style_dir"] / "style.json"
    render_res = run.cmd([
        PY, str(SRC_DIR / "render_pipeline.py"),
        "--scenes", str(assets["scenes_json"]),
        "--work-dir", str(render_dir), "--final-out", str(out_mp4),
        "--width", str(w), "--height", str(h), "--fps", str(DEFAULT_FPS),
        "--style", str(style_json), "--library", str(assets["lib_dir"]),
        "--audio", str(assets["final_audio"]),
        "--captions", str(assets["captions_ass"]),
    ])
    render_summary = _parse_prefixed_json(render_res.stdout or "", "PIPELINE_RENDER_OK ")
    if not render_summary:
        raise RuntimeError("render_pipeline did not report a summary")
    streams = (render_summary.get("streams") or {}).get("final") or {}
    if streams.get("video") != 1 or streams.get("audio") != 1:
        raise RuntimeError("ffprobe stream check failed: %r" % streams)

    critic_dir = work_dir / ("critic" if draft else "critic_final")
    critic_scenes_out = work_dir / ("scenes_draft_repaired.json" if draft else "scenes_final.json")
    critic_cmd = [
        PY, str(SRC_DIR / "visual_critic.py"),
        "--scenes", str(assets["scenes_json"]),
        "--segments-dir", str(render_dir / "final"),
        "--out-dir", str(critic_dir), "--work-dir", str(render_dir),
        "--out-video", str(out_mp4), "--scenes-out", str(critic_scenes_out),
        "--width", str(w), "--height", str(h), "--fps", str(DEFAULT_FPS),
        "--style", str(style_json), "--library", str(assets["lib_dir"]),
        "--audio", str(assets["final_audio"]),
        "--captions", str(assets["captions_ass"]),
        "--max-rounds", "2",
    ]
    estilo = assets["style_dir"] / "estilo.md"
    if estilo.is_file():
        critic_cmd += ["--estilo", str(estilo)]
    if use_vision:
        critic_cmd.append("--vision")
    critic_res = run.cmd(critic_cmd, check=False)
    report_path = critic_dir / "critic_report.json"
    if not report_path.is_file():
        raise RuntimeError("visual_critic report missing: %s" % report_path)
    critic_report = json.loads(report_path.read_text(encoding="utf-8"))
    if critic_res.returncode != 0 and not critic_report.get("passed"):
        run.log("CRITIC_WARN stage=%s passed=false failed=%s" % (
            stage_label, critic_report.get("failed_scene_ids")))
    preview_path = work_dir / ("preview_%s.mp4" % _safe_task(base["task_id"])) if draft else out_mp4
    if draft:
        shutil.copyfile(out_mp4, preview_path)
    return {
        "video": preview_path if draft else out_mp4,
        "muxed": out_mp4,
        "render_dir": render_dir,
        "render_summary": render_summary,
        "critic_report": critic_report,
        "critic_report_path": report_path,
        "contact_sheet": Path(critic_report["contact_sheet"]),
        "critic_scenes_out": critic_scenes_out,
    }


# ---------------------------------------------------------------------------
# Checkpoint / restore
# ---------------------------------------------------------------------------


def _safe_extract_tar(tar_path: Path, dest: Path) -> List[str]:
    dest.mkdir(parents=True, exist_ok=True)
    root = dest.resolve()
    names: List[str] = []
    with tarfile.open(tar_path, "r:gz") as tf:
        for member in tf.getmembers():
            if member.issym() or member.islnk() or member.isdev():
                raise RuntimeError("unsafe tar member (link/device): %s" % member.name)
            target = (dest / member.name).resolve()
            if target != root and root not in target.parents:
                raise RuntimeError("unsafe tar path: %s" % member.name)
            if member.isdir():
                target.mkdir(parents=True, exist_ok=True)
            elif member.isfile():
                target.parent.mkdir(parents=True, exist_ok=True)
                src = tf.extractfile(member)
                if src is None:
                    continue
                with target.open("wb") as fh:
                    shutil.copyfileobj(src, fh)
                names.append(member.name.lstrip("./"))
    return names


def _write_checkpoint(work_dir: Path, ckpt_path: Path, assets: Dict[str, Any],
                      critic_report: Dict[str, Any], contact_sheet: Path,
                      meta: Dict[str, Any]) -> None:
    staging = work_dir / "ckpt_stage"
    if staging.exists():
        shutil.rmtree(staging)
    staging.mkdir(parents=True)
    for name in ("historia.md", "cenas.md", "scenes.json", "final_audio.wav",
                 "captions.ass", "words.json", "audio_meta.json"):
        src = work_dir / name
        if not src.is_file():
            raise RuntimeError("checkpoint source missing: %s" % src)
        shutil.copyfile(src, staging / name)
    shutil.copyfile(work_dir / "critic" / "critic_report.json", staging / "critic_report.json")
    shutil.copyfile(contact_sheet, staging / "contact_sheet.png")
    shutil.copytree(assets["style_dir"], staging / "style", dirs_exist_ok=True)
    _copy_library_minimal(assets["lib_dir"], staging / "library")
    (staging / "checkpoint_meta.json").write_text(
        json.dumps(meta, indent=2) + "\n", encoding="utf-8")
    ckpt_path.parent.mkdir(parents=True, exist_ok=True)
    with tarfile.open(ckpt_path, "w:gz") as tf:
        for item in sorted(staging.iterdir()):
            tf.add(item, arcname=item.name)
    if not ckpt_path.is_file() or ckpt_path.stat().st_size <= 0:
        raise RuntimeError("checkpoint archive was not written: %s" % ckpt_path)


def _restore_checkpoint(adapter, resume_ckpt: str, work_dir: Path,
                        run: _Run) -> Tuple[Path, Path]:
    name = Path(str(resume_ckpt)).name
    if not name:
        raise RuntimeError("resume_ckpt is empty")
    dest = work_dir / "checkpoints" / name
    dest.parent.mkdir(parents=True, exist_ok=True)
    got = False
    try:
        dl = adapter.download_file("video_checkpoints", name, str(dest))
        got = bool(isinstance(dl, dict) and dl.get("ok", False) and
                   dl.get("found", True) and dest.is_file() and dest.stat().st_size > 0)
    except Exception as exc:  # noqa: BLE001 - fallback to local path
        run.lines.append("checkpoint adapter download failed: %s" % _scrub(str(exc))[:160])
    if not got:
        local = Path(str(resume_ckpt))
        if local.is_file() and local.stat().st_size > 0:
            shutil.copyfile(local, dest)
            got = True
    if not got:
        raise RuntimeError("checkpoint not found via adapter or local path: %s" % resume_ckpt)
    restored = work_dir / "restored"
    if restored.exists():
        shutil.rmtree(restored)
    names = _safe_extract_tar(dest, restored)
    run.log("CKPT restored=%s files=%d bytes=%d" % (name, len(names), dest.stat().st_size))
    return restored, dest


# ---------------------------------------------------------------------------
# Flows
# ---------------------------------------------------------------------------


def _upload_ok(res: Dict[str, Any], label: str) -> Dict[str, Any]:
    if not isinstance(res, dict) or not res.get("ok", False):
        raise RuntimeError("%s upload failed: %s" % (
            label, (res or {}).get("message", (res or {}).get("code", "unknown"))))
    return res


def _artifact_url(res: Dict[str, Any]) -> str:
    return str(res.get("drive_url") or res.get("path") or "")


def _run_edit(args, adapter, base: Dict[str, Any], task_id: str, safe: str,
              work_dir: Path, run: _Run) -> Dict[str, Any]:
    started = time.perf_counter()
    assets = _prepare_assets(
        adapter, base, task_id, args.topic, args.format, args.style_id,
        args.raw_folder, work_dir, run, emit_stages=True)
    use_vision = bool(os.environ.get("GEMINI_API_KEY", "").strip() and
                      not _parse_bool(getattr(args, "no_vision", False)))
    if use_vision:
        try:
            qc = adapter.quota_check("video_visual_critic", {"task_id": task_id})
            if not qc.get("allowed", False):
                run.log("VISION quota denied (%s); deterministic critic only" %
                        _scrub(qc.get("reason", "")))
                use_vision = False
        except Exception as exc:  # noqa: BLE001
            run.lines.append("quota_check skipped: %s" % _scrub(str(exc))[:160])
            use_vision = False
    draft = _render_and_critique(
        adapter, base, assets, work_dir, args.format, "draft",
        draft=True, use_vision=use_vision, run=run)
    # Keep repaired draft scenes as the canonical scenes for checkpoint.
    if draft["critic_scenes_out"].is_file():
        shutil.copyfile(draft["critic_scenes_out"], work_dir / "scenes.json")

    ckpt_path = work_dir / ("ckpt_%s.tar.gz" % safe)
    meta = {
        "task_id": task_id, "topic": args.topic, "format": args.format,
        "style_id": args.style_id, "stage": args.stage,
        "audio_duration_sec": round(assets["audio_duration_sec"], 4),
        "critic_passed": bool(draft["critic_report"].get("passed")),
        "rounds_used": int(draft["critic_report"].get("rounds_used", 0)),
    }
    _write_checkpoint(work_dir, ckpt_path, assets, draft["critic_report"],
                      draft["contact_sheet"], meta)
    preview_up = _upload_ok(
        adapter.upload_preview(task_id, str(draft["video"]), "preview_%s.mp4" % safe),
        "preview")
    ckpt_up = _upload_ok(
        adapter.upload_checkpoint(task_id, str(ckpt_path), ckpt_path.name),
        "checkpoint")
    sheet_up = _upload_ok(
        adapter.upload_file("video_checkpoints", str(draft["contact_sheet"]),
                            "contact_sheet.png", "image/png", task_id=task_id),
        "contact_sheet")
    cenas_up = _upload_ok(
        adapter.upload_file("video_checkpoints", str(work_dir / "cenas.md"),
                            "cenas.md", "text/markdown", task_id=task_id),
        "cenas")
    elapsed = round(time.perf_counter() - started, 3)
    telemetry = {
        "elapsed_edit_sec": elapsed,
        "critic_passed": bool(draft["critic_report"].get("passed")),
        "rounds_used": int(draft["critic_report"].get("rounds_used", 0)),
        "failed_scene_ids": draft["critic_report"].get("failed_scene_ids", []),
        "contact_sheet_cells": (draft["critic_report"].get("grid") or {}).get("scenes", 0),
        "scene_count": assets["scene_count"],
        "audio_duration_sec": round(assets["audio_duration_sec"], 3),
        "audio_mode": assets["audio_mode"],
        "vision": (draft["critic_report"].get("layers") or {}).get("vision", {}).get("status"),
    }
    run.log("EDIT_DONE rounds=%d critic_passed=%s ckpt=%s preview=%s" % (
        telemetry["rounds_used"], telemetry["critic_passed"],
        ckpt_path.name, draft["video"].name))
    return {
        "assets": assets, "draft": draft,
        "preview_up": preview_up, "ckpt_up": ckpt_up,
        "sheet_up": sheet_up, "cenas_up": cenas_up,
        "ckpt_path": ckpt_path, "ckpt_name": ckpt_path.name,
        "preview_url": _artifact_url(preview_up),
        "telemetry": telemetry, "elapsed_sec": elapsed,
    }


def _load_restored_assets(args, work_dir: Path, restored: Path,
                          run: _Run) -> Dict[str, Any]:
    cenas = restored / "cenas.md"
    if not cenas.is_file():
        raise RuntimeError("checkpoint missing cenas.md")
    style_dir = restored / "style"
    lib_dir = restored / "library"
    if not (style_dir / "style.json").is_file() or not (lib_dir / "manifest.json").is_file():
        style_dir, lib_dir = _load_style_library(adapter=None, style_id=args.style_id,
                                                 work_dir=work_dir, run=run)
    for name in ("historia.md", "final_audio.wav", "captions.ass", "words.json"):
        src = restored / name
        if not src.is_file():
            raise RuntimeError("checkpoint missing %s" % name)
        shutil.copyfile(src, work_dir / name)
    shutil.copyfile(cenas, work_dir / "cenas.md")
    if (restored / "critic_report.json").is_file():
        (work_dir / "critic").mkdir(parents=True, exist_ok=True)
        shutil.copyfile(restored / "critic_report.json",
                        work_dir / "critic" / "critic_report.json")
    parsed = work_dir / "scenes_parsed.json"
    parse_res = run.cmd([
        PY, str(SRC_DIR / "script_director.py"),
        "--parse-cenas", str(work_dir / "cenas.md"),
        "--format", args.format, "--topic", args.topic,
        "--style-id", args.style_id, "--library", str(lib_dir),
        "--scenes-out", str(parsed),
    ])
    if "SCRIPT_DIRECTOR_OK" not in (parse_res.stdout or ""):
        raise RuntimeError("script_director --parse-cenas failed")
    llm_match = re.search(r"llm_calls=(\d+)", parse_res.stdout or "")
    llm_calls = int(llm_match.group(1)) if llm_match else 0
    if llm_calls != 0:
        raise RuntimeError("build_only parse-cenas reported nonzero LLM calls")
    scenes_doc = json.loads(parsed.read_text(encoding="utf-8"))
    words_doc = json.loads((work_dir / "words.json").read_text(encoding="utf-8"))
    audio_meta = {}
    if (restored / "audio_meta.json").is_file():
        audio_meta = json.loads((restored / "audio_meta.json").read_text(encoding="utf-8"))
    elif (work_dir / "audio_meta.json").is_file():
        audio_meta = json.loads((work_dir / "audio_meta.json").read_text(encoding="utf-8"))
    audio_dur = float(audio_meta.get("audio_duration_sec") or
                      aa.wav_duration_sec(work_dir / "final_audio.wav"))
    snapped = aa.snap_scenes_to_words(scenes_doc, words_doc, audio_dur)
    (work_dir / "scenes.json").write_text(json.dumps(snapped, indent=2) + "\n", encoding="utf-8")
    present = [n for n in ("historia.md", "cenas.md", "final_audio.wav", "captions.ass",
                           "words.json", "style/style.json", "library/manifest.json",
                           "critic_report.json")
               if (restored / n).is_file() or (work_dir / n).is_file()]
    meta = {
        "task_id": audio_meta.get("task_id", ""), "topic": args.topic,
        "format": args.format, "style_id": args.style_id, "fps": DEFAULT_FPS,
        "audio_duration_sec": round(audio_dur, 4),
        "words_count": len(words_doc) if isinstance(words_doc, list) else len(words_doc.get("words", [])),
        "scene_count": len(snapped.get("scenes", [])),
        "llm_calls": llm_calls,
    }
    return {
        "work_dir": work_dir, "style_dir": style_dir, "lib_dir": lib_dir,
        "script_dir": work_dir,
        "historia_md": work_dir / "historia.md",
        "cenas_md": work_dir / "cenas.md",
        "scenes_json": work_dir / "scenes.json",
        "final_audio": work_dir / "final_audio.wav",
        "captions_ass": work_dir / "captions.ass",
        "words_json": work_dir / "words.json",
        "audio_duration_sec": audio_dur,
        "audio_mode": "checkpoint",
        "words_count": meta["words_count"],
        "scene_count": meta["scene_count"],
        "llm_calls": llm_calls,
        "cache_hits": len(present),
        "cache_hit_assets": present,
    }


def _run_build(args, adapter, base: Dict[str, Any], task_id: str, safe: str,
               work_dir: Path, run: _Run,
               local_assets: Optional[Dict[str, Any]] = None,
               draft_rounds: int = 0) -> Dict[str, Any]:
    started = time.perf_counter()
    run.emit_stage(adapter, base, "3/4: restore_checkpoint")
    if local_assets is not None:
        assets = local_assets
        assets.setdefault("llm_calls", 0)
        assets.setdefault("cache_hits", 9)
        assets.setdefault("cache_hit_assets", ["edit_stage_cache"])
        run.log("RESTORE source=edit_cache assets=reused")
    elif args.resume_ckpt:
        restored, _ckpt_path = _restore_checkpoint(adapter, args.resume_ckpt, work_dir, run)
        assets = _load_restored_assets(args, work_dir, restored, run)
    else:
        run.log("RESTORE source=none (no resume_ckpt; generating fresh assets)")
        fresh = _prepare_assets(
            adapter, base, task_id, args.topic, args.format, args.style_id,
            args.raw_folder, work_dir, run, emit_stages=False)
        fresh["llm_calls"] = 0
        fresh["cache_hits"] = 0
        fresh["cache_hit_assets"] = []
        assets = fresh
    use_vision = bool(os.environ.get("GEMINI_API_KEY", "").strip() and
                      not _parse_bool(getattr(args, "no_vision", False)))
    final = _render_and_critique(
        adapter, base, assets, work_dir, args.format, "final",
        draft=False, use_vision=use_vision, run=run)
    if not final["critic_report"].get("passed"):
        raise RuntimeError(
            "final contact-sheet sanity check failed after %s rounds: %r" % (
                final["critic_report"].get("rounds_used"),
                final["critic_report"].get("failed_scene_ids")))
    if not final["contact_sheet"].is_file():
        raise RuntimeError("final contact sheet missing: %s" % final["contact_sheet"])
    streams = ((final["render_summary"].get("streams") or {}).get("final") or {})
    if streams.get("video") != 1 or streams.get("audio") != 1:
        raise RuntimeError("final ffprobe verification failed: %r" % streams)
    final_up = _upload_ok(
        adapter.upload_final(task_id, str(final["video"]), "video_%s.mp4" % safe),
        "final")
    final_url = _artifact_url(final_up)
    final_rounds = int(final["critic_report"].get("rounds_used", 0))
    rounds_used = max(int(draft_rounds), final_rounds)
    elapsed = round(time.perf_counter() - started, 3)
    meta = {
        "task_id": task_id, "run_id": base.get("run_id", ""),
        "mode": "VIDEO_STUDIO", "source": "video-studio",
        "topic": args.topic, "format": args.format, "stage": args.stage,
        "status": "DONE", "gpu_route": "cpp_procedural",
        "cache_hits": int(assets.get("cache_hits", 0)),
        "cache_hit_assets": assets.get("cache_hit_assets", []),
        "rounds_used": rounds_used,
        "draft_rounds_used": int(draft_rounds),
        "final_rounds_used": final_rounds,
        "critic_passed": bool(final["critic_report"].get("passed")),
        "contact_sheet": str(final["contact_sheet"]),
        "final_file": str(final["video"]),
        "final_url": final_url,
        "video_url": final_url,
        "audio_duration_sec": round(assets["audio_duration_sec"], 4),
        "scene_count": assets["scene_count"],
        "streams": streams,
        "llm_calls": int(assets.get("llm_calls", 0)),
        "elapsed_build_sec": elapsed,
    }
    run_log_path = work_dir / ("log_%s.txt" % safe)
    run_log_path.write_text("\n".join(run.lines + [json.dumps({k: v for k, v in meta.items() if k != "cache_hit_assets"}, sort_keys=True)]) + "\n",
                            encoding="utf-8")
    try:
        log_up = adapter.upload_file("video_logs", str(run_log_path),
                                     "log_%s.txt" % safe, "text/plain", task_id=task_id)
        if not log_up.get("ok", False):
            run.log("LOG_UPLOAD_WARN %s" % log_up.get("code", "failed"))
    except Exception as exc:  # noqa: BLE001 - log upload must not fail final
        run.lines.append("log upload warning: %s" % _scrub(str(exc))[:160])
    log_res = adapter.emit_log(dict(meta, summary="V4 final built", status="DONE"))
    if str(log_res.get("status") or "").lower() == "error":
        run.lines.append("VIDEO_LOG_WARN: " + str(log_res.get("message", "")))
    result_payload = {
        "task_id": task_id, "run_id": base.get("run_id", ""),
        "mode": "VIDEO_STUDIO", "source": "video-studio",
        "topic": args.topic, "format": args.format, "stage": args.stage,
        "status": "DONE", "result": "DONE",
        "gpu_route": "cpp_procedural",
        "cache_hits": int(assets.get("cache_hits", 0)),
        "rounds_used": rounds_used,
        "draft_rounds_used": int(draft_rounds),
        "final_rounds_used": final_rounds,
        "critic_passed": bool(final["critic_report"].get("passed")),
        "final_url": final_url,
        "video_url": final_url,
        "ckpt_name": args.resume_ckpt or "",
        "streams": streams,
        "telemetry": {
            "audio_duration_sec": round(assets["audio_duration_sec"], 3),
            "scene_count": assets["scene_count"],
            "llm_calls": int(assets.get("llm_calls", 0)),
            "elapsed_build_sec": elapsed,
            "contact_sheet": str(final["contact_sheet"]),
        },
        "summary": "V4 pipeline finished %s (%s, %dx%d)" % (
            task_id, args.format, streams.get("width", 0) or _dims(args.format)[0],
            _dims(args.format)[1]),
    }
    tr = adapter.emit_task_result(result_payload)
    if str(tr.get("status") or "").lower() == "error":
        raise RuntimeError("TASK_RESULT failed: %s" % tr.get("message", ""))
    _mark_reported(work_dir)
    out = {
        "status": "OK",
        "task_result_status": "DONE",
        "awaiting_approval": False,
        "task_id": task_id,
        "format": args.format,
        "stage": args.stage,
        "adapter": type(adapter).__name__,
        "preview_workspace": "",
        "ckpt_workspace": "video_checkpoints" if args.resume_ckpt else "",
        "final_workspace": "video_finals",
        "gpu_route": "cpp_procedural",
        "cache_hits": int(assets.get("cache_hits", 0)),
        "rounds_used": rounds_used,
        "draft_rounds_used": int(draft_rounds),
        "final_rounds_used": final_rounds,
        "critic_passed": bool(final["critic_report"].get("passed")),
        "audio_duration_sec": round(assets["audio_duration_sec"], 4),
        "scene_count": assets["scene_count"],
        "llm_calls": int(assets.get("llm_calls", 0)),
        "streams": streams,
        "final": str(final["video"]),
        "final_url": final_url,
        "run_log": str(run_log_path),
        "elapsed_sec": elapsed,
    }
    return out


# ---------------------------------------------------------------------------
# Main flow
# ---------------------------------------------------------------------------


def _mark_reported(work_dir: Path) -> None:
    try:
        work_dir.mkdir(parents=True, exist_ok=True)
        (work_dir / "task_result_reported").write_text("1", encoding="utf-8")
    except OSError:
        pass


def _report_failure(adapter, base: Dict[str, Any], work_dir: Path, run: _Run,
                    exc: Exception) -> None:
    err = _scrub(str(exc))[:600]
    try:
        payload = dict(base)
        payload.update({
            "status": "FAILED", "result": "FAILED", "error": err,
            "summary": "V4 pipeline failed: " + err[:200],
        })
        adapter.emit_task_result(payload)
        try:
            adapter.emit_log(dict(base, status="FAILED", error=err))
        except Exception:  # noqa: BLE001
            pass
        run_log = work_dir / ("log_failure_%s.txt" % _safe_task(base.get("task_id", "manual")))
        run_log.write_text("\n".join(run.lines + ["ERROR " + err]) + "\n", encoding="utf-8")
        _mark_reported(work_dir)
    except Exception:  # noqa: BLE001 - failure reporting must not mask error
        pass


def run_pipeline(args: argparse.Namespace) -> Dict[str, Any]:
    stage = str(args.stage or "edit_only").strip()
    if stage not in VIDEO_STAGES:
        raise ValueError("stage must be one of: " + ", ".join(VIDEO_STAGES))
    fmt = str(args.format or "9:16").strip()
    if fmt not in ("9:16", "16:9"):
        raise ValueError("format must be 9:16 or 16:9")
    auto_approve = _parse_bool(args.auto_approve)
    run_id = str(os.environ.get("GITHUB_RUN_ID") or "local").strip()
    task_id = str(args.task_id or "").strip() or ("manual_" + run_id)
    safe = _safe_task(task_id)
    work_dir = Path(args.work_dir).resolve()
    work_dir.mkdir(parents=True, exist_ok=True)
    run = _Run(work_dir)
    adapter = get_adapter(args.adapter)
    base = {
        "task_id": task_id, "run_id": run_id, "mode": "VIDEO_STUDIO",
        "source": "video-studio", "topic": str(args.topic),
        "format": fmt, "stage": stage,
    }
    try:
        if stage == "build_only":
            return _run_build(args, adapter, base, task_id, safe, work_dir, run)
        edit = _run_edit(args, adapter, base, task_id, safe, work_dir, run)
        if stage == "edit_only" and not auto_approve:
            awaiting_payload = dict(base)
            awaiting_payload.update({
                "status": "awaiting_approval",
                "result": "awaiting_approval",
                "approval_id": "apr_" + safe,
                "ckpt_name": edit["ckpt_name"],
                "storyboard_url": _artifact_url(edit["cenas_up"]),
                "lowres_preview_url": edit["preview_url"],
                "telemetry": dict(edit["telemetry"],
                                  ckpt_bytes=edit["ckpt_path"].stat().st_size,
                                  contact_sheet_url=_artifact_url(edit["sheet_up"])),
                "summary": "V4 draft ready for approval (%s, stage=%s)" % (task_id, stage),
            })
            tr = adapter.emit_task_result(awaiting_payload)
            if str(tr.get("status") or "").lower() == "error":
                raise RuntimeError("TASK_RESULT failed: %s" % tr.get("message", ""))
            log_res = adapter.emit_log(dict(edit["telemetry"], task_id=task_id,
                                            run_id=run_id, status="awaiting_approval"))
            if str(log_res.get("status") or "").lower() == "error":
                run.log("VIDEO_LOG_WARN: " + str(log_res.get("message", "")))
            run_log_path = work_dir / ("log_edit_%s.txt" % safe)
            run_log_path.write_text("\n".join(run.lines) + "\n", encoding="utf-8")
            try:
                adapter.upload_file("video_logs", str(run_log_path),
                                    "log_edit_%s.txt" % safe, "text/plain",
                                    task_id=task_id)
            except Exception:  # noqa: BLE001
                pass
            _mark_reported(work_dir)
            out = {
                "status": "awaiting_approval",
                "task_result_status": "awaiting_approval",
                "awaiting_approval": True,
                "task_id": task_id,
                "format": fmt,
                "stage": stage,
                "adapter": type(adapter).__name__,
                "preview_workspace": edit["preview_up"].get("workspace"),
                "ckpt_workspace": edit["ckpt_up"].get("workspace"),
                "final_workspace": "",
                "approval_id": "apr_" + safe,
                "ckpt_name": edit["ckpt_name"],
                "lowres_preview_url": edit["preview_url"],
                "storyboard_url": _artifact_url(edit["cenas_up"]),
                "contact_sheet": str(edit["draft"]["contact_sheet"]),
                "rounds_used": edit["telemetry"]["rounds_used"],
                "critic_passed": edit["telemetry"]["critic_passed"],
                "audio_duration_sec": round(edit["assets"]["audio_duration_sec"], 4),
                "scene_count": edit["assets"]["scene_count"],
                "elapsed_sec": edit["elapsed_sec"],
            }
            return out
        if auto_approve or stage == "all":
            run.log("AUTO_APPROVE stage=%s proceeding to final build" % stage)
        return _run_build(
            args, adapter, base, task_id, safe, work_dir, run,
            local_assets=edit["assets"],
            draft_rounds=int(edit["telemetry"]["rounds_used"]))
    except Exception as exc:
        _report_failure(adapter, base, work_dir, run, exc)
        raise


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="ARTGEN Video Studio V4 async pipeline")
    parser.add_argument("--task-id", default="")
    parser.add_argument("--topic", required=True)
    parser.add_argument("--format", default="9:16")
    parser.add_argument("--style-id", default=DEFAULT_STYLE_ID)
    parser.add_argument("--raw-folder", default="")
    parser.add_argument("--stage", default="edit_only")
    parser.add_argument("--resume-ckpt", default="")
    parser.add_argument("--auto-approve", default="false")
    parser.add_argument("--work-dir", default="/tmp/video_work")
    parser.add_argument("--probe-bin", default="")
    parser.add_argument("--adapter", default="")
    parser.add_argument("--no-vision", action="store_true")
    return parser


def main(argv: Optional[list] = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        out = run_pipeline(args)
    except (AdapterError, ValueError, RuntimeError) as exc:
        print("PIPELINE_FAIL: %s" % _scrub(exc), file=sys.stderr)
        return 1
    except Exception as exc:  # noqa: BLE001 - CLI boundary
        print("PIPELINE_FAIL: %s" % _scrub(exc), file=sys.stderr)
        return 1
    print("PIPELINE_OK " + json.dumps(out, sort_keys=True), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
