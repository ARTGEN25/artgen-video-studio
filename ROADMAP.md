# Video Studio Roadmap

## Current state — Phase V1 COMPLETE (procedural scene engine)

- Independent private repo `ARTGEN25/artgen-video-studio` with CI
  (`.github/workflows/ci.yml`) and the 7-input runner workflow
  (`.github/workflows/video-studio.yml`: `task_id`, `topic`, `format`,
  `raw_folder`, `stage`, `resume_ckpt`, `auto_approve`).
- **Phase V1 COMPLETE** — self-contained C++17/OpenMP procedural 2D/2.5D
  cartoon engine under `cpp_engine/`:
  - `include/palette.hpp` locked 10-key cartoon palette (`bg_top`,
    `bg_bottom`, `midground`, `ground`, `primary`, `secondary`, `accent`,
    `skin`, `outline`, `shadow`) with strict `#RRGGBB` + key validation.
  - `include/easing.hpp` `linear`, cubic `ease_in_out`, `pico_suave`,
    overshoot+settle `bounce`, `spring`, and non-static `continuous_camera(t)`.
  - `include/rasterizer.hpp` analytical SDF anti-aliased RGBA framebuffer:
    circles, rounded rects, capsules/limbs, polygons, bezier/arc strokes,
    variable outer/inner strokes, 3-tone toon shading by `light_angle_deg`,
    and automatic floor/contact shadows.
  - `include/camera.hpp` 2.5D parallax layers (`backdrop 0.2x`,
    `midground 0.5x`, foreground `1.0x`) with zoom/pan/subtle shake.
  - `include/rig.hpp` modular cartoon character rig (front/3-4 yaw, coat/tie/
    hat props, gesture arms, separated gaze eyes + blink every 3.4s, brows,
    combinable mouths, 7 expressions with `bounce` pop-ins).
  - `include/text.hpp` 5x7 block-font caption rasterizer on rounded cards;
    `include/scene.hpp` layered scene compositor with backdrop/midground/
    ground, motion graphics, expression sequences and fade/slide/zoom/wipe
    transitions; `third_party/json_min.hpp` dependency-free JSON parser.
  - `src/scene_render.cpp` builds `bin/scene_render` (`g++ -std=c++17 -O3
    -fopenmp`), validates scenes, renders OpenMP frame batches to raw RGBA
    piped into `ffmpeg` (`libx264`, `yuv420p`).
  - `src/render_pipeline.py` per-scene parallel orchestrator (compile-if-
    needed, bounded by `os.cpu_count()`, `--scene-id` single-scene rerender,
    controlled draft `540x960` and final `1080x1920@24fps` concatenation).
  - `tests/test_v1_cpp_engine.py` verifies easing/palette/rasterizer/rig/
    scenes, strict palette rejection, ffprobe h264/1080x1920/24fps/duration,
    non-flat frames + multiple transitions, benchmark timing, and single-scene
    rerender isolation; CI compiles all targets and runs V0 + V1 tests.
- V0 foundation retained: C++ probe `bin/video_probe`, modular Python `src/`
  (`video_audio`, `style_extractor`, `library_builder`, `script_director`,
  `audio_aligner`, `sfx_synth`, `visual_critic`, `pipeline`), Drive
  `ARTGEN_VIDEO_OS/` 7 folders + `ARTGEN_Video_Ledger` 4 tabs, Brain's seven
  explicit `video_*` workspace keys, SaaS adapter layer
  (`adapters/base.py`, `artgen_bridge.py`, `local_adapter.py`) and Brain
  dispatch/approval/verification routing to `GH_VIDEO_REPO`
  (`artgen-video-studio`).

## Next milestones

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
