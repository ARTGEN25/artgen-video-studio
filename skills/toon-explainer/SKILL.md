# Channel Skill Pack: toon-explainer

Style: `toon-explainer` (Toon Explainer) - reusable 0-discovery pack; locked palette.
## Visual lock
- Palette: bg_top=#7EC8E3 bg_bottom=#F7D9A8 midground=#5DA9A6 ground=#3F6B57 primary=#F26B4E secondary=#2E4057 accent=#FFD166 skin=#F2B48C outline=#1B1B24 shadow=#24313F
- Stroke: outer 6.0px / inner 2.0px; toon tones 3; light 49.0 deg; floor shadow True.
- Camera: pan 1.2%/s zoom 3.5%/s; cuts hook 1.2s median 2.4s.
## Library (reusable, 0 discovery)
- Characters: guard, inventor, narrator_host
- Props: briefcase, chart_card, coin, magnifying_glass
- Faces: 7 brows [neutral, happy, angry, raised, sad, suspicious, worried] x 8 mouths [neutral, smile, open_shock, frown, smirk, villain_grin, talk_a, talk_o] = 56 combos; gazes [center, left, right, up].
## Camera curves
- drift_up(z=1.04 px=0.000 py=-0.020); hold(z=1.00 px=0.000 py=0.000); pan_left(z=1.03 px=-0.025 py=0.000); pan_right(z=1.03 px=0.025 py=0.000); slow_push(z=1.06 px=0.000 py=0.000); zoom_in(z=1.10 px=0.000 py=0.000); zoom_out(z=1.00 px=0.000 py=0.000)
## Voice & captions
- Voice: edge-tts rate +14%, max pause 120ms, fallback synthetic.
- Captions: <=4 words, Alignment=2, MarginV=520, MarginL/R=140/140, uppercase.
## Script rules
- <=90 words; Hook->Tension->Twist; hook <=2.5s; beats 1.2-3.0s.
## Critic learnings
- Keep the lead character inside the center-safe zone with clear floor shadow.
- Never ship flat/blank frames: every scene needs motion and palette lock.
- Re-use inventor/guard/narrator_host + props from the library; no new assets.
