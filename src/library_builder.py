#!/usr/bin/env python3
"""library_builder.py -- Phase V2 reusable Character & Prop Library.

Builds, validates and renders the style-locked library under
``library/<style_id>/``::

    characters/<id>.json   declarative traits + expressions
    props/<id>.json        declarative procedural prop metadata
    manifest.json          index, palette keys, combos and sheet paths
    sheets/<id>_sheet.png  12-cell expression/turnaround sheet (via C++)

Every color in a library asset must reference a key from the style pack's
locked 10-color palette (or its exact hex value); off-palette colors are
rejected.  Packs are packed as deterministic ``<style_id>_library.tar.gz``
archives and synchronised through the adapter ``video_library`` workspace
(``ARTGEN_VIDEO_OS/03_LIBRARY``).
"""

from __future__ import annotations

import argparse
import gzip
import io
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import tarfile
import tempfile
import zlib
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

ROOT = Path(__file__).resolve().parent.parent
CPP_DIR = ROOT / "cpp_engine"
RENDER_BIN = CPP_DIR / "bin" / "scene_render"

if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from style_extractor import (  # noqa: E402
    PALETTE_KEYS,
    StyleExtractionError,
    load_style_pack_file,
    validate_style_dict,
    _slug,
)

LIBRARY_SCHEMA_VERSION = 2

# Face rig control vocabulary (must match cpp_engine/include/rig.hpp).
BROW_CONTROLS: Tuple[str, ...] = (
    "neutral",
    "happy",
    "angry",
    "raised",
    "sad",
    "suspicious",
    "worried",
)
MOUTH_CONTROLS: Tuple[str, ...] = (
    "neutral",
    "smile",
    "open_shock",
    "frown",
    "smirk",
    "villain_grin",
    "talk_a",
    "talk_o",
)
GAZE_CONTROLS: Tuple[str, ...] = ("center", "left", "right", "up")
COMBINABLE_EMOTIONS = len(BROW_CONTROLS) * len(MOUTH_CONTROLS)  # 7 x 8 = 56

OUTFIT_TOKENS = ("coat", "vest", "tie", "collar")
HAT_KINDS = ("bowler", "cap", "helm", "none")
GLASSES_KINDS = ("round", "square", "none")
HAIR_STYLES = ("swept", "short", "spiky", "bun", "bald", "long")
WEARABLE_PROPS = ("coat", "vest", "tie", "collar", "hat", "bowler", "cap", "helm")
PROCEDURAL_PROPS = (
    "briefcase",
    "magnifying_glass",
    "coin",
    "chart_card",
    "scroll",
    "microphone",
)
STARTER_PROP_IDS: Tuple[str, ...] = (
    "briefcase",
    "magnifying_glass",
    "coin",
    "chart_card",
)
STARTER_CHARACTER_IDS: Tuple[str, ...] = ("inventor", "narrator_host", "guard")
STARTER_EXPRESSION_NAMES: Tuple[str, ...] = (
    "neutral",
    "happy",
    "shocked",
    "angry",
    "sad",
    "suspicious",
    "villain",
)

# ---------------------------------------------------------------------------
# Starter pack definitions (palette-key colors only)
# ---------------------------------------------------------------------------


def starter_characters(style_id: str = "toon-explainer") -> Dict[str, Dict[str, Any]]:
    return {
        "inventor": {
            "id": "inventor",
            "name": "Inventor",
            "kind": "character",
            "style_id": style_id,
            "traits": {
                "outfit": ["coat", "collar"],
                "hat": "none",
                "glasses": "round",
                "mustache": True,
                "hair_style": "swept",
                "primary_color": "primary",
                "accent_color": "accent",
                "default_props": ["magnifying_glass"],
                "eye_leads_head": 1.0,
            },
            "expressions": [
                {"name": "neutral", "brow": "neutral", "mouth": "neutral", "gaze": "center"},
                {"name": "happy", "brow": "happy", "mouth": "smile", "gaze": "center"},
                {"name": "curious", "brow": "raised", "mouth": "smirk", "gaze": "right"},
                {"name": "eureka", "brow": "happy", "mouth": "open_shock", "gaze": "up"},
                {"name": "shocked", "brow": "raised", "mouth": "open_shock", "gaze": "center"},
                {"name": "villain", "brow": "angry", "mouth": "smile", "gaze": "center"},
            ],
            "tags": ["scientist", "inventor", "explainer", "lead"],
        },
        "narrator_host": {
            "id": "narrator_host",
            "name": "Narrator Host",
            "kind": "character",
            "style_id": style_id,
            "traits": {
                "outfit": ["vest", "tie", "collar"],
                "hat": "none",
                "glasses": "square",
                "mustache": False,
                "hair_style": "short",
                "primary_color": "secondary",
                "accent_color": "accent",
                "default_props": ["microphone"],
                "eye_leads_head": 1.0,
            },
            "expressions": [
                {"name": "neutral", "brow": "neutral", "mouth": "neutral", "gaze": "center"},
                {"name": "happy", "brow": "happy", "mouth": "smile", "gaze": "center"},
                {"name": "talking", "brow": "neutral", "mouth": "talk_a", "gaze": "left"},
                {"name": "excited", "brow": "raised", "mouth": "talk_o", "gaze": "center"},
                {"name": "suspicious", "brow": "suspicious", "mouth": "smirk", "gaze": "right"},
                {"name": "sad", "brow": "sad", "mouth": "frown", "gaze": "center"},
            ],
            "tags": ["host", "narrator", "presenter"],
        },
        "guard": {
            "id": "guard",
            "name": "Guard",
            "kind": "character",
            "style_id": style_id,
            "traits": {
                "outfit": ["coat", "collar"],
                "hat": "helm",
                "glasses": "none",
                "mustache": True,
                "hair_style": "bald",
                "primary_color": "secondary",
                "accent_color": "primary",
                "default_props": ["briefcase"],
                "eye_leads_head": 1.0,
            },
            "expressions": [
                {"name": "neutral", "brow": "neutral", "mouth": "neutral", "gaze": "center"},
                {"name": "angry", "brow": "angry", "mouth": "frown", "gaze": "center"},
                {"name": "suspicious", "brow": "suspicious", "mouth": "smirk", "gaze": "left"},
                {"name": "worried", "brow": "worried", "mouth": "frown", "gaze": "right"},
                {"name": "villain", "brow": "angry", "mouth": "smile", "gaze": "center"},
                {"name": "happy", "brow": "happy", "mouth": "smile", "gaze": "center"},
            ],
            "tags": ["guard", "security", "support", "antagonist"],
        },
    }


def starter_props(style_id: str = "toon-explainer") -> Dict[str, Dict[str, Any]]:
    return {
        "briefcase": {
            "id": "briefcase",
            "name": "Briefcase",
            "kind": "prop",
            "style_id": style_id,
            "renderer": "procedural",
            "color": "secondary",
            "accent_color": "accent",
            "palette_keys": ["secondary", "accent", "outline", "shadow"],
            "tags": ["business", "handheld", "object"],
        },
        "magnifying_glass": {
            "id": "magnifying_glass",
            "name": "Magnifying Glass",
            "kind": "prop",
            "style_id": style_id,
            "renderer": "procedural",
            "color": "accent",
            "accent_color": "primary",
            "palette_keys": ["accent", "primary", "bg_top", "outline"],
            "tags": ["detective", "search", "tool"],
        },
        "coin": {
            "id": "coin",
            "name": "Coin",
            "kind": "prop",
            "style_id": style_id,
            "renderer": "procedural",
            "color": "accent",
            "accent_color": "secondary",
            "palette_keys": ["accent", "secondary", "outline", "shadow"],
            "tags": ["money", "reward", "icon"],
        },
        "chart_card": {
            "id": "chart_card",
            "name": "Chart Card",
            "kind": "prop",
            "style_id": style_id,
            "renderer": "procedural",
            "color": "primary",
            "accent_color": "accent",
            "palette_keys": ["primary", "accent", "bg_top", "outline"],
            "tags": ["data", "chart", "explainer", "ui"],
        },
    }


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------


def _is_hex(value: str) -> bool:
    return bool(re.fullmatch(r"#[0-9A-Fa-f]{6}", str(value or "")))


def _palette_hex_set(palette: Dict[str, str]) -> set:
    return {str(v).upper() for v in palette.values()}


def validate_color_ref(value: Any, palette: Dict[str, str], field: str) -> str:
    """Accept only palette keys or exact locked palette hex values."""
    if not isinstance(value, str) or not value:
        raise ValueError("%s must be a non-empty color reference" % field)
    if value in palette:
        return value
    if _is_hex(value) and value.upper() in _palette_hex_set(palette):
        return value
    raise ValueError(
        "%s '%s' is off-palette (use one of %s or an exact palette hex)"
        % (field, value, ", ".join(PALETTE_KEYS))
    )


def load_style_definition(style_arg: str | Path) -> Dict[str, Any]:
    """Load style.json from a directory or file path and validate it."""
    path = Path(style_arg)
    if path.is_dir():
        path = path / "style.json"
    if not path.is_file():
        raise FileNotFoundError("style.json not found: %s" % path)
    data = json.loads(path.read_text(encoding="utf-8"))
    validate_style_dict(data)
    return data


def validate_character(
    char: Dict[str, Any],
    style: Dict[str, Any],
    prop_ids: Optional[Iterable[str]] = None,
) -> None:
    if not isinstance(char, dict):
        raise ValueError("character entry must be an object")
    cid = char.get("id")
    if not isinstance(cid, str) or not re.fullmatch(r"[a-z0-9_]+", cid):
        raise ValueError("character id must be a lowercase slug: %r" % (cid,))
    if char.get("kind") != "character":
        raise ValueError("character '%s' must have kind 'character'" % cid)
    style_id = style.get("style_id")
    if char.get("style_id") not in (None, style_id):
        raise ValueError(
            "character '%s' style_id '%s' does not match style '%s'"
            % (cid, char.get("style_id"), style_id)
        )
    palette = style["palette"]
    traits = char.get("traits")
    if not isinstance(traits, dict):
        raise ValueError("character '%s' missing 'traits' object" % cid)
    outfit = traits.get("outfit", [])
    if isinstance(outfit, str):
        outfit = [outfit]
    if not isinstance(outfit, list):
        raise ValueError("character '%s' outfit must be a list" % cid)
    for token in outfit:
        if token not in OUTFIT_TOKENS:
            raise ValueError("character '%s' unknown outfit token '%s'" % (cid, token))
    if "hat" in traits and traits["hat"] not in HAT_KINDS:
        raise ValueError("character '%s' unsupported hat '%s'" % (cid, traits["hat"]))
    if "glasses" in traits and traits["glasses"] not in GLASSES_KINDS:
        raise ValueError("character '%s' unsupported glasses '%s'" % (cid, traits["glasses"]))
    if "mustache" in traits and not isinstance(traits["mustache"], bool):
        raise ValueError("character '%s' mustache must be boolean" % cid)
    if "hair_style" in traits and traits["hair_style"] not in HAIR_STYLES:
        raise ValueError("character '%s' unsupported hair_style '%s'" % (cid, traits["hair_style"]))
    if "primary_color" in traits:
        validate_color_ref(traits["primary_color"], palette, "character '%s' primary_color" % cid)
    if "accent_color" in traits:
        validate_color_ref(traits["accent_color"], palette, "character '%s' accent_color" % cid)
    eye_lead = traits.get("eye_leads_head", 1.0)
    if not isinstance(eye_lead, (int, float)) or not (0.0 <= float(eye_lead) <= 2.0):
        raise ValueError("character '%s' eye_leads_head out of range" % cid)
    allowed_props = set(PROCEDURAL_PROPS) | set(WEARABLE_PROPS)
    if prop_ids is not None:
        allowed_props |= set(prop_ids)
    for prop in traits.get("default_props", []):
        if prop not in allowed_props:
            raise ValueError("character '%s' unknown default prop '%s'" % (cid, prop))
    expressions = char.get("expressions", [])
    if not isinstance(expressions, list):
        raise ValueError("character '%s' expressions must be a list" % cid)
    for expr in expressions:
        if not isinstance(expr, dict):
            raise ValueError("character '%s' expression entries must be objects" % cid)
        if "brow" in expr and expr["brow"] not in BROW_CONTROLS:
            raise ValueError("character '%s' unknown brow '%s'" % (cid, expr["brow"]))
        if "mouth" in expr and expr["mouth"] not in MOUTH_CONTROLS:
            raise ValueError("character '%s' unknown mouth '%s'" % (cid, expr["mouth"]))
        if "gaze" in expr and expr["gaze"] not in GAZE_CONTROLS:
            raise ValueError("character '%s' unknown gaze '%s'" % (cid, expr["gaze"]))


def validate_prop(prop: Dict[str, Any], style: Dict[str, Any]) -> None:
    if not isinstance(prop, dict):
        raise ValueError("prop entry must be an object")
    pid = prop.get("id")
    if not isinstance(pid, str) or pid not in PROCEDURAL_PROPS:
        raise ValueError("prop id '%s' is not a procedural prop" % (pid,))
    if prop.get("kind") != "prop":
        raise ValueError("prop '%s' must have kind 'prop'" % pid)
    style_id = style.get("style_id")
    if prop.get("style_id") not in (None, style_id):
        raise ValueError(
            "prop '%s' style_id '%s' does not match style '%s'"
            % (pid, prop.get("style_id"), style_id)
        )
    palette = style["palette"]
    validate_color_ref(prop.get("color"), palette, "prop '%s' color" % pid)
    validate_color_ref(prop.get("accent_color"), palette, "prop '%s' accent_color" % pid)
    keys = prop.get("palette_keys", [])
    if not isinstance(keys, list) or not keys:
        raise ValueError("prop '%s' palette_keys must be a non-empty list" % pid)
    for key in keys:
        if not isinstance(key, str) or key not in PALETTE_KEYS:
            raise ValueError("prop '%s' palette key '%s' is not locked" % (pid, key))


def validate_library(
    lib_dir: str | Path, style: Dict[str, Any], require_sheets: bool = False
) -> Dict[str, Any]:
    """Validate every character/prop/manifest file in a library directory."""
    directory = Path(lib_dir)
    chars_dir = directory / "characters"
    props_dir = directory / "props"
    if not chars_dir.is_dir() or not props_dir.is_dir():
        raise ValueError("library missing characters/ or props/ directories")
    props: Dict[str, Dict[str, Any]] = {}
    for path in sorted(props_dir.glob("*.json")):
        prop = json.loads(path.read_text(encoding="utf-8"))
        validate_prop(prop, style)
        if prop["id"] != path.stem:
            raise ValueError("prop file name mismatch: %s vs %s" % (path.name, prop["id"]))
        props[prop["id"]] = prop
    chars: Dict[str, Dict[str, Any]] = {}
    for path in sorted(chars_dir.glob("*.json")):
        char = json.loads(path.read_text(encoding="utf-8"))
        validate_character(char, style, props.keys())
        if char["id"] != path.stem:
            raise ValueError("character file name mismatch: %s vs %s" % (path.name, char["id"]))
        chars[char["id"]] = char
    if not chars:
        raise ValueError("library has no characters")
    if len(BROW_CONTROLS) * len(MOUTH_CONTROLS) < 30:
        raise ValueError("face rig must expose at least 30 combinable emotions")
    manifest = None
    manifest_path = directory / "manifest.json"
    if manifest_path.is_file():
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        if manifest.get("style_id") not in (None, style.get("style_id")):
            raise ValueError("manifest style_id does not match style pack")
        listed_chars = set(manifest.get("character_ids") or [])
        listed_props = set(manifest.get("prop_ids") or [])
        if listed_chars and listed_chars != set(chars):
            raise ValueError("manifest character_ids out of sync with characters/")
        if listed_props and listed_props != set(props):
            raise ValueError("manifest prop_ids out of sync with props/")
    elif require_sheets:
        raise ValueError("manifest.json missing from library")
    sheets = directory / "sheets"
    if require_sheets:
        for cid in chars:
            sheet = sheets / ("%s_sheet.png" % cid)
            if not sheet.is_file() or sheet.stat().st_size < 1024:
                raise ValueError("missing rendered sheet for character '%s'" % cid)
    return {
        "characters": chars,
        "props": props,
        "manifest": manifest,
    }


# ---------------------------------------------------------------------------
# Helpers: PNG reference writer (stored deflate, readable by C++ engine)
# ---------------------------------------------------------------------------


def write_png_stored(path: str | Path, width: int, height: int, rgb: bytes) -> None:
    """Write a valid RGB PNG using stored deflate blocks (no zlib compress)."""
    if len(rgb) != width * height * 3:
        raise ValueError("rgb payload size mismatch")
    raw = bytearray()
    stride = width * 3
    for y in range(height):
        raw.append(0)
        raw.extend(rgb[y * stride : (y + 1) * stride])
    stream = bytearray(b"\x78\x01")
    offset = 0
    total = len(raw)
    while offset < total or total == 0:
        chunk = raw[offset : offset + 65535]
        offset += len(chunk)
        final = 1 if offset >= total else 0
        stream.append(final)
        stream.extend(struct.pack("<HH", len(chunk), (~len(chunk)) & 0xFFFF))
        stream.extend(chunk)
        if total == 0:
            break
    stream.extend(struct.pack(">I", zlib.adler32(bytes(raw)) & 0xFFFFFFFF))

    def chunk(kind: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(kind + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", crc)

    out = bytearray(b"\x89PNG\r\n\x1a\n")
    out.extend(chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)))
    out.extend(chunk(b"IDAT", bytes(stream)))
    out.extend(chunk(b"IEND", b""))
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(bytes(out))


# ---------------------------------------------------------------------------
# Library construction + sheet rendering
# ---------------------------------------------------------------------------


def _write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def _engine_sources() -> List[Path]:
    files = [CPP_DIR / "Makefile", CPP_DIR / "src" / "scene_render.cpp"]
    files.extend(sorted((CPP_DIR / "include").glob("*.hpp")))
    files.extend(sorted((CPP_DIR / "third_party").glob("*.hpp")))
    return [f for f in files if f.is_file()]


def _ensure_renderer() -> Path:
    if RENDER_BIN.is_file() and os.access(RENDER_BIN, os.X_OK):
        built = RENDER_BIN.stat().st_mtime
        newest = max((f.stat().st_mtime for f in _engine_sources()), default=0.0)
        if built >= newest:
            return RENDER_BIN
    res = subprocess.run(
        ["make", "-C", str(CPP_DIR), "bin/scene_render"],
        capture_output=True,
        text=True,
    )
    if res.returncode != 0:
        raise RuntimeError(
            "cpp_engine build failed:\n" + (res.stdout or "") + (res.stderr or "")
        )
    if not (RENDER_BIN.is_file() and os.access(RENDER_BIN, os.X_OK)):
        raise RuntimeError("scene_render binary missing after build: %s" % RENDER_BIN)
    return RENDER_BIN


def _style_file(style_dir: Path) -> Path:
    candidate = style_dir / "style.json"
    if candidate.is_file():
        return candidate
    if style_dir.is_file():
        return style_dir
    raise FileNotFoundError("style.json not found: %s" % style_dir)


def _write_sheet_scene(
    char_id: str, lib_dir: Path, scene_path: Path, compare_ref: Optional[str] = None
) -> None:
    scene: Dict[str, Any] = {
        "library": str(lib_dir.resolve()),
        "scenes": [
            {
                "id": "sheet",
                "duration": 1.0,
                "background": "studio",
                "ground": True,
                "characters": [
                    {
                        "character": char_id,
                        "x": 0.5,
                        "y": 0.85,
                        "scale": 1.0,
                    }
                ],
            }
        ],
    }
    _write_json(scene_path, scene)


def render_character_sheet(
    char_id: str,
    lib_dir: str | Path,
    style_dir: str | Path,
    out_png: str | Path,
    width: int = 1600,
    height: int = 1200,
    compare_ref: Optional[str] = None,
    compare_out: Optional[str] = None,
    time_sec: float = 0.5,
) -> Dict[str, Any]:
    """Render a 12-cell turnaround sheet or side-by-side compare PNG."""
    lib = Path(lib_dir)
    style_arg = Path(style_dir)
    style_file = _style_file(style_arg)
    style = load_style_definition(style_file)
    validation = validate_library(lib, style, require_sheets=False)
    if char_id not in validation["characters"]:
        raise ValueError("character '%s' not found in %s" % (char_id, lib))
    binary = _ensure_renderer()
    out_path = Path(out_png)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="artgen_sheet_") as tmp:
        tmp_dir = Path(tmp)
        scene_path = tmp_dir / "sheet_scene.json"
        _write_sheet_scene(char_id, lib, scene_path, compare_ref)
        base_cmd = [
            str(binary),
            "--scene", str(scene_path),
            "--scene-id", "sheet",
            "--style", str(style_file),
            "--library", str(lib.resolve()),
        ]
        if compare_ref:
            if not Path(compare_ref).is_file():
                raise FileNotFoundError("compare reference not found: %s" % compare_ref)
            target = Path(compare_out) if compare_out else out_path
            target.parent.mkdir(parents=True, exist_ok=True)
            cmd = base_cmd + [
                "--compare-ref", str(compare_ref),
                "--frame-out", str(target),
                "--width", str(width if width != 1600 else 540),
                "--height", str(height if height != 1200 else 960),
                "--time", str(time_sec),
            ]
            res = subprocess.run(cmd, capture_output=True, text=True)
            if res.returncode != 0:
                raise RuntimeError(
                    "scene_render compare failed: "
                    + ((res.stderr or res.stdout or "").strip())
                )
            if not target.is_file() or target.stat().st_size < 1024:
                raise RuntimeError("compare PNG was not produced: %s" % target)
            return {
                "character": char_id,
                "mode": "compare",
                "png": str(target),
                "compare_ref": str(compare_ref),
                "bytes": target.stat().st_size,
                "stdout": res.stdout.strip(),
            }
        cmd = base_cmd + [
            "--sheet-out", str(out_path),
            "--width", str(width),
            "--height", str(height),
        ]
        res = subprocess.run(cmd, capture_output=True, text=True)
        if res.returncode != 0:
            raise RuntimeError(
                "scene_render sheet failed: "
                + ((res.stderr or res.stdout or "").strip())
            )
        if not out_path.is_file() or out_path.stat().st_size < 1024:
            raise RuntimeError("sheet PNG was not produced: %s" % out_path)
        return {
            "character": char_id,
            "mode": "sheet",
            "png": str(out_path),
            "width": width,
            "height": height,
            "bytes": out_path.stat().st_size,
            "stdout": res.stdout.strip(),
        }


def build_starter_library(
    out_dir: str | Path,
    style_dir: str | Path,
    style_id: str = "toon-explainer",
    render_sheets: bool = True,
    compare_ref: Optional[str] = None,
    compare_out: Optional[str] = None,
) -> Dict[str, Any]:
    """Write the starter character/prop library and render sheets."""
    out = Path(out_dir)
    style_file = _style_file(Path(style_dir))
    style = load_style_definition(style_file)
    if style.get("style_id") != style_id:
        raise ValueError(
            "style pack style_id '%s' does not match requested '%s'"
            % (style.get("style_id"), style_id)
        )
    chars = starter_characters(style_id)
    props = starter_props(style_id)
    for char in chars.values():
        validate_character(char, style, props.keys())
    for prop in props.values():
        validate_prop(prop, style)
    if len(BROW_CONTROLS) * len(MOUTH_CONTROLS) < 30:
        raise ValueError("fewer than 30 combinable emotions")

    for cid, char in sorted(chars.items()):
        _write_json(out / "characters" / ("%s.json" % cid), char)
    for pid, prop in sorted(props.items()):
        _write_json(out / "props" / ("%s.json" % pid), prop)

    manifest: Dict[str, Any] = {
        "schema_version": LIBRARY_SCHEMA_VERSION,
        "style_id": style_id,
        "generated_by": "library_builder.py",
        "palette": dict(style["palette"]),
        "palette_keys": list(PALETTE_KEYS),
        "character_ids": sorted(chars),
        "prop_ids": sorted(props),
        "props": [
            {
                "id": pid,
                "name": props[pid]["name"],
                "file": "props/%s.json" % pid,
                "tags": list(props[pid].get("tags", [])),
            }
            for pid in sorted(props)
        ],
        "characters": [
            {
                "id": cid,
                "name": chars[cid]["name"],
                "file": "characters/%s.json" % cid,
                "sheet": "sheets/%s_sheet.png" % cid,
                "default_props": list(chars[cid]["traits"].get("default_props", [])),
                "tags": list(chars[cid].get("tags", [])),
            }
            for cid in sorted(chars)
        ],
        "combos": {
            "brow_controls": list(BROW_CONTROLS),
            "mouth_controls": list(MOUTH_CONTROLS),
            "gaze_controls": list(GAZE_CONTROLS),
            "brow_count": len(BROW_CONTROLS),
            "mouth_count": len(MOUTH_CONTROLS),
            "combinable_emotions": COMBINABLE_EMOTIONS,
            "villain_combo": {"brow": "angry", "mouth": "smile"},
        },
        "sheets": {},
        "version": LIBRARY_SCHEMA_VERSION,
    }
    _write_json(out / "manifest.json", manifest)

    rendered: List[Dict[str, Any]] = []
    if render_sheets:
        for cid in sorted(chars):
            sheet_path = out / "sheets" / ("%s_sheet.png" % cid)
            result = render_character_sheet(
                cid, out, style_file, sheet_path, width=1600, height=1200
            )
            rendered.append(result)
            manifest["sheets"][cid] = "sheets/%s_sheet.png" % cid
        if compare_ref:
            compare_path = (
                Path(compare_out)
                if compare_out
                else out / "sheets" / "compare.png"
            )
            if compare_path.is_dir():
                compare_path = compare_path / "compare.png"
            result = render_character_sheet(
                sorted(chars)[0],
                out,
                style_file,
                compare_path,
                compare_ref=str(compare_ref),
                compare_out=str(compare_path),
            )
            rendered.append(result)
            manifest["compare_sheet"] = str(
                Path(compare_path).resolve().relative_to(out.resolve())
                if Path(compare_path).resolve().is_relative_to(out.resolve())
                else compare_path
            )
        _write_json(out / "manifest.json", manifest)

    validation = validate_library(out, style, require_sheets=render_sheets)
    return {
        "style_id": style_id,
        "out_dir": str(out),
        "characters": sorted(chars),
        "props": sorted(props),
        "sheets": dict(manifest["sheets"]),
        "combos": manifest["combos"],
        "rendered": rendered,
        "manifest": manifest,
        "validation": {
            "characters": len(validation["characters"]),
            "props": len(validation["props"]),
        },
    }


# ---------------------------------------------------------------------------
# Deterministic archive + adapter sync
# ---------------------------------------------------------------------------


def _archive_members(lib_dir: Path) -> List[Tuple[str, Path]]:
    members: List[Tuple[str, Path]] = []
    for path in sorted(lib_dir.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(lib_dir).as_posix()
        if rel.endswith(".tar.gz") or path.name.startswith("."):
            continue
        members.append((rel, path))
    return members


def pack_library(style_id: str, lib_dir: str | Path, out_path: str | Path) -> str:
    """Create a deterministic ``<style_id>_library.tar.gz`` archive."""
    lib = Path(lib_dir)
    target = Path(out_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    buf = io.BytesIO()
    with gzip.GzipFile(fileobj=buf, mode="wb", mtime=0, filename="") as gz:
        with tarfile.open(fileobj=gz, mode="w", format=tarfile.PAX_FORMAT) as tar:
            for rel, path in _archive_members(lib):
                data = path.read_bytes()
                info = tarfile.TarInfo(name=rel)
                info.size = len(data)
                info.mtime = 0
                info.uid = 0
                info.gid = 0
                info.uname = ""
                info.gname = ""
                info.mode = 0o644
                tar.addfile(info, io.BytesIO(data))
    target.write_bytes(buf.getvalue())
    return str(target)


def extract_library_archive(archive: str | Path, out_dir: str | Path) -> List[str]:
    """Safely extract a library tar.gz, rejecting traversal/member escapes."""
    out = Path(out_dir).resolve()
    out.mkdir(parents=True, exist_ok=True)
    extracted: List[str] = []
    with tarfile.open(archive, "r:gz") as tar:
        for member in tar.getmembers():
            if not member.isfile():
                continue
            rel = member.name.replace("\\", "/")
            if rel.startswith("/") or ".." in Path(rel).parts:
                raise ValueError("unsafe archive member: %s" % member.name)
            target = (out / rel).resolve()
            if out not in target.parents and target != out:
                raise ValueError("archive member escapes destination: %s" % member.name)
            target.parent.mkdir(parents=True, exist_ok=True)
            src = tar.extractfile(member)
            if src is None:
                continue
            target.write_bytes(src.read())
            extracted.append(rel)
    return sorted(extracted)


def library_remote_names(style_id: str) -> Tuple[str, str]:
    sid = _slug(style_id)
    return sid + "_library.tar.gz", sid + "_manifest.json"


def save_library_pack(style_id: str, lib_dir: str | Path, adapter: Any) -> Dict[str, Any]:
    """Pack and upload a library pack + manifests to ``video_library``."""
    lib = Path(lib_dir)
    manifest_path = lib / "manifest.json"
    if not manifest_path.is_file():
        raise FileNotFoundError("manifest.json not found in %s" % lib)
    tar_name, manifest_name = library_remote_names(style_id)
    with tempfile.TemporaryDirectory(prefix="artgen_libpack_") as tmp:
        archive = pack_library(style_id, lib, Path(tmp) / tar_name)
        up_tar = adapter.upload_file(
            "video_library", archive, tar_name, "application/gzip"
        )
        up_manifest = adapter.upload_file(
            "video_library", str(manifest_path), manifest_name, "application/json"
        )
        up_alias = adapter.upload_file(
            "video_library", str(manifest_path), "manifest.json", "application/json"
        )
    for name, res in (
        ("archive", up_tar),
        ("manifest", up_manifest),
        ("alias", up_alias),
    ):
        if not (isinstance(res, dict) and res.get("ok", True)):
            raise RuntimeError("library %s upload failed: %r" % (name, res))
    return {
        "style_id": _slug(style_id),
        "workspace": "video_library",
        "archive_name": tar_name,
        "manifest_name": manifest_name,
        "archive": up_tar,
        "manifest": up_manifest,
        "alias_manifest": up_alias,
    }


def load_library_pack(style_id: str, out_dir: str | Path, adapter: Any) -> Dict[str, Any]:
    """Download and safely extract a library pack from ``video_library``."""
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    tar_name, manifest_name = library_remote_names(style_id)
    with tempfile.TemporaryDirectory(prefix="artgen_libload_") as tmp:
        archive = Path(tmp) / tar_name
        dl_tar = adapter.download_file("video_library", tar_name, str(archive))
        if not isinstance(dl_tar, dict) or not dl_tar.get("found", True):
            raise FileNotFoundError("library pack not found in video_library: %s" % tar_name)
        dl_manifest = adapter.download_file(
            "video_library", manifest_name, str(out / "manifest.json")
        )
        if not isinstance(dl_manifest, dict) or not dl_manifest.get("found", True):
            # Archive itself includes manifest.json; extraction restores it.
            (out / "manifest.json").unlink(missing_ok=True)
        members = extract_library_archive(archive, out)
    manifest_path = out / "manifest.json"
    if not manifest_path.is_file():
        raise FileNotFoundError("manifest.json missing after extracting library pack")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    return {
        "style_id": _slug(style_id),
        "workspace": "video_library",
        "out_dir": str(out),
        "members": members,
        "manifest": manifest,
        "downloads": {"archive": dl_tar, "manifest": dl_manifest},
    }


def main(argv: Optional[list] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Build a reusable style-locked character & prop library."
    )
    parser.add_argument("--style-id", default="toon-explainer")
    parser.add_argument("--out-dir", default=None)
    parser.add_argument("--style-dir", default=None, help="Style directory or style.json path")
    parser.add_argument("--render-sheets", dest="render_sheets", action="store_true", default=True)
    parser.add_argument("--no-sheets", dest="render_sheets", action="store_false")
    parser.add_argument("--compare-ref", default=None)
    parser.add_argument("--compare-out", default=None)
    parser.add_argument("--pack-out", default=None, help="Optional .tar.gz output path")
    args = parser.parse_args(argv)
    style_id = _slug(args.style_id)
    style_dir = Path(args.style_dir) if args.style_dir else Path("styles") / style_id
    out_dir = Path(args.out_dir) if args.out_dir else Path("library") / style_id
    try:
        result = build_starter_library(
            out_dir,
            style_dir,
            style_id=style_id,
            render_sheets=args.render_sheets,
            compare_ref=args.compare_ref,
            compare_out=args.compare_out,
        )
        if args.pack_out:
            pack_library(style_id, out_dir, args.pack_out)
    except (
        StyleExtractionError,
        ValueError,
        OSError,
        RuntimeError,
        json.JSONDecodeError,
    ) as exc:
        print("LIBRARY_BUILDER_FAIL: %s" % exc, file=sys.stderr)
        return 1
    print(
        "LIBRARY_BUILDER_OK style_id=%s characters=%d props=%d sheets=%d "
        "emotions=%d out=%s"
        % (
            style_id,
            len(result["characters"]),
            len(result["props"]),
            len(result["sheets"]),
            COMBINABLE_EMOTIONS,
            result["out_dir"],
        )
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
