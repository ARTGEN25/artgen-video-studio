#!/usr/bin/env python3
"""pipeline.py - V0 deterministic Video Studio pipeline.

Wires the foundation pieces together for the 7-input ``video-studio.yml``
workflow contract:

    topic + format -> script_director stub -> cpp_engine probe render
    -> preview + checkpoint upload -> VIDEO_STAGE / VIDEO_LOG / TASK_RESULT

The heavy creative stages arrive in V1-V5 (see ROADMAP.md); this runner proves
the end-to-end dispatch, artifact workspace isolation and Brain event path.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tarfile
from pathlib import Path
from typing import Any, Dict, Optional

SRC_DIR = Path(__file__).resolve().parent
REPO_ROOT = SRC_DIR.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

import script_director  # noqa: E402
from adapters import AdapterError, get_adapter  # noqa: E402

VIDEO_STAGES = ("edit_only", "build_only", "all")


def _parse_bool(value: Any) -> bool:
    return str(value if value is not None else "").strip().lower() in ("1", "true", "yes", "on")


def _dimensions(fmt: str) -> tuple:
    return (180, 320) if str(fmt).strip() == "9:16" else (320, 180)


def _run_probe(probe_bin: Path, out_path: Path, width: int, height: int,
               fps: int = 30, seconds: float = 1.0) -> None:
    if not probe_bin.is_file():
        raise RuntimeError("probe binary missing: %s (run make -C cpp_engine)" % probe_bin)
    cmd = [
        str(probe_bin),
        "--out", str(out_path),
        "--width", str(width),
        "--height", str(height),
        "--fps", str(fps),
        "--seconds", str(seconds),
    ]
    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode != 0 or not out_path.is_file() or out_path.stat().st_size == 0:
        raise RuntimeError("probe render failed: %s %s" % (result.stdout, result.stderr))
    print(result.stdout.strip() or "PROBE_OK")


def _write_checkpoint(work_dir: Path, ckpt_path: Path, metadata: Dict[str, Any]) -> None:
    public_dir = work_dir / "public"
    out_dir = work_dir / "out"
    files = []
    for candidate in (
        public_dir / "storyboard.json",
        out_dir / "preview.mp4",
        work_dir / "metadata.json",
    ):
        if candidate.is_file():
            files.append(candidate)
    if not files:
        raise RuntimeError("nothing to checkpoint")
    with tarfile.open(ckpt_path, "w:gz") as tar:
        for path in files:
            tar.add(path, arcname=str(path.relative_to(work_dir)))
    metadata["ckpt_bytes"] = ckpt_path.stat().st_size


def run_pipeline(args: argparse.Namespace) -> Dict[str, Any]:
    stage = str(args.stage or "edit_only").strip()
    if stage not in VIDEO_STAGES:
        raise ValueError("stage must be one of: " + ", ".join(VIDEO_STAGES))
    fmt = str(args.format or "9:16").strip()
    if fmt not in ("9:16", "16:9"):
        raise ValueError("format must be 9:16 or 16:9")
    auto_approve = _parse_bool(args.auto_approve)
    task_id = str(args.task_id or "").strip() or ("manual_" + str(os.environ.get("GITHUB_RUN_ID") or "local"))
    run_id = str(os.environ.get("GITHUB_RUN_ID") or "local").strip()

    work_dir = Path(args.work_dir).resolve()
    public_dir = work_dir / "public"
    out_dir = work_dir / "out"
    public_dir.mkdir(parents=True, exist_ok=True)
    out_dir.mkdir(parents=True, exist_ok=True)

    storyboard = script_director.direct_script(args.topic, fmt)
    storyboard_path = public_dir / "storyboard.json"
    storyboard_path.write_text(json.dumps(storyboard, indent=2) + "\n", encoding="utf-8")

    probe_bin = Path(args.probe_bin).resolve() if args.probe_bin else (REPO_ROOT / "cpp_engine" / "bin" / "video_probe")
    preview_path = out_dir / "preview.mp4"
    width, height = _dimensions(fmt)
    _run_probe(probe_bin, preview_path, width, height, fps=30, seconds=1.0)

    adapter = get_adapter(args.adapter)
    payload_base = {
        "task_id": task_id,
        "run_id": run_id,
        "mode": "VIDEO_STUDIO",
        "source": "video-studio",
        "topic": str(args.topic),
        "format": fmt,
        "stage": stage,
    }
    stage_res = adapter.emit_stage(dict(payload_base, status="running", phase="v0_probe"))
    if str(stage_res.get("status") or "").lower() == "error":
        raise RuntimeError("VIDEO_STAGE failed: %s" % stage_res.get("message", ""))

    preview_up = adapter.upload_preview(task_id, str(preview_path))
    if not preview_up.get("ok"):
        raise RuntimeError("preview upload failed: %s" % preview_up.get("message", preview_up.get("code", "")))

    metadata: Dict[str, Any] = {
        "task_id": task_id,
        "run_id": run_id,
        "topic": str(args.topic),
        "format": fmt,
        "stage": stage,
        "resume_ckpt": str(args.resume_ckpt or ""),
        "raw_folder": str(args.raw_folder or ""),
        "auto_approve": auto_approve,
        "preview_file": str(preview_path),
        "preview_workspace": preview_up.get("workspace"),
        "preview_url": preview_up.get("drive_url") or preview_up.get("path") or "",
    }
    (work_dir / "metadata.json").write_text(json.dumps(metadata, indent=2) + "\n", encoding="utf-8")

    ckpt_path = work_dir / ("ckpt_%s.tar.gz" % task_id)
    _write_checkpoint(work_dir, ckpt_path, metadata)
    ckpt_up = adapter.upload_checkpoint(task_id, str(ckpt_path), ckpt_path.name)
    if not ckpt_up.get("ok"):
        raise RuntimeError("checkpoint upload failed: %s" % ckpt_up.get("message", ckpt_up.get("code", "")))

    final_up: Dict[str, Any] = {}
    awaiting = stage == "edit_only" and not auto_approve
    status = "awaiting_approval" if awaiting else "OK"
    if not awaiting:
        final_up = adapter.upload_final(task_id, str(preview_path))
        if not final_up.get("ok"):
            raise RuntimeError("final upload failed: %s" % final_up.get("message", final_up.get("code", "")))
        metadata["final_url"] = final_up.get("drive_url") or final_up.get("path") or ""

    log_res = adapter.emit_log(dict(metadata, status=status))
    if str(log_res.get("status") or "").lower() == "error":
        print("VIDEO_LOG_WARN: " + str(log_res.get("message", "")), file=sys.stderr)

    preview_url = str(metadata.get("preview_url") or "")
    result_payload: Dict[str, Any] = dict(
        payload_base,
        status=status,
        summary=(
            "V0 probe pipeline %s (%dx%d, stage=%s)" % (task_id, width, height, stage)
        ),
        run_url="https://github.com/%s/actions/runs/%s" % (
            os.environ.get("GITHUB_REPOSITORY", ""), run_id),
        ckpt_name=ckpt_path.name,
        storyboard_url=preview_url,
        lowres_preview_url=preview_url,
    )
    if awaiting:
        result_payload["approval_id"] = "apr_" + task_id
    result = adapter.emit_task_result(result_payload)
    if str(result.get("status") or "").lower() == "error":
        raise RuntimeError("TASK_RESULT failed: %s" % result.get("message", ""))

    out = {
        "status": status,
        "task_id": task_id,
        "format": fmt,
        "stage": stage,
        "preview": preview_up,
        "checkpoint": ckpt_up,
        "final": final_up,
        "adapter": type(adapter).__name__,
        "awaiting_approval": awaiting,
    }
    print("PIPELINE_OK " + json.dumps({
        "task_id": task_id,
        "status": status,
        "stage": stage,
        "format": fmt,
        "preview_workspace": preview_up.get("workspace"),
        "ckpt_workspace": ckpt_up.get("workspace"),
        "adapter": type(adapter).__name__,
        "awaiting_approval": awaiting,
    }, sort_keys=True))
    return out


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="ARTGEN Video Studio V0 pipeline")
    parser.add_argument("--task-id", default="")
    parser.add_argument("--topic", required=True)
    parser.add_argument("--format", default="9:16")
    parser.add_argument("--raw-folder", default="")
    parser.add_argument("--stage", default="edit_only")
    parser.add_argument("--resume-ckpt", default="")
    parser.add_argument("--auto-approve", default="false")
    parser.add_argument("--work-dir", default="/tmp/video_work")
    parser.add_argument("--probe-bin", default="")
    parser.add_argument("--adapter", default="")
    return parser


def main(argv: Optional[list] = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        run_pipeline(args)
    except (AdapterError, ValueError, RuntimeError) as exc:
        print("PIPELINE_FAIL: %s" % exc, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
