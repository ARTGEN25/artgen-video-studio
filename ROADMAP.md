# Video Studio Roadmap

## Current state — Phase V5 COMPLETE (Channel Skill Packs; V0 → V5 100% COMPLETE)

- Independent private repo `ARTGEN25/artgen-video-studio` with CI
  (`.github/workflows/ci.yml`) and the 7-input runner workflow
  (`.github/workflows/video-studio.yml`: `task_id`, `topic`, `format`,
  `raw_folder`, `stage`, `resume_ckpt`, `auto_approve`).
- **Phase V5 COMPLETE** — reusable Channel Skill Packs + compact opencode-only
  CLI script & Vision integration (`V0 → V5 100% COMPLETE`):
  - `src/skill_pack.py` + `skills/toon-explainer/{skill.json,SKILL.md}`:
    one reusable pack per channel bundling `style_id` + `style.json` (locked
    10-key palette/stroke/shading/camera), library manifest summary (exact
    allowed characters `guard`, `inventor`, `narrator_host`; props
    `briefcase`, `magnifying_glass`, `coin`, `chart_card`; 7 brows × 8
    mouths = 56 faces + gazes), camera `curves`, `voice` (`edge-tts`
    `rate=+14%`), `caption` (`<=4 words`, `MarginV=520`), `script_rules`
    (`<=90 words`, `Hook->Tension->Twist`), and `critic_learnings`
    loaded/updated from the `learnings/video.md` pattern; strict
    `SKILL.md <= 10 KB` prompt budget (built pack 1,565 bytes); optional
    critic learning updates; `save_channel_skill`/`load_channel_skill`
    round-trip `<channel>_skill.tar.gz` through the `video_styles` workspace
    (`02_STYLES`).
  - `src/pipeline.py`: `--channel <id>` (default `toon-explainer`), optional
    `[CHANNEL:<slug>]` topic tag and `channel:<slug>` `raw_folder` tag parsed
    out before speech/telemetry; loads the Channel Skill Pack at the start of
    `edit_only`/`all` (bundled `skills/<channel_id>` or adapter restore, with
    `discovery_steps=0`), skips style extraction entirely, passes compact
    `SKILL.md` to script + critic, auto-enables opencode script + Vision
    critic when the `opencode` CLI is on PATH and not disabled (respects
    `--no-vision`/quota, falls back to deterministic/Layer A), and records
    `channel_id`, `skill_pack` and `script_source` in telemetry and
    `TASK_RESULT`; the 7 workflow inputs stay unchanged.
  - `src/script_director.py`: `--skill-md` injects the compact skill digest
    into a token-capped prompt (`SKILL_PROMPT_CHAR_BUDGET=4200`,
    `LLM_PROMPT_CHAR_BUDGET=7000`); `opencode run --auto --model
    ${OPENCODE_MODEL:-opencode/deepseek-v4.1-flash-free}` with `</dev/null`
    and a bounded timeout generates `historia.md` + `cenas.md` with validated
    varied library beats, props, camera curves and expression bounce, with
    graceful deterministic fallback on missing/disabled/error CLI calls.
  - `src/visual_critic.py`: `--skill-md` adds a compact skill digest to the
    Animation Director prompt (`VISION_PROMPT_CHAR_BUDGET=7500`) alongside
    `contact_sheet.png` + `estilo.md`; optional Layer B opencode CLI review
    (`--vision`, `--file contact_sheet.png`, `</dev/null`, bounded timeout),
    max 2 repair rounds, Layer A fallback whenever opencode is unavailable or
    disabled.
  - `tests/test_v5_channel_skills.py`: skill pack build/validate + `SKILL.md`
    budget + adapter tar round-trip + learnings/prompt checks, `[CHANNEL:]`
    tag parsing, and two-topic E2E (`1959 Cacareco rhino election`,
    `1932 Australia Emu War`) via `pipeline.py --stage all --adapter local`
    producing two 1080x1920 H.264/AAC MP4s with identical locked palette,
    reusable `inventor`/`guard` library and `discovery_steps=0`; wired into
    CI alongside V0–V4.
- **Phase V4 COMPLETE** — Contact-Sheet Multi-Agent Visual Critic + full
  async `edit_only -> WAITING_APPROVAL -> build_only` pipeline:
  - `src/visual_critic.py`: builds one compact labeled `contact_sheet.png`
    grid (mid-scene keyframe + zoomed character crop per scene_id) from
    rendered scene segments or draft MP4 + `scenes.json`; Layer A
    deterministic pixel checks ($0: flat/blank RGB variance, start/mid/end
    motion MAD, locked-palette distance) plus optional Layer B opencode CLI
    Animation Director (`--vision` + `opencode`, skipped offline/CI when
    unavailable or disabled);
    `critic_report.json` (`passed`, `rounds_used <= 2`, `failed_scene_ids`,
    `suggested_fixes`); bounded max-2-round repair applies expression/camera
    boost or fallback preset and calls `render_pipeline.py --scene-id <bad>`
    to re-render ONLY failed segments (passing segments stay byte-identical).
  - `src/pipeline.py`: full async orchestrator with `edit_only`,
    `build_only`, `all`/`auto_approve`; progress `1/4: style_and_script`,
    `2/4: draft_and_critic`, `3/4: restore_checkpoint`,
    `4/4: final_render`; loads style/library via adapter or bundled
    `toon-explainer`; custom `raw_folder/voz.wav` or edge-tts +14% (with
    deterministic offline fallback); script_director + audio_aligner snap +
    sfx_synth + captions; 540x960 / 960x540 draft + critic -> preview +
    `ckpt_<task>.tar.gz` + `contact_sheet.png` + `cenas.md` uploads and
    `TASK_RESULT awaiting_approval` with `approval_id`/telemetry; `build_only`
    restores checkpoint, runs `script_director.py --parse-cenas` (0 LLM
    tokens, honors manual `cenas.md` edits), snaps words and renders final
    1080x1920 / 1920x1080 @24fps + AAC + burned captions with ffprobe
    `video=1/audio=1` verification and final contact-sheet sanity check,
    uploads `video_<task>.mp4` + run log and posts `TASK_RESULT DONE`
    (`gpu_route=cpp_procedural`, `cache_hits`, `rounds_used`).
  - `.github/workflows/video-studio.yml`: preserves the exact 7 dispatch
    inputs, compiles `cpp_engine`, installs runtime Python deps (`edge-tts`,
    `Pillow`), attempts a fail-soft `opencode` CLI install, passes optional
    `OPENCODE_MODEL` (default `opencode/deepseek-v4.1-flash-free`), masks
    tokens/URLs, calls `src/pipeline.py --adapter bridge`, and reports an
    honest failure `TASK_RESULT` under `if: always()` when a step crashes
    before the pipeline can report.
  - `tests/test_v4_critic_workflow.py`: selective critic repair proof
    (corrupt scene 2 replaced, scenes 1/3 hash+mtime untouched, passed in
    <=2 rounds), full async edit_only -> edit `cenas.md` -> build_only E2E
    with zero build LLM calls, 1080x1920 h264+aac ffprobe and events checks,
    plus workflow YAML 7-input contract validation; wired into CI.
- **Phase V3 COMPLETE** — Script Director, tight voice/word sync, code SFX,
  center-safe captions and full audio+caption mux:
  - `src/script_director.py`: deterministic viral Shorts structure
    (`historia.md` <=90 words: absurd hook with place+year in 0–2.5s,
    escalating "But" problem, surprise twist payoff), editable micro-beat
    table `cenas.md` (`1.2s–3.0s`: beat_id | time_start | time_end |
    spoken_text | character | brow | mouth | gaze | prop | camera_curve |
    sfx_cue), strict `validate_against_library` against
    `library/<style>/manifest.json`, optional opencode-only LLM hook, and
    zero-LLM `--parse-cenas` round-trip back into `scenes.json`.
  - `src/audio_aligner.py`: Path A edge-tts `--rate +14%`; Path B
    `--voice-file` upload; dead-pause trimming (>0.12s) via pure-Python WAV
    or ffmpeg; emits `voice.wav` + `words.json` (`{word,start,end}`) with
    faster-whisper/whisper when installed else deterministic energy/
    speech-region forced aligner; `snap_scenes_to_words` snaps scene
    boundaries, expression bounce keyframes and `sfx_cue` timestamps to
    exact word timestamps and locks total duration to audio duration.
  - `src/sfx_synth.py`: pure stdlib (`math`/`wave`/`struct`) synthesis of
    `soft_whoosh`, `subtle_pop`, `tick_pulse`, `reveal_chime` + warm
    `ambient_bed`; mixes foreground voice + synced cues + ducked bed
    (numerically verified <= -22 dB below voice RMS) into
    `final_audio.wav`/`.m4a` with stems + `mix_report.json`.
  - `src/captions.py`: `.ass` from `words.json`, strict <=4 words per
    caption group respecting punctuation/beat splits, word-level `\kf`
    karaoke with style.json accent color highlight, center-safe
    Alignment=2 / MarginV>=500 / MarginL/R>=120 on 1080x1920.
  - `src/render_pipeline.py`: `--audio` + `--captions` mux/burn-in (`ass=`
    filter, AAC 160k, `apad`+`-shortest`) with ffprobe `video=1` + `audio=1`
    verification reported in `streams`.
  - `tests/test_v3_audio_script_sfx.py`: script/parse-cenas validation,
    synthetic WAV trim + words + word-exact snap, all 4 cues + bed ducking
    RMS proof, <=4-word/MarginV ASS checks, and a full 3-scene
    1080x1920@24fps narrated + SFX + captioned MP4 ffprobe check; CI runs
    V0 + V1 + V2 + V3.
- **Phase V2 COMPLETE** — Style Extractor + reusable Character & Prop Library:
  - `src/style_extractor.py` deterministically analyses reference MP4s or
    frame images (ffmpeg sampling at 2 fps, shot-cut delta analysis, camera
    drift + stroke/light extraction) and writes strict `style.json` (10-key
    locked palette matching `palette.hpp`, outer/inner stroke ratio 2.5–3.0x,
    `light_angle_deg`, `toon_tones=3`, `floor_shadow=true`, hook/median cut
    cadence, pan/zoom drift) plus `estilo.md` (`Cores`, `Traço`, `Luz`,
    `Câmera`, `Cortes`). Ships the starter `styles/toon-explainer/` preset
    (vibrant 2D Toon-on-3D Explainer palette, outer 6 px / inner 2 px,
    light angle 49°, hook cut 1.2 s) and `save_style_pack`/`load_style_pack`
    around the `video_styles` workspace (`02_STYLES`).
  - `cpp_engine/include/rig.hpp` upgraded with declarative traits (`outfit`
    coat/vest/tie/collar, `hat` bowler/cap/helm/none, `glasses`
    round/square/none, `mustache`, `hair_style`, palette-constrained
    `primary_color`/`accent_color`), independent face controls (`brow` 7,
    `mouth` 8, `gaze` 4, `eye_leads_head`, 3–4 s auto-blink, bounce pop-ins,
    villain combo = angry brow + smile mouth) and held procedural props.
  - New `cpp_engine/include/props.hpp` (briefcase, magnifying_glass, coin,
    chart_card, scroll, microphone rendered with active strokes/toon
    shading/floor shadow), `cpp_engine/include/png.hpp` (dependency-free PNG
    writer/reader), and scene-level `props[]` in `include/scene.hpp`.
  - `cpp_engine/src/scene_render.cpp` adds `--style`, `--library`,
    `--frame-out`, `--sheet-out` (12-cell 1600x1200 expression + 3/4
    turnaround sheet), `--compare-ref` side-by-side comparison PNG at
    matching scale, and `--time`; `src/render_pipeline.py` passes optional
    `--style`/`--library` to per-scene tasks.
  - `src/library_builder.py` + starter `library/toon-explainer/`: 3 characters
    (`inventor`, `narrator_host`, `guard`) and 4 props (`briefcase`,
    `magnifying_glass`, `coin`, `chart_card`) with strict palette validation
    (`7 brows × 8 mouths = 56` combinable emotions), rendered sheet PNGs via
    `bin/scene_render`, and deterministic tar.gz `save_library_pack`/
    `load_library_pack` through the `video_library` workspace (`03_LIBRARY`).
  - `tests/test_v2_style_library.py` covers extraction from synthetic
    references (MP4 in CI), style adapter round-trip, library validation +
    off-palette rejection, non-flat sheet and compare PNGs, library pack
    round-trip, and a 2-scene V2 animated MP4 (`inventor` + `guard` + props +
    villain combo) verified by ffprobe; CI runs V0 + V1 + V2 tests.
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

## Phase status

**V0 → V5 100% COMPLETE.** All phases are implemented, committed on `main`
and covered by `.github/workflows/ci.yml` (`test_v0_foundation.py` through
`test_v5_channel_skills.py`). The 7-input `workflow_dispatch` gateway contract
remains unchanged; channel selection rides inside the existing `topic`
(`[CHANNEL:<slug>] ...`) or `raw_folder` (`channel:<slug>`) inputs.
