#!/usr/bin/env python3
"""skill_pack.py -- Phase V5 reusable Channel Skill Packs.

A Channel Skill Pack bundles everything a video channel needs into one compact,
token-cheap contract:

    skill.json   locked style, library vocabulary (characters/props/faces),
                 camera curves, voice + caption config, script rules and
                 critic learnings.
    SKILL.md     prompt-ready compact digest, strictly <= 10 KB, injected into
                 script and vision prompts so every video stays token-cheap.

Packs live in ``skills/<channel_id>/`` and mirror to the ``video_styles``
adapter workspace as ``<channel_id>_skill.tar.gz`` (plus individual
``*_skill.json`` / ``*_SKILL.md`` copies) so a runner can restore the pack
with zero discovery steps.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import sys
import tarfile
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

DEFAULT_CHANNEL_ID = "toon-explainer"
DEFAULT_STYLE_ID = "toon-explainer"
MAX_SKILL_MD_BYTES = 10 * 1024
SCHEMA_VERSION = 1

PALETTE_KEYS: Tuple[str, ...] = (
    "bg_top", "bg_bottom", "midground", "ground", "primary",
    "secondary", "accent", "skin", "outline", "shadow",
)
EXPECTED_BROWS = 7
EXPECTED_MOUTHS = 8
DEFAULT_LEARNINGS: Tuple[str, ...] = (
    "Keep the lead character inside the center-safe zone with clear floor shadow.",
    "Never ship flat/blank frames: every scene needs motion and palette lock.",
    "Re-use inventor/guard/narrator_host + props from the library; no new assets.",
)

DEFAULT_CURVES: Dict[str, Dict[str, float]] = {
    "slow_push": {"zoom": 1.06, "pan_x": 0.0, "pan_y": 0.0},
    "pan_left": {"zoom": 1.03, "pan_x": -0.025, "pan_y": 0.0},
    "pan_right": {"zoom": 1.03, "pan_x": 0.025, "pan_y": 0.0},
    "zoom_in": {"zoom": 1.10, "pan_x": 0.0, "pan_y": 0.0},
    "zoom_out": {"zoom": 1.00, "pan_x": 0.0, "pan_y": 0.0},
    "drift_up": {"zoom": 1.04, "pan_x": 0.0, "pan_y": -0.02},
    "hold": {"zoom": 1.00, "pan_x": 0.0, "pan_y": 0.0},
}


class SkillPackError(ValueError):
    """Raised when a Channel Skill Pack is invalid or over budget."""


def _slug(value: Any) -> str:
    cleaned = re.sub(r"[^a-z0-9-]+", "-", str(value or "").strip().lower()).strip("-")
    if not cleaned:
        raise SkillPackError("channel_id is required")
    return cleaned


def default_skill_dir(channel_id: str = DEFAULT_CHANNEL_ID) -> Path:
    return ROOT / "skills" / _slug(channel_id)


def _read_json(path: Path) -> Dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise SkillPackError("invalid JSON %s: %s" % (path, exc)) from exc
    if not isinstance(data, dict):
        raise SkillPackError("expected JSON object in %s" % path)
    return data


def _palette_sha(style: Dict[str, Any]) -> str:
    palette = style.get("palette") if isinstance(style, dict) else {}
    raw = json.dumps(palette, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:16]


# ---------------------------------------------------------------------------
# Critic learnings (learnings/video.md pattern)
# ---------------------------------------------------------------------------


def load_critic_learnings(path: Optional[str | Path] = None,
                          limit: int = 8) -> List[str]:
    """Read compact bullet learnings from a ``learnings/video.md`` style file."""
    candidates: List[Path] = []
    if path is not None:
        p = Path(path)
        candidates.extend([p, p / "video.md"] if p.is_dir() else [p])
    candidates.extend([
        ROOT / "learnings" / "video.md",
        Path.cwd() / "learnings" / "video.md",
    ])
    for candidate in candidates:
        if not candidate.is_file():
            continue
        items: List[str] = []
        for raw in candidate.read_text(encoding="utf-8").splitlines():
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            line = re.sub(r"^[-*]\s+|^\d+[.)]\s+", "", line).strip()
            if not line or line.startswith("<!--") or line.lower().startswith("http"):
                continue
            line = " ".join(line.split())[:180]
            if line not in items:
                items.append(line)
            if len(items) >= limit:
                break
        if items:
            return items
    return list(DEFAULT_LEARNINGS)


def update_critic_learnings(path: str | Path, items: Sequence[str],
                            limit: int = 8) -> Path:
    """Persist bounded compact learnings to a ``learnings/video.md`` file."""
    dest = Path(path)
    if dest.is_dir():
        dest = dest / "video.md"
    dest.parent.mkdir(parents=True, exist_ok=True)
    clean: List[str] = []
    existing = load_critic_learnings(dest, limit=limit) if dest.is_file() else []
    for raw in list(existing) + [str(x) for x in items]:
        line = " ".join(str(raw or "").split())[:180]
        if line and line not in clean:
            clean.append(line)
    clean = clean[-limit:]
    body = ["# Video Studio Learnings", "", "## Video", ""]
    body.extend("- " + line for line in clean)
    dest.write_text("\n".join(body) + "\n", encoding="utf-8")
    return dest


def record_critic_learning(skill_dir: str | Path, report: Dict[str, Any],
                           learnings_path: Optional[str | Path] = None) -> List[str]:
    """Fold a critic_report.json verdict into the pack's critic_learnings."""
    directory = Path(skill_dir)
    skill_path = directory / "skill.json"
    new_items: List[str] = []
    failed = [str(x) for x in report.get("failed_scene_ids", [])] if isinstance(report, dict) else []
    rounds = int(report.get("rounds_used", 0) or 0) if isinstance(report, dict) else 0
    if failed:
        new_items.append("Critic flagged scenes %s; boost motion/expressions or use fallback." %
                         ",".join(failed[:6]))
    elif rounds > 0:
        new_items.append("Critic repaired draft in %d round(s); keep palette and motion strong." % rounds)
    if learnings_path is not None:
        try:
            update_critic_learnings(learnings_path, new_items or
                                    ["Visual critic passed draft with locked palette."])
        except OSError:
            pass
    if not new_items or not skill_path.is_file():
        return new_items
    try:
        skill = _read_json(skill_path)
        items = [str(x) for x in skill.get("critic_learnings", [])]
        for item in new_items:
            if item not in items:
                items.append(item)
        skill["critic_learnings"] = items[-8:]
        render_skill_md(skill)  # validates budget before writing
        write_skill_pack(skill, directory)
    except Exception:  # noqa: BLE001 - learning update must never break render
        return new_items
    return new_items


# ---------------------------------------------------------------------------
# Build / validate / render
# ---------------------------------------------------------------------------


def _vocab_from_manifest(manifest: Dict[str, Any]) -> Dict[str, List[str]]:
    try:
        import script_director as sd
        return sd.library_vocab(manifest)
    except Exception:
        chars = ([str(c.get("id")) for c in manifest.get("characters", [])
                  if isinstance(c, dict) and c.get("id")] or
                 [str(x) for x in manifest.get("character_ids", [])])
        props = ([str(p.get("id")) for p in manifest.get("props", [])
                  if isinstance(p, dict) and p.get("id")] or
                 [str(x) for x in manifest.get("prop_ids", [])])
        combos = manifest.get("combos") or {}
        brows = [str(x) for x in combos.get("brow_controls", [])] or [
            "neutral", "happy", "angry", "raised", "sad", "suspicious", "worried"]
        mouths = [str(x) for x in combos.get("mouth_controls", [])] or [
            "neutral", "smile", "open_shock", "frown", "smirk",
            "villain_grin", "talk_a", "talk_o"]
        gazes = [str(x) for x in combos.get("gaze_controls", [])] or [
            "center", "left", "right", "up"]
        return {"characters": chars, "props": props, "brows": brows,
                "mouths": mouths, "gazes": gazes}


def build_skill_pack(channel_id: str = DEFAULT_CHANNEL_ID,
                     style_dir: Optional[str | Path] = None,
                     library_dir: Optional[str | Path] = None,
                     learnings_path: Optional[str | Path] = None,
                     voice: Optional[Dict[str, Any]] = None,
                     caption: Optional[Dict[str, Any]] = None,
                     script_rules: Optional[Dict[str, Any]] = None,
                     name: Optional[str] = None) -> Dict[str, Any]:
    """Build a compact skill dict from a style pack + library manifest."""
    channel = _slug(channel_id)
    style_src = Path(style_dir) if style_dir else ROOT / "styles" / channel
    if style_src.is_dir():
        style_src = style_src / "style.json"
    if not style_src.is_file():
        raise SkillPackError("style.json not found for channel %s: %s" % (channel, style_src))
    style = _read_json(style_src)

    lib_src = Path(library_dir) if library_dir else ROOT / "library" / style.get("style_id", channel)
    if lib_src.is_dir():
        lib_src = lib_src / "manifest.json"
    if not lib_src.is_file():
        raise SkillPackError("library manifest not found for channel %s: %s" % (channel, lib_src))
    manifest = _read_json(lib_src)
    vocab = _vocab_from_manifest(manifest)
    if len(vocab["brows"]) != EXPECTED_BROWS or len(vocab["mouths"]) != EXPECTED_MOUTHS:
        raise SkillPackError(
            "library must expose %d brows x %d mouths (got %d x %d)" % (
                EXPECTED_BROWS, EXPECTED_MOUTHS,
                len(vocab["brows"]), len(vocab["mouths"])))
    try:
        import script_director as sd
        curves = json.loads(json.dumps(sd.CAMERA_CURVES))
    except Exception:
        curves = json.loads(json.dumps(DEFAULT_CURVES))
    pack_voice = {
        "engine": "edge-tts",
        "voice": "en-US-AndrewNeural",
        "rate": "+14%",
        "max_pause_ms": 120,
        "fallback": "synthetic",
    }
    if voice:
        pack_voice.update(voice)
    pack_caption = {
        "max_words": 4,
        "margin_v": 520,
        "margin_l": 140,
        "margin_r": 140,
        "alignment": 2,
        "play_res_x": 1080,
        "play_res_y": 1920,
        "case": "uppercase",
    }
    if caption:
        pack_caption.update(caption)
    rules = {
        "max_words": 90,
        "structure": "Hook->Tension->Twist",
        "hook_max_sec": 2.5,
        "min_beat_sec": 1.2,
        "max_beat_sec": 3.0,
        "llm_prompt_budget_chars": 4200,
    }
    if script_rules:
        rules.update(script_rules)
    learnings = load_critic_learnings(learnings_path)
    skill: Dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "channel_id": channel,
        "name": name or style.get("name") or channel,
        "style_id": str(style.get("style_id") or channel),
        "style": style,
        "library": {
            "style_id": str(manifest.get("style_id") or style.get("style_id") or channel),
            "characters": list(vocab["characters"]),
            "props": list(vocab["props"]),
            "brows": list(vocab["brows"]),
            "mouths": list(vocab["mouths"]),
            "gazes": list(vocab["gazes"]),
            "brow_count": len(vocab["brows"]),
            "mouth_count": len(vocab["mouths"]),
            "combinable_emotions": len(vocab["brows"]) * len(vocab["mouths"]),
            "manifest": manifest,
        },
        "curves": curves,
        "voice": pack_voice,
        "caption": pack_caption,
        "script_rules": rules,
        "critic_learnings": learnings,
        "prompt_budget_bytes": MAX_SKILL_MD_BYTES,
    }
    validate_skill(skill)
    return skill


def validate_skill(skill: Dict[str, Any]) -> Dict[str, Any]:
    """Validate a Channel Skill Pack strictly; raises SkillPackError."""
    if not isinstance(skill, dict):
        raise SkillPackError("skill must be a JSON object")
    channel = _slug(skill.get("channel_id"))
    if not str(skill.get("style_id") or "").strip():
        raise SkillPackError("skill style_id missing")
    style = skill.get("style")
    if not isinstance(style, dict) or not isinstance(style.get("palette"), dict):
        raise SkillPackError("skill.style.palette missing")
    if set(style["palette"].keys()) != set(PALETTE_KEYS):
        raise SkillPackError("skill.style.palette must contain the 10 locked keys")
    for key, value in style["palette"].items():
        if not re.fullmatch(r"#[0-9A-Fa-f]{6}", str(value)):
            raise SkillPackError("invalid palette color %s=%r" % (key, value))
    lib = skill.get("library")
    if not isinstance(lib, dict):
        raise SkillPackError("skill.library missing")
    chars = [str(x) for x in lib.get("characters", [])]
    props = [str(x) for x in lib.get("props", [])]
    brows = [str(x) for x in lib.get("brows", [])]
    mouths = [str(x) for x in lib.get("mouths", [])]
    gazes = [str(x) for x in lib.get("gazes", [])]
    if not chars or not props:
        raise SkillPackError("skill.library needs characters and props")
    if len(chars) != len(set(chars)) or len(props) != len(set(props)):
        raise SkillPackError("skill.library ids must be unique")
    if len(brows) != EXPECTED_BROWS or len(mouths) != EXPECTED_MOUTHS:
        raise SkillPackError("library vocab must be 7 brows x 8 mouths (got %d x %d)" % (
            len(brows), len(mouths)))
    if not gazes:
        raise SkillPackError("skill.library.gazes required")
    if "inventor" not in chars and "guard" not in chars:
        raise SkillPackError("skill.library must include reusable inventor/guard characters")
    curves = skill.get("curves")
    if not isinstance(curves, dict) or not curves:
        raise SkillPackError("skill.curves missing")
    for cname, cval in curves.items():
        if not isinstance(cval, dict):
            raise SkillPackError("curve %s must be an object" % cname)
        for k in ("zoom", "pan_x", "pan_y"):
            if not isinstance(cval.get(k), (int, float)):
                raise SkillPackError("curve %s missing numeric %s" % (cname, k))
    voice = skill.get("voice") or {}
    if not isinstance(voice, dict) or str(voice.get("rate", "")) != "+14%":
        raise SkillPackError("skill.voice.rate must be '+14%'")
    caption = skill.get("caption") or {}
    try:
        max_words = int(caption.get("max_words", 0))
        margin_v = int(caption.get("margin_v", 0))
    except (TypeError, ValueError) as exc:
        raise SkillPackError("skill.caption numeric fields invalid") from exc
    if not (1 <= max_words <= 4):
        raise SkillPackError("skill.caption.max_words must be <= 4")
    if margin_v != 520:
        raise SkillPackError("skill.caption.margin_v must be 520")
    rules = skill.get("script_rules") or {}
    try:
        max_script_words = int(rules.get("max_words", 0))
    except (TypeError, ValueError) as exc:
        raise SkillPackError("skill.script_rules.max_words invalid") from exc
    if not (12 <= max_script_words <= 90):
        raise SkillPackError("skill.script_rules.max_words must be <= 90")
    structure = str(rules.get("structure", ""))
    if not all(tok in structure for tok in ("Hook", "Tension", "Twist")):
        raise SkillPackError("skill.script_rules.structure must be Hook->Tension->Twist")
    learnings = skill.get("critic_learnings")
    if not isinstance(learnings, list) or not [x for x in learnings if str(x).strip()]:
        raise SkillPackError("skill.critic_learnings must be a non-empty list")
    md = render_skill_md(skill)
    md_bytes = len(md.encode("utf-8"))
    if md_bytes > MAX_SKILL_MD_BYTES:
        raise SkillPackError("SKILL.md exceeds %d bytes (%d)" % (MAX_SKILL_MD_BYTES, md_bytes))
    return {
        "ok": True,
        "channel_id": channel,
        "style_id": str(skill.get("style_id")),
        "skill_md_bytes": md_bytes,
        "budget_bytes": MAX_SKILL_MD_BYTES,
        "characters": chars,
        "props": props,
        "brows": len(brows),
        "mouths": len(mouths),
        "emotion_combos": len(brows) * len(mouths),
        "curves": sorted(curves.keys()),
        "critic_learnings": len(learnings),
        "palette_sha": _palette_sha(style),
    }


def render_skill_md(skill: Dict[str, Any]) -> str:
    """Render the compact prompt-ready SKILL.md (<= 10 KB budget).

    Validates only the fields needed for rendering so validate_skill can call
    this budget check without recursion.
    """
    channel = _slug(skill.get("channel_id"))
    style = skill.get("style") or {}
    palette = style.get("palette") or {}
    lib = skill.get("library") or {}
    curves = skill.get("curves") or {}
    voice = skill.get("voice") or {}
    caption = skill.get("caption") or {}
    rules = skill.get("script_rules") or {}
    learnings = [str(x).strip() for x in (skill.get("critic_learnings") or []) if str(x).strip()]
    chars = ", ".join(str(x) for x in lib.get("characters", []))
    props = ", ".join(str(x) for x in lib.get("props", []))
    brows = ", ".join(str(x) for x in lib.get("brows", []))
    mouths = ", ".join(str(x) for x in lib.get("mouths", []))
    gazes = ", ".join(str(x) for x in lib.get("gazes", []))
    pal = " ".join("%s=%s" % (k, palette.get(k, "")) for k in PALETTE_KEYS if k in palette)
    curve_bits = "; ".join(
        "%s(z=%.2f px=%.3f py=%.3f)" % (
            k, float(v.get("zoom", 1)), float(v.get("pan_x", 0)), float(v.get("pan_y", 0)))
        for k, v in sorted(curves.items()) if isinstance(v, dict))
    learn_lines = "\n".join("- " + " ".join(x.split())[:180] for x in learnings[:8])
    lines = [
        "# Channel Skill Pack: %s" % channel,
        "",
        "Style: `%s` (%s) - reusable 0-discovery pack; locked palette." % (
            skill.get("style_id", channel), skill.get("name", channel)),
        "## Visual lock",
        "- Palette: %s" % pal,
        "- Stroke: outer %.1fpx / inner %.1fpx; toon tones %s; light %s deg; floor shadow %s." % (
            float((style.get("stroke") or {}).get("outer_stroke_px", 6)),
            float((style.get("stroke") or {}).get("inner_stroke_px", 2)),
            (style.get("shading") or {}).get("toon_tones", 3),
            (style.get("shading") or {}).get("light_angle_deg", 49),
            (style.get("shading") or {}).get("floor_shadow", True)),
        "- Camera: pan %s%%/s zoom %s%%/s; cuts hook %ss median %ss." % (
            (style.get("camera") or {}).get("pan_pct_sec", 1.2),
            (style.get("camera") or {}).get("zoom_pct_sec", 3.5),
            (style.get("cuts") or {}).get("hook_cut_sec", 1.2),
            (style.get("cuts") or {}).get("median_cut_sec", 2.4)),
        "## Library (reusable, 0 discovery)",
        "- Characters: %s" % chars,
        "- Props: %s" % props,
        "- Faces: %d brows [%s] x %d mouths [%s] = %d combos; gazes [%s]." % (
            len(lib.get("brows", [])), brows, len(lib.get("mouths", [])), mouths,
            len(lib.get("brows", [])) * len(lib.get("mouths", [])), gazes),
        "## Camera curves",
        "- %s" % curve_bits,
        "## Voice & captions",
        "- Voice: %s rate %s, max pause %sms, fallback %s." % (
            voice.get("engine", "edge-tts"), voice.get("rate", "+14%"),
            voice.get("max_pause_ms", 120), voice.get("fallback", "synthetic")),
        "- Captions: <=%s words, Alignment=%s, MarginV=%s, MarginL/R=%s/%s, %s." % (
            caption.get("max_words", 4), caption.get("alignment", 2),
            caption.get("margin_v", 520), caption.get("margin_l", 140),
            caption.get("margin_r", 140), caption.get("case", "uppercase")),
        "## Script rules",
        "- <=%s words; %s; hook <=%ss; beats %s-%ss." % (
            rules.get("max_words", 90), rules.get("structure", "Hook->Tension->Twist"),
            rules.get("hook_max_sec", 2.5), rules.get("min_beat_sec", 1.2),
            rules.get("max_beat_sec", 3.0)),
        "## Critic learnings",
        learn_lines or "- Keep palette, motion and center-safe framing intact.",
        "",
    ]
    md = "\n".join(lines)
    if len(md.encode("utf-8")) > MAX_SKILL_MD_BYTES:
        # Trim learnings first, then hard-slice safely (callers validate format).
        md = md.encode("utf-8")[:MAX_SKILL_MD_BYTES - 32].decode("utf-8", "ignore") + "\n"
    return md


def write_skill_pack(skill: Dict[str, Any], out_dir: str | Path) -> Dict[str, Any]:
    """Write skill.json + SKILL.md after validation; returns paths + bytes."""
    validate_skill(skill)
    directory = Path(out_dir)
    directory.mkdir(parents=True, exist_ok=True)
    skill_path = directory / "skill.json"
    md_path = directory / "SKILL.md"
    md = render_skill_md(skill)
    md_bytes = len(md.encode("utf-8"))
    if md_bytes > MAX_SKILL_MD_BYTES:
        raise SkillPackError("SKILL.md exceeds %d bytes (%d)" % (MAX_SKILL_MD_BYTES, md_bytes))
    skill_path.write_text(json.dumps(skill, ensure_ascii=False, indent=2) + "\n",
                          encoding="utf-8")
    md_path.write_text(md, encoding="utf-8")
    return {"skill_json": str(skill_path), "skill_md": str(md_path),
            "skill_md_bytes": md_bytes, "out_dir": str(directory)}


def load_skill_pack(skill_dir: str | Path) -> Dict[str, Any]:
    """Load + validate skill.json from a pack directory."""
    directory = Path(skill_dir)
    skill_path = directory / "skill.json" if directory.is_dir() else directory
    if not skill_path.is_file():
        raise SkillPackError("skill.json not found: %s" % skill_path)
    skill = _read_json(skill_path)
    validate_skill(skill)
    return skill


# ---------------------------------------------------------------------------
# Adapter round-trip (video_styles workspace)
# ---------------------------------------------------------------------------


def skill_remote_names(channel_id: str) -> Dict[str, str]:
    slug = _slug(channel_id)
    return {
        "tarball": "%s_skill.tar.gz" % slug,
        "skill_json": "%s_skill.json" % slug,
        "skill_md": "%s_SKILL.md" % slug,
    }


def save_channel_skill(channel_id: str, skill_dir: str | Path,
                       adapter: Any) -> Dict[str, Any]:
    """Pack + upload a Channel Skill Pack into the ``video_styles`` workspace."""
    slug = _slug(channel_id)
    directory = Path(skill_dir)
    skill = load_skill_pack(directory)
    skill_path = directory / "skill.json"
    md_path = directory / "SKILL.md"
    if not md_path.is_file():
        write_skill_pack(skill, directory)
    if len(md_path.read_bytes()) > MAX_SKILL_MD_BYTES:
        raise SkillPackError("SKILL.md exceeds %d bytes" % MAX_SKILL_MD_BYTES)
    names = skill_remote_names(slug)
    tar_path = directory / names["tarball"]
    with tarfile.open(tar_path, "w:gz") as tf:
        tf.add(skill_path, arcname="skill.json")
        tf.add(md_path, arcname="SKILL.md")
    up_tar = adapter.upload_file(
        "video_styles", str(tar_path), names["tarball"], "application/gzip")
    up_json = adapter.upload_file(
        "video_styles", str(skill_path), names["skill_json"], "application/json")
    up_md = adapter.upload_file(
        "video_styles", str(md_path), names["skill_md"], "text/markdown")
    for label, res in (("tarball", up_tar), ("skill_json", up_json), ("skill_md", up_md)):
        if not isinstance(res, dict) or not res.get("ok", False):
            raise RuntimeError("skill %s upload failed: %r" % (label, res))
    return {
        "ok": True,
        "channel_id": slug,
        "workspace": "video_styles",
        "remote_name": names["tarball"],
        "remote_names": names,
        "tarball": up_tar,
        "skill_json": up_json,
        "skill_md": up_md,
        "skill_md_bytes": md_path.stat().st_size,
    }


def _safe_extract_skill_tar(tar_path: Path, dest: Path) -> None:
    dest.mkdir(parents=True, exist_ok=True)
    root = dest.resolve()
    with tarfile.open(tar_path, "r:gz") as tf:
        for member in tf.getmembers():
            name = member.name.lstrip("./")
            if not member.isfile() or name not in ("skill.json", "SKILL.md"):
                continue
            target = (dest / name).resolve()
            if root not in target.parents and target != root:
                continue
            src = tf.extractfile(member)
            if src is not None:
                target.write_bytes(src.read())


def load_channel_skill(channel_id: str, out_dir: str | Path,
                       adapter: Any) -> Dict[str, Any]:
    """Download + validate a Channel Skill Pack from ``video_styles``."""
    slug = _slug(channel_id)
    directory = Path(out_dir)
    directory.mkdir(parents=True, exist_ok=True)
    names = skill_remote_names(slug)
    tar_dest = directory / names["tarball"]
    dl_tar = adapter.download_file("video_styles", names["tarball"], str(tar_dest))
    found_tar = bool(isinstance(dl_tar, dict) and dl_tar.get("ok", True) and
                     dl_tar.get("found", True) and tar_dest.is_file() and
                     tar_dest.stat().st_size > 0)
    if found_tar:
        _safe_extract_skill_tar(tar_dest, directory)
    else:
        skill_path = directory / "skill.json"
        md_path = directory / "SKILL.md"
        dl_json = adapter.download_file("video_styles", names["skill_json"], str(skill_path))
        dl_md = adapter.download_file("video_styles", names["skill_md"], str(md_path))
        got_json = bool(isinstance(dl_json, dict) and dl_json.get("ok", True) and
                        dl_json.get("found", True) and skill_path.is_file())
        got_md = bool(isinstance(dl_md, dict) and dl_md.get("ok", True) and
                      dl_md.get("found", True) and md_path.is_file())
        if not (got_json and got_md):
            raise FileNotFoundError("channel skill pack not found in video_styles: %s" %
                                    names["tarball"])
    skill = load_skill_pack(directory)
    skill_path = directory / "skill.json"
    md_path = directory / "SKILL.md"
    if not md_path.is_file():
        write_skill_pack(skill, directory)
    if md_path.stat().st_size > MAX_SKILL_MD_BYTES:
        raise SkillPackError("SKILL.md exceeds %d bytes" % MAX_SKILL_MD_BYTES)
    summary = validate_skill(skill)
    return {
        "ok": True,
        "channel_id": slug,
        "workspace": "video_styles",
        "out_dir": str(directory),
        "skill_json": str(skill_path),
        "skill_md": str(md_path),
        "skill_md_bytes": md_path.stat().st_size,
        "summary": summary,
        "downloads": {"tarball": dl_tar},
    }


def materialize_assets(skill: Dict[str, Any], style_dir: str | Path,
                       lib_dir: str | Path) -> Dict[str, Any]:
    """Write style.json/estilo.md + library manifest/assets from a skill pack.

    Uses the repository's bundled character/prop JSON files for the channel's
    ``style_id`` (no adapter discovery / no style extraction).
    """
    validate_skill(skill)
    style_out = Path(style_dir)
    lib_out = Path(lib_dir)
    style_out.mkdir(parents=True, exist_ok=True)
    lib_out.mkdir(parents=True, exist_ok=True)
    style_id = str(skill.get("style_id") or DEFAULT_STYLE_ID)
    (style_out / "style.json").write_text(
        json.dumps(skill["style"], ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    estilo_src = ROOT / "styles" / style_id / "estilo.md"
    if estilo_src.is_file():
        shutil.copyfile(estilo_src, style_out / "estilo.md")
    else:
        (style_out / "estilo.md").write_text(
            render_skill_md(skill), encoding="utf-8")
    manifest = skill["library"].get("manifest")
    if not isinstance(manifest, dict):
        manifest = {
            "schema_version": 2,
            "style_id": style_id,
            "palette": skill["style"].get("palette", {}),
            "character_ids": skill["library"]["characters"],
            "prop_ids": skill["library"]["props"],
            "characters": [{"id": c, "name": c, "file": "characters/%s.json" % c}
                           for c in skill["library"]["characters"]],
            "props": [{"id": p, "name": p, "file": "props/%s.json" % p}
                      for p in skill["library"]["props"]],
            "combos": {
                "brow_controls": skill["library"]["brows"],
                "mouth_controls": skill["library"]["mouths"],
                "gaze_controls": skill["library"]["gazes"],
            },
        }
    else:
        # Keep the manifest summary locked to the skill's declared vocab.
        manifest = json.loads(json.dumps(manifest))
        manifest.setdefault("combos", {})["brow_controls"] = skill["library"]["brows"]
        manifest["combos"]["mouth_controls"] = skill["library"]["mouths"]
        manifest["combos"]["gaze_controls"] = skill["library"]["gazes"]
    (lib_out / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    bundled_lib = ROOT / "library" / style_id
    for sub in ("characters", "props"):
        src = bundled_lib / sub
        if src.is_dir():
            shutil.copytree(src, lib_out / sub, dirs_exist_ok=True)
    return {
        "style_dir": style_out,
        "lib_dir": lib_out,
        "style_json": style_out / "style.json",
        "estilo_md": style_out / "estilo.md",
        "manifest_json": lib_out / "manifest.json",
    }


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def main(argv: Optional[list] = None) -> int:
    parser = argparse.ArgumentParser(description="V5 Channel Skill Pack builder")
    parser.add_argument("--channel", default=DEFAULT_CHANNEL_ID)
    parser.add_argument("--style-dir", default=None)
    parser.add_argument("--library-dir", default=None)
    parser.add_argument("--out-dir", default=None)
    parser.add_argument("--learnings", default=None)
    parser.add_argument("--check", action="store_true",
                        help="Validate existing pack instead of rebuilding")
    args = parser.parse_args(argv)
    try:
        if args.check:
            skill_dir = Path(args.out_dir) if args.out_dir else default_skill_dir(args.channel)
            skill = load_skill_pack(skill_dir)
            summary = validate_skill(skill)
        else:
            skill = build_skill_pack(
                args.channel, args.style_dir, args.library_dir, args.learnings)
            out_dir = Path(args.out_dir) if args.out_dir else default_skill_dir(args.channel)
            written = write_skill_pack(skill, out_dir)
            summary = validate_skill(skill)
            summary["out_dir"] = written["out_dir"]
        print("SKILL_PACK_OK channel=%s style=%s skill_md_bytes=%d budget=%d "
              "characters=%d props=%d brows=%d mouths=%d combos=%d learnings=%d sha=%s" % (
                  summary["channel_id"], summary["style_id"],
                  summary["skill_md_bytes"], summary["budget_bytes"],
                  len(summary["characters"]), len(summary["props"]),
                  summary["brows"], summary["mouths"], summary["emotion_combos"],
                  summary["critic_learnings"], summary["palette_sha"]))
        return 0
    except (SkillPackError, OSError, RuntimeError) as exc:
        print("SKILL_PACK_FAIL: %s" % exc, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
