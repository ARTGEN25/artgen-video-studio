#!/usr/bin/env python3
"""Phase V4 tests for contact-sheet critic + async edit_only/build_only flow.

Covers:
  1. visual_critic.py selective repair: render 3 scenes at 540x960, corrupt
     scene 2 with a flat black clip, run visual_critic.py -> contact_sheet.png
     produced, scene 2 flagged + re-rendered ONLY (scenes 1 and 3 remain
     byte-identical with unchanged mtime), final passed=true in <=2 rounds.
  2. Full async E2E (local_adapter): pipeline.py --stage edit_only uploads
     preview + ckpt + contact_sheet + cenas and emits awaiting_approval; then
     edit an expression in cenas.md inside the checkpoint, run build_only
     --resume-ckpt -> 1080x1920 MP4 with video=1/audio=1, zero LLM calls in
     build_only, DONE event with gpu_route=cpp_procedural.
  3. .github/workflows/video-studio.yml contract: 7 workflow_dispatch inputs,
     cpp build, runtime deps, bridge pipeline invocation, honest always()
     failure TASK_RESULT.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import time
import tarfile
from fractions import Fraction
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
SRC = ROOT / "src"
STYLE_FILE = ROOT / "styles" / "toon-explainer" / "style.json"
LIB_DIR = ROOT / "library" / "toon-explainer"
PIPELINE = SRC / "pipeline.py"
VISUAL_CRITIC = SRC / "visual_critic.py"
RENDER_PIPELINE = SRC / "render_pipeline.py"
WORKFLOW = ROOT / ".github" / "workflows" / "video-studio.yml"
CI_WORKFLOW = ROOT / ".github" / "workflows" / "ci.yml"

sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(SRC))

import audio_aligner as aa  # noqa: E402


def _has_ffmpeg() -> bool:
    return bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))


def _run(cmd, **kwargs):
    return subprocess.run(cmd, capture_output=True, text=True, **kwargs)


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _write_tone_wav(path: Path, phrases: list, sr: int = 16000,
                    lead: float = 0.5, pause: float = 0.4,
                    trail: float = 0.5, amp: float = 0.35) -> float:
    samples = [0.0] * int(round(sr * lead))
    for idx, dur in enumerate(phrases):
        n = int(round(sr * dur))
        freq = 190.0 + 45.0 * idx
        for i in range(n):
            t = i / float(sr)
            mod = 0.62 + 0.38 * math.sin(2.0 * math.pi * 3.1 * t + idx)
            samples.append(amp * mod * (
                math.sin(2.0 * math.pi * freq * t) +
                0.25 * math.sin(2.0 * math.pi * 2 * freq * t)))
        if idx < len(phrases) - 1:
            samples.extend([0.0] * int(round(sr * pause)))
    samples.extend([0.0] * int(round(sr * trail)))
    aa.write_wav(path, samples, sr)
    return len(samples) / float(sr)


def _ffprobe(path: Path) -> dict:
    res = _run([
        "ffprobe", "-v", "error", "-print_format", "json",
        "-show_format", "-show_streams", str(path),
    ])
    assert res.returncode == 0, res.stderr
    return json.loads(res.stdout)


def _rate_value(text):
    if not text or text in ("N/A", "0/0"):
        return None
    try:
        return float(Fraction(text))
    except (ValueError, ZeroDivisionError):
        return None


def _png_info(path: Path):
    data = path.read_bytes()
    assert data[:8] == b"\x89PNG\r\n\x1a\n", "invalid PNG signature"
    w, h = struct.unpack(">II", data[16:24])
    return w, h, len(data)


def _decode_pcm_rms(path: Path) -> float:
    res = subprocess.run([
        "ffmpeg", "-v", "error", "-i", str(path),
        "-f", "s16le", "-ac", "1", "-ar", "16000", "-",
    ], capture_output=True)
    assert res.returncode == 0 and len(res.stdout) > 2000, len(res.stdout)
    import array
    arr = array.array("h")
    arr.frombytes(res.stdout[: len(res.stdout) - (len(res.stdout) % 2)])
    return math.sqrt(sum((x / 32768.0) ** 2 for x in arr) / max(1, len(arr)))


def _events(local_root: Path):
    path = local_root / "07_LOGS" / "events.jsonl"
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()
            if line.strip()]


# ---------------------------------------------------------------------------
# Test 1: visual_critic selective repair
# ---------------------------------------------------------------------------


def _three_scene_doc():
    chars = [("inventor", "raised", "open_shock", "left", "briefcase"),
             ("guard", "angry", "villain_grin", "right", "coin"),
             ("narrator_host", "happy", "smile", "up", "chart_card")]
    transitions = ["slide", "fade", "zoom"]
    backgrounds = ["studio", "city", "stage"]
    props = ["briefcase", "coin", "chart_card"]
    scenes = []
    for i in range(3):
        cid, brow, mouth, gaze, _p = chars[i]
        scenes.append({
            "id": str(i + 1),
            "duration": 1.2,
            "background": backgrounds[i],
            "ground": True,
            "transition": transitions[i],
            "transition_sec": 0.18,
            "camera": {"zoom": 1.06 + 0.02 * i, "pan_x": 0.02 * (1 if i != 1 else -1),
                       "pan_y": 0.0},
            "characters": [{
                "character": cid, "x": 0.5, "y": 0.82, "scale": 0.84,
                "expression": "neutral", "brow": brow, "mouth": mouth, "gaze": gaze,
                "expressions": [
                    {"at": 0.0, "expression": "neutral", "brow": brow,
                     "mouth": mouth, "gaze": gaze},
                    {"at": 0.45, "expression": "happy", "brow": "happy",
                     "mouth": "talk_o", "gaze": "center"},
                ],
            }],
            "props": [{"name": props[i], "x": 0.78, "y": 0.56, "scale": 0.70}],
        })
    return {"schema_version": 3, "style_id": "toon-explainer", "format": "9:16",
            "scenes": scenes}


def test_visual_critic_selective_repair():
    if not _has_ffmpeg():
        print("SKIP visual_critic_selective_repair (ffmpeg/ffprobe not installed)")
        return
    tmp = Path(tempfile.mkdtemp(prefix="v4_critic_"))
    try:
        scenes_path = tmp / "scenes.json"
        scenes_path.write_text(json.dumps(_three_scene_doc(), indent=2), encoding="utf-8")
        work = tmp / "render"
        draft = tmp / "draft.mp4"
        rres = _run([
            sys.executable, str(RENDER_PIPELINE),
            "--scenes", str(scenes_path), "--work-dir", str(work),
            "--final-out", str(draft), "--width", "540", "--height", "960",
            "--fps", "24", "--style", str(STYLE_FILE), "--library", str(LIB_DIR),
        ])
        assert rres.returncode == 0, rres.stdout + rres.stderr
        segs = [work / "final" / ("scene_%d.mp4" % i) for i in (1, 2, 3)]
        for seg in segs:
            assert seg.is_file() and seg.stat().st_size > 1000, seg
        keep = {}
        for idx in (0, 2):
            keep[segs[idx].name] = (_sha256(segs[idx]), segs[idx].stat().st_mtime_ns,
                                    segs[idx].stat().st_size)
        original_sha = {s.name: _sha256(s) for s in segs}

        # Corrupt scene 2 with a flat black clip.
        black = tmp / "black.mp4"
        bres = _run([
            "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
            "-f", "lavfi", "-i", "color=c=black:s=540x960:r=24:d=1.2",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-r", "24", str(black),
        ])
        assert bres.returncode == 0, bres.stderr
        shutil.copyfile(black, segs[1])
        corrupt_sha = _sha256(segs[1])
        assert corrupt_sha != original_sha["scene_2.mp4"]

        critic_dir = tmp / "critic"
        env = dict(os.environ)
        env["ARTGEN_DISABLE_OPENCODE"] = "1"  # offline -> Layer B must skip cleanly
        cres = _run([
            sys.executable, str(VISUAL_CRITIC),
            "--scenes", str(scenes_path),
            "--segments-dir", str(work / "final"),
            "--out-dir", str(critic_dir),
            "--work-dir", str(work),
            "--out-video", str(draft),
            "--scenes-out", str(critic_dir / "scenes_repaired.json"),
            "--width", "540", "--height", "960", "--fps", "24",
            "--style", str(STYLE_FILE), "--library", str(LIB_DIR),
            "--max-rounds", "2", "--vision",
        ], env=env)
        assert cres.returncode == 0, cres.stdout + cres.stderr
        assert "VISUAL_CRITIC_OK" in cres.stdout, cres.stdout
        report = json.loads((critic_dir / "critic_report.json").read_text(encoding="utf-8"))
        assert report["passed"] is True, report
        assert 1 <= int(report["rounds_used"]) <= 2, report
        assert report["failed_scene_ids"] == [], report["failed_scene_ids"]
        assert report["initial_failed_scene_ids"] == ["2"], report["initial_failed_scene_ids"]
        hist = report["repair_history"]
        assert len(hist) == report["rounds_used"], hist
        assert hist[0]["failed_scene_ids"] == ["2"], hist
        assert hist[0]["rerendered_scene_ids"] == ["2"], hist
        assert report["layers"]["vision"]["status"] == "skipped", report["layers"]["vision"]
        det = report["layers"]["deterministic"]["scenes"]
        assert det["2"]["issues"] == [], det["2"]
        assert det["2"]["metrics"]["variance"] > 42.0, det["2"]
        assert det["1"]["issues"] == [] and det["3"]["issues"] == [], det

        sheet = critic_dir / "contact_sheet.png"
        assert sheet.is_file() and sheet.stat().st_size > 5000
        sw, sh, sbytes = _png_info(sheet)
        assert sw > 250 and sh > 250, (sw, sh, sbytes)
        # Passing scene segments untouched (identical hash + mtime + size).
        for idx in (0, 2):
            name = segs[idx].name
            now = (_sha256(segs[idx]), segs[idx].stat().st_mtime_ns,
                   segs[idx].stat().st_size)
            assert now == keep[name], (name, now, keep[name])
        # Failed scene 2 was actually re-rendered (new non-corrupt content).
        repaired_sha = _sha256(segs[1])
        assert repaired_sha not in (corrupt_sha,), repaired_sha
        assert segs[1].stat().st_size > 1000
        assert "scene_2.mp4" in json.dumps(hist), hist
        print("PASS visual_critic selective repair rounds=%d sheet=%dx%d "
              "scene2_rerendered_only=true untouched=1,3" % (
                  report["rounds_used"], sw, sh))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ---------------------------------------------------------------------------
# Test 2: full async edit_only -> edit cenas -> build_only
# ---------------------------------------------------------------------------


def test_full_async_edit_then_build():
    if not _has_ffmpeg():
        print("SKIP full_async_edit_then_build (ffmpeg/ffprobe not installed)")
        return
    tmp = Path(tempfile.mkdtemp(prefix="v4_pipeline_"))
    try:
        local_root = tmp / "local_root"
        raw_dir = tmp / "raw"
        raw_dir.mkdir(parents=True)
        _write_tone_wav(raw_dir / "voz.wav", [0.95, 0.95, 0.95])
        marker = tmp / "llm_called.marker"
        fake_bin = tmp / "fake_bin"
        fake_bin.mkdir()
        fake_llm = fake_bin / "opencode"
        fake_llm.write_text(
            "#!/bin/sh\ntouch '%s'\necho '{}'\n" % marker, encoding="utf-8")
        fake_llm.chmod(0o755)
        env = dict(os.environ)
        env["VIDEO_LOCAL_ROOT"] = str(local_root)
        env["PYTHONPATH"] = str(ROOT)
        env["PATH"] = str(fake_bin) + os.pathsep + env.get("PATH", "")
        for key in ("ARTGEN_DISABLE_OPENCODE", "ARTGEN_OPENCODE_DISABLED",
                    "ARTGEN_OPENCODE_DISABLE", "ARTGEN_TEST_DISABLE_OPENCODE",
                    "ARTGEN_DISABLE_LLM", "OPENCODE_DISABLED", "OPENCODE_DISABLE",
                    "ARTGEN_V3_USE_LLM"):
            env.pop(key, None)
        env.setdefault("OPENCODE_MODEL", "opencode/deepseek-v4.1-flash-free")
        task_id = "V4T1"
        topic = "why ancient Romans used urine as mouthwash"

        work1 = tmp / "work_edit"
        cmd1 = [
            sys.executable, str(PIPELINE),
            "--task-id", task_id, "--topic", topic, "--format", "9:16",
            "--style-id", "toon-explainer", "--raw-folder", str(raw_dir),
            "--stage", "edit_only", "--auto-approve", "false",
            "--adapter", "local", "--no-vision", "--work-dir", str(work1),
        ]
        res1 = _run(cmd1, env=env)
        assert res1.returncode == 0, res1.stdout + res1.stderr
        assert "PROGRESS 1/4: style_and_script" in res1.stdout, res1.stdout[-1200:]
        assert "PROGRESS 2/4: draft_and_critic" in res1.stdout, res1.stdout[-1200:]
        assert "PIPELINE_OK" in res1.stdout, res1.stdout[-1200:]
        out1 = json.loads(res1.stdout.split("PIPELINE_OK", 1)[1].strip().splitlines()[0])
        assert out1["status"] == "awaiting_approval" and out1["awaiting_approval"] is True, out1
        assert out1["preview_workspace"] == "video_previews", out1
        assert out1["ckpt_workspace"] == "video_checkpoints", out1
        assert out1["approval_id"] == "apr_" + task_id, out1
        assert out1["ckpt_name"] == "ckpt_%s.tar.gz" % task_id, out1
        assert int(out1["rounds_used"]) <= 2, out1

        preview = local_root / "05_PREVIEWS" / ("preview_%s.mp4" % task_id)
        ckpt = local_root / "04_CHECKPOINTS" / ("ckpt_%s.tar.gz" % task_id)
        sheet = local_root / "04_CHECKPOINTS" / "contact_sheet.png"
        cenas_up = local_root / "04_CHECKPOINTS" / "cenas.md"
        assert preview.is_file() and preview.stat().st_size > 5000
        assert ckpt.is_file() and ckpt.stat().st_size > 5000
        assert sheet.is_file() and cenas_up.is_file()
        _png_info(sheet)
        pinfo = _ffprobe(preview)
        pv = [s for s in pinfo["streams"] if s.get("codec_type") == "video"]
        pa = [s for s in pinfo["streams"] if s.get("codec_type") == "audio"]
        assert len(pv) == 1 and len(pa) == 1, pinfo["streams"]
        assert int(pv[0]["width"]) == 540 and int(pv[0]["height"]) == 960, pv[0]
        assert pa[0]["codec_name"] == "aac", pa[0]

        with tarfile.open(ckpt, "r:gz") as tf:
            names = set(n.lstrip("./") for n in tf.getnames())
        for required in ("historia.md", "cenas.md", "scenes.json", "final_audio.wav",
                         "captions.ass", "words.json", "style/style.json",
                         "library/manifest.json", "critic_report.json"):
            assert required in names, (required, sorted(names))

        events1 = _events(local_root)
        phases1 = [e.get("phase") for e in events1 if e.get("event_type") == "VIDEO_STAGE"]
        assert "1/4: style_and_script" in phases1 and "2/4: draft_and_critic" in phases1, phases1
        tr1 = [e for e in events1 if e.get("event_type") == "TASK_RESULT"]
        assert tr1 and tr1[-1]["status"] == "awaiting_approval", tr1[-1] if tr1 else None
        last1 = tr1[-1]
        for key in ("approval_id", "ckpt_name", "storyboard_url", "lowres_preview_url"):
            assert last1.get(key), (key, last1)
        assert last1["telemetry"]["rounds_used"] <= 2, last1["telemetry"]
        assert "critic_passed" in last1["telemetry"]
        assert marker.exists(), "edit stage was expected to exercise configured LLM hook"

        # Operator edits an expression inside cenas.md in the uploaded ckpt.
        patch_dir = tmp / "ckpt_patch"
        with tarfile.open(ckpt, "r:gz") as tf:
            tf.extractall(patch_dir, filter="data")
        cenas_path = patch_dir / "cenas.md"
        lines = cenas_path.read_text(encoding="utf-8").splitlines()
        row_idx = next(i for i, ln in enumerate(lines) if re.match(r"^\|\s*b\d+\s*\|", ln.strip()))
        parts = [p.strip() for p in lines[row_idx].strip().strip("|").split("|")]
        assert len(parts) == 11, parts
        new_char = "guard" if parts[4] != "guard" else "inventor"
        new_brow = "suspicious" if parts[5] != "suspicious" else "angry"
        new_mouth = "villain_grin" if parts[6] != "villain_grin" else "smirk"
        new_gaze = "up" if parts[7] != "up" else "right"
        parts[4], parts[5], parts[6], parts[7] = new_char, new_brow, new_mouth, new_gaze
        lines[row_idx] = "| " + " | ".join(parts) + " |"
        cenas_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        patched = tmp / "ckpt_patched.tar.gz"
        with tarfile.open(patched, "w:gz") as tf:
            for item in sorted(patch_dir.iterdir()):
                tf.add(item, arcname=item.name)
        shutil.copyfile(patched, ckpt)
        marker.unlink(missing_ok=True)

        # build_only must use --parse-cenas (zero LLM calls) and render final.
        work2 = tmp / "work_build"
        cmd2 = [
            sys.executable, str(PIPELINE),
            "--task-id", task_id, "--topic", topic, "--format", "9:16",
            "--style-id", "toon-explainer", "--stage", "build_only",
            "--resume-ckpt", ckpt.name, "--adapter", "local", "--no-vision",
            "--work-dir", str(work2),
        ]
        res2 = _run(cmd2, env=env)
        assert res2.returncode == 0, res2.stdout + res2.stderr
        assert "PROGRESS 3/4: restore_checkpoint" in res2.stdout, res2.stdout[-1200:]
        assert "PROGRESS 4/4: final_render" in res2.stdout, res2.stdout[-1200:]
        assert "mode=parse_cenas" in res2.stdout, res2.stdout[-1500:]
        assert "llm_calls=0" in res2.stdout, res2.stdout[-1500:]
        assert "PIPELINE_OK" in res2.stdout, res2.stdout[-1500:]
        assert not marker.exists(), "build_only must not call any LLM"
        out2 = json.loads(res2.stdout.split("PIPELINE_OK", 1)[1].strip().splitlines()[0])
        assert out2["status"] == "OK" and out2["task_result_status"] == "DONE", out2
        assert out2["awaiting_approval"] is False, out2
        assert out2["gpu_route"] == "cpp_procedural", out2
        assert out2["llm_calls"] == 0, out2
        assert out2["streams"]["video"] == 1 and out2["streams"]["audio"] == 1, out2
        assert int(out2["cache_hits"]) >= 5, out2
        assert int(out2["rounds_used"]) <= 2, out2

        # Manual cenas.md edit is reflected in the build scenes.
        final_scenes = json.loads((work2 / "scenes.json").read_text(encoding="utf-8"))
        ch = final_scenes["scenes"][0]["characters"][0]
        assert ch["character"] == new_char, ch
        assert (ch["brow"], ch["mouth"], ch["gaze"]) == (new_brow, new_mouth, new_gaze), ch
        assert ch["expressions"][0]["brow"] == new_brow, ch["expressions"][0]

        final_mp4 = local_root / "06_FINALS" / ("video_%s.mp4" % task_id)
        assert final_mp4.is_file() and final_mp4.stat().st_size > 10000
        info = _ffprobe(final_mp4)
        vids = [s for s in info["streams"] if s.get("codec_type") == "video"]
        auds = [s for s in info["streams"] if s.get("codec_type") == "audio"]
        assert len(vids) == 1 and len(auds) == 1, info["streams"]
        v = vids[0]
        assert v["codec_name"] == "h264" and int(v["width"]) == 1080 and int(v["height"]) == 1920, v
        assert v["pix_fmt"] == "yuv420p", v
        rate = _rate_value(v.get("r_frame_rate"))
        assert rate is not None and abs(rate - 24.0) < 0.01, v
        assert auds[0]["codec_name"] == "aac", auds[0]
        dur = float((info.get("format") or {}).get("duration") or 0)
        assert dur > 1.0 and abs(dur - float(out2["audio_duration_sec"])) < 0.35, (
            dur, out2["audio_duration_sec"])
        rms = _decode_pcm_rms(final_mp4)
        assert rms > 0.01, rms

        # Final contact-sheet sanity check report exists and passed.
        final_report = json.loads(
            (work2 / "critic_final" / "critic_report.json").read_text(encoding="utf-8"))
        assert final_report["passed"] is True, final_report
        assert int(final_report["rounds_used"]) <= 2, final_report
        fsheet = work2 / "critic_final" / "contact_sheet.png"
        assert fsheet.is_file() and fsheet.stat().st_size > 5000
        _png_info(fsheet)

        events2 = _events(local_root)
        phases2 = [e.get("phase") for e in events2 if e.get("event_type") == "VIDEO_STAGE"]
        assert "3/4: restore_checkpoint" in phases2 and "4/4: final_render" in phases2, phases2
        tr2 = [e for e in events2 if e.get("event_type") == "TASK_RESULT"]
        last2 = tr2[-1]
        assert last2["status"] == "DONE", last2
        assert last2.get("gpu_route") == "cpp_procedural", last2
        assert "cache_hits" in last2 and "rounds_used" in last2, last2
        assert last2.get("final_url"), last2
        run_log = local_root / "07_LOGS" / ("log_%s.txt" % task_id)
        assert run_log.is_file() and run_log.stat().st_size > 100, run_log
        print("BENCHMARK v4_async_e2e edit_only+build_only elapsed=%.2fs+%.2fs" % (
            float(out1.get("elapsed_sec", 0)), float(out2.get("elapsed_sec", 0))))
        print("PASS v4_async_e2e draft=540x960 ckpt_ok=true cenas_edit_reflected=true "
              "final=1080x1920 h264+aac video=1 audio=1 llm_calls_build=0 done_event=true "
              "final_rounds=%d" % int(final_report["rounds_used"]))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ---------------------------------------------------------------------------
# Test 3: opencode-only script/critic hook + deterministic fallback
# ---------------------------------------------------------------------------


def test_opencode_script_critic_hook_and_fallback():
    tmp = Path(tempfile.mkdtemp(prefix="v4_opencode_"))
    try:
        md_text = (ROOT / "skills" / "toon-explainer" / "SKILL.md").read_text(encoding="utf-8")
        args_log = tmp / "opencode_args.log"
        fake_bin = tmp / "fake_bin"
        fake_bin.mkdir()
        fake_llm = fake_bin / "opencode"
        fake_llm.write_text(
            "#!/bin/sh\n"
            "stdin_data=$(cat)\n"
            "{\n"
            "  echo CALL\n"
            "  echo \"STDIN_LEN=${#stdin_data}\"\n"
            "  for a in \"$@\"; do echo \"ARG:$a\"; done\n"
            "} >> \"$ARGS_LOG\"\n"
            "is_vision=0\n"
            "for a in \"$@\"; do\n"
            "  if [ \"$a\" = \"--file\" ]; then is_vision=1; fi\n"
            "done\n"
            "if [ \"$is_vision\" = \"1\" ]; then\n"
            "  echo '{\"passed\": false, \"failed_scene_ids\": [\"2\", \"99\"], "
            "\"suggested_fixes\": [\"camera_boost\"], \"notes\": \"scene 2 flat\"}'\n"
            "else\n"
            "  echo '{\"sentences\": [\"In 1959 Sao Paulo, a rhino named Cacareco ran for city council.\", "
            "\"But 400 human politicians dismissed the joke candidate and ignored the crowd.\", "
            "\"Then Cacareco won more votes than every human and exposed the twist.\"], "
            "\"beats\": [{\"spoken_text\": \"In 1959 Sao Paulo, Cacareco ran.\", "
            "\"character\": \"inventor\", \"brow\": \"raised\", \"mouth\": \"open_shock\", "
            "\"gaze\": \"center\", \"prop\": \"coin\", \"camera_curve\": \"slow_push\", "
            "\"sfx_cue\": \"soft_whoosh\"}, "
            "{\"spoken_text\": \"But 400 politicians laughed.\", \"character\": \"guard\", "
            "\"brow\": \"angry\", \"mouth\": \"talk_o\", \"gaze\": \"left\", "
            "\"prop\": \"chart_card\", \"camera_curve\": \"pan_left\", \"sfx_cue\": \"tick_pulse\"}, "
            "{\"spoken_text\": \"Then the rhino won the twist.\", \"character\": \"inventor\", "
            "\"brow\": \"happy\", \"mouth\": \"smile\", \"gaze\": \"up\", "
            "\"prop\": \"briefcase\", \"camera_curve\": \"drift_up\", \"sfx_cue\": \"reveal_chime\"}]}'\n"
            "fi\n",
            encoding="utf-8",
        )
        fake_llm.chmod(0o755)
        env = dict(os.environ)
        for key in ("ARTGEN_DISABLE_OPENCODE", "ARTGEN_OPENCODE_DISABLED",
                    "ARTGEN_OPENCODE_DISABLE", "ARTGEN_TEST_DISABLE_OPENCODE",
                    "ARTGEN_DISABLE_LLM", "OPENCODE_DISABLED", "OPENCODE_DISABLE",
                    "ARTGEN_V3_USE_LLM", "OPENCODE_MODEL"):
            env.pop(key, None)
        env["PATH"] = str(fake_bin) + os.pathsep + env.get("PATH", "")
        env["ARGS_LOG"] = str(args_log)

        out_dir = tmp / "script_opencode"
        topic = "1959 Cacareco rhino election"
        res = _run([
            sys.executable, str(SRC / "script_director.py"),
            "--topic", topic, "--out-dir", str(out_dir),
            "--style-id", "toon-explainer", "--library", str(LIB_DIR),
            "--max-words", "90", "--use-llm",
            "--skill-md", str(ROOT / "skills" / "toon-explainer" / "SKILL.md"),
        ], env=env)
        assert res.returncode == 0, res.stdout + res.stderr
        assert "SCRIPT_DIRECTOR_OK" in res.stdout, res.stdout
        assert "source=opencode" in res.stdout and "llm_calls=1" in res.stdout, res.stdout
        historia = (out_dir / "historia.md").read_text(encoding="utf-8")
        narration = " ".join(
            ln.strip() for ln in historia.splitlines()
            if ln.strip() and not ln.startswith(("#", "<!--")))
        assert len(narration.split()) <= 90, len(narration.split())
        assert "Cacareco" in narration, narration
        cenas_md = (out_dir / "cenas.md").read_text(encoding="utf-8")
        import script_director as sd
        beats = sd.parse_cenas(cenas_md)
        assert len(beats) == 3, beats
        assert len({b["brow"] for b in beats}) >= 2, beats
        assert len({b["mouth"] for b in beats}) >= 2, beats
        assert len({b["prop"] for b in beats}) >= 2, beats
        assert len({b["camera_curve"] for b in beats}) >= 2, beats
        scenes_doc = json.loads((out_dir / "scenes.json").read_text(encoding="utf-8"))
        exprs = scenes_doc["scenes"][0]["characters"][0]["expressions"]
        assert len(exprs) == 2 and 0.0 < float(exprs[1]["at"]) < float(
            scenes_doc["scenes"][0]["duration"]), exprs
        log_text = args_log.read_text(encoding="utf-8")
        assert "ARG:run" in log_text and "ARG:--auto" in log_text, log_text
        assert "ARG:--model" in log_text, log_text
        assert "ARG:opencode/deepseek-v4.1-flash-free" in log_text, log_text
        assert "STDIN_LEN=0" in log_text, log_text
        assert "Channel Skill Pack: toon-explainer" in log_text, log_text[:1000]
        assert "Allowed characters:" in log_text, log_text[:1000]

        # Optional critic hook uses the same CLI with --file and /dev/null stdin.
        sheet = tmp / "contact_sheet.png"
        sheet.write_bytes(b"\x89PNG\r\n\x1a\nfake")
        runner = tmp / "vision_runner.py"
        runner.write_text(
            "import json, sys\n"
            "from pathlib import Path\n"
            "sys.path.insert(0, %r)\n"
            "import visual_critic as vc\n"
            "print(json.dumps(vc._vision_critic(Path(%r), %r, ['1', '2', '3'], "
            "skill_md=%r)))\n" % (
                str(SRC), str(sheet),
                "estilo guide: strong outline + floor shadow",
                "Channel Skill Pack: toon-explainer\nHook->Tension->Twist"),
            encoding="utf-8")
        before_vision = len(log_text)
        vres = _run([sys.executable, str(runner)], env=env)
        assert vres.returncode == 0, vres.stdout + vres.stderr
        verdict = json.loads(vres.stdout.strip().splitlines()[-1])
        assert verdict["status"] == "ok", verdict
        assert verdict["model"] == "opencode/deepseek-v4.1-flash-free", verdict
        assert verdict["failed_scene_ids"] == ["2"], verdict
        assert verdict["suggested_fixes"] == ["camera_boost"], verdict
        vlog = args_log.read_text(encoding="utf-8")[before_vision:]
        assert "ARG:run" in vlog and "ARG:--auto" in vlog, vlog
        assert "ARG:--file" in vlog and str(sheet) in vlog, vlog
        assert "STDIN_LEN=0" in vlog, vlog
        assert "Animation Director" in vlog, vlog[:1000]
        assert "Channel Skill Pack: toon-explainer" in vlog, vlog[:1000]

        # Disabled in unit tests -> deterministic template + Layer A skip, no CLI call.
        disable_env = dict(env)
        disable_env["ARTGEN_DISABLE_OPENCODE"] = "1"
        before_disabled = len(args_log.read_text(encoding="utf-8"))
        out_fallback = tmp / "script_fallback"
        fres = _run([
            sys.executable, str(SRC / "script_director.py"),
            "--topic", "1932 Australia Emu War", "--out-dir", str(out_fallback),
            "--style-id", "toon-explainer", "--library", str(LIB_DIR),
            "--max-words", "90",
        ], env=disable_env)
        assert fres.returncode == 0, fres.stdout + fres.stderr
        assert "source=template" in fres.stdout and "llm_calls=0" in fres.stdout, fres.stdout
        fver = _run([sys.executable, str(runner)], env=disable_env)
        assert fver.returncode == 0, fver.stdout + fver.stderr
        fverdict = json.loads(fver.stdout.strip().splitlines()[-1])
        assert fverdict["status"] == "skipped", fverdict
        assert len(args_log.read_text(encoding="utf-8")) == before_disabled

        # CLI error also falls back deterministically.
        bad_bin = tmp / "bad_bin"
        bad_bin.mkdir()
        bad = bad_bin / "opencode"
        bad.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
        bad.chmod(0o755)
        bad_env = dict(env)
        bad_env["PATH"] = str(bad_bin) + os.pathsep + env.get("PATH", "")
        out_bad = tmp / "script_bad"
        bres = _run([
            sys.executable, str(SRC / "script_director.py"),
            "--topic", "1959 Cacareco rhino election", "--out-dir", str(out_bad),
            "--style-id", "toon-explainer", "--library", str(LIB_DIR),
            "--max-words", "90", "--use-llm",
        ], env=bad_env)
        assert bres.returncode == 0, bres.stdout + bres.stderr
        assert "source=template" in bres.stdout, bres.stdout
        print("PASS opencode_script_critic_hook source=opencode fallback=template "
              "vision=ok stdin_devnull=true skill_injected=true")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ---------------------------------------------------------------------------
# Test 4: workflow YAML contract
# ---------------------------------------------------------------------------


def test_workflow_contract():
    text = WORKFLOW.read_text(encoding="utf-8")
    m = re.search(r"workflow_dispatch:\s*\n\s+inputs:\s*\n(.*?)(?=\n\S|\npermissions:|\njobs:)", text, re.S)
    assert m, "workflow_dispatch.inputs block not found"
    block = m.group(1)
    names = re.findall(r"^      ([a-z_]+):\s*$", block, re.M)
    expected = ["task_id", "topic", "format", "raw_folder", "stage",
                "resume_ckpt", "auto_approve"]
    assert names == expected, (names, expected)
    assert "required: true" in block.split("topic:", 1)[1].split("format:", 1)[0]
    assert "default: 'edit_only'" in block
    for token in ("uses: actions/checkout@v7", "uses: actions/setup-python@v7",
                  "make -C cpp_engine", "edge-tts", "Pillow",
                  "python3 src/pipeline.py", "--adapter bridge",
                  "::add-mask::", "TASK_RESULT",
                  "if: always()", "opencode", "continue-on-error: true",
                  "OPENCODE_MODEL", "opencode/deepseek-v4.1-flash-free"):
        assert token in text, token
    assert ("GEM" + "INI") not in text.upper(), "legacy provider reference in workflow"
    # Fallback failure report runs under always() and only when unreported.
    assert "steps.run_pipeline.outcome" in text and "task_result_reported" in text
    ci_text = CI_WORKFLOW.read_text(encoding="utf-8")
    assert "test_v4_critic_workflow.py" in ci_text
    print("PASS workflow_contract inputs=7 bridge=true failure_report=always() "
          "opencode_failsoft=true ci_wired=true")


def main():
    tests = [
        ("visual critic selective repair", test_visual_critic_selective_repair),
        ("full async edit_only -> build_only", test_full_async_edit_then_build),
        ("opencode script/critic hook + fallback", test_opencode_script_critic_hook_and_fallback),
        ("video-studio workflow contract", test_workflow_contract),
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
