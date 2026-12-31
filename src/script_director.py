#!/usr/bin/env python3
"""script_director.py -- Phase V3 Viral Script Director.

Turns a topic + style pack + library manifest into a complete Shorts script
pack with zero LLM tokens by default:

    historia.md   <= max-words (default 90) viral narration:
                  absurd/surprising hook with place + year (0-2.5s),
                  escalating "But ..." problem, surprise twist payoff.
    cenas.md      human-editable markdown micro-beat table (1.2s-3.0s):
                  beat_id | time_start | time_end | spoken_text | character |
                  brow | mouth | gaze | prop | camera_curve | sfx_cue
    scenes.json   strict scene document for bin/scene_render, validated
                  against library/<style>/manifest.json.

Operator edits to cenas.md round-trip directly into scenes.json with
``--parse-cenas`` and zero LLM calls.  The optional AI hook calls the
``opencode`` CLI only (``opencode run --auto --model ...``) when available on
PATH and not disabled for unit tests; deterministic template generation is
always the safe fallback.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

SCHEMA_VERSION = 3
DEFAULT_STYLE_ID = "toon-explainer"
DEFAULT_MAX_WORDS = 90
SKILL_PROMPT_CHAR_BUDGET = 4200
LLM_PROMPT_CHAR_BUDGET = 7000
OPENCODE_MODEL_DEFAULT = "opencode/deepseek-v4.1-flash-free"
OPENCODE_TIMEOUT_DEFAULT = 180
OPENCODE_TIMEOUT_MIN = 5
OPENCODE_TIMEOUT_MAX = 180
OPENCODE_DISABLE_ENV_KEYS = (
    "ARTGEN_DISABLE_OPENCODE",
    "ARTGEN_OPENCODE_DISABLED",
    "ARTGEN_OPENCODE_DISABLE",
    "ARTGEN_TEST_DISABLE_OPENCODE",
    "ARTGEN_DISABLE_LLM",
    "OPENCODE_DISABLED",
    "OPENCODE_DISABLE",
)

CENAS_COLUMNS: Tuple[str, ...] = (
    "beat_id",
    "time_start",
    "time_end",
    "spoken_text",
    "character",
    "brow",
    "mouth",
    "gaze",
    "prop",
    "camera_curve",
    "sfx_cue",
)

CAMERA_CURVES: Dict[str, Dict[str, float]] = {
    "slow_push": {"zoom": 1.06, "pan_x": 0.0, "pan_y": 0.0},
    "pan_left": {"zoom": 1.03, "pan_x": -0.025, "pan_y": 0.0},
    "pan_right": {"zoom": 1.03, "pan_x": 0.025, "pan_y": 0.0},
    "zoom_in": {"zoom": 1.10, "pan_x": 0.0, "pan_y": 0.0},
    "zoom_out": {"zoom": 1.00, "pan_x": 0.0, "pan_y": 0.0},
    "drift_up": {"zoom": 1.04, "pan_x": 0.0, "pan_y": -0.02},
    "hold": {"zoom": 1.00, "pan_x": 0.0, "pan_y": 0.0},
}
SFX_CUES: Tuple[str, ...] = (
    "none",
    "soft_whoosh",
    "subtle_pop",
    "tick_pulse",
    "reveal_chime",
)

# Kept for tests/inspection: number of external LLM invocations this process.
LLM_CALLS = 0

_PLACES = (
    "Lagos", "Tokyo", "Nairobi", "Manila", "Lisbon",
    "Mumbai", "Seoul", "Cairo", "Oslo", "Bogota",
)
_YEARS = (2024, 2025, 2026)
_ROLES = ("baker", "librarian", "mechanic", "night guard", "street vendor")
_STOP = {
    "the", "a", "an", "of", "to", "in", "on", "for", "and", "or", "how",
    "why", "what", "is", "are", "with", "from", "that", "this", "your",
    "their", "his", "her", "its", "about", "into",
}


# ---------------------------------------------------------------------------
# Library manifest + validation
# ---------------------------------------------------------------------------


class ScriptDirectorError(ValueError):
    """Raised when script/beat/scene validation fails."""


def default_library_dir(style_id: str = DEFAULT_STYLE_ID) -> Path:
    return ROOT / "library" / style_id


def load_library_manifest(
    library: Optional[str | Path] = None,
    style_id: str = DEFAULT_STYLE_ID,
) -> Dict[str, Any]:
    path = Path(library) if library else default_library_dir(style_id)
    if path.is_dir():
        path = path / "manifest.json"
    if not path.is_file():
        raise ScriptDirectorError(f"library manifest not found: {path}")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ScriptDirectorError(f"invalid library manifest {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise ScriptDirectorError("library manifest must be a JSON object")
    return data


def library_vocab(manifest: Dict[str, Any]) -> Dict[str, List[str]]:
    chars = [str(c.get("id")) for c in manifest.get("characters", [])
             if isinstance(c, dict) and c.get("id")]
    props = [str(p.get("id")) for p in manifest.get("props", [])
             if isinstance(p, dict) and p.get("id")]
    combos = manifest.get("combos") or {}
    brows = [str(x) for x in (combos.get("brow_controls") or [])]
    mouths = [str(x) for x in (combos.get("mouth_controls") or [])]
    gazes = [str(x) for x in (combos.get("gaze_controls") or [])]
    # Fall back to manifest-declared assets if combos are absent.
    if not chars:
        chars = ["inventor"]
    if not props:
        props = ["coin"]
    if not brows:
        brows = ["neutral", "happy", "angry", "raised", "sad", "suspicious", "worried"]
    if not mouths:
        mouths = ["neutral", "smile", "open_shock", "frown", "smirk",
                  "villain_grin", "talk_a", "talk_o"]
    if not gazes:
        gazes = ["center", "left", "right", "up"]
    return {
        "characters": sorted(set(chars)),
        "props": sorted(set(props)),
        "brows": brows,
        "mouths": mouths,
        "gazes": gazes,
    }


def _iter_validation_items(data: Any) -> Iterable[Dict[str, Any]]:
    if isinstance(data, list):
        yield from (item for item in data if isinstance(item, dict))
        return
    if not isinstance(data, dict):
        return
    if isinstance(data.get("beats"), list):
        yield from (b for b in data["beats"] if isinstance(b, dict))
    scenes = data.get("scenes")
    if isinstance(scenes, list):
        for scene in scenes:
            if not isinstance(scene, dict):
                continue
            for ch in scene.get("characters", []) or []:
                if not isinstance(ch, dict):
                    continue
                ch_flat = dict(ch)
                # Compare top-level scene metadata too.
                for key in ("sfx_cue", "camera_curve"):
                    if key in scene and key not in ch_flat:
                        ch_flat[key] = scene[key]
                yield ch_flat
                for seq in ch.get("expressions", []) or []:
                    if isinstance(seq, dict):
                        yield seq
            for prop in scene.get("props", []) or []:
                if isinstance(prop, dict):
                    yield prop
                elif isinstance(prop, str):
                    yield {"prop": prop}
            yield {k: scene[k] for k in ("sfx_cue", "camera_curve") if k in scene}


def validate_against_library(data: Any, manifest: Dict[str, Any],
                             allow_none_prop: bool = True) -> bool:
    """Verify every character/prop/brow/mouth/gaze exists in manifest."""
    if not isinstance(manifest, dict):
        raise ScriptDirectorError("manifest must be a dict")
    vocab = library_vocab(manifest)
    chars = set(vocab["characters"])
    props = set(vocab["props"])
    brows = set(vocab["brows"])
    mouths = set(vocab["mouths"])
    gazes = set(vocab["gazes"])

    for item in _iter_validation_items(data):
        for key in ("character", "library_character"):
            val = item.get(key)
            if val not in (None, "") and str(val) not in chars:
                raise ScriptDirectorError(
                    f"unknown character '{val}' (library has: {', '.join(sorted(chars))})")
        prop = item.get("prop", item.get("name"))
        if prop not in (None, ""):
            p = str(prop)
            if not (allow_none_prop and p.lower() == "none") and p not in props:
                raise ScriptDirectorError(
                    f"unknown prop '{p}' (library has: {', '.join(sorted(props))})")
        brow = item.get("brow")
        if brow not in (None, "") and str(brow) not in brows:
            raise ScriptDirectorError(f"unknown brow '{brow}'")
        mouth = item.get("mouth")
        if mouth not in (None, "") and str(mouth) not in mouths:
            raise ScriptDirectorError(f"unknown mouth '{mouth}'")
        gaze = item.get("gaze")
        if gaze not in (None, "") and str(gaze) not in gazes:
            raise ScriptDirectorError(f"unknown gaze '{gaze}'")
        curve = item.get("camera_curve")
        if curve not in (None, "") and str(curve) not in CAMERA_CURVES:
            raise ScriptDirectorError(f"unknown camera_curve '{curve}'")
        cue = item.get("sfx_cue")
        if cue not in (None, "") and str(cue) not in SFX_CUES:
            raise ScriptDirectorError(f"unknown sfx_cue '{cue}'")
    return True


# ---------------------------------------------------------------------------
# Deterministic viral script generation
# ---------------------------------------------------------------------------


def _topic_key(topic: str) -> str:
    return "".join(ch for ch in topic.lower() if ch.isalnum()) or "mystery"


def _short_topic(topic: str) -> str:
    tokens = re.findall(r"[A-Za-z0-9']+", topic)
    picked: List[str] = []
    for tok in tokens:
        if tok.lower() in _STOP:
            continue
        picked.append(tok)
        if len(picked) == 2:
            break
    return " ".join(picked) if picked else "it"


def _count_words(text: str) -> int:
    return len(re.findall(r"\S+", text))


def _split_sentences(text: str) -> List[str]:
    parts = re.split(r"(?<=[.!?])\s+", " ".join(text.split()))
    return [p.strip() for p in parts if p.strip()]


def _dedupe_sentences(sentences: List[str], max_words: int) -> List[str]:
    """Trim sentences to <= max_words while keeping hook and twist keywords."""
    total = sum(_count_words(s) for s in sentences)
    if total <= max_words:
        return sentences
    out = list(sentences)
    # Drop tokens from the middle problem sentence first.
    while total > max_words and len(out) > 2:
        idx = 1
        tokens = out[idx].split()
        if len(tokens) <= 4:
            out.pop(idx)
        else:
            out[idx] = " ".join(tokens[:-1]).rstrip(",;:") + "."
        total = sum(_count_words(s) for s in out)
    if total > max_words:
        joined = " ".join(out)
        tokens = joined.split()[:max_words]
        if tokens and not tokens[-1].endswith((".", "!", "?")):
            tokens[-1] = tokens[-1].rstrip(",;:") + "."
        out = [" ".join(tokens)]
    return out


def generate_script(topic: str, max_words: int = DEFAULT_MAX_WORDS,
                    place: Optional[str] = None,
                    year: Optional[int] = None) -> Dict[str, Any]:
    """Deterministic hook -> escalating problem -> surprise twist script."""
    clean_topic = " ".join(str(topic or "").split())
    if not clean_topic:
        raise ScriptDirectorError("topic is required")
    if max_words < 12:
        raise ScriptDirectorError("max_words must be at least 12")
    key = _topic_key(clean_topic)
    digest = sum((i + 1) * ord(ch) for i, ch in enumerate(key))
    chosen_place = place or _PLACES[digest % len(_PLACES)]
    chosen_year = int(year) if year else _YEARS[(digest // 7) % len(_YEARS)]
    role = _ROLES[(digest // 11) % len(_ROLES)]
    short = _short_topic(clean_topic)

    hook = f"In {chosen_year}, {chosen_place} outlawed {short} overnight."
    problem = (
        f"But {chosen_place} needed {short} to survive, and every shortcut "
        f"only made the crisis worse."
    )
    twist = (
        f"Then a quiet {role} revealed the twist: {short} worked best when "
        f"everyone shared it for free."
    )
    sentences = _dedupe_sentences([hook, problem, twist], max_words)
    narration = " ".join(sentences)
    if _count_words(narration) > max_words:
        raise ScriptDirectorError("generated script exceeds max_words")
    return {
        "hook": sentences[0] if sentences else hook,
        "problem": sentences[1] if len(sentences) > 1 else "",
        "twist": sentences[-1],
        "sentences": sentences,
        "narration": narration,
        "word_count": _count_words(narration),
        "max_words": int(max_words),
        "place": chosen_place,
        "year": chosen_year,
    }


def build_llm_prompt(topic: str, max_words: int, skill_md: str = "",
                     manifest: Optional[Dict[str, Any]] = None) -> str:
    """Build a compact token-cheap script prompt with the channel SKILL.md."""
    skill_excerpt = " ".join(str(skill_md or "").split())
    if len(skill_excerpt) > SKILL_PROMPT_CHAR_BUDGET:
        skill_excerpt = skill_excerpt[:SKILL_PROMPT_CHAR_BUDGET - 3].rstrip() + "..."
    vocab_bits = ""
    if isinstance(manifest, dict):
        vocab = library_vocab(manifest)
        vocab_bits = (
            "Allowed characters: %s; props: %s; brows: %s; mouths: %s; gazes: %s. "
            % (", ".join(vocab["characters"]), ", ".join(vocab["props"]),
               ", ".join(vocab["brows"]), ", ".join(vocab["mouths"]),
               ", ".join(vocab["gazes"])))
    prompt = (
        "You are a viral Shorts script director. Use this compact channel skill pack:\n"
        "--- SKILL.md ---\n%s\n--- end SKILL.md ---\n%s"
        "Write a story about: %s.\n"
        "Story rules: <= %d words, absurd hook with place+year in the first 2.5s, "
        "escalating But tension, surprise twist. %s"
        "Return strict JSON only: {\"sentences\": [hook, tension, twist], "
        "\"beats\": [{\"spoken_text\": str, \"character\": str, \"brow\": str, "
        "\"mouth\": str, \"gaze\": str, \"prop\": str, \"camera_curve\": str, "
        "\"sfx_cue\": str}]}. Keep beats <= 8 words." % (
            skill_excerpt, vocab_bits, topic, max_words,
            "Prefer literal story facts from the topic. " if "hook" in (skill_excerpt.lower() + "tension") else "")
    )
    if len(prompt) > LLM_PROMPT_CHAR_BUDGET:
        prompt = prompt[:LLM_PROMPT_CHAR_BUDGET]
    return prompt


def _env_truthy(name: str) -> bool:
    return str(os.environ.get(name, "")).strip().lower() in ("1", "true", "yes", "on")


def opencode_disabled() -> bool:
    """True when unit tests / operators explicitly disable the CLI hook."""
    if any(_env_truthy(name) for name in OPENCODE_DISABLE_ENV_KEYS):
        return True
    raw = str(os.environ.get("ARTGEN_V3_USE_LLM", "")).strip().lower()
    return raw in ("0", "false", "no", "off")


def opencode_bin() -> Optional[str]:
    if opencode_disabled():
        return None
    tool = shutil.which("opencode")
    return str(tool) if tool else None


def opencode_available() -> bool:
    return opencode_bin() is not None


def opencode_model() -> str:
    return os.environ.get("OPENCODE_MODEL", "").strip() or OPENCODE_MODEL_DEFAULT


def opencode_timeout() -> int:
    raw = os.environ.get("ARTGEN_OPENCODE_TIMEOUT", "").strip()
    if not raw:
        return OPENCODE_TIMEOUT_DEFAULT
    try:
        value = int(float(raw))
    except (TypeError, ValueError):
        return OPENCODE_TIMEOUT_DEFAULT
    return max(OPENCODE_TIMEOUT_MIN, min(OPENCODE_TIMEOUT_MAX, value))


def run_opencode(prompt: str, file_path: Optional[str | Path] = None,
                 model: Optional[str] = None,
                 timeout: Optional[int] = None) -> Optional[str]:
    """Call opencode CLI only, with stdin=/dev/null and a bounded timeout."""
    tool = opencode_bin()
    if not tool:
        return None
    cmd = [tool, "run", "--auto", "--model", model or opencode_model()]
    if file_path is not None:
        cmd += ["--file", str(file_path)]
    cmd.append(prompt)
    budget = timeout or opencode_timeout()
    try:
        res = subprocess.run(
            cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True,
            timeout=budget)
    except subprocess.TimeoutExpired:
        print("OPENCODE_WARN timeout=%ss" % budget, file=sys.stderr)
        return None
    except Exception as exc:  # noqa: BLE001 - missing/offline/error -> fallback
        print("OPENCODE_WARN error=%s" % type(exc).__name__, file=sys.stderr)
        return None
    if res.returncode != 0:
        tail = " ".join((res.stderr or res.stdout or "").split())[:160]
        print("OPENCODE_WARN rc=%d detail=%s" % (res.returncode, tail),
              file=sys.stderr)
        return None
    text = (res.stdout or "").strip()
    if not text:
        print("OPENCODE_WARN empty_stdout", file=sys.stderr)
    return text or None


def _extract_json_object(text: str) -> Optional[Dict[str, Any]]:
    raw = str(text or "").strip()
    if not raw:
        return None
    candidates = [raw]
    fence = re.search(r"```(?:json)?\s*(.*?)```", raw, re.S | re.I)
    if fence:
        candidates.insert(0, fence.group(1).strip())
    decoder = json.JSONDecoder()
    for cand in candidates:
        try:
            val = json.loads(cand)
            if isinstance(val, dict):
                return val
        except Exception:  # noqa: BLE001 - try embedded object
            pass
        for match in re.finditer(r"\{", cand):
            try:
                val, _end = decoder.raw_decode(cand[match.start():])
                if isinstance(val, dict):
                    return val
            except Exception:  # noqa: BLE001 - keep scanning
                continue
    return None


def _clean_llm_beats(raw_beats: Any, manifest: Dict[str, Any],
                     max_words: int) -> Optional[List[Dict[str, Any]]]:
    if not isinstance(raw_beats, list) or not raw_beats:
        return None
    vocab = library_vocab(manifest)
    chars, props = vocab["characters"], vocab["props"]
    brows, mouths, gazes = vocab["brows"], vocab["mouths"], vocab["gazes"]
    curves = [c for c in CAMERA_CURVES if c != "hold"] + ["hold"]
    cues = [c for c in SFX_CUES if c != "none"]
    lead = "inventor" if "inventor" in chars else chars[0]
    beats: List[Dict[str, Any]] = []
    cursor = 0.0
    total_words = 0
    for idx, item in enumerate(raw_beats[:8]):
        if not isinstance(item, dict):
            return None
        text = " ".join(str(item.get("spoken_text") or "").split())
        if not text:
            return None
        n_words = _count_words(text)
        total_words += n_words
        if total_words > max_words:
            return None
        duration = round(max(1.2, min(3.0, n_words / 2.85)), 2)
        start = round(cursor, 2)
        end = round(cursor + duration, 2)
        cursor = end
        ch = str(item.get("character") or lead)
        if ch not in chars:
            ch = chars[idx % len(chars)]
        brow = str(item.get("brow") or "")
        if brow not in brows:
            brow = "raised" if (idx == 0 and "raised" in brows) else brows[(idx * 2 + 1) % len(brows)]
        mouth = str(item.get("mouth") or "")
        if mouth not in mouths:
            mouth = "open_shock" if (idx == 0 and "open_shock" in mouths) else mouths[(idx * 3 + 1) % len(mouths)]
        gaze = str(item.get("gaze") or "")
        if gaze not in gazes:
            gaze = gazes[idx % len(gazes)]
        prop = str(item.get("prop") or "")
        if prop not in props and prop != "none":
            prop = "none" if idx % 4 == 3 else props[idx % len(props)]
        if not prop:
            prop = "none" if idx % 4 == 3 else props[idx % len(props)]
        curve = str(item.get("camera_curve") or "")
        if curve not in CAMERA_CURVES:
            curve = curves[idx % len(curves)]
        cue = str(item.get("sfx_cue") or "")
        if cue not in SFX_CUES:
            cue = "none" if idx % 3 == 0 else cues[idx % len(cues)]
        beats.append({
            "beat_id": f"b{idx + 1:02d}",
            "time_start": start, "time_end": end, "spoken_text": text,
            "character": ch, "brow": brow, "mouth": mouth, "gaze": gaze,
            "prop": prop, "camera_curve": curve, "sfx_cue": cue,
        })
    # Guarantee visible expression/prop/camera variety even if the model
    # repeated a single value across every beat.
    if len(beats) >= 2:
        if len({b["brow"] for b in beats}) == 1:
            for idx, beat in enumerate(beats):
                if idx == 0 and "raised" in brows:
                    beat["brow"] = "raised"
                else:
                    beat["brow"] = brows[(idx * 2 + 1) % len(brows)]
        if len({b["mouth"] for b in beats}) == 1:
            for idx, beat in enumerate(beats):
                if idx == 0 and "open_shock" in mouths:
                    beat["mouth"] = "open_shock"
                else:
                    beat["mouth"] = mouths[(idx * 3 + 1) % len(mouths)]
        if len({b["gaze"] for b in beats}) == 1 and len(gazes) > 1:
            for idx, beat in enumerate(beats):
                beat["gaze"] = gazes[idx % len(gazes)]
        if len({b["prop"] for b in beats}) <= 1 and len(props) > 1:
            for idx, beat in enumerate(beats):
                beat["prop"] = props[idx % len(props)]
        if len({b["camera_curve"] for b in beats}) <= 1 and len(curves) > 1:
            for idx, beat in enumerate(beats):
                beat["camera_curve"] = curves[idx % len(curves)]
    try:
        validate_against_library(beats, manifest)
    except ScriptDirectorError:
        return None
    return beats


def _maybe_llm_script(topic: str, max_words: int,
                      enabled: bool, skill_md: str = "",
                      manifest: Optional[Dict[str, Any]] = None) -> Optional[Dict[str, Any]]:
    """Optional opencode CLI hook. Returns None on any failure."""
    global LLM_CALLS
    if not enabled or not opencode_available():
        return None
    prompt = build_llm_prompt(topic, max_words, skill_md=skill_md, manifest=manifest)
    model = opencode_model()
    LLM_CALLS += 1
    try:
        text = run_opencode(prompt, model=model)
        if not text:
            return None
        data = _extract_json_object(text)
        if not data:
            return None
        raw_sentences = data.get("sentences")
        if not isinstance(raw_sentences, list):
            return None
        sentences = [str(s).strip() for s in raw_sentences if str(s).strip()]
        if len(sentences) < 2:
            return None
        sentences = _dedupe_sentences(sentences, max_words)
        narration = " ".join(sentences)
        if _count_words(narration) > max_words:
            return None
        info = generate_script(topic, max_words)
        info.update({
            "sentences": sentences,
            "narration": narration,
            "hook": sentences[0],
            "problem": sentences[1] if len(sentences) > 1 else "",
            "twist": sentences[-1],
            "word_count": _count_words(narration),
            "source": "opencode",
            "model": model,
        })
        if isinstance(manifest, dict) and data.get("beats") is not None:
            beats = _clean_llm_beats(data.get("beats"), manifest, max_words)
            if beats:
                info["beats"] = beats
        return info
    except Exception:  # noqa: BLE001 - optional hook must never break CI
        return None


def _chunk_words(sentence: str, max_chunk: int = 6) -> List[str]:
    tokens = sentence.split()
    if not tokens:
        return []
    chunks: List[str] = []
    i = 0
    while i < len(tokens):
        take = min(max_chunk, len(tokens) - i)
        # Avoid leaving a tiny 1-word tail when it can be absorbed.
        if 0 < len(tokens) - (i + take) < 3 and take < max_chunk:
            take = min(max_chunk, len(tokens) - i)
        chunk = tokens[i:i + take]
        if len(tokens) - (i + take) == 1 and take < max_chunk + 1:
            chunk = tokens[i:]
            i = len(tokens)
        else:
            i += take
        chunks.append(" ".join(chunk))
    return chunks


def build_beats(script: Dict[str, Any], manifest: Dict[str, Any]) -> List[Dict[str, Any]]:
    vocab = library_vocab(manifest)
    chars = vocab["characters"]
    props = vocab["props"]
    brows = vocab["brows"]
    mouths = vocab["mouths"]
    gazes = vocab["gazes"]

    # Micro-beat text chunks from every sentence.
    chunks: List[Tuple[int, str]] = []
    sentences = script.get("sentences") or [script["narration"]]
    for s_idx, sentence in enumerate(sentences):
        for chunk in _chunk_words(sentence, max_chunk=6):
            chunks.append((s_idx, chunk))
    if not chunks:
        raise ScriptDirectorError("script produced no beats")

    words_per_sec = 2.85
    beats: List[Dict[str, Any]] = []
    cursor = 0.0
    lead = "inventor" if "inventor" in chars else chars[0]
    curves = ["slow_push", "pan_left", "zoom_in", "pan_right", "drift_up", "hold"]
    last_idx = len(chunks) - 1
    for idx, (s_idx, text) in enumerate(chunks):
        n_words = max(1, _count_words(text))
        duration = max(1.2, min(3.0, round(n_words / words_per_sec, 2)))
        start = round(cursor, 2)
        end = round(cursor + duration, 2)
        cursor = end

        if idx == 0:
            character = lead
            brow, mouth, gaze = "raised", "open_shock", "center"
            prop = props[idx % len(props)]
            curve, cue = "slow_push", "soft_whoosh"
        elif idx == last_idx:
            character = lead if idx % 2 == 0 else chars[idx % len(chars)]
            brow, mouth, gaze = "happy", "smile", "up"
            prop = props[idx % len(props)]
            curve, cue = "drift_up", "reveal_chime"
        else:
            character = lead if idx % 3 == 0 else chars[(idx + 1) % len(chars)]
            brow = brows[(idx * 2) % len(brows)]
            mouth = mouths[(idx * 3 + 1) % len(mouths)]
            gaze = gazes[idx % len(gazes)]
            prop = "none" if idx % 4 == 3 else props[idx % len(props)]
            curve = curves[idx % len(curves)]
            cue = ("tick_pulse", "subtle_pop")[idx % 2]
        beats.append({
            "beat_id": f"b{idx + 1:02d}",
            "time_start": start,
            "time_end": end,
            "spoken_text": text,
            "character": character,
            "brow": brow,
            "mouth": mouth,
            "gaze": gaze,
            "prop": prop,
            "camera_curve": curve,
            "sfx_cue": cue,
        })
    return beats


# ---------------------------------------------------------------------------
# cenas.md render / parse
# ---------------------------------------------------------------------------


def render_cenas_md(beats: Sequence[Dict[str, Any]], topic: str = "",
                    style_id: str = DEFAULT_STYLE_ID) -> str:
    lines = [
        "# cenas.md -- editable micro-beats (1.2s-3.0s)",
        f"# style_id: {style_id}",
        f"# topic: {topic}",
        "# Edit any cell, then run: python3 src/script_director.py --parse-cenas cenas.md",
        "",
    ]
    lines.append("| " + " | ".join(CENAS_COLUMNS) + " |")
    lines.append("| " + " | ".join(["---"] * len(CENAS_COLUMNS)) + " |")
    for beat in beats:
        row = []
        for col in CENAS_COLUMNS:
            value = beat.get(col, "")
            if col in ("time_start", "time_end"):
                text = f"{float(value):.2f}"
            else:
                text = " ".join(str(value).split()).replace("|", "/")
            row.append(text)
        lines.append("| " + " | ".join(row) + " |")
    lines.append("")
    return "\n".join(lines)


def parse_cenas(md_text: str) -> List[Dict[str, Any]]:
    """Parse the markdown cenas table back into beat dicts."""
    header: Optional[List[str]] = None
    beats: List[Dict[str, Any]] = []
    for raw_line in md_text.splitlines():
        line = raw_line.strip()
        if not line.startswith("|"):
            continue
        cells = [c.strip() for c in line.strip("|").split("|")]
        if header is None:
            lowered = [c.lower() for c in cells]
            if "beat_id" in lowered and "spoken_text" in lowered:
                header = lowered
            continue
        if all(re.fullmatch(r":?-{2,}:?", c) for c in cells if c):
            continue
        if len(cells) != len(header):
            continue
        row = dict(zip(header, cells))
        try:
            t_start = float(str(row.get("time_start", "")).rstrip("s"))
            t_end = float(str(row.get("time_end", "")).rstrip("s"))
        except ValueError as exc:
            raise ScriptDirectorError(
                f"invalid time cell in beat {row.get('beat_id')!r}") from exc
        if t_end <= t_start:
            raise ScriptDirectorError(
                f"beat {row.get('beat_id')!r} must satisfy time_end > time_start")
        beat = {
            "beat_id": row.get("beat_id") or f"b{len(beats) + 1:02d}",
            "time_start": round(t_start, 3),
            "time_end": round(t_end, 3),
            "spoken_text": row.get("spoken_text", "").strip(),
            "character": row.get("character", "").strip(),
            "brow": row.get("brow", "").strip(),
            "mouth": row.get("mouth", "").strip(),
            "gaze": row.get("gaze", "").strip(),
            "prop": row.get("prop", "").strip() or "none",
            "camera_curve": row.get("camera_curve", "").strip() or "hold",
            "sfx_cue": row.get("sfx_cue", "").strip() or "none",
        }
        beats.append(beat)
    if not beats:
        raise ScriptDirectorError("cenas.md contains no beat rows")
    return beats


# ---------------------------------------------------------------------------
# beats -> scenes.json
# ---------------------------------------------------------------------------


def _beat_expressions(beat: Dict[str, Any], duration: float) -> List[Dict[str, Any]]:
    brow = beat.get("brow") or "neutral"
    mouth = beat.get("mouth") or "neutral"
    gaze = beat.get("gaze") or "center"
    bounce = round(max(0.05, min(duration - 0.05, duration * 0.45)), 3)
    return [
        {"at": 0.0, "expression": "neutral", "brow": brow,
         "mouth": mouth, "gaze": gaze},
        {"at": bounce, "expression": "happy" if mouth in ("smile", "villain_grin") else "neutral",
         "brow": brow, "mouth": mouth, "gaze": gaze},
    ]


def beats_to_scenes(
    beats: Sequence[Dict[str, Any]],
    manifest: Dict[str, Any],
    topic: str = "",
    style_id: str = DEFAULT_STYLE_ID,
    format_: str = "9:16",
) -> Dict[str, Any]:
    validate_against_library(list(beats), manifest)
    backgrounds = ("studio", "city", "stage", "hills")
    transitions = ("slide", "fade", "zoom", "wipe")
    scenes: List[Dict[str, Any]] = []
    for idx, beat in enumerate(beats):
        duration = round(float(beat["time_end"]) - float(beat["time_start"]), 3)
        if duration < 0.05:
            duration = 0.05
        curve = beat.get("camera_curve") or "hold"
        cam = dict(CAMERA_CURVES.get(curve, CAMERA_CURVES["hold"]))
        expr = _beat_expressions(beat, duration)
        character = {
            "character": beat["character"],
            "x": 0.5,
            "y": 0.82,
            "scale": 0.84,
            "expression": "neutral",
            "brow": beat.get("brow") or "neutral",
            "mouth": beat.get("mouth") or "neutral",
            "gaze": beat.get("gaze") or "center",
            "expressions": expr,
        }
        scene: Dict[str, Any] = {
            "id": str(idx + 1),
            "beat_id": beat["beat_id"],
            "duration": duration,
            "background": backgrounds[idx % len(backgrounds)],
            "ground": True,
            "transition": transitions[idx % len(transitions)],
            "transition_sec": 0.18,
            "camera": cam,
            "characters": [character],
            "spoken_text": beat["spoken_text"],
            "camera_curve": curve,
            "sfx_cue": beat.get("sfx_cue") or "none",
            "sfx_cue_at": round(min(max(0.02, duration * 0.2), max(0.02, duration - 0.02)), 3),
        }
        prop = str(beat.get("prop") or "none")
        if prop and prop.lower() != "none":
            scene["props"] = [{
                "name": prop,
                "x": 0.80,
                "y": 0.56,
                "scale": 0.70,
            }]
        scenes.append(scene)
    doc = {
        "schema_version": SCHEMA_VERSION,
        "style_id": style_id,
        "topic": topic,
        "format": format_,
        "beats": [dict(b) for b in beats],
        "scenes": scenes,
    }
    return doc


def _write_outputs(out_dir: Path, topic: str, script: Dict[str, Any],
                   beats: List[Dict[str, Any]], scenes_doc: Dict[str, Any],
                   style_id: str) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "historia.md").write_text(
        f"# historia.md -- {topic}\n\n"
        f"<!-- words: {script.get('word_count', _count_words(script['narration']))} -->\n\n"
        + "\n\n".join(script["sentences"]) + "\n",
        encoding="utf-8",
    )
    (out_dir / "cenas.md").write_text(
        render_cenas_md(beats, topic=topic, style_id=style_id),
        encoding="utf-8",
    )
    (out_dir / "scenes.json").write_text(
        json.dumps(scenes_doc, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def direct_script(topic: str, fmt: str = "9:16",
                  style_pack: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """V0-compatible deterministic storyboard for the 7-input pipeline."""
    clean_topic = " ".join(str(topic or "").split())
    if not clean_topic:
        raise ValueError("topic is required")
    orientation = "vertical" if str(fmt).strip() == "9:16" else "horizontal"
    return {
        "schema_version": 1,
        "title": clean_topic[:80],
        "topic": clean_topic,
        "format": str(fmt or "9:16"),
        "orientation": orientation,
        "style": dict(style_pack or {}),
        "scenes": [
            {
                "id": 1,
                "kicker": "V0",
                "text": clean_topic[:120],
                "layout": "card",
                "duration_ms": 1000,
            }
        ],
        "stage": "v0_foundation_stub",
    }


def main(argv: Optional[list] = None) -> int:
    parser = argparse.ArgumentParser(description="V3 viral script director")
    parser.add_argument("--topic", default=None)
    parser.add_argument("--format", "--fmt", dest="format", default="9:16")
    parser.add_argument("--out-dir", default=None)
    parser.add_argument("--out", default=None,
                        help="Output storyboard/scenes path (legacy compatible)")
    parser.add_argument("--style-id", default=DEFAULT_STYLE_ID)
    parser.add_argument("--library", default=None)
    parser.add_argument("--max-words", type=int, default=DEFAULT_MAX_WORDS)
    parser.add_argument("--use-llm", action="store_true")
    parser.add_argument("--skill-md", default=None,
                        help="Compact channel SKILL.md injected into the LLM prompt")
    parser.add_argument("--channel", default="toon-explainer")
    parser.add_argument("--parse-cenas", default=None,
                        help="Parse operator-edited cenas.md into scenes.json (0 LLM)")
    parser.add_argument("--scenes-out", default=None)
    args = parser.parse_args(argv)

    try:
        manifest = load_library_manifest(args.library, args.style_id)
        if args.parse_cenas:
            md_path = Path(args.parse_cenas)
            if not md_path.is_file():
                raise ScriptDirectorError(f"cenas file not found: {md_path}")
            beats = parse_cenas(md_path.read_text(encoding="utf-8"))
            scenes_doc = beats_to_scenes(
                beats, manifest, topic=args.topic or "",
                style_id=args.style_id, format_=args.format)
            out_path = Path(args.scenes_out) if args.scenes_out else (
                Path(args.out) if args.out else md_path.parent / "scenes.json")
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_text(
                json.dumps(scenes_doc, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8")
            print("SCRIPT_DIRECTOR_OK mode=parse_cenas beats=%d scenes=%d "
                  "llm_calls=%d out=%s" % (
                      len(beats), len(scenes_doc["scenes"]), LLM_CALLS, out_path))
            return 0

        if not args.topic:
            raise ScriptDirectorError("--topic is required (or use --parse-cenas)")
        enabled = opencode_available()
        skill_md = ""
        skill_candidates: List[Path] = []
        if args.skill_md:
            sp = Path(args.skill_md)
            if sp.is_dir():
                sp = sp / "SKILL.md"
            skill_candidates.append(sp)
        if getattr(args, "channel", None):
            skill_candidates.append(ROOT / "skills" / str(args.channel) / "SKILL.md")
        skill_candidates.append(ROOT / "skills" / DEFAULT_STYLE_ID / "SKILL.md")
        for sp in skill_candidates:
            if sp.is_file():
                skill_md = sp.read_text(encoding="utf-8")
                break
        script = _maybe_llm_script(args.topic, args.max_words, enabled,
                                   skill_md=skill_md, manifest=manifest)
        if script is None:
            script = generate_script(args.topic, args.max_words)
            script.setdefault("source", "template")
        if isinstance(script.get("beats"), list) and script["beats"]:
            beats = script["beats"]
        else:
            beats = build_beats(script, manifest)
        validate_against_library(list(beats), manifest)
        scenes_doc = beats_to_scenes(
            beats, manifest, topic=args.topic, style_id=args.style_id,
            format_=args.format)
        out_dir = Path(args.out_dir) if args.out_dir else (
            Path(args.out).parent if args.out and str(args.out) not in ("", ".") else Path("out/script"))
        if args.out and not args.out_dir:
            out_dir = Path(args.out).parent if Path(args.out).parent != Path(".") else Path("out/script")
        _write_outputs(out_dir, args.topic, script, beats, scenes_doc, args.style_id)
        if args.out and args.out.lower().endswith(".json"):
            out_path = Path(args.out)
            if out_path.resolve() != (out_dir / "scenes.json").resolve():
                out_path.parent.mkdir(parents=True, exist_ok=True)
                out_path.write_text(
                    json.dumps(scenes_doc, ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8")
        print("SCRIPT_DIRECTOR_OK words=%d beats=%d scenes=%d source=%s "
              "llm_calls=%d out_dir=%s" % (
                  script["word_count"], len(beats), len(scenes_doc["scenes"]),
                  script.get("source", "template"), LLM_CALLS, out_dir))
        return 0
    except Exception as exc:  # noqa: BLE001 - CLI boundary
        print(f"SCRIPT_DIRECTOR_FAIL: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
