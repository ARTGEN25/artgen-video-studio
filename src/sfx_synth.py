#!/usr/bin/env python3
"""sfx_synth.py -- Phase V3 code-synthesized subtle SFX + ducked ambient bed.

Pure Python stdlib waveforms (math/wave/struct/random) with an optional ffmpeg
mixer/encoder:

  soft_whoosh   filtered noise sweep (transition)
  subtle_pop    short pitch-drop blip (expression/pop-in)
  tick_pulse    tiny high tick (beat/emphasis)
  reveal_chime  two-tone bell (twist/reveal)
  ambient_bed   warm low pad, ducked <= -22 dB below the foreground voice

Mixes foreground narration (priority, normalised near -14 LUFS / RMS target),
synced sfx_cue triggers at exact scene timestamps, and the ducked ambient bed
into final_audio.wav (and final_audio.m4a when ffmpeg is available).
"""

from __future__ import annotations

import argparse
import array
import json
import math
import os
import random
import shutil
import subprocess
import sys
import tempfile
import wave
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from audio_aligner import (  # noqa: E402
    AudioAlignerError,
    read_wav,
    write_wav,
)

SFX_CUES: Tuple[str, ...] = (
    "soft_whoosh",
    "subtle_pop",
    "tick_pulse",
    "reveal_chime",
)
DEFAULT_SR = 48000
VOICE_RMS_TARGET = 0.15          # approx -16.5 dBFS, near -14 LUFS speech
BED_MAX_DB_BELOW_VOICE = -23.0   # guaranteed <= -22 dB attenuation


class SfxSynthError(RuntimeError):
    """Raised when sfx synthesis or mixing fails."""


def _rms(samples: Sequence[float]) -> float:
    if not samples:
        return 0.0
    return math.sqrt(sum(v * v for v in samples) / len(samples))


def _db(value: float) -> float:
    return 20.0 * math.log10(max(1e-12, value))


def _scale_to_rms(samples: List[float], target_rms: float) -> List[float]:
    cur = _rms(samples)
    if cur <= 1e-9:
        return samples
    g = target_rms / cur
    return [v * g for v in samples]


def _clip_soft(samples: List[float], ceiling: float = 0.98) -> List[float]:
    peak = max((abs(v) for v in samples), default=0.0)
    if peak <= ceiling or peak <= 0:
        return samples
    g = ceiling / peak
    return [v * g for v in samples]


def synth_cue(name: str, duration_sec: Optional[float] = None,
              sr: int = DEFAULT_SR) -> List[float]:
    """Synthesize one subtle procedural cue as mono float samples."""
    if name not in SFX_CUES:
        raise SfxSynthError(f"unknown sfx cue '{name}' (known: {', '.join(SFX_CUES)})")
    rng = random.Random(0xC0FFEE + sum(ord(c) for c in name))
    if name == "soft_whoosh":
        dur = duration_sec or 0.42
        n = int(sr * dur)
        out = [0.0] * n
        state = 0.0
        phase = 0.0
        for i in range(n):
            t = i / float(sr)
            frac = t / dur
            env = math.sin(math.pi * min(1.0, max(0.0, frac))) ** 2
            noise = rng.uniform(-1.0, 1.0)
            state = state * 0.82 + noise * 0.18
            freq = 220.0 + 520.0 * frac
            phase += 2.0 * math.pi * freq / sr
            out[i] = env * (0.55 * state + 0.20 * math.sin(phase))
        return _scale_to_peak(out, 0.55)
    if name == "subtle_pop":
        dur = duration_sec or 0.12
        n = int(sr * dur)
        out = [0.0] * n
        phase = 0.0
        for i in range(n):
            t = i / float(sr)
            frac = t / dur
            freq = 760.0 * (1.0 - frac) + 260.0 * frac
            phase += 2.0 * math.pi * freq / sr
            env = math.exp(-9.0 * frac) * min(1.0, frac * 40.0)
            out[i] = 0.85 * env * math.sin(phase)
        return _scale_to_peak(out, 0.5)
    if name == "tick_pulse":
        dur = duration_sec or 0.055
        n = int(sr * dur)
        out = [0.0] * n
        for i in range(n):
            t = i / float(sr)
            frac = t / dur
            env = math.exp(-18.0 * frac)
            out[i] = env * (0.6 * math.sin(2 * math.pi * 1700.0 * t)
                            + 0.25 * math.sin(2 * math.pi * 3100.0 * t))
        return _scale_to_peak(out, 0.35)
    if name == "reveal_chime":
        dur = duration_sec or 0.62
        n = int(sr * dur)
        out = [0.0] * n
        for i in range(n):
            t = i / float(sr)
            frac = t / dur
            attack = min(1.0, frac * 22.0)
            env = attack * math.exp(-4.2 * frac)
            out[i] = env * (
                0.55 * math.sin(2 * math.pi * 880.0 * t)
                + 0.32 * math.sin(2 * math.pi * 1318.5 * t)
                + 0.14 * math.sin(2 * math.pi * 1760.0 * t)
            )
        return _scale_to_peak(out, 0.45)
    raise SfxSynthError("unreachable")


def _scale_to_peak(samples: List[float], peak_target: float) -> List[float]:
    peak = max((abs(v) for v in samples), default=0.0)
    if peak <= 1e-9:
        return samples
    g = peak_target / peak
    return [v * g for v in samples]


def synth_ambient_bed(duration_sec: float, sr: int = DEFAULT_SR) -> List[float]:
    """Warm low-level pad with slow amplitude motion (before ducking)."""
    dur = max(0.05, float(duration_sec))
    n = int(round(sr * dur))
    out = [0.0] * n
    freqs = (110.0, 164.81, 220.0, 329.63)
    amps = (0.42, 0.28, 0.18, 0.08)
    for i in range(n):
        t = i / float(sr)
        lfo = 0.78 + 0.22 * math.sin(2.0 * math.pi * 0.11 * t)
        lfo2 = 0.84 + 0.16 * math.sin(2.0 * math.pi * 0.07 * t + 1.3)
        s = 0.0
        for f, a in zip(freqs, amps):
            s += a * math.sin(2.0 * math.pi * f * t * lfo2)
        out[i] = s * lfo
    return out


def write_cue_wavs(out_dir: str | Path, sr: int = DEFAULT_SR) -> List[str]:
    folder = Path(out_dir) / "sfx"
    folder.mkdir(parents=True, exist_ok=True)
    files: List[str] = []
    for cue in SFX_CUES:
        wav = folder / f"{cue}.wav"
        write_wav(wav, synth_cue(cue, sr=sr), sr)
        files.append(str(wav))
    return files


def _load_voice_wav(voice_path: str | Path, tmp: Path) -> Tuple[List[float], int]:
    src = Path(voice_path)
    if not src.is_file():
        raise SfxSynthError(f"voice audio not found: {src}")
    if src.suffix.lower() == ".wav":
        return read_wav(src)
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise SfxSynthError("ffmpeg required to decode non-WAV voice audio")
    wav = tmp / "voice_decoded.wav"
    res = subprocess.run([
        ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-i", str(src),
        "-ar", str(DEFAULT_SR), "-ac", "1", "-c:a", "pcm_s16le", str(wav),
    ], capture_output=True, text=True)
    if res.returncode != 0 or not wav.is_file():
        raise SfxSynthError(f"ffmpeg decode failed: {res.stderr.strip()[:200]}")
    return read_wav(wav)


def events_from_scenes(scenes_doc: Any) -> List[Dict[str, Any]]:
    """Extract synced sfx events from scene sfx_cue / sfx_cue_at fields."""
    scenes = scenes_doc.get("scenes") if isinstance(scenes_doc, dict) else scenes_doc
    if not isinstance(scenes, list):
        return []
    events: List[Dict[str, Any]] = []
    cursor = 0.0
    for sc in scenes:
        if not isinstance(sc, dict):
            continue
        try:
            dur = float(sc.get("duration", 0.0))
        except (TypeError, ValueError):
            dur = 0.0
        cue = str(sc.get("sfx_cue") or "none").strip()
        if cue in SFX_CUES:
            try:
                at = float(sc.get("sfx_cue_at", 0.0) or 0.0)
            except (TypeError, ValueError):
                at = 0.0
            at = max(0.0, min(max(0.0, dur - 0.01), at))
            events.append({"cue": cue, "at": round(cursor + at, 3)})
        cursor += max(0.0, dur)
    return events


def parse_cue_spec(spec: str) -> List[Dict[str, Any]]:
    events: List[Dict[str, Any]] = []
    for item in str(spec or "").split(","):
        item = item.strip()
        if not item:
            continue
        if "@" in item:
            cue, at_s = item.split("@", 1)
            try:
                at = float(at_s)
            except ValueError as exc:
                raise SfxSynthError(f"invalid cue timestamp in {item!r}") from exc
        else:
            cue, at = item, 0.0
        cue = cue.strip()
        if cue not in SFX_CUES:
            raise SfxSynthError(f"unknown sfx cue '{cue}' in --cues")
        events.append({"cue": cue, "at": max(0.0, at)})
    return events


def mix_final_audio(
    voice_path: str | Path,
    out_dir: str | Path,
    events: Optional[Sequence[Dict[str, Any]]] = None,
    ambient: bool = True,
    duration_sec: Optional[float] = None,
    sr: int = DEFAULT_SR,
    encode_m4a: bool = True,
) -> Dict[str, Any]:
    """Mix normalised voice + subtle SFX + ducked bed into final_audio.wav."""
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix="v3_sfx_"))
    try:
        voice_raw, voice_sr = _load_voice_wav(voice_path, tmp)
        sr = voice_sr or sr
        # Normalise foreground voice toward target RMS with peak headroom.
        peak = max((abs(v) for v in voice_raw), default=0.0)
        if peak <= 1e-9:
            raise SfxSynthError("voice audio is silent")
        voice = list(voice_raw)
        cur_rms = _rms(voice)
        target = min(VOICE_RMS_TARGET, 0.85 / max(peak, 1e-9) * cur_rms)
        voice = [v * (target / cur_rms) for v in voice] if cur_rms > 1e-9 else voice
        voice = _clip_soft(voice, 0.95)
        voice_rms = _rms(voice)

        voice_sec = len(voice) / float(sr)
        total_sec = max(voice_sec, float(duration_sec or voice_sec))
        total_n = max(1, int(round(total_sec * sr)))
        if len(voice) < total_n:
            voice.extend([0.0] * (total_n - len(voice)))

        # Ambient bed: baseline attenuation <= -23 dB relative to voice RMS,
        # then extra ducking while speech is active.
        bed_mix = [0.0] * total_n
        bed_rms = 0.0
        bed_db = None
        if ambient and total_n > 0:
            bed = synth_ambient_bed(total_sec, sr)
            bed = bed[:total_n] + [0.0] * max(0, total_n - len(bed))
            raw_bed_rms = _rms(bed)
            if raw_bed_rms > 1e-9:
                target_bed_rms = voice_rms * (10.0 ** (BED_MAX_DB_BELOW_VOICE / 20.0))
                gain = target_bed_rms / raw_bed_rms
                # Duck an additional ~4 dB under active speech envelope.
                env_win = max(1, int(sr * 0.03))
                step = max(1, env_win // 2)
                env = [0.0] * total_n
                block_env = []
                for start in range(0, total_n, step):
                    seg = voice[start:start + env_win]
                    block_env.append(_rms(seg) if seg else 0.0)
                for bi in range(len(block_env)):
                    val = block_env[bi]
                    e0 = bi * step
                    e1 = min(total_n, e0 + step)
                    env[e0:e1] = [val] * (e1 - e0)
                threshold = voice_rms * 0.35
                for i in range(total_n):
                    duck = 0.62 if env[i] >= threshold else 1.0
                    bed_mix[i] = bed[i] * gain * duck
                bed_rms = _rms(bed_mix)
                bed_db = _db(bed_rms / max(1e-12, voice_rms))
                if bed_db > -22.0:
                    # Hard guarantee: never exceed -22 dB relative to voice.
                    fix = (10.0 ** (-22.5 / 20.0)) * voice_rms / max(1e-12, bed_rms)
                    bed_mix = [v * fix for v in bed_mix]
                    bed_rms = _rms(bed_mix)
                    bed_db = _db(bed_rms / max(1e-12, voice_rms))

        # SFX cues at exact timestamps, subtle relative to voice.
        sfx_buf = [0.0] * total_n
        live_events = []
        for ev in events or []:
            cue = str(ev.get("cue") or "").strip()
            if cue not in SFX_CUES:
                continue
            try:
                at = float(ev.get("at", ev.get("time_sec", 0.0)) or 0.0)
            except (TypeError, ValueError):
                at = 0.0
            cue_samples = synth_cue(cue, sr=sr)
            start = max(0, int(round(at * sr)))
            peak_cue = max((abs(v) for v in cue_samples), default=0.0)
            # Subtle cue peak ~ -12 dB below normalised voice peak.
            cue_gain = (0.22 * max(voice_rms * 4.0, 0.2)) / max(peak_cue, 1e-9)
            for j, val in enumerate(cue_samples):
                idx = start + j
                if idx >= total_n:
                    break
                sfx_buf[idx] += val * cue_gain
            live_events.append({"cue": cue, "at": round(at, 3)})

        sfx_rms = _rms(sfx_buf)
        mixed = [voice[i] + bed_mix[i] + sfx_buf[i] for i in range(total_n)]
        mixed = _clip_soft(mixed, 0.98)
        final_wav = out / "final_audio.wav"
        write_wav(final_wav, mixed, sr)

        # Keep stems so ducking can be verified/inspected.
        stems = out / "stems"
        stems.mkdir(parents=True, exist_ok=True)
        write_wav(stems / "voice.wav", voice, sr)
        if ambient:
            write_wav(stems / "ambient_bed.wav", bed_mix, sr)
        write_wav(stems / "sfx.wav", sfx_buf, sr)

        m4a_path = None
        if encode_m4a and shutil.which("ffmpeg"):
            m4a = out / "final_audio.m4a"
            res = subprocess.run([
                "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
                "-i", str(final_wav), "-c:a", "aac", "-b:a", "160k", str(m4a),
            ], capture_output=True, text=True)
            if res.returncode == 0 and m4a.is_file():
                m4a_path = str(m4a)

        report = {
            "final_audio": str(final_wav),
            "final_audio_m4a": m4a_path,
            "sample_rate": sr,
            "duration_sec": round(total_sec, 4),
            "duration_ms": int(round(total_sec * 1000)),
            "voice_rms": round(voice_rms, 6),
            "voice_rms_db": round(_db(voice_rms), 2),
            "ambient_bed_rms": round(bed_rms, 8),
            "ambient_bed_db_below_voice": round(bed_db, 2) if bed_db is not None else None,
            "sfx_rms": round(sfx_rms, 6),
            "sfx_events": live_events,
            "ducked": bool(bed_db is not None and bed_db <= -22.0),
        }
        (out / "mix_report.json").write_text(
            json.dumps(report, indent=2) + "\n", encoding="utf-8")
        return report
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def synth_bed(duration_ms: int, cuts_ms: Optional[List[int]] = None,
              ambient: bool = True, out_dir: Optional[str | Path] = None) -> Dict[str, Any]:
    """Compatibility helper: write cues + bed for a duration/cut list."""
    out = Path(out_dir) if out_dir else Path(tempfile.mkdtemp(prefix="v3_bed_"))
    out.mkdir(parents=True, exist_ok=True)
    cue_files = write_cue_wavs(out)
    dur = max(0.05, float(duration_ms) / 1000.0)
    bed = synth_ambient_bed(dur)
    bed_path = out / "ambient_bed.wav"
    write_wav(bed_path, bed, DEFAULT_SR)
    events = [{"cue": "soft_whoosh", "at": round(float(ms) / 1000.0, 3)}
              for ms in (cuts_ms or []) if float(ms) > 0]
    return {
        "cues": cue_files,
        "ambient_bed": str(bed_path) if ambient else None,
        "events": events,
        "duration_ms": int(round(dur * 1000)),
    }


def main(argv: Optional[list] = None) -> int:
    parser = argparse.ArgumentParser(description="V3 procedural SFX + ducked bed")
    parser.add_argument("--voice", default=None, help="voice WAV/MP3")
    parser.add_argument("--out-dir", default="out/audio")
    parser.add_argument("--out", default=None, help="final audio WAV path")
    parser.add_argument("--scenes", default=None, help="scenes.json with sfx_cue fields")
    parser.add_argument("--cues", default="", help="comma list cue@seconds")
    parser.add_argument("--cuts-ms", default="", help="comma cut timestamps for whooshes")
    parser.add_argument("--duration-ms", type=int, default=0)
    parser.add_argument("--no-ambient", action="store_true")
    parser.add_argument("--write-cues", action="store_true")
    parser.add_argument("--no-m4a", action="store_true")
    args = parser.parse_args(argv)
    try:
        if not args.voice:
            if args.write_cues:
                files = write_cue_wavs(args.out_dir)
                print("SFX_SYNTH_OK mode=cues files=%d out_dir=%s" % (len(files), args.out_dir))
                return 0
            raise SfxSynthError("--voice is required")
        events: List[Dict[str, Any]] = []
        if args.scenes:
            doc = json.loads(Path(args.scenes).read_text(encoding="utf-8"))
            events.extend(events_from_scenes(doc))
        if args.cues:
            events.extend(parse_cue_spec(args.cues))
        for item in args.cuts_ms.split(","):
            item = item.strip()
            if item:
                events.append({"cue": "soft_whoosh", "at": float(item) / 1000.0})
        events.sort(key=lambda e: float(e.get("at", 0.0)))
        dur = args.duration_ms / 1000.0 if args.duration_ms > 0 else None
        report = mix_final_audio(
            args.voice, args.out_dir, events=events,
            ambient=not args.no_ambient, duration_sec=dur,
            encode_m4a=not args.no_m4a)
        if args.out:
            dest = Path(args.out)
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(report["final_audio"], dest)
            report["final_audio"] = str(dest)
        print(
            "SFX_SYNTH_OK duration_ms=%d cues=%d voice_rms_db=%.2f "
            "bed_db_below_voice=%s ducked=%s final_audio=%s%s" % (
                report["duration_ms"], len(report["sfx_events"]),
                report["voice_rms_db"],
                ("%.2f" % report["ambient_bed_db_below_voice"])
                if report["ambient_bed_db_below_voice"] is not None else "none",
                report["ducked"], report["final_audio"],
                (" m4a=%s" % report["final_audio_m4a"]) if report["final_audio_m4a"] else ""))
        return 0
    except Exception as exc:  # noqa: BLE001 - CLI boundary
        print(f"SFX_SYNTH_FAIL: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
