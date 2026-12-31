#!/usr/bin/env python3
"""audio_aligner.py -- Phase V3 tight voice + word timestamps + scene snap.

Extends src/video_audio.py with two narration paths:

  Path A (auto TTS): edge-tts at a brisk +14% rate, silence-trimmed with
  dead pauses > 0.12s compressed/removed via ffmpeg (or pure-Python WAV trim),
  emitting voice.wav + words.json.

  Path B (custom voice upload): --voice-file voz.wav|voz.mp3, silence-trimmed,
  words aligned with faster-whisper/whisper when installed, otherwise a
  deterministic energy/speech-region forced aligner (offline/CI safe, no
  multi-GB model download).

Also implements snap_scenes_to_words(scenes_json, words_json, audio_duration_sec)
which snaps every scene boundary, expression bounce keyframe and sfx_cue
timestamp to exact spoken word timestamps and forces total scene duration to
match the audio.
"""

from __future__ import annotations

import argparse
import asyncio
import copy
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import wave
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

DEFAULT_VOICE = "en-US-AndrewNeural"
DEFAULT_RATE = "+14%"
DEFAULT_MAX_PAUSE_MS = 120
TICKS_PER_MS = 10_000


class AudioAlignerError(RuntimeError):
    """Raised when narration trim/alignment fails."""


# ---------------------------------------------------------------------------
# WAV helpers (pure stdlib)
# ---------------------------------------------------------------------------


def read_wav(path: str | Path) -> Tuple[List[float], int]:
    """Read PCM WAV into mono float samples in [-1, 1] and sample rate."""
    with wave.open(str(path), "rb") as wf:
        channels = wf.getnchannels()
        width = wf.getsampwidth()
        rate = wf.getframerate()
        frames = wf.readframes(wf.getnframes())
    if width == 1:
        vals = [(b - 128) / 128.0 for b in frames]
    elif width == 2:
        import array
        arr = array.array("h")
        arr.frombytes(frames[: len(frames) - (len(frames) % 2)])
        if sys.byteorder != "little":
            arr.byteswap()
        vals = [v / 32768.0 for v in arr]
    elif width == 3:
        vals = []
        for i in range(0, len(frames) - 2, 3):
            v = int.from_bytes(frames[i:i + 3], "little", signed=True)
            vals.append(v / 8388608.0)
    elif width == 4:
        import array
        arr = array.array("i")
        arr.frombytes(frames[: len(frames) - (len(frames) % 4)])
        if sys.byteorder != "little":
            arr.byteswap()
        vals = [v / 2147483648.0 for v in arr]
    else:
        raise AudioAlignerError(f"unsupported WAV sample width: {width}")
    if channels > 1:
        mono = [vals[i::channels] for i in range(channels)]
        n = min(len(c) for c in mono)
        vals = [sum(c[i] for c in mono) / channels for i in range(n)]
    return [float(v) for v in vals], int(rate)


def write_wav(path: str | Path, samples: Sequence[float], rate: int,
              channels: int = 1, width: int = 2) -> None:
    import array
    out = array.array("h")
    for v in samples:
        clamped = max(-1.0, min(1.0, float(v)))
        out.append(int(round(clamped * 32767.0)))
    if sys.byteorder != "little":
        out.byteswap()
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(channels)
        wf.setsampwidth(width)
        wf.setframerate(rate)
        wf.writeframes(out.tobytes())


def wav_duration_sec(path: str | Path) -> float:
    with wave.open(str(path), "rb") as wf:
        return wf.getnframes() / float(wf.getframerate())


# ---------------------------------------------------------------------------
# Speech / silence detection + trimming
# ---------------------------------------------------------------------------


def detect_speech_regions(
    samples: Sequence[float],
    rate: int,
    frame_ms: int = 10,
    threshold_ratio: float = 0.08,
    min_speech_ms: int = 50,
    merge_gap_ms: int = 60,
) -> List[Tuple[int, int]]:
    """Return [(start_sample, end_sample)] speech regions via RMS energy."""
    n = len(samples)
    if n == 0 or rate <= 0:
        return []
    frame = max(1, int(rate * frame_ms / 1000))
    n_frames = (n + frame - 1) // frame
    rms = [0.0] * n_frames
    peak = 0.0
    for fi in range(n_frames):
        seg = samples[fi * frame:(fi + 1) * frame]
        if not seg:
            continue
        energy = sum(v * v for v in seg) / len(seg)
        val = math.sqrt(energy)
        rms[fi] = val
        if val > peak:
            peak = val
    if peak <= 1e-6:
        return []
    # Noise floor uses a low percentile so synthetic silence (0) never dominates.
    ordered = sorted(rms)
    floor = ordered[int(len(ordered) * 0.15)]
    threshold = max(peak * threshold_ratio, floor * 2.5, 0.002)
    voiced = [v >= threshold for v in rms]
    # Fill tiny unvoiced gaps (intra-word dips).
    merge_frames = max(1, int(merge_gap_ms / frame_ms))
    regions: List[List[int]] = []
    start = None
    gap = 0
    for fi, flag in enumerate(voiced):
        if flag:
            if start is None:
                start = fi
            gap = 0
        elif start is not None:
            gap += 1
            if gap > merge_frames:
                regions.append([start, fi - gap])
                start = None
                gap = 0
    if start is not None:
        regions.append([start, n_frames - 1 - gap])
    min_frames = max(1, int(min_speech_ms / frame_ms))
    out: List[Tuple[int, int]] = []
    for s_f, e_f in regions:
        if e_f - s_f + 1 < min_frames:
            continue
        s = s_f * frame
        e = min(n, (e_f + 1) * frame)
        out.append((s, e))
    return out


def trim_pauses(
    samples: Sequence[float],
    rate: int,
    max_pause_sec: float = DEFAULT_MAX_PAUSE_MS / 1000.0,
    edge_pad_sec: float = 0.02,
) -> Tuple[List[float], Dict[str, Any]]:
    """Trim leading/trailing silence and cap interior pauses at max_pause_sec."""
    regions = detect_speech_regions(samples, rate)
    info: Dict[str, Any] = {
        "input_samples": len(samples),
        "regions": len(regions),
        "trimmed_sec": 0.0,
        "output_samples": len(samples),
    }
    if not regions:
        return list(samples), info
    edge = max(0, int(round(edge_pad_sec * rate)))
    pause_samples = max(0, int(round(max_pause_sec * rate)))
    pieces: List[Sequence[float]] = []

    first_s, first_e = regions[0]
    lead_start = max(0, first_s - edge)
    if lead_start < first_s:
        pieces.append(samples[lead_start:first_s])
    prev_end = first_s
    for idx, (s, e) in enumerate(regions):
        if idx > 0:
            gap = s - prev_end
            if gap > 0:
                # Keep at most max_pause_sec of actual silence before speech.
                keep = min(gap, pause_samples)
                keep_start = s - keep
                if keep > 0:
                    pieces.append(samples[keep_start:s])
        pieces.append(samples[s:e])
        prev_end = e
    last_e = regions[-1][1]
    tail_end = min(len(samples), last_e + edge)
    if tail_end > last_e:
        pieces.append(samples[last_e:tail_end])
    out: List[float] = []
    for piece in pieces:
        out.extend(piece)
    info["output_samples"] = len(out)
    info["input_sec"] = round(len(samples) / float(rate), 4)
    info["output_sec"] = round(len(out) / float(rate), 4)
    info["trimmed_sec"] = round((len(samples) - len(out)) / float(rate), 4)
    return out, info


# ---------------------------------------------------------------------------
# Forced aligner (offline, deterministic) + optional whisper
# ---------------------------------------------------------------------------


def _normalize_token(token: str) -> str:
    return re.sub(r"[^a-z0-9']+", "", token.lower())


def forced_align_words(
    text: str,
    samples: Sequence[float],
    rate: int,
    regions: Optional[List[Tuple[int, int]]] = None,
) -> List[Dict[str, Any]]:
    """Energy/speech-region forced aligner producing word timestamps."""
    tokens = [t for t in str(text or "").split() if _normalize_token(t)]
    if not tokens:
        return []
    if regions is None:
        regions = detect_speech_regions(samples, rate)
    duration = len(samples) / float(rate)
    if not regions:
        regions = [(0, len(samples))]
    reg_sec = [(s / float(rate), e / float(rate)) for s, e in regions]
    total_voiced = sum(e - s for s, e in reg_sec)
    if total_voiced <= 0:
        total_voiced = duration or 1.0
    weights = [max(1, len(_normalize_token(t))) for t in tokens]
    total_w = float(sum(weights))

    def voiced_pos_to_time(pos: float) -> float:
        pos = max(0.0, min(total_voiced, pos))
        acc = 0.0
        for s, e in reg_sec:
            span = e - s
            if pos <= acc + span or (s, e) == reg_sec[-1]:
                return s + (pos - acc)
            acc += span
        return reg_sec[-1][1]

    words: List[Dict[str, Any]] = []
    cursor = 0.0
    for token, weight in zip(tokens, weights):
        span = total_voiced * weight / total_w
        start_t = voiced_pos_to_time(cursor)
        end_t = voiced_pos_to_time(cursor + span)
        cursor += span
        if end_t <= start_t:
            end_t = min(duration, start_t + 0.02)
        start_ms = int(round(start_t * 1000))
        end_ms = max(start_ms + 10, int(round(end_t * 1000)))
        end_ms = min(int(round(duration * 1000)), end_ms)
        if end_ms <= start_ms:
            end_ms = start_ms + 10
        words.append({
            "word": token,
            "start": round(start_ms / 1000.0, 3),
            "end": round(end_ms / 1000.0, 3),
            "startMs": start_ms,
            "endMs": end_ms,
        })
    return words


def _try_whisper_words(wav_path: str | Path) -> Optional[List[Dict[str, Any]]]:
    if os.environ.get("ARTGEN_V3_USE_WHISPER", "1").strip() in ("0", "false", "no"):
        return None
    try:
        from faster_whisper import WhisperModel  # type: ignore
    except Exception:
        try:
            import whisper  # type: ignore
        except Exception:
            return None
        try:
            model = whisper.load_model("tiny")
            result = model.transcribe(str(wav_path), word_timestamps=True)
            out = []
            for seg in result.get("segments", []):
                for w in seg.get("words", []):
                    word = str(w.get("word", "")).strip()
                    if not word:
                        continue
                    out.append({
                        "word": word,
                        "start": round(float(w["start"]), 3),
                        "end": round(float(w["end"]), 3),
                        "startMs": int(round(float(w["start"]) * 1000)),
                        "endMs": int(round(float(w["end"]) * 1000)),
                    })
            return out or None
        except Exception:
            return None
    try:
        model = WhisperModel("tiny", device="cpu", compute_type="int8")
        segments, _info = model.transcribe(str(wav_path), word_timestamps=True)
        out = []
        for seg in segments:
            for w in getattr(seg, "words", []) or []:
                word = str(getattr(w, "word", "")).strip()
                if not word:
                    continue
                st = round(float(w.start), 3)
                en = round(float(w.end), 3)
                out.append({
                    "word": word, "start": st, "end": en,
                    "startMs": int(round(st * 1000)), "endMs": int(round(en * 1000)),
                })
        return out or None
    except Exception:
        return None


def align_text_to_audio(text: str, wav_path: str | Path,
                        use_whisper: bool = True) -> List[Dict[str, Any]]:
    if use_whisper:
        whisper_words = _try_whisper_words(wav_path)
        if whisper_words:
            return whisper_words
    samples, rate = read_wav(wav_path)
    regions = detect_speech_regions(samples, rate)
    return forced_align_words(text, samples, rate, regions)


# ---------------------------------------------------------------------------
# Voice preparation (Path A TTS / Path B uploaded voice)
# ---------------------------------------------------------------------------


def _convert_to_wav(src: str | Path, dst: str | Path) -> None:
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise AudioAlignerError(
            f"ffmpeg required to convert {Path(src).suffix or 'audio'} to WAV")
    cmd = [
        ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-i", str(src),
        "-ar", "48000", "-ac", "1", "-c:a", "pcm_s16le", str(dst),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.returncode != 0 or not Path(dst).is_file():
        raise AudioAlignerError(f"ffmpeg decode failed: {res.stderr.strip()[:200]}")


def _synth_edge_tts(text: str, voice: str, rate: str, raw_path: str) -> None:
    try:
        import edge_tts  # type: ignore
    except Exception as exc:
        raise AudioAlignerError("edge-tts is not installed (pip install edge-tts)") from exc

    async def _run() -> None:
        communicate = edge_tts.Communicate(text, voice, rate=rate)
        with open(raw_path, "wb") as fh:
            async for chunk in communicate.stream():
                if chunk.get("type") == "audio":
                    fh.write(chunk.get("data") or b"")

    try:
        asyncio.run(_run())
    except Exception as exc:  # noqa: BLE001
        raise AudioAlignerError(f"edge-tts synthesis failed: {exc}") from exc
    if not os.path.isfile(raw_path) or os.path.getsize(raw_path) == 0:
        raise AudioAlignerError("edge-tts produced empty audio")


def prepare_voice(
    out_dir: str | Path,
    text: str,
    voice: str = DEFAULT_VOICE,
    rate: str = DEFAULT_RATE,
    voice_file: Optional[str | Path] = None,
    max_pause_sec: float = DEFAULT_MAX_PAUSE_MS / 1000.0,
    use_whisper: bool = True,
) -> Dict[str, Any]:
    """Produce out_dir/voice.wav + words.json + align_report.json."""
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    report: Dict[str, Any] = {"rate": rate, "max_pause_sec": max_pause_sec}
    tmp_dir = Path(tempfile.mkdtemp(prefix="v3_align_"))
    try:
        if voice_file:
            src = Path(voice_file)
            if not src.is_file():
                raise AudioAlignerError(f"voice file not found: {src}")
            mode = "custom_voice"
            if src.suffix.lower() == ".wav":
                raw_wav = tmp_dir / "raw.wav"
                shutil.copyfile(src, raw_wav)
            else:
                raw_wav = tmp_dir / "raw.wav"
                _convert_to_wav(src, raw_wav)
        else:
            mode = "tts"
            raw_mp3 = tmp_dir / "raw.mp3"
            _synth_edge_tts(text, voice, rate, str(raw_mp3))
            raw_wav = tmp_dir / "raw.wav"
            _convert_to_wav(str(raw_mp3), str(raw_wav))

        samples, sr = read_wav(raw_wav)
        if not samples:
            raise AudioAlignerError("decoded voice has no samples")
        trimmed, trim_info = trim_pauses(samples, sr, max_pause_sec=max_pause_sec)
        voice_wav = out / "voice.wav"
        write_wav(voice_wav, trimmed, sr)
        duration_sec = len(trimmed) / float(sr)
        regions = detect_speech_regions(trimmed, sr)

        words: List[Dict[str, Any]] = []
        aligner = "energy_forced"
        if use_whisper and not text.strip():
            words = _try_whisper_words(voice_wav) or []
            if words:
                aligner = "whisper"
        if text.strip():
            if use_whisper:
                whisper_words = _try_whisper_words(voice_wav)
                if whisper_words:
                    words = whisper_words
                    aligner = "whisper"
            if not words:
                words = forced_align_words(text, trimmed, sr, regions)
        if not words:
            raise AudioAlignerError("could not align any words (provide --text)")

        words_path = out / "words.json"
        words_path.write_text(
            json.dumps(words, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        report.update({
            "mode": mode,
            "voice": voice,
            "sample_rate": sr,
            "duration_sec": round(duration_sec, 4),
            "duration_ms": int(round(duration_sec * 1000)),
            "words": len(words),
            "aligner": aligner,
            "trim": trim_info,
            "voice_wav": str(voice_wav),
            "words_json": str(words_path),
        })
        (out / "align_report.json").write_text(
            json.dumps(report, indent=2) + "\n", encoding="utf-8")
        return report
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


# ---------------------------------------------------------------------------
# Word-exact scene snapping
# ---------------------------------------------------------------------------


def _word_seconds(w: Dict[str, Any]) -> Tuple[float, float]:
    if "startMs" in w:
        start = float(w["startMs"]) / 1000.0
    else:
        start = float(w.get("start", 0.0))
    if "endMs" in w:
        end = float(w["endMs"]) / 1000.0
    else:
        end = float(w.get("end", start + 0.05))
    if start > 10_000 or end > 10_000:  # tolerate ms in start/end keys
        start /= 1000.0
        end /= 1000.0
    return start, max(start + 0.001, end)


def _norm_word(text: str) -> str:
    return re.sub(r"[^a-z0-9']+", "", str(text).lower())


def snap_scenes_to_words(
    scenes_json: Any,
    words_json: Any,
    audio_duration_sec: float,
) -> Any:
    """Snap scene boundaries, bounce keyframes and sfx cues to word times."""
    is_list = isinstance(scenes_json, list)
    doc = copy.deepcopy(scenes_json)
    if isinstance(doc, dict):
        scenes = doc.get("scenes")
    else:
        scenes = doc
    if not isinstance(scenes, list) or not scenes:
        raise AudioAlignerError("scenes_json must contain scenes")
    words_raw = words_json.get("words") if isinstance(words_json, dict) else words_json
    if not isinstance(words_raw, list):
        raise AudioAlignerError("words_json must be a list of word objects")
    words: List[Dict[str, Any]] = []
    for item in words_raw:
        if isinstance(item, dict) and str(item.get("word", "")).strip():
            st, en = _word_seconds(item)
            words.append({"word": str(item["word"]), "start": st, "end": en})
    if not words:
        raise AudioAlignerError("words_json is empty")

    audio_dur = float(audio_duration_sec or 0.0)
    if audio_dur <= 0:
        audio_dur = words[-1]["end"]

    old_durations: List[float] = []
    for sc in scenes:
        try:
            d = float(sc.get("duration", 0.0))
        except (TypeError, ValueError):
            d = 0.0
        old_durations.append(max(0.05, d))
    total_old = sum(old_durations) or 1.0

    # Match each scene's spoken text to sequential word tokens.
    normalized = [_norm_word(w["word"]) for w in words]
    matches: List[List[int]] = []
    cursor = 0
    fully_matched = True
    for sc in scenes:
        text = sc.get("spoken_text")
        if text is None and isinstance(sc.get("beat"), dict):
            text = sc["beat"].get("spoken_text")
        tokens = [_norm_word(t) for t in str(text or "").split()]
        tokens = [t for t in tokens if t]
        if not tokens:
            fully_matched = False
            matches.append([])
            continue
        found: List[int] = []
        for tok in tokens:
            while cursor < len(normalized) and normalized[cursor] != tok:
                cursor += 1
            if cursor < len(normalized):
                found.append(cursor)
                cursor += 1
        if not found:
            fully_matched = False
        matches.append(found)

    if not fully_matched or any(not m for m in matches):
        # Proportional fallback across the word list.
        matches = []
        n_words = len(words)
        old_acc = 0.0
        for d in old_durations:
            start_idx = int(round(n_words * old_acc / total_old))
            old_acc += d
            end_idx = int(round(n_words * old_acc / total_old))
            end_idx = min(n_words, max(start_idx + 1, end_idx))
            start_idx = min(start_idx, n_words - 1)
            matches.append(list(range(start_idx, end_idx)))

    # Compute snapped boundaries from first/last matched word of each scene.
    boundaries: List[Tuple[float, float]] = []
    prev_boundary = 0.0
    for idx, scene in enumerate(scenes):
        m = matches[idx]
        if m:
            start = 0.0 if idx == 0 else words[m[0]]["start"]
            end = words[m[-1]]["end"]
        else:
            start = 0.0 if idx == 0 else prev_boundary
            end = prev_boundary + old_durations[idx] / total_old * audio_dur
        if idx == 0:
            start = 0.0
        if idx == len(scenes) - 1:
            end = audio_dur
        start = max(prev_boundary, min(start, audio_dur - 0.05))
        end = min(audio_dur, max(end, start + 0.05))
        boundaries.append((round(start, 3), round(end, 3)))
        prev_boundary = end

    # Recompute last boundary exactly to audio duration.
    boundaries[-1] = (boundaries[-1][0], round(audio_dur, 3))

    for idx, scene in enumerate(scenes):
        start, end = boundaries[idx]
        old_dur = old_durations[idx]
        new_dur = round(max(0.05, end - start), 3)
        scene["duration"] = new_dur
        scene["time_start"] = round(start, 3)
        scene["time_end"] = round(end, 3)
        m = [wi for wi in matches[idx] if 0 <= wi < len(words)]
        scene_words = words[m[0]:m[-1] + 1] if m else []
        # Snap expression bounce keyframes to exact word start timestamps.
        for ch in scene.get("characters", []) or []:
            if not isinstance(ch, dict):
                continue
            seq = ch.get("expressions")
            if not isinstance(seq, list):
                continue
            for k_idx, key in enumerate(seq):
                if not isinstance(key, dict):
                    continue
                if k_idx == 0 and float(key.get("at", 0.0) or 0.0) <= 0.0:
                    key["at"] = 0.0
                    continue
                try:
                    at_old = float(key.get("at", 0.0))
                except (TypeError, ValueError):
                    at_old = 0.0
                if scene_words:
                    frac = max(0.0, min(1.0, at_old / old_dur if old_dur > 0 else 0.0))
                    wi = min(len(scene_words) - 1,
                             max(0, int(round(frac * max(0, len(scene_words) - 1)))))
                    snapped = scene_words[wi]["start"] - start
                else:
                    snapped = min(new_dur - 0.02, at_old / old_dur * new_dur if old_dur > 0 else 0.0)
                snapped = max(0.0, min(new_dur - 0.02, snapped))
                key["at"] = round(snapped, 3)
                key["snapped_to_word"] = scene_words[wi]["word"] if scene_words else ""
        # Snap sfx cue timestamp to the nearest following/contained word start.
        if "sfx_cue" in scene and str(scene.get("sfx_cue") or "none") != "none":
            try:
                cue_old = float(scene.get("sfx_cue_at", 0.0))
            except (TypeError, ValueError):
                cue_old = 0.0
            if scene_words:
                frac = max(0.0, min(1.0, cue_old / old_dur if old_dur > 0 else 0.0))
                wi = min(len(scene_words) - 1,
                         max(0, int(round(frac * max(0, len(scene_words) - 1)))))
                cue_new = scene_words[wi]["start"] - start
                scene["sfx_cue_word"] = scene_words[wi]["word"]
            else:
                cue_new = min(new_dur - 0.02, cue_old / old_dur * new_dur if old_dur > 0 else 0.0)
            scene["sfx_cue_at"] = round(max(0.0, min(new_dur - 0.02, cue_new)), 3)

    if isinstance(doc, dict):
        doc["audio_duration_sec"] = round(audio_dur, 3)
        doc["snapped_to_words"] = True
        return doc
    return scenes


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def main(argv: Optional[list] = None) -> int:
    parser = argparse.ArgumentParser(description="V3 tight voice aligner")
    parser.add_argument("--text", default="")
    parser.add_argument("--script", default="")
    parser.add_argument("--voice-file", default=None)
    parser.add_argument("--out-dir", default="out/audio")
    parser.add_argument("--voice", default=DEFAULT_VOICE)
    parser.add_argument("--rate", default=DEFAULT_RATE)
    parser.add_argument("--max-pause-ms", type=int, default=DEFAULT_MAX_PAUSE_MS)
    parser.add_argument("--no-whisper", action="store_true")
    parser.add_argument("--scenes", default=None,
                        help="Optional scenes.json to snap to word timestamps")
    parser.add_argument("--scenes-out", default=None)
    args = parser.parse_args(argv)
    try:
        text = args.text
        if not text and args.script:
            text = Path(args.script).read_text(encoding="utf-8")
        text = " ".join(text.split())
        report = prepare_voice(
            args.out_dir, text, voice=args.voice, rate=args.rate,
            voice_file=args.voice_file,
            max_pause_sec=max(0, args.max_pause_ms) / 1000.0,
            use_whisper=not args.no_whisper,
        )
        snapped_out = ""
        if args.scenes:
            scenes_path = Path(args.scenes)
            doc = json.loads(scenes_path.read_text(encoding="utf-8"))
            words = json.loads((Path(args.out_dir) / "words.json").read_text(encoding="utf-8"))
            out_doc = snap_scenes_to_words(doc, words, report["duration_sec"])
            out_path = Path(args.scenes_out) if args.scenes_out else scenes_path.with_name(
                scenes_path.stem + "_snapped.json")
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_text(json.dumps(out_doc, indent=2) + "\n", encoding="utf-8")
            snapped_out = str(out_path)
        print(
            "AUDIO_ALIGNER_OK mode=%s duration_ms=%d words=%d trimmed_ms=%d "
            "voice=%s words_out=%s%s" % (
                report["mode"], report["duration_ms"], report["words"],
                int(round(report["trim"]["trimmed_sec"] * 1000)),
                report["voice_wav"], report["words_json"],
                (" snapped_scenes=%s" % snapped_out) if snapped_out else ""))
        return 0
    except Exception as exc:  # noqa: BLE001 - CLI boundary
        print(f"AUDIO_ALIGNER_FAIL: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
