# ARTGEN Video Studio

Private, standalone runtime for the ARTGEN Video Studio. It owns the video
pipeline, its C++ frame engine, narration/alignment helpers, style and library
data, and the SaaS adapter layer that persists video artifacts under
`ARTGEN_VIDEO_OS/` instead of mixing them with `ARTGEN_OS`.

This repo is one of the studios in the ARTGEN split:

| Studio | Repo | Role |
|---|---|---|
| Central Bridge | `ARTGEN25/artgen-ops` (`workspace-bridge` Brain + `artgen-gateway`) | control plane, ledger, dispatch, status |
| Coding Studio | `ARTGEN25/artgen-factory` | generic build/runner workflows |
| **Video Studio** | **`ARTGEN25/artgen-video-studio`** | **video pipelines, audio, styles, library** |
| Browser Studio | `ARTGEN25/artgen-browser-studio` | browser sessions, control plane, stream UI |

## Status — Phase V0 → V5 100% COMPLETE

All roadmap phases are implemented and CI-covered: V0 foundation/adapters,
V1 C++ procedural engine, V2 style extractor + reusable library, V3 script/
audio/SFX/captions, V4 contact-sheet visual critic + async edit/build flow,
and **V5 Channel Skill Packs** (`src/skill_pack.py` +
`skills/toon-explainer/{skill.json,SKILL.md}`, `--channel <id>` and
`[CHANNEL:<slug>]` topic tag in `src/pipeline.py`, compact skill prompt
injection into opencode CLI script generation and Vision critic, and
deterministic/Layer-A fallbacks). CI runs `tests/test_v0_foundation.py`
through `tests/test_v5_channel_skills.py`; the gateway keeps the same 7
`video-studio.yml` dispatch inputs.

## Repository layout

```
cpp_engine/          C++17/OpenMP frame probe engine (pipes RGBA into ffmpeg)
  Makefile
  src/probe_main.cpp
src/
  video_audio.py     narration -> voice.mp3 + words.json (edge-tts + BGM ducking)
  style_extractor.py V2: visual style extraction
  library_builder.py V2: reusable asset library builder
  script_director.py V3/V5: topic + compact SKILL.md -> script + cenas.md
  audio_aligner.py   V3: word/scene alignment
  sfx_synth.py       V3: sound effects and beds
  visual_critic.py   V4/V5: contact-sheet critic + compact skill Vision prompt
  skill_pack.py      V5: Channel Skill Pack build/validate/tar prompt budget
  pipeline.py        V5: --channel + [CHANNEL:] tag, skill pack, async stages
adapters/            SaaS adapter contract + Brain/local implementations
styles/              extracted style packs (02_STYLES mirror)
library/             reusable asset library records (03_LIBRARY mirror)
skills/              channel skill packs (V5: toon-explainer/{skill.json,SKILL.md})
tests/               deterministic foundation tests (no network)
.github/workflows/   ci.yml + video-studio.yml (7-input gateway contract)
```

## Workspace isolation

Video artifacts never touch `ARTGEN_OS/04_DATA_OUTPUTS`. The seven explicit
`video_*` workspace keys map 1:1 onto `ARTGEN_VIDEO_OS/` folders:

| Workspace key | `ARTGEN_VIDEO_OS` folder |
|---|---|
| `video_references` | `01_REFERENCES` |
| `video_styles` | `02_STYLES` |
| `video_library` | `03_LIBRARY` |
| `video_checkpoints` | `04_CHECKPOINTS` |
| `video_previews` | `05_PREVIEWS` |
| `video_finals` | `06_FINALS` |
| `video_logs` | `07_LOGS` |

The isolated ledger spreadsheet is `ARTGEN_Video_Ledger` (tabs `Video_Runs`,
`Style_Packs`, `Asset_Library`, `Credit_Ledger`).

## SaaS adapter contract

`adapters/base.py` defines `VideoAdapter` with the methods every backend must
provide:

```python
upload_file(workspace, local_path, remote_name, mime_type="application/octet-stream", task_id="", run_id="")
download_file(workspace, remote_name, dest)
upload_checkpoint(task_id, path, remote_name=None)
upload_preview(task_id, path, remote_name=None)
upload_final(task_id, path, remote_name=None)
emit_stage(payload)
emit_task_result(payload)
emit_log(payload)
consume_credit(site_name, amount=1)
quota_check(stage, payload=None)
```

- **`adapters/artgen_bridge.py`** — production. Talks to the Apps Script Brain
  via `APPS_SCRIPT_URL`/`APPS_SCRIPT_TOKEN`, passes explicit `workspace=video_*`
  keys so the Brain resolves them under `ARTGEN_VIDEO_OS`, retries four
  attempts (`3s -> 7s -> 15s`) on transport failure, HTTP 429/5xx, or
  `retryable`/`ERR_BUSY`, and scrubs tokens (`<masked>`) and URLs (`<url>`)
  from all diagnostics.
- **`adapters/local_adapter.py`** — filesystem mode under `$VIDEO_LOCAL_ROOT`
  (default `~/.artgen_video_os`) with the same seven folder layout,
  `07_LOGS/events.jsonl`, `credit_ledger.json` and `quota_state.json`.
- `adapters.get_adapter()` selects `bridge` when Apps Script env is present,
  else `local` (or explicit `VIDEO_ADAPTER=bridge|local`).

## C++ engine

`cpp_engine/src/probe_main.cpp` is the V0 foundation binary: it fills RGBA
frames in parallel with OpenMP and pipes them into `ffmpeg` (libx264,
yuv420p, faststart) to emit a valid 1-second MP4 verified by `ffprobe`.

```bash
make -C cpp_engine
./cpp_engine/bin/video_probe --out out/probe.mp4 --seconds 1
ffprobe -v error -show_entries format=duration -of default=nw=1:nk=1 out/probe.mp4
```

## Workflow contract

`.github/workflows/video-studio.yml` exposes exactly seven dispatch inputs and
is routed by the gateway for mode `VIDEO_STUDIO`:

```yaml
task_id, topic, format, raw_folder, stage, resume_ckpt, auto_approve
```

The workflow runs the deterministic V0 pipeline and reports through
`adapters/artgen_bridge.py`: it uploads checkpoints/previews to the
`video_checkpoints`/`video_previews` workspaces and posts `VIDEO_STAGE` and
`TASK_RESULT` events to the Brain. Secrets required in this repo:
`APPS_SCRIPT_URL`, `APPS_SCRIPT_TOKEN`; optional `OPENCODE_MODEL` (default
`opencode/deepseek-v4.1-flash-free`). The workflow attempts a fail-soft
`opencode` CLI install; script/critic calls use `opencode` only and fall back
deterministically when it is unavailable or disabled with
`ARTGEN_DISABLE_OPENCODE=1` in tests.

## Local checks

```bash
make -C cpp_engine
python3 -m py_compile src/*.py adapters/*.py tests/*.py
python3 tests/test_v0_foundation.py
python3 tests/test_v5_channel_skills.py
# CI runs test_v0_foundation .. test_v5_channel_skills (V0-V5)
```
