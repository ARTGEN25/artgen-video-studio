#!/usr/bin/env python3
"""Phase V5 tests for reusable Channel Skill Packs.

Covers:
  1. skill_pack.py builds + validates skills/toon-explainer (SKILL.md <= 10 KB),
     bundles exact style/library vocab (7 brows x 8 mouths), voice/caption/
     script/critic rules, updates learnings/video.md, and round-trips
     <channel>_skill.tar.gz through the local adapter's video_styles workspace.
  2. [CHANNEL:<slug>] topic tag parsing strips the tag from the spoken topic
     and resolves channel_id (plus channel:<slug> raw_folder fallback).
  3. Two distinct topics run through pipeline.py --stage all --adapter local
     using the toon-explainer skill pack produce valid 1080x1920 H.264/AAC
     MP4s sharing the exact locked palette and reusable inventor/guard
     library with discovery_steps=0.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
from fractions import Fraction
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
SRC = ROOT / "src"
PIPELINE = SRC / "pipeline.py"
SKILL_DIR = ROOT / "skills" / "toon-explainer"
STYLE_FILE = ROOT / "styles" / "toon-explainer" / "style.json"
LIB_DIR = ROOT / "library" / "toon-explainer"
CI_WORKFLOW = ROOT / ".github" / "workflows" / "ci.yml"

sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(SRC))

import audio_aligner as aa  # noqa: E402
import pipeline  # noqa: E402
import script_director as sd  # noqa: E402
import skill_pack as sp  # noqa: E402
import visual_critic as vc  # noqa: E402


def _has_ffmpeg() -> bool:
    return bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))


def _run(cmd, **kwargs):
    return subprocess.run(cmd, capture_output=True, text=True, **kwargs)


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


def _events(local_root: Path):
    path = local_root / "07_LOGS" / "events.jsonl"
    if not path.is_file():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()
            if line.strip()]


# ---------------------------------------------------------------------------
# Test 1: build / validate / save / restore Channel Skill Pack
# ---------------------------------------------------------------------------


def test_skill_pack_build_roundtrip():
    tmp = Path(tempfile.mkdtemp(prefix="v5_skill_"))
    try:
        repo_skill = sp.load_skill_pack(SKILL_DIR)
        repo_summary = sp.validate_skill(repo_skill)
        md_path = SKILL_DIR / "SKILL.md"
        md_text = md_path.read_text(encoding="utf-8")
        md_bytes = md_path.stat().st_size
        assert md_bytes == len(md_text.encode("utf-8"))
        assert md_bytes <= sp.MAX_SKILL_MD_BYTES, md_bytes
        assert md_bytes <= 10 * 1024, md_bytes
        assert repo_summary["style_id"] == "toon-explainer", repo_summary
        assert repo_summary["brows"] == 7 and repo_summary["mouths"] == 8, repo_summary
        assert repo_summary["emotion_combos"] == 56, repo_summary
        assert repo_summary["characters"] == ["guard", "inventor", "narrator_host"], repo_summary
        assert "inventor" in repo_summary["characters"] and "guard" in repo_summary["characters"]
        assert len(repo_summary["curves"]) >= 5, repo_summary["curves"]
        assert repo_skill["voice"]["rate"] == "+14%", repo_skill["voice"]
        assert int(repo_skill["caption"]["max_words"]) <= 4, repo_skill["caption"]
        assert int(repo_skill["caption"]["margin_v"]) == 520, repo_skill["caption"]
        assert int(repo_skill["script_rules"]["max_words"]) <= 90, repo_skill["script_rules"]
        structure = repo_skill["script_rules"]["structure"]
        assert "Hook" in structure and "Tension" in structure and "Twist" in structure
        assert repo_skill["critic_learnings"], repo_skill["critic_learnings"]
        for token in ("bg_top=#7EC8E3", "bg_bottom=#F7D9A8", "inventor",
                      "guard", "7 brows", "8 mouths", "rate +14%",
                      "MarginV=520", "Hook->Tension->Twist"):
            assert token in md_text, token

        style = json.loads(STYLE_FILE.read_text(encoding="utf-8"))
        manifest = json.loads((LIB_DIR / "manifest.json").read_text(encoding="utf-8"))
        assert repo_skill["style"]["palette"] == style["palette"], "palette drift"
        assert set(repo_skill["library"]["characters"]) == set(
            c["id"] for c in manifest["characters"])
        assert set(repo_skill["library"]["props"]) == set(
            p["id"] for p in manifest["props"])
        assert len(repo_skill["library"]["brows"]) == 7
        assert len(repo_skill["library"]["mouths"]) == 8

        # Rebuild is deterministic and matches the checked-in pack.
        built = sp.build_skill_pack("toon-explainer")
        built_summary = sp.validate_skill(built)
        assert built_summary["palette_sha"] == repo_summary["palette_sha"]
        assert built_summary["skill_md_bytes"] == repo_summary["skill_md_bytes"]
        assert built["style"]["palette"] == repo_skill["style"]["palette"]
        assert built["voice"]["rate"] == "+14%"
        assert built["caption"]["max_words"] <= 4
        assert built["caption"]["margin_v"] == 520

        # Prompt builders keep the skill digest compact.
        prompt = sd.build_llm_prompt("1959 Cacareco rhino election", 90, md_text, manifest)
        assert "Channel Skill Pack: toon-explainer" in prompt, prompt[:600]
        assert "Allowed characters:" in prompt
        assert "inventor" in prompt and "guard" in prompt
        assert len(prompt) <= sd.LLM_PROMPT_CHAR_BUDGET, len(prompt)
        vprompt = vc.build_vision_prompt("estilo guide " * 500, md_text, ["1", "2"])
        assert "Channel Skill Pack: toon-explainer" in vprompt
        assert "S1, S2" in vprompt
        assert len(vprompt) <= vc.VISION_PROMPT_CHAR_BUDGET, len(vprompt)

        # Critic learnings update the pack (and optional learnings/video.md).
        learn_pack = tmp / "learn_pack"
        learn_pack.mkdir()
        shutil.copyfile(SKILL_DIR / "skill.json", learn_pack / "skill.json")
        shutil.copyfile(SKILL_DIR / "SKILL.md", learn_pack / "SKILL.md")
        learn_md = tmp / "learnings" / "video.md"
        new_items = sp.record_critic_learning(
            learn_pack,
            {"passed": False, "failed_scene_ids": ["2", "5"], "rounds_used": 1},
            learnings_path=learn_md,
        )
        assert new_items, "expected critic learning item"
        assert learn_md.is_file()
        assert "2,5" in learn_md.read_text(encoding="utf-8")
        learned = sp.load_skill_pack(learn_pack)
        assert any("2,5" in str(x) for x in learned["critic_learnings"])
        assert (learn_pack / "SKILL.md").stat().st_size <= 10 * 1024

        # Save + restore <channel>_skill.tar.gz via local_adapter (video_styles).
        pack_dir = tmp / "pack_to_save"
        pack_dir.mkdir()
        shutil.copyfile(SKILL_DIR / "skill.json", pack_dir / "skill.json")
        shutil.copyfile(SKILL_DIR / "SKILL.md", pack_dir / "SKILL.md")
        local_root = tmp / "local_root"
        os.environ["VIDEO_LOCAL_ROOT"] = str(local_root)
        from adapters.local_adapter import LocalAdapter
        adapter = LocalAdapter(str(local_root))
        saved = sp.save_channel_skill("toon-explainer", pack_dir, adapter)
        assert saved["ok"] is True and saved["workspace"] == "video_styles"
        tar_name = "toon-explainer_skill.tar.gz"
        assert saved["remote_name"] == tar_name, saved
        remote_tar = local_root / "02_STYLES" / tar_name
        assert remote_tar.is_file() and remote_tar.stat().st_size > 500, remote_tar
        restore_dir = tmp / "restored"
        restored = sp.load_channel_skill("toon-explainer", restore_dir, adapter)
        assert restored["ok"] is True and restored["channel_id"] == "toon-explainer"
        assert (restore_dir / "skill.json").is_file()
        assert (restore_dir / "SKILL.md").is_file()
        restored_skill = sp.load_skill_pack(restore_dir)
        assert restored_skill["style"]["palette"] == style["palette"]
        assert (restore_dir / "SKILL.md").stat().st_size <= 10 * 1024
        assert (restore_dir / "SKILL.md").read_text(encoding="utf-8") == md_text

        ci_text = CI_WORKFLOW.read_text(encoding="utf-8")
        assert "test_v5_channel_skills.py" in ci_text
        print("PASS skill_pack bytes=%d/%d chars=%d props=%d brows=7 mouths=8 "
              "combos=56 learnings=%d tar_roundtrip=true ci_wired=true" % (
                  md_bytes, sp.MAX_SKILL_MD_BYTES,
                  len(repo_summary["characters"]), len(repo_summary["props"]),
                  repo_summary["critic_learnings"]))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ---------------------------------------------------------------------------
# Test 2: [CHANNEL:<slug>] topic tag parsing
# ---------------------------------------------------------------------------


def test_channel_tag_parsing():
    parsed = pipeline.parse_channel_topic(
        "[CHANNEL:toon-explainer] 1959 Cacareco rhino election")
    assert parsed["channel_id"] == "toon-explainer", parsed
    assert parsed["topic"] == "1959 Cacareco rhino election", parsed
    assert parsed["channel_source"] == "topic_tag", parsed
    assert parsed["tag_channel"] == "toon-explainer", parsed

    # Tag is case-insensitive and strips cleanly from spoken topic/title.
    upper = pipeline.parse_channel_topic(
        "  [channel:Toon-Explainer]   1932 Australia Emu War  ")
    assert upper["channel_id"] == "toon-explainer", upper
    assert upper["topic"] == "1932 Australia Emu War", upper

    # raw_folder may carry channel:<slug> without touching the topic.
    folder = pipeline.parse_channel_topic(
        "plain topic", "channel:toon-explainer/refs", "")
    assert folder["channel_id"] == "toon-explainer", folder
    assert folder["topic"] == "plain topic", folder
    assert folder["channel_source"] == "raw_folder_tag", folder

    # Default channel + explicit --channel override.
    default = pipeline.parse_channel_topic("no tag here")
    assert default["channel_id"] == "toon-explainer", default
    assert default["channel_source"] == "default", default
    explicit = pipeline.parse_channel_topic(
        "[CHANNEL:other] topic", "", "custom-channel")
    assert explicit["channel_id"] == "custom-channel", explicit
    assert explicit["channel_source"] == "arg", explicit
    assert explicit["topic"] == "topic", explicit
    print("PASS channel_tag_parse channel_id=toon-explainer stripped=true "
          "raw_folder_tag=true override=true")


# ---------------------------------------------------------------------------
# Test 3: two distinct topics -> consistent palette + reusable library
# ---------------------------------------------------------------------------


def test_two_topics_channel_skill_consistency():
    if not _has_ffmpeg():
        print("SKIP two_topics_channel_skill_consistency (ffmpeg/ffprobe not installed)")
        return
    tmp = Path(tempfile.mkdtemp(prefix="v5_pipeline_"))
    try:
        local_root = tmp / "local_root"
        capture = tmp / "llm_prompt.txt"
        args_log = tmp / "opencode_args.log"
        fake_bin = tmp / "fake_bin"
        fake_bin.mkdir()
        fake_llm = fake_bin / "opencode"
        fake_llm.write_text(
            "#!/bin/sh\n"
            "printf '%s\\n' \"$@\" >> \"$ARGS_LOG\"\n"
            "is_vision=0\n"
            "prev=''\n"
            "for a in \"$@\"; do\n"
            "  [ \"$a\" = \"--file\" ] && is_vision=1\n"
            "  prev=\"$a\"\n"
            "done\n"
            "if [ \"$is_vision\" = \"0\" ]; then\n"
            "  printf '%s' \"$prev\" > \"$CAPTURE_FILE\"\n"
            "fi\n"
            "echo '{}'\n",
            encoding="utf-8",
        )
        fake_llm.chmod(0o755)
        env = dict(os.environ)
        env["VIDEO_LOCAL_ROOT"] = str(local_root)
        env["PYTHONPATH"] = str(ROOT)
        env["PATH"] = str(fake_bin) + os.pathsep + env.get("PATH", "")
        env["CAPTURE_FILE"] = str(capture)
        env["ARGS_LOG"] = str(args_log)
        env["OPENCODE_MODEL"] = "opencode/deepseek-v4.1-flash-free"
        for key in ("ARTGEN_DISABLE_OPENCODE", "ARTGEN_OPENCODE_DISABLED",
                    "ARTGEN_OPENCODE_DISABLE", "ARTGEN_TEST_DISABLE_OPENCODE",
                    "ARTGEN_DISABLE_LLM", "OPENCODE_DISABLED", "OPENCODE_DISABLE",
                    "ARTGEN_V3_USE_LLM"):
            env.pop(key, None)

        style = json.loads(STYLE_FILE.read_text(encoding="utf-8"))
        manifest = json.loads((LIB_DIR / "manifest.json").read_text(encoding="utf-8"))
        expected_palette = style["palette"]
        expected_chars = set(c["id"] for c in manifest["characters"])
        expected_props = set(p["id"] for p in manifest["props"])
        assert {"inventor", "guard"} <= expected_chars

        topics = [
            ("V5T1", "1959 Cacareco rhino election"),
            ("V5T2", "1932 Australia Emu War"),
        ]
        palettes = []
        pal_shas = []
        histories = []
        for idx, (task_id, topic) in enumerate(topics):
            raw_dir = tmp / ("raw_%d" % idx)
            raw_dir.mkdir()
            _write_tone_wav(raw_dir / "voz.wav", [0.95, 0.95, 0.95])
            work = tmp / ("work_%d" % idx)
            cmd = [
                sys.executable, str(PIPELINE),
                "--task-id", task_id, "--topic", topic, "--format", "9:16",
                "--style-id", "toon-explainer", "--raw-folder", str(raw_dir),
                "--stage", "all", "--auto-approve", "true",
                "--adapter", "local", "--work-dir", str(work),
            ]
            res = _run(cmd, env=env)
            assert res.returncode == 0, (res.stdout[-2000:], res.stderr[-2000:])
            assert "PIPELINE_OK" in res.stdout, res.stdout[-2000:]
            assert "SKILL_PACK channel=toon-explainer" in res.stdout, res.stdout[-2000:]
            assert "discovery_steps=0" in res.stdout, res.stdout[-2000:]
            assert "PROGRESS 1/4: style_and_script" in res.stdout
            assert "PROGRESS 4/4: final_render" in res.stdout
            out = json.loads(res.stdout.split("PIPELINE_OK", 1)[1].strip().splitlines()[0])
            assert out["status"] == "OK" and out["task_result_status"] == "DONE", out
            assert out["channel_id"] == "toon-explainer", out
            assert out["script_source"] == "template", out
            assert out["llm_calls"] == 1, out
            assert out["skill_pack"]["style_id"] == "toon-explainer", out["skill_pack"]
            assert out["skill_pack"]["discovery_steps"] == 0, out["skill_pack"]
            assert out["skill_pack"]["skill_md_bytes"] <= 10 * 1024, out["skill_pack"]
            assert out["skill_pack"]["brows"] == 7 and out["skill_pack"]["mouths"] == 8
            assert {"inventor", "guard"} <= set(out["skill_pack"]["characters"])
            assert out["streams"]["video"] == 1 and out["streams"]["audio"] == 1, out["streams"]

            prompt = capture.read_text(encoding="utf-8")
            assert "Channel Skill Pack: toon-explainer" in prompt, prompt[:500]
            assert "Allowed characters:" in prompt and "guard" in prompt
            assert len(prompt) <= sd.LLM_PROMPT_CHAR_BUDGET, len(prompt)
            args_text = args_log.read_text(encoding="utf-8")
            assert "--auto" in args_text and "--model" in args_text, args_text[:500]
            assert "opencode/deepseek-v4.1-flash-free" in args_text, args_text[:500]

            final_mp4 = local_root / "06_FINALS" / ("video_%s.mp4" % task_id)
            assert final_mp4.is_file() and final_mp4.stat().st_size > 10000, final_mp4
            info = _ffprobe(final_mp4)
            vids = [s for s in info["streams"] if s.get("codec_type") == "video"]
            auds = [s for s in info["streams"] if s.get("codec_type") == "audio"]
            assert len(vids) == 1 and len(auds) == 1, info["streams"]
            v = vids[0]
            assert v["codec_name"] == "h264", v
            assert int(v["width"]) == 1080 and int(v["height"]) == 1920, v
            assert v.get("pix_fmt") == "yuv420p", v
            assert out["format"] == "9:16"
            assert auds[0]["codec_name"] == "aac", auds[0]
            dur = float((info.get("format") or {}).get("duration") or 0)
            assert dur > 1.0, dur

            wstyle = json.loads((work / "style" / "style.json").read_text(encoding="utf-8"))
            assert wstyle["palette"] == expected_palette, "palette changed per topic"
            palettes.append(wstyle["palette"])
            pal_shas.append(out["skill_pack"]["palette_sha"])
            assert len(set(pal_shas)) == 1, pal_shas

            wmanifest = json.loads(
                (work / "library" / "manifest.json").read_text(encoding="utf-8"))
            vocab = sd.library_vocab(wmanifest)
            assert set(vocab["characters"]) == expected_chars, vocab["characters"]
            assert set(vocab["props"]) == expected_props, vocab["props"]
            assert len(vocab["brows"]) == 7 and len(vocab["mouths"]) == 8
            assert (work / "skill" / "skill.json").is_file()
            assert (work / "skill" / "SKILL.md").stat().st_size <= 10 * 1024

            scenes_doc = json.loads((work / "scenes.json").read_text(encoding="utf-8"))
            used_chars = set()
            used_props = set()
            for scene in scenes_doc["scenes"]:
                for ch in scene["characters"]:
                    used_chars.add(ch["character"])
                    assert ch["brow"] in vocab["brows"], ch
                    assert ch["mouth"] in vocab["mouths"], ch
                    assert ch["gaze"] in vocab["gazes"], ch
                for prop in scene.get("props", []):
                    used_props.add(prop["name"])
                    assert prop["name"] in expected_props, prop
            assert used_chars <= expected_chars, used_chars
            assert {"inventor", "guard"} <= used_chars, used_chars
            assert used_props <= expected_props, used_props

            historia = (work / "historia.md").read_text(encoding="utf-8")
            narration = " ".join(
                ln.strip() for ln in historia.splitlines()
                if ln.strip() and not ln.startswith(("#", "<!--")))
            assert len(narration.split()) <= 90, len(narration.split())
            assert " but " in f" {narration.lower()} " and "twist" in narration.lower()
            histories.append(narration)
            cenas_md = (work / "cenas.md").read_text(encoding="utf-8")
            assert "| beat_id | time_start | time_end | spoken_text |" in cenas_md
            assert "toon-explainer" in (work / "audio_meta.json").read_text(encoding="utf-8")

            task_events = [e for e in _events(local_root)
                           if e.get("task_id") == task_id]
            results = [e for e in task_events if e.get("event_type") == "TASK_RESULT"]
            assert results, task_events
            last = results[-1]
            assert last["status"] == "DONE", last
            assert last["channel_id"] == "toon-explainer", last
            assert last["skill_pack"]["palette_sha"] == pal_shas[0], last
            assert last["telemetry"]["discovery_steps"] == 0, last["telemetry"]
            assert "channel=toon-explainer" in last["summary"], last["summary"]

        assert len(palettes) == 2 and palettes[0] == palettes[1] == expected_palette
        assert len(set(histories)) == 2, "distinct topics must yield distinct stories"
        assert "--file" in args_log.read_text(encoding="utf-8")
        print("PASS v5_two_topics_consistency videos=2 palette_locked=true "
              "palette_sha=%s library=inventor+guard discovery_steps=0 "
              "topics=%r,%r" % (pal_shas[0], topics[0][1], topics[1][1]))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def main():
    tests = [
        ("skill pack build/save/restore", test_skill_pack_build_roundtrip),
        ("channel tag topic parsing", test_channel_tag_parsing),
        ("two-topic skill pack consistency", test_two_topics_channel_skill_consistency),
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
