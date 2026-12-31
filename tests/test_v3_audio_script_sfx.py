#!/usr/bin/env python3
"""Phase V3 tests for Script Director + Audio Aligner + SFX + Captions + Mux.

Covers:
  1. script_director.py: <=90 word viral hook -> escalating "But" problem ->
     twist, library validation (rejects invalid character), and --parse-cenas
     operator edits reflected in scenes.json with zero LLM calls.
  2. audio_aligner.py: silence trimming on a synthetic multi-phrase speech WAV,
     valid words.json, and word-exact scene boundary/keyframe/sfx snapping.
  3. sfx_synth.py: all 4 procedural cues + ambient bed synthesized, mixed into
     final_audio.wav, numerically proving the bed is ducked <= -22 dB below
     foreground voice RMS.
  4. captions.py + End-to-End render_pipeline.py: every ASS dialogue line has
     <=4 words, Alignment=2 / MarginV>=500 / MarginL/R>=120, then a complete
     3-scene 1080x1920@24fps narrated + SFX + captioned MP4 verified by
     ffprobe (video=1 H.264 + audio=1 AAC, non-flat frames, non-silent audio).
"""

from __future__ import annotations

import array
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import wave
from fractions import Fraction
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
SRC = ROOT / "src"
STYLE_DIR = ROOT / "styles" / "toon-explainer"
LIB_DIR = ROOT / "library" / "toon-explainer"
STYLE_FILE = STYLE_DIR / "style.json"
SCENE_RENDER = ROOT / "cpp_engine" / "bin" / "scene_render"

sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(SRC))

import audio_aligner as aa  # noqa: E402
import captions as cap  # noqa: E402
import render_pipeline  # noqa: E402
import script_director as sd  # noqa: E402
import sfx_synth as sfx  # noqa: E402


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _has_ffmpeg() -> bool:
    return bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))


def _run(cmd, **kwargs):
    return subprocess.run(cmd, capture_output=True, text=True, **kwargs)


def _write_tone_wav(path: Path, phrases: list, sr: int = 16000,
                    lead: float = 0.5, pause: float = 0.4,
                    trail: float = 0.5, amp: float = 0.35) -> float:
    """Write a synthetic multi-phrase speech-like WAV; return duration (s)."""
    samples = [0.0] * int(round(sr * lead))
    for idx, dur in enumerate(phrases):
        n = int(round(sr * dur))
        freq = 190.0 + 45.0 * idx
        for i in range(n):
            t = i / float(sr)
            mod = 0.62 + 0.38 * math.sin(2.0 * math.pi * 3.1 * t + idx)
            # Add a second harmonic so RMS/energy detector sees voiced frames.
            samples.append(amp * mod * (math.sin(2.0 * math.pi * freq * t)
                                        + 0.25 * math.sin(2.0 * math.pi * 2 * freq * t)))
        if idx < len(phrases) - 1:
            samples.extend([0.0] * int(round(sr * pause)))
    samples.extend([0.0] * int(round(sr * trail)))
    aa.write_wav(path, samples, sr)
    return len(samples) / float(sr)


def _rms_of_wav(path: Path) -> float:
    samples, _sr = aa.read_wav(path)
    if not samples:
        return 0.0
    return math.sqrt(sum(v * v for v in samples) / len(samples))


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


def _extract_frames(path: Path, w: int = 54, h: int = 96) -> list:
    res = subprocess.run([
        "ffmpeg", "-v", "error", "-i", str(path),
        "-vf", f"scale={w}:{h}", "-f", "rawvideo", "-pix_fmt", "rgb24", "-",
    ], capture_output=True)
    assert res.returncode == 0, res.stderr.decode("utf-8", "replace")
    frame_size = w * h * 3
    assert len(res.stdout) >= frame_size * 2, len(res.stdout)
    assert len(res.stdout) % frame_size == 0
    return [res.stdout[i:i + frame_size]
            for i in range(0, len(res.stdout), frame_size)]


def _variance(frame: bytes) -> float:
    n = len(frame)
    mean = sum(frame) / n
    return sum((v - mean) ** 2 for v in frame) / n


# ---------------------------------------------------------------------------
# Test 1: script_director
# ---------------------------------------------------------------------------


def test_script_director_and_parse_cenas():
    tmp = Path(tempfile.mkdtemp(prefix="v3_script_"))
    try:
        marker = tmp / "llm_was_called.marker"
        fake_llm = tmp / "fake_llm.sh"
        fake_llm.write_text(
            "#!/bin/sh\ntouch '%s'\necho '{}'\n" % marker, encoding="utf-8")
        fake_llm.chmod(0o755)
        env = dict(os.environ)
        env["ARTGEN_V3_LLM_CMD"] = str(fake_llm)

        out_dir = tmp / "script"
        topic = "how octopuses edit their own RNA"
        res = _run([
            sys.executable, str(SRC / "script_director.py"),
            "--topic", topic, "--out-dir", str(out_dir),
            "--style-id", "toon-explainer", "--library", str(LIB_DIR),
            "--max-words", "90",
        ], env=env)
        assert res.returncode == 0, res.stdout + res.stderr
        assert "SCRIPT_DIRECTOR_OK" in res.stdout, res.stdout
        assert not marker.exists(), "default generation must not call an LLM"

        historia = (out_dir / "historia.md").read_text(encoding="utf-8")
        narration = " ".join(
            line.strip() for line in historia.splitlines()
            if line.strip() and not line.startswith(("#", "<!--")))
        words = narration.split()
        assert len(words) <= 90, len(words)
        assert re.search(r"\b20\d\d\b", words[0] + " " + " ".join(words[1:8])), narration
        assert " but " in f" {narration.lower()} ", narration
        assert "twist" in narration.lower(), narration

        cenas_path = out_dir / "cenas.md"
        scenes_path = out_dir / "scenes.json"
        cenas_md = cenas_path.read_text(encoding="utf-8")
        header = "| beat_id | time_start | time_end | spoken_text | character | brow | mouth | gaze | prop | camera_curve | sfx_cue |"
        assert header in cenas_md, cenas_md[:400]
        beats = sd.parse_cenas(cenas_md)
        assert len(beats) >= 3
        for b in beats:
            dur = float(b["time_end"]) - float(b["time_start"])
            assert 1.2 - 1e-6 <= dur <= 3.0 + 1e-6, (b["beat_id"], dur)

        manifest = sd.load_library_manifest(LIB_DIR)
        doc = json.loads(scenes_path.read_text(encoding="utf-8"))
        assert doc["schema_version"] == 3
        assert len(doc["scenes"]) == len(beats)
        assert sd.validate_against_library(doc, manifest) is True
        for scene in doc["scenes"]:
            assert scene["duration"] > 0
            ch = scene["characters"][0]
            assert ch["character"] in sd.library_vocab(manifest)["characters"]
            assert ch["brow"] in manifest["combos"]["brow_controls"]
            assert ch["mouth"] in manifest["combos"]["mouth_controls"]

        # Invalid character is rejected by direct validation and CLI.
        bad_doc = json.loads(json.dumps(doc))
        bad_doc["scenes"][0]["characters"][0]["character"] = "dragon"
        try:
            sd.validate_against_library(bad_doc, manifest)
            raise AssertionError("invalid character accepted")
        except sd.ScriptDirectorError as exc:
            assert "unknown character" in str(exc), str(exc)
        bad_cenas = tmp / "bad_cenas.md"
        bad_cenas.write_text(
            cenas_md.replace("| inventor |", "| dragon |", 1), encoding="utf-8")
        bad = _run([
            sys.executable, str(SRC / "script_director.py"),
            "--parse-cenas", str(bad_cenas), "--library", str(LIB_DIR),
            "--scenes-out", str(tmp / "bad_scenes.json"),
        ], env=env)
        assert bad.returncode != 0, bad.stdout + bad.stderr
        assert "SCRIPT_DIRECTOR_FAIL" in bad.stderr and "unknown character" in bad.stderr

        # Operator edit in cenas.md -> --parse-cenas reflects it with 0 LLM calls.
        edited = cenas_md.replace(
            "| inventor | raised | open_shock | center | briefcase | slow_push | soft_whoosh |",
            "| guard | angry | smile | left | coin | pan_right | reveal_chime |",
            1)
        assert edited != cenas_md, "expected beat 1 row to edit"
        edited_path = tmp / "cenas_edited.md"
        edited_path.write_text(edited, encoding="utf-8")
        parsed_out = tmp / "scenes_edited.json"
        pres = _run([
            sys.executable, str(SRC / "script_director.py"),
            "--parse-cenas", str(edited_path), "--library", str(LIB_DIR),
            "--scenes-out", str(parsed_out),
        ], env=env)
        assert pres.returncode == 0, pres.stdout + pres.stderr
        assert "mode=parse_cenas" in pres.stdout and "llm_calls=0" in pres.stdout, pres.stdout
        assert not marker.exists(), "--parse-cenas must never invoke an LLM"
        edited_doc = json.loads(parsed_out.read_text(encoding="utf-8"))
        first = edited_doc["scenes"][0]
        ch = first["characters"][0]
        assert ch["character"] == "guard", ch
        assert (ch["brow"], ch["mouth"], ch["gaze"]) == ("angry", "smile", "left"), ch
        assert first["props"][0]["name"] == "coin", first["props"]
        assert first["camera"]["pan_x"] > 0, first["camera"]
        assert first["sfx_cue"] == "reveal_chime", first["sfx_cue"]
        assert sd.validate_against_library(edited_doc, manifest) is True
        print("PASS script_director words=%d beats=%d parse_cenas_edits=true llm_calls=0"
              % (len(words), len(beats)))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ---------------------------------------------------------------------------
# Test 2: audio_aligner trim + words.json + word-exact scene snap
# ---------------------------------------------------------------------------


def test_audio_aligner_trim_words_and_snap():
    tmp = Path(tempfile.mkdtemp(prefix="v3_align_"))
    try:
        raw = tmp / "voz_raw.wav"
        phrases = [
            "In 2026, Lagos banned coin tricks.",
            "But the guard needed one.",
            "Then the inventor revealed the twist.",
        ]
        text = " ".join(phrases)
        raw_dur = _write_tone_wav(raw, [0.95, 0.95, 0.95])
        out_dir = tmp / "audio"

        # Input scenes with matching spoken_text, bounce keyframes & sfx cue.
        in_scenes = {
            "scenes": [
                {
                    "id": str(i + 1),
                    "duration": [1.2, 0.9, 1.1][i],
                    "spoken_text": phrases[i],
                    "sfx_cue": ["soft_whoosh", "tick_pulse", "reveal_chime"][i],
                    "sfx_cue_at": 0.1,
                    "characters": [{
                        "character": "inventor",
                        "expressions": [
                            {"at": 0.0, "expression": "neutral", "brow": "neutral",
                             "mouth": "neutral", "gaze": "center"},
                            {"at": [0.5, 0.4, 0.45][i], "expression": "happy",
                             "brow": "happy", "mouth": "smile", "gaze": "center"},
                        ],
                    }],
                }
                for i in range(3)
            ]
        }
        scenes_in = tmp / "scenes_in.json"
        scenes_in.write_text(json.dumps(in_scenes), encoding="utf-8")
        snapped_path = tmp / "scenes_snapped.json"
        res = _run([
            sys.executable, str(SRC / "audio_aligner.py"),
            "--voice-file", str(raw), "--text", text,
            "--out-dir", str(out_dir), "--no-whisper",
            "--max-pause-ms", "120",
            "--scenes", str(scenes_in), "--scenes-out", str(snapped_path),
        ])
        assert res.returncode == 0, res.stdout + res.stderr
        assert "AUDIO_ALIGNER_OK" in res.stdout and "mode=custom_voice" in res.stdout, res.stdout
        voice_wav = out_dir / "voice.wav"
        words_path = out_dir / "words.json"
        assert voice_wav.is_file() and words_path.is_file()

        trimmed_dur = aa.wav_duration_sec(voice_wav)
        assert trimmed_dur < raw_dur - 0.9, (trimmed_dur, raw_dur)
        report = json.loads((out_dir / "align_report.json").read_text(encoding="utf-8"))
        assert report["trim"]["trimmed_sec"] > 0.9, report["trim"]
        # Pauses are capped: three 0.95s phrases + <=2*0.12s gaps + edges.
        assert trimmed_dur <= 3.0 + 0.15, trimmed_dur

        words = json.loads(words_path.read_text(encoding="utf-8"))
        tokens = text.split()
        assert len(words) == len(tokens), (len(words), len(tokens))
        prev_end = -1.0
        for w, tok in zip(words, tokens):
            assert w["word"] == tok, (w, tok)
            for key in ("start", "end"):
                assert key in w and isinstance(w[key], (int, float)), w
            assert 0.0 <= w["start"] < w["end"] <= trimmed_dur + 0.02, w
            assert w["start"] >= prev_end - 0.025, (w, prev_end)
            prev_end = w["end"]

        snapped = json.loads(snapped_path.read_text(encoding="utf-8"))
        scenes = snapped["scenes"]
        assert len(scenes) == 3
        total = sum(float(s["duration"]) for s in scenes)
        assert abs(total - trimmed_dur) <= 0.005, (total, trimmed_dur)
        assert abs(float(snapped["audio_duration_sec"]) - trimmed_dur) <= 0.005

        # Scene boundaries equal exact word timestamps.
        cursor = 0
        for idx, (scene, phrase) in enumerate(zip(scenes, phrases)):
            n_tok = len(phrase.split())
            first_word = words[cursor]
            last_word = words[cursor + n_tok - 1]
            cursor += n_tok
            if idx == 0:
                assert float(scene["time_start"]) == 0.0, scene["time_start"]
            else:
                assert abs(float(scene["time_start"]) - first_word["start"]) <= 0.005, (
                    idx, scene["time_start"], first_word)
            if idx < 2:
                assert abs(float(scene["time_end"]) - last_word["end"]) <= 0.005, (
                    idx, scene["time_end"], last_word)
            else:
                assert abs(float(scene["time_end"]) - trimmed_dur) <= 0.005
            exp = scene["characters"][0]["expressions"][1]
            assert exp["at"] >= 0.0 and exp["at"] <= float(scene["duration"])
            assert exp.get("snapped_to_word"), exp
            assert float(scene["sfx_cue_at"]) >= 0.0
            assert scene["sfx_cue_word"]
        # Consecutive boundary equality between scene end and next start.
        for idx in range(2):
            assert abs(float(scenes[idx]["time_end"]) - float(scenes[idx + 1]["time_start"])) <= 0.002
        print("PASS audio_aligner raw_sec=%.2f trimmed_sec=%.2f words=%d snapped=3"
              % (raw_dur, trimmed_dur, len(words)))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ---------------------------------------------------------------------------
# Test 3: sfx_synth cues + ducked bed RMS verification
# ---------------------------------------------------------------------------


def test_sfx_synth_cues_and_ducked_bed():
    tmp = Path(tempfile.mkdtemp(prefix="v3_sfx_"))
    try:
        # All 4 cues + ambient bed synthesize to real non-flat waveforms.
        for cue in sfx.SFX_CUES:
            samples = sfx.synth_cue(cue)
            assert len(samples) > 100, cue
            assert _rms_of_samples(samples) > 0.01, cue
            assert max(abs(v) for v in samples) > 0.05, cue
        bed = sfx.synth_ambient_bed(2.0)
        assert len(bed) > 1000 and _rms_of_samples(bed) > 0.05
        cue_files = sfx.write_cue_wavs(tmp / "cues")
        assert len(cue_files) == 4
        for f in cue_files:
            assert Path(f).is_file() and Path(f).stat().st_size > 1000

        voice = tmp / "voice.wav"
        voice_dur = _write_tone_wav(voice, [0.9, 0.9, 0.9], sr=48000,
                                    lead=0.0, pause=0.0, trail=0.0)
        out_dir = tmp / "mix"
        res = _run([
            sys.executable, str(SRC / "sfx_synth.py"),
            "--voice", str(voice), "--out-dir", str(out_dir),
            "--cues", "soft_whoosh@0.10,subtle_pop@0.60,tick_pulse@1.10,reveal_chime@1.80",
            "--no-m4a",
        ])
        assert res.returncode == 0, res.stdout + res.stderr
        assert "SFX_SYNTH_OK" in res.stdout, res.stdout
        final_wav = out_dir / "final_audio.wav"
        assert final_wav.is_file() and final_wav.stat().st_size > 10000
        mix_report = json.loads((out_dir / "mix_report.json").read_text(encoding="utf-8"))
        assert len(mix_report["sfx_events"]) == 4, mix_report
        assert mix_report["ducked"] is True, mix_report
        bed_db = float(mix_report["ambient_bed_db_below_voice"])
        assert bed_db <= -22.0, mix_report

        # Independent numerical verification from stems + final mix.
        voice_rms = _rms_of_wav(out_dir / "stems" / "voice.wav")
        bed_rms = _rms_of_wav(out_dir / "stems" / "ambient_bed.wav")
        final_rms = _rms_of_wav(final_wav)
        assert voice_rms > 0.05, voice_rms
        assert bed_rms > 0.0 and final_rms > 0.05, (bed_rms, final_rms)
        measured_db = 20.0 * math.log10(bed_rms / voice_rms)
        assert measured_db <= -22.0, measured_db
        assert abs(aa.wav_duration_sec(final_wav) - voice_dur) < 0.1
        # Deterministic cues: re-synth matches.
        assert sfx.synth_cue("reveal_chime") == sfx.synth_cue("reveal_chime")
        print("PASS sfx_synth cues=4 bed_db=%.2f measured_db=%.2f final_rms=%.3f"
              % (bed_db, measured_db, final_rms))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _rms_of_samples(samples) -> float:
    if not samples:
        return 0.0
    return math.sqrt(sum(float(v) * float(v) for v in samples) / len(samples))


# ---------------------------------------------------------------------------
# Test 4: captions + end-to-end 1080x1920 narrated/SFX/captioned MP4
# ---------------------------------------------------------------------------


def test_captions_and_end_to_end_pipeline():
    tmp = Path(tempfile.mkdtemp(prefix="v3_e2e_"))
    try:
        # ----- captions contract -----
        words = [
            {"word": "One", "start": 0.00, "end": 0.25},
            {"word": "two.", "start": 0.25, "end": 0.50},
            {"word": "Three", "start": 0.55, "end": 0.80},
            {"word": "four", "start": 0.80, "end": 1.05},
            {"word": "five", "start": 1.05, "end": 1.30},
            {"word": "six", "start": 1.30, "end": 1.55},
            {"word": "seven", "start": 1.60, "end": 1.90},
            {"word": "eight", "start": 1.90, "end": 2.20},
        ]
        groups = cap.build_groups(words, max_words=4)
        assert all(len(g["words"]) <= 4 for g in groups), groups
        # Sentence boundary after "two." keeps the first group short.
        assert [w["word"] for w in groups[0]["words"]] == ["One", "two."], groups[0]
        assert len(groups) == 3, groups

        words_path = tmp / "caption_words.json"
        words_path.write_text(json.dumps(words), encoding="utf-8")
        ass_path = tmp / "captions.ass"
        cres = _run([
            sys.executable, str(SRC / "captions.py"),
            "--words", str(words_path), "--style", str(STYLE_FILE),
            "--out", str(ass_path),
        ])
        assert cres.returncode == 0, cres.stdout + cres.stderr
        assert "CAPTIONS_OK" in cres.stdout, cres.stdout
        ass_text = ass_path.read_text(encoding="utf-8")
        style_line = [l for l in ass_text.splitlines() if l.startswith("Style: Caption,")]
        assert len(style_line) == 1, ass_text[:500]
        cols = style_line[0].split(",")
        # Alignment column (index 18 counting "Style: Caption" as 0? parse by names)
        style_fmt = [l for l in ass_text.splitlines() if l.startswith("Format:")][0]
        style_names = [x.strip() for x in style_fmt.split(":", 1)[1].split(",")]
        style_vals = [x.strip() for x in style_line[0].split(":", 1)[1].split(",")]
        style_map = dict(zip(style_names, style_vals))
        assert style_map["Alignment"] == "2", style_map
        assert int(style_map["MarginV"]) >= 500, style_map
        assert int(style_map["MarginL"]) >= 120 and int(style_map["MarginR"]) >= 120, style_map
        # Accent color from style.json (#FFD166 -> ASS BGR 66D1FF).
        assert "66D1FF" in style_line[0].upper(), style_line[0]
        dialogue_lines = [l for l in ass_text.splitlines() if l.startswith("Dialogue:")]
        assert len(dialogue_lines) == len(groups), dialogue_lines
        for line in dialogue_lines:
            body = line.split(",,0,0,0,,", 1)[1]
            plain = re.sub(r"\{[^}]*\}", "", body)
            assert len(plain.split()) <= 4, (plain, line)
            assert "\\kf" in body or "\\k" in body, line
        print("PASS captions lines=%d max_words=4 alignment=2 margin_v=%s margin_lr=%s/%s"
              % (len(dialogue_lines), style_map["MarginV"],
                 style_map["MarginL"], style_map["MarginR"]))

        if not _has_ffmpeg():
            print("SKIP v3_e2e_1080x1920_narrated_sfx_captions (ffmpeg/ffprobe not installed)")
            return

        # ----- End-to-end: 3 scenes + trimmed voice + SFX mix + captions -----
        phrases = [
            "In 2026, Lagos banned coin tricks.",
            "But the guard needed one.",
            "Then the inventor revealed the twist.",
        ]
        text = " ".join(phrases)
        raw_voice = tmp / "voz_custom.wav"
        _write_tone_wav(raw_voice, [0.95, 0.95, 0.95])
        audio_dir = tmp / "audio"
        in_scenes = {
            "scenes": [
                {
                    "id": str(i + 1),
                    "duration": [1.1, 0.95, 1.05][i],
                    "background": ["studio", "city", "stage"][i],
                    "ground": True,
                    "transition": ["slide", "fade", "zoom"][i],
                    "transition_sec": 0.18,
                    "camera": [{"zoom": 1.05, "pan_x": 0.02, "pan_y": 0.0},
                               {"zoom": 1.03, "pan_x": -0.02, "pan_y": 0.0},
                               {"zoom": 1.06, "pan_x": 0.0, "pan_y": -0.015}][i],
                    "spoken_text": phrases[i],
                    "sfx_cue": ["soft_whoosh", "tick_pulse", "reveal_chime"][i],
                    "sfx_cue_at": 0.12,
                    "characters": [
                        {
                            "character": ["inventor", "guard", "inventor"][i],
                            "x": 0.50, "y": 0.82, "scale": 0.84,
                            "expression": "neutral",
                            "brow": ["raised", "angry", "happy"][i],
                            "mouth": ["open_shock", "villain_grin", "smile"][i],
                            "gaze": ["left", "right", "up"][i],
                            "expressions": [
                                {"at": 0.0, "expression": "neutral",
                                 "brow": ["raised", "angry", "happy"][i],
                                 "mouth": ["open_shock", "villain_grin", "smile"][i],
                                 "gaze": ["left", "right", "up"][i]},
                                {"at": [0.45, 0.4, 0.45][i],
                                 "expression": "happy", "brow": "happy",
                                 "mouth": "talk_o", "gaze": "center"},
                            ],
                        }
                    ],
                    "props": [{
                        "name": ["coin", "chart_card", "magnifying_glass"][i],
                        "x": 0.78, "y": 0.55, "scale": 0.72,
                    }],
                }
                for i in range(3)
            ]
        }
        scenes_in = tmp / "scenes_in.json"
        scenes_in.write_text(json.dumps(in_scenes), encoding="utf-8")
        snapped_out = tmp / "scenes_snapped.json"
        ares = _run([
            sys.executable, str(SRC / "audio_aligner.py"),
            "--voice-file", str(raw_voice), "--text", text,
            "--out-dir", str(audio_dir), "--no-whisper",
            "--scenes", str(scenes_in), "--scenes-out", str(snapped_out),
        ])
        assert ares.returncode == 0, ares.stdout + ares.stderr
        assert "AUDIO_ALIGNER_OK" in ares.stdout, ares.stdout
        snapped_doc = json.loads(snapped_out.read_text(encoding="utf-8"))
        audio_dur = aa.wav_duration_sec(audio_dir / "voice.wav")
        assert abs(sum(float(s["duration"]) for s in snapped_doc["scenes"]) - audio_dur) < 0.01

        sres = _run([
            sys.executable, str(SRC / "sfx_synth.py"),
            "--voice", str(audio_dir / "voice.wav"),
            "--scenes", str(snapped_out),
            "--out-dir", str(audio_dir), "--no-m4a",
        ])
        assert sres.returncode == 0, sres.stdout + sres.stderr
        assert "SFX_SYNTH_OK" in sres.stdout and "ducked=True" in sres.stdout, sres.stdout
        final_audio = audio_dir / "final_audio.wav"
        assert final_audio.is_file()

        ass_out = tmp / "captions_final.ass"
        cres2 = _run([
            sys.executable, str(SRC / "captions.py"),
            "--words", str(audio_dir / "words.json"),
            "--style", str(STYLE_FILE), "--out", str(ass_out),
        ])
        assert cres2.returncode == 0, cres2.stdout + cres2.stderr
        words = json.loads((audio_dir / "words.json").read_text(encoding="utf-8"))
        for line in ass_out.read_text(encoding="utf-8").splitlines():
            if line.startswith("Dialogue:"):
                body = line.split(",,0,0,0,,", 1)[1]
                plain = re.sub(r"\{[^}]*\}", "", body)
                assert len(plain.split()) <= 4, plain

        work = tmp / "work"
        final = tmp / "final_v3.mp4"
        started = time.perf_counter()
        pres = _run([
            sys.executable, str(SRC / "render_pipeline.py"),
            "--scenes", str(snapped_out), "--work-dir", str(work),
            "--final-out", str(final),
            "--style", str(STYLE_FILE), "--library", str(LIB_DIR),
            "--audio", str(final_audio), "--captions", str(ass_out),
            "--width", "1080", "--height", "1920", "--fps", "24",
        ])
        elapsed = time.perf_counter() - started
        assert pres.returncode == 0, pres.stdout + pres.stderr
        assert "PIPELINE_RENDER_OK" in pres.stdout, pres.stdout
        summary = json.loads(
            pres.stdout.split("PIPELINE_RENDER_OK", 1)[1].strip().splitlines()[0])
        assert summary["status"] == "ok", summary
        assert summary["rendered_scenes"] == ["1", "2", "3"], summary
        assert summary["audio"] == str(final_audio), summary
        assert summary["captions"] == str(ass_out), summary
        assert len(summary["tasks"]) == 3, summary
        assert summary["streams"]["final"]["video"] == 1, summary["streams"]
        assert summary["streams"]["final"]["audio"] == 1, summary["streams"]

        # ffprobe: H.264 1080x1920@24fps + AAC audio.
        info = _ffprobe(final)
        video = [s for s in info["streams"] if s.get("codec_type") == "video"]
        audio = [s for s in info["streams"] if s.get("codec_type") == "audio"]
        assert len(video) == 1 and len(audio) == 1, info["streams"]
        v = video[0]
        assert v.get("codec_name") == "h264", v
        assert int(v.get("width")) == 1080 and int(v.get("height")) == 1920, v
        assert v.get("pix_fmt") == "yuv420p", v
        rate = _rate_value(v.get("r_frame_rate"))
        assert rate is not None and abs(rate - 24.0) < 0.01, v
        a = audio[0]
        assert a.get("codec_name") == "aac", a
        duration = float((info.get("format") or {}).get("duration") or 0)
        assert abs(duration - audio_dur) <= 0.20, (duration, audio_dur)

        # Non-flat pixels + animated frames.
        frames = _extract_frames(final)
        assert len(frames) >= int(audio_dur * 24) - 4, len(frames)
        variances = [_variance(f) for f in frames]
        med_var = sorted(variances)[len(variances) // 2]
        assert med_var > 100.0, med_var
        # Non-silent muxed audio verified by decoding AAC back to PCM RMS.
        pcm = subprocess.run([
            "ffmpeg", "-v", "error", "-i", str(final),
            "-f", "s16le", "-ac", "1", "-ar", "16000", "-",
        ], capture_output=True)
        assert pcm.returncode == 0 and len(pcm.stdout) > 2000
        arr = array.array("h")
        arr.frombytes(pcm.stdout[: len(pcm.stdout) - (len(pcm.stdout) % 2)])
        af_rms = math.sqrt(sum((x / 32768.0) ** 2 for x in arr) / max(1, len(arr)))
        assert af_rms > 0.02, af_rms
        print("BENCHMARK v3_e2e 3 scenes 1080x1920 elapsed=%.2fs" % elapsed)
        print("PASS v3_e2e_ffprobe duration=%.3fs video=1(h264 1080x1920@24) "
              "audio=1(aac) frames=%d median_var=%.1f audio_rms=%.3f words=%d"
              % (duration, len(frames), med_var, af_rms, len(words)))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def main():
    tests = [
        ("script director + parse cenas", test_script_director_and_parse_cenas),
        ("audio aligner trim + words + snap", test_audio_aligner_trim_words_and_snap),
        ("sfx synth cues + ducked bed", test_sfx_synth_cues_and_ducked_bed),
        ("captions + end-to-end pipeline", test_captions_and_end_to_end_pipeline),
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
