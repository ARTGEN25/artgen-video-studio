# Video Studio Roadmap

## Current state — Phase V0 (studio split foundation)

- Independent private repo `ARTGEN25/artgen-video-studio` with CI
  (`.github/workflows/ci.yml`) and the 7-input runner workflow
  (`.github/workflows/video-studio.yml`: `task_id`, `topic`, `format`,
  `raw_folder`, `stage`, `resume_ckpt`, `auto_approve`).
- C++17/OpenMP frame engine (`cpp_engine/`) compiles to `video_probe` and
  pipes parallel RGBA frames into `ffmpeg`, producing a `ffprobe`-verified MP4.
- Clean modular Python foundation under `src/`: adapted `video_audio.py`
  (edge-tts narration + `words.json` + BGM ducking) plus `style_extractor`,
  `library_builder`, `script_director`, `audio_aligner`, `sfx_synth`,
  `visual_critic`, and `pipeline`.
- Video data isolated under Drive `ARTGEN_VIDEO_OS/` (7 folders:
  `01_REFERENCES` … `07_LOGS`) + `ARTGEN_Video_Ledger` (4 tabs:
  `Video_Runs`, `Style_Packs`, `Asset_Library`, `Credit_Ledger`). Brain exposes
  only seven explicit `video_*` workspace keys; `ARTGEN_OS/04_DATA_OUTPUTS`
  stays at its original `7/7` folders.
- SaaS adapter layer: `adapters/base.py` contract,
  `adapters/artgen_bridge.py` (Brain workspaces, 4-attempt `ERR_BUSY` retry,
  masked tokens/URLs) and `adapters/local_adapter.py` (filesystem mode).
- Brain routes `VIDEO_STUDIO` dispatch, storyboard `approve_stage`
  (`approve-video`), GitHub run verification and queue reconciliation to
  `GH_VIDEO_REPO` (`artgen-video-studio`).

## Next milestones

### V1 — `cpp_engine` real render engine
- Expand `cpp_engine` from the V0 frame probe into the production compositor:
  scene layers, text/caption rasterization, transitions, motion graphics.
- Keep piping raw frames into `ffmpeg`; add deterministic frame checksums and
  golden-frame tests.
- Add per-stage timing and memory telemetry to `07_LOGS`.

### V2 — `style_extractor` + `library_builder`
- Extract reusable style packs (palette, typography, pacing, layout presets)
  from reference assets into `styles/` and `video_styles` (`02_STYLES`).
- Build a searchable asset library under `library/` and `video_library`
  (`03_LIBRARY`), recording provenance and credit usage in `Style_Packs` /
  `Asset_Library`.

### V3 — `script_director` + `audio_aligner` + `sfx_synth`
- `script_director`: topic + style pack -> hook/body/CTA script and scene
  storyboard.
- `audio_aligner`: align `words.json` to scene cuts and beat markers, emit
  caption timing.
- `sfx_synth`: procedural beds/whooshes and per-transition SFX mixed under
  narration (`video_audio.py` ducking path).

### V4 — `visual_critic` contact sheets + async preview/final
- `visual_critic`: build contact sheets from rendered frames, score
  readability/contrast/composition, gate before final upload.
- Async two-stage render: low-res preview (`05_PREVIEWS`) + approval gate,
  then final `1080x1920` vertical (or `1920x1080` horizontal) upload to
  `06_FINALS` (`video_finals`).

### V5 — Channel Skill Packs
- Ship channel-specific skill packs under `skills/` (tone, cadence, visual
  grammar, CTA patterns, compliance checklists) selectable per task.
- Skills become versioned assets in `02_STYLES`/`03_LIBRARY` and are surfaced
  to the Brain via the `video-studio` workflow inputs without breaking the
  7-input gateway contract.
