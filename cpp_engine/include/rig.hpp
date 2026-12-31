// ARTGEN Video Studio — Phase V2 modular 2D cartoon character rig.
//
// V1: front / 3-4 yaw, coat / tie / hat, gesture arms + hands, separated face
// pieces (eyes with gaze + eye-leads-head, brows, combinable mouths), 7
// expression presets with bounce pop-ins, and a blink every ~3.4 seconds.
// V2: declarative library traits (outfit coat/vest/tie/collar, hat
// bowler/cap/helm/none, glasses round/square/none, mustache, hair_style,
// palette-constrained primary/accent colors), independent brow/mouth/gaze
// controls (7 brows x 8 mouths = 56 combinable emotions), and reusable
// procedural props rendered with the active style.json stroke/shading spec.
#pragma once

#include <algorithm>
#include <cmath>
#include <string>
#include <vector>

#include "camera.hpp"
#include "palette.hpp"
#include "props.hpp"
#include "rasterizer.hpp"

namespace artgen {

constexpr float kBlinkPeriodSec = 3.4f;
constexpr float kBlinkDurationSec = 0.12f;

// Active style.json render parameters (stroke weights at 1080p, light angle,
// toon tone count and floor shadow toggle).
struct StyleSpec {
  float outer_stroke_px = 6.0f;
  float inner_stroke_px = 2.0f;
  float light_angle_deg = 49.0f;
  int toon_tones = 3;
  bool floor_shadow = true;
};

struct CharacterSpec {
  float x = 0.5f;
  float y = 0.84f;
  float scale = 1.0f;
  float yaw = 0.0f;
  std::string expression = "happy";
  std::vector<std::string> props = {"coat", "tie", "hat"};

  // Declarative library traits (Phase V2).
  bool wear_coat = false;
  bool wear_vest = false;
  bool wear_tie = false;
  bool wear_collar = false;
  std::string hat = "";        // bowler | cap | helm | none
  std::string glasses = "";    // round | square | none
  bool mustache = false;
  std::string hair_style = "swept";  // swept|short|spiky|bun|bald|long
  std::string primary_color = "primary";
  std::string accent_color = "accent";

  // Independent separated face controls (override expression preset when
  // non-empty).
  std::string brow = "";   // neutral|happy|angry|raised|sad|suspicious|worried
  std::string mouth = "";  // neutral|smile|open_shock|frown|smirk|villain_grin|talk_a|talk_o
  std::string gaze = "";   // center|left|right|up
  float eye_leads_head = 1.0f;

  bool hasProp(const std::string& name) const {
    for (const auto& p : props) {
      if (p == name) return true;
    }
    return false;
  }
  bool coatActive() const { return wear_coat || hasProp("coat"); }
  bool vestActive() const { return wear_vest || hasProp("vest"); }
  bool tieActive() const { return wear_tie || hasProp("tie"); }
  bool collarActive() const { return wear_collar || hasProp("collar"); }
  std::string hatKind() const {
    if (!hat.empty()) return hat;
    if (hasProp("bowler") || hasProp("hat")) return "bowler";
    if (hasProp("cap")) return "cap";
    if (hasProp("helm")) return "helm";
    return "none";
  }
};

enum class MouthKind {
  Flat = 0,
  Smile = 1,
  Frown = 2,
  ShockedO = 3,
  Grit = 4,
  Smirk = 5,
  VillainGrin = 6,
  TalkA = 7,
  TalkO = 8,
};

// Combinable expression parts: each named expression is a preset over the same
// eyebrow / eye / mouth primitives, so combos are deterministic and testable.
struct ExpressionCombo {
  float brow_raise_left = 0.0f;
  float brow_raise_right = 0.0f;
  float brow_tilt_left = 0.0f;   // + lowers inner tip, - raises inner tip
  float brow_tilt_right = 0.0f;
  float eye_scale_x = 1.0f;
  float eye_scale_y = 1.0f;
  float pupil_scale = 1.0f;
  MouthKind mouth = MouthKind::Flat;
  bool show_teeth = false;
};

inline bool isKnownExpression(const std::string& name) {
  return name == "neutral" || name == "happy" || name == "angry" ||
         name == "shocked" || name == "sad" || name == "suspicious" ||
         name == "villain";
}

inline bool isKnownBrow(const std::string& name) {
  return name == "neutral" || name == "happy" || name == "angry" ||
         name == "raised" || name == "sad" || name == "suspicious" ||
         name == "worried";
}

inline bool isKnownMouth(const std::string& name) {
  return name == "neutral" || name == "smile" || name == "open_shock" ||
         name == "frown" || name == "smirk" || name == "villain_grin" ||
         name == "talk_a" || name == "talk_o";
}

inline bool isKnownGaze(const std::string& name) {
  return name == "center" || name == "left" || name == "right" ||
         name == "up";
}

inline bool isKnownHat(const std::string& name) {
  return name == "bowler" || name == "cap" || name == "helm" ||
         name == "none";
}

inline bool isKnownGlasses(const std::string& name) {
  return name == "round" || name == "square" || name == "none";
}

inline bool isKnownHairStyle(const std::string& name) {
  return name == "swept" || name == "short" || name == "spiky" ||
         name == "bun" || name == "bald" || name == "long";
}

inline bool isWearablePropName(const std::string& name) {
  return name == "coat" || name == "tie" || name == "hat" ||
         name == "vest" || name == "collar" || name == "bowler" ||
         name == "cap" || name == "helm";
}

inline ExpressionCombo expressionCombo(const std::string& name) {
  ExpressionCombo c;
  if (name == "neutral") {
    c.mouth = MouthKind::Flat;
  } else if (name == "happy") {
    c.brow_raise_left = -6.0f;
    c.brow_raise_right = -6.0f;
    c.mouth = MouthKind::Smile;
  } else if (name == "angry") {
    c.brow_raise_left = 6.0f;
    c.brow_raise_right = 6.0f;
    c.brow_tilt_left = 22.0f;
    c.brow_tilt_right = 22.0f;
    c.mouth = MouthKind::Grit;
    c.show_teeth = true;
  } else if (name == "shocked") {
    c.brow_raise_left = -26.0f;
    c.brow_raise_right = -26.0f;
    c.eye_scale_x = 1.15f;
    c.eye_scale_y = 1.18f;
    c.pupil_scale = 0.78f;
    c.mouth = MouthKind::ShockedO;
  } else if (name == "sad") {
    c.brow_raise_left = -10.0f;
    c.brow_raise_right = -10.0f;
    c.brow_tilt_left = -14.0f;
    c.brow_tilt_right = -14.0f;
    c.mouth = MouthKind::Frown;
  } else if (name == "suspicious") {
    c.brow_raise_left = -10.0f;
    c.brow_raise_right = -1.0f;
    c.brow_tilt_right = 10.0f;
    c.eye_scale_x = 0.94f;
    c.eye_scale_y = 0.80f;
    c.mouth = MouthKind::Smirk;
  } else if (name == "villain") {
    c.brow_raise_left = -6.0f;
    c.brow_raise_right = -6.0f;
    c.brow_tilt_left = 20.0f;
    c.brow_tilt_right = 20.0f;
    c.eye_scale_y = 0.84f;
    c.pupil_scale = 0.86f;
    c.mouth = MouthKind::VillainGrin;
    c.show_teeth = true;
  } else {
    c.mouth = MouthKind::Smile;
  }
  return c;
}

inline void applyBrowControl(ExpressionCombo* c, const std::string& brow) {
  if (brow.empty()) return;
  c->brow_raise_left = 0.0f;
  c->brow_raise_right = 0.0f;
  c->brow_tilt_left = 0.0f;
  c->brow_tilt_right = 0.0f;
  if (brow == "happy") {
    c->brow_raise_left = -6.0f;
    c->brow_raise_right = -6.0f;
  } else if (brow == "angry") {
    c->brow_raise_left = 6.0f;
    c->brow_raise_right = 6.0f;
    c->brow_tilt_left = 22.0f;
    c->brow_tilt_right = 22.0f;
  } else if (brow == "raised") {
    c->brow_raise_left = -24.0f;
    c->brow_raise_right = -24.0f;
  } else if (brow == "sad") {
    c->brow_raise_left = -10.0f;
    c->brow_raise_right = -10.0f;
    c->brow_tilt_left = -14.0f;
    c->brow_tilt_right = -14.0f;
  } else if (brow == "suspicious") {
    c->brow_raise_left = -10.0f;
    c->brow_raise_right = -1.0f;
    c->brow_tilt_right = 10.0f;
  } else if (brow == "worried") {
    c->brow_raise_left = -16.0f;
    c->brow_raise_right = -12.0f;
    c->brow_tilt_left = -12.0f;
    c->brow_tilt_right = -7.0f;
  }
}

inline void applyMouthControl(ExpressionCombo* c, const std::string& mouth) {
  if (mouth.empty()) return;
  if (mouth == "neutral") {
    c->mouth = MouthKind::Flat;
    c->show_teeth = false;
  } else if (mouth == "smile") {
    c->mouth = MouthKind::Smile;
    c->show_teeth = false;
  } else if (mouth == "open_shock") {
    c->mouth = MouthKind::ShockedO;
    c->show_teeth = false;
  } else if (mouth == "frown") {
    c->mouth = MouthKind::Frown;
    c->show_teeth = false;
  } else if (mouth == "smirk") {
    c->mouth = MouthKind::Smirk;
    c->show_teeth = false;
  } else if (mouth == "villain_grin") {
    c->mouth = MouthKind::VillainGrin;
    c->show_teeth = true;
  } else if (mouth == "talk_a") {
    c->mouth = MouthKind::TalkA;
    c->show_teeth = false;
  } else if (mouth == "talk_o") {
    c->mouth = MouthKind::TalkO;
    c->show_teeth = false;
  }
}

// Resolve a palette key or a hex color that exactly matches a locked palette
// entry. Library traits may only use colors already in style.json.
inline bool rigColorFromName(const Palette& pal, const std::string& name,
                             Color* out) {
  const int slot = paletteSlot(name);
  if (slot >= 0) {
    const Color colors[kPaletteKeyCount] = {
        pal.bg_top,   pal.bg_bottom, pal.midground, pal.ground, pal.primary,
        pal.secondary, pal.accent,   pal.skin,     pal.outline, pal.shadow,
    };
    if (out) *out = colors[slot];
    return true;
  }
  Color c;
  if (!parseHexColor(name, &c)) return false;
  const Color colors[kPaletteKeyCount] = {
      pal.bg_top,   pal.bg_bottom, pal.midground, pal.ground, pal.primary,
      pal.secondary, pal.accent,   pal.skin,     pal.outline, pal.shadow,
  };
  for (const Color& p : colors) {
    if (p.r == c.r && p.g == c.g && p.b == c.b) {
      if (out) *out = p;
      return true;
    }
  }
  return false;
}

inline Color traitColor(const Palette& pal, const std::string& name,
                        Color fallback) {
  Color c;
  return rigColorFromName(pal, name, &c) ? c : fallback;
}

inline ShapeStyle rigStyle(Color fill, Color outline, float outer_px,
                           float inner_px, float light_angle,
                           bool toon = true) {
  ShapeStyle st;
  st.fill = fill;
  st.outline = outline;
  st.detail = darkenColor(outline, 0.1f);
  st.outer_stroke_px = outer_px;
  st.inner_stroke_px = inner_px;
  st.inner_alpha = 0.28f;
  st.light_angle_deg = light_angle;
  st.toon = toon;
  return st;
}

inline bool isBlinking(float t) {
  const float phase = std::fmod(t + (kBlinkPeriodSec - 0.16f), kBlinkPeriodSec);
  return phase >= 0.0f && phase < kBlinkDurationSec;
}

inline void drawCharacter(Framebuffer& fb, const CameraContext& cam,
                          const Palette& pal, const CharacterSpec& spec,
                          float time, const std::string& expression,
                          float expression_bounce = 1.0f,
                          float light_angle_deg = 45.0f,
                          const StyleSpec* style = nullptr) {
  const float S = cam.scaleFor(kForegroundLayer) * spec.scale;
  if (S <= 0.0f) return;
  const Point anchor = cam.project(
      Point{static_cast<float>(cam.width) * spec.x,
            static_cast<float>(cam.height) * spec.y},
      kForegroundLayer);
  if (anchor.x < -400.0f * S || anchor.x > cam.width + 400.0f * S) return;

  const float outer = (style ? style->outer_stroke_px : 5.6f) * S;
  const float inner = (style ? style->inner_stroke_px : 2.0f) * S;
  const float light = style ? style->light_angle_deg : light_angle_deg;
  const bool draw_shadow = style ? style->floor_shadow : true;

  const Color outline = pal.outline;
  const Color primary = traitColor(pal, spec.primary_color, pal.primary);
  const Color accent = traitColor(pal, spec.accent_color, pal.accent);
  const float detail = std::max(1.2f * S, inner * 0.9f);
  const float pop = clampf(expression_bounce, 0.78f, 1.28f);
  const float bounce_offset = -(pop - 1.0f) * 34.0f * S;
  const float idle = std::sin(time * 2.3f + 0.4f);

  const float lead = clampf(spec.eye_leads_head, 0.0f, 2.0f);
  const float yaw = clampf(
      spec.yaw + 0.14f * std::sin(time * 1.25f + 0.35f) * lead, -1.0f, 1.0f);
  const float yaw_abs = std::fabs(yaw);
  float gaze_x = 0.0f;
  float gaze_y = 0.0f;
  if (!spec.gaze.empty()) {
    float gx = 0.0f;
    float gy = 0.0f;
    if (spec.gaze == "left") gx = -0.70f;
    else if (spec.gaze == "right") gx = 0.70f;
    else if (spec.gaze == "up") gy = -0.78f;
    gaze_x = clampf(gx + yaw * 0.30f * lead, -1.0f, 1.0f);
    gaze_y = clampf(gy + 0.05f * std::sin(time * 1.7f) * lead, -1.0f, 1.0f);
  } else {
    gaze_x = clampf(yaw * 1.45f * lead +
                        0.16f * std::sin(time * 2.05f) * lead,
                    -1.0f, 1.0f);
    gaze_y = clampf(0.10f * std::sin(time * 1.7f + 0.2f) * lead, -1.0f, 1.0f);
  }

  const float bob = idle * 7.0f * S + bounce_offset;
  const float lean = yaw * 12.0f * S;
  const Point body_center{anchor.x + lean * 0.4f, anchor.y - 350.0f * S + bob * 0.35f};

  const bool prop_coat = spec.coatActive();
  const bool prop_vest = spec.vestActive();
  const bool prop_tie = spec.tieActive();
  const bool prop_collar = spec.collarActive();
  const std::string hat_kind = spec.hatKind();

  // Automatic floor / contact shadow directly beneath the character.
  if (draw_shadow) {
    drawContactShadow(fb, Point{anchor.x + lean * 0.3f, anchor.y + 12.0f * S},
                      250.0f * S * spec.scale, 48.0f * S * spec.scale, 0.38f,
                      pal.shadow);
  }

  // Legs + shoes.
  const Color pants = prop_coat ? pal.secondary : darkenColor(pal.secondary, 0.08f);
  for (int side = -1; side <= 1; side += 2) {
    const float sx = static_cast<float>(side);
    const Point hip{anchor.x + sx * 62.0f * S, anchor.y - 245.0f * S + bob * 0.5f};
    const Point foot{anchor.x + sx * 72.0f * S, anchor.y - 36.0f * S};
    drawCapsule(fb, hip, foot, 40.0f * S,
                rigStyle(pants, outline, outer, inner, light));
    drawRoundedRect(fb, Point{foot.x + sx * 18.0f * S, foot.y + 8.0f * S},
                    62.0f * S, 25.0f * S, 22.0f * S,
                    rigStyle(darkenColor(pal.secondary, 0.28f), outline,
                             outer, 0.0f, light));
  }

  // Back arm (screen left) swings gently.
  const float arm_sway = std::sin(time * 1.9f + 0.3f);
  const Point shoulder_l{anchor.x - 126.0f * S + lean, body_center.y - 148.0f * S};
  const Point elbow_l{anchor.x - 210.0f * S + lean + arm_sway * 12.0f * S,
                      body_center.y - 25.0f * S};
  const Point hand_l{anchor.x - 242.0f * S + lean + arm_sway * 20.0f * S,
                     body_center.y + 96.0f * S};
  const Color back_sleeve =
      prop_coat ? primary
                : (prop_vest ? darkenColor(primary, 0.08f) : primary);
  const Color front_sleeve = primary;
  drawCapsule(fb, shoulder_l, elbow_l, 40.0f * S,
              rigStyle(back_sleeve, outline, outer, inner, light));
  drawCapsule(fb, elbow_l, hand_l, 35.0f * S,
              rigStyle(back_sleeve, outline, outer, inner, light));
  drawCircle(fb, hand_l, 35.0f * S,
             rigStyle(pal.skin, outline, outer, detail, light));

  // Torso / coat / vest.
  if (prop_coat) {
    const std::vector<Point> coat = {
        Point{body_center.x - 138.0f * S, body_center.y - 170.0f * S},
        Point{body_center.x + 138.0f * S, body_center.y - 170.0f * S},
        Point{body_center.x + 168.0f * S, body_center.y + 150.0f * S},
        Point{body_center.x - 168.0f * S, body_center.y + 150.0f * S},
    };
    drawPolygon(fb, coat, rigStyle(primary, outline, outer, inner, light));
    drawBezierStroke(
        fb, Point{body_center.x - 86.0f * S, body_center.y - 150.0f * S},
        Point{body_center.x - 20.0f * S, body_center.y - 60.0f * S},
        Point{body_center.x - 5.0f * S, body_center.y + 20.0f * S},
        Point{body_center.x, body_center.y + 140.0f * S},
        4.0f * S, darkenColor(primary, 0.28f), outline, detail);
  } else if (prop_vest) {
    // Shirt + tailored vest with V-neck and buttons.
    const Color shirt = mixColor(pal.secondary, pal.bg_top, 0.72f);
    drawRoundedRect(fb, body_center, 142.0f * S, 168.0f * S, 58.0f * S,
                    rigStyle(shirt, outline, outer, inner, light));
    const std::vector<Point> vest = {
        Point{body_center.x - 124.0f * S, body_center.y - 128.0f * S},
        Point{body_center.x - 30.0f * S, body_center.y - 160.0f * S},
        Point{body_center.x, body_center.y - 70.0f * S},
        Point{body_center.x + 30.0f * S, body_center.y - 160.0f * S},
        Point{body_center.x + 124.0f * S, body_center.y - 128.0f * S},
        Point{body_center.x + 138.0f * S, body_center.y + 128.0f * S},
        Point{body_center.x - 138.0f * S, body_center.y + 128.0f * S},
    };
    drawPolygon(fb, vest, rigStyle(primary, outline, outer, inner, light));
    for (int i = 0; i < 3; ++i) {
      drawCircle(fb, Point{body_center.x,
                           body_center.y - 20.0f * S +
                               static_cast<float>(i) * 48.0f * S},
                 9.0f * S,
                 rigStyle(accent, outline, outer * 0.35f, 0.0f, light, false));
    }
  } else {
    drawRoundedRect(fb, body_center, 142.0f * S, 168.0f * S, 58.0f * S,
                    rigStyle(primary, outline, outer, inner, light));
  }

  // Collar + tie.
  if (prop_collar) {
    const Color collar_col = mixColor(pal.skin, Color{255, 255, 255, 255}, 0.72f);
    drawPolygon(fb,
                {Point{body_center.x - 78.0f * S, body_center.y - 154.0f * S},
                 Point{body_center.x - 4.0f * S, body_center.y - 122.0f * S},
                 Point{body_center.x - 70.0f * S, body_center.y - 86.0f * S}},
                rigStyle(collar_col, outline, outer * 0.72f, 0.0f, light));
    drawPolygon(fb,
                {Point{body_center.x + 78.0f * S, body_center.y - 154.0f * S},
                 Point{body_center.x + 4.0f * S, body_center.y - 122.0f * S},
                 Point{body_center.x + 70.0f * S, body_center.y - 86.0f * S}},
                rigStyle(collar_col, outline, outer * 0.72f, 0.0f, light));
  }
  if (prop_tie) {
    drawPolygon(fb,
                {Point{body_center.x - 26.0f * S, body_center.y - 138.0f * S},
                 Point{body_center.x + 26.0f * S, body_center.y - 138.0f * S},
                 Point{body_center.x + 32.0f * S, body_center.y - 44.0f * S},
                 Point{body_center.x, body_center.y - 20.0f * S},
                 Point{body_center.x - 32.0f * S, body_center.y - 44.0f * S}},
                rigStyle(accent, outline, outer * 0.7f, 0.0f, light));
  }

  // Front arm (screen right) gestures (wave / point) based on expression.
  const bool gesture_up = expression == "happy" || expression == "shocked" ||
                          expression == "villain";
  const Point shoulder_r{anchor.x + 126.0f * S + lean,
                         body_center.y - 148.0f * S};
  Point elbow_r, hand_r;
  if (gesture_up) {
    const float wave = std::sin(time * 4.6f + 0.5f);
    elbow_r = Point{anchor.x + 224.0f * S + lean, body_center.y - 60.0f * S};
    hand_r = Point{anchor.x + 256.0f * S + lean + wave * 22.0f * S,
                   body_center.y - 222.0f * S + wave * 12.0f * S};
  } else if (expression == "suspicious") {
    elbow_r = Point{anchor.x + 188.0f * S + lean, body_center.y - 20.0f * S};
    hand_r = Point{anchor.x + 122.0f * S + lean, body_center.y - 122.0f * S};
  } else {
    elbow_r = Point{anchor.x + 212.0f * S + lean - arm_sway * 10.0f * S,
                    body_center.y - 20.0f * S};
    hand_r = Point{anchor.x + 236.0f * S + lean - arm_sway * 18.0f * S,
                   body_center.y + 104.0f * S};
  }
  drawCapsule(fb, shoulder_r, elbow_r, 40.0f * S,
              rigStyle(front_sleeve, outline, outer, inner, light));
  drawCapsule(fb, elbow_r, hand_r, 35.0f * S,
              rigStyle(front_sleeve, outline, outer, inner, light));
  drawCircle(fb, hand_r, 35.0f * S,
             rigStyle(pal.skin, outline, outer, detail, light));

  // Neck.
  drawCapsule(fb, Point{body_center.x + yaw * 8.0f * S,
                        body_center.y - 160.0f * S},
              Point{body_center.x + yaw * 16.0f * S,
                    body_center.y - 238.0f * S},
              34.0f * S,
              rigStyle(darkenColor(pal.skin, 0.06f), outline, outer * 0.8f,
                       0.0f, light));

  // Head + hair (back side) + ears.
  const Point hc{anchor.x + yaw * 38.0f * S + lean,
                 body_center.y - 302.0f * S + bounce_offset * 0.45f};
  const float head_r = 150.0f * S * (0.98f + 0.05f * (pop - 1.0f));
  const float head_rx = head_r * (1.0f - 0.10f * yaw_abs);
  const bool bald = spec.hair_style == "bald";
  const Color hair_col = pal.secondary;

  if (!bald) {
    if (spec.hair_style == "long") {
      for (int side = -1; side <= 1; side += 2) {
        drawEllipse(fb,
                    Point{hc.x + static_cast<float>(side) * head_rx * 0.86f -
                              yaw * 14.0f * S,
                          hc.y + head_r * 0.28f},
                    head_rx * 0.40f, head_r * 0.82f,
                    rigStyle(hair_col, outline, outer, inner, light));
      }
    }
    drawEllipse(fb, Point{hc.x - yaw * 22.0f * S, hc.y - 44.0f * S},
                head_rx * 1.02f, head_r * 0.94f,
                rigStyle(hair_col, outline, outer, inner, light));
    if (spec.hair_style == "bun") {
      drawCircle(fb, Point{hc.x - yaw * 18.0f * S, hc.y - head_r * 1.12f},
                 head_r * 0.33f,
                 rigStyle(hair_col, outline, outer, inner, light));
    }
  }

  // Ears.
  for (int side = -1; side <= 1; side += 2) {
    const float sx = static_cast<float>(side);
    const float ear_x = hc.x + sx * (head_rx - 7.0f * S) - yaw * 12.0f * S;
    drawCircle(fb, Point{ear_x, hc.y + 8.0f * S}, 29.0f * S,
               rigStyle(pal.skin, outline, outer * 0.8f, 0.0f, light));
  }

  // Face skin (separate from hair cap).
  drawEllipse(fb, hc, head_rx, head_r,
              rigStyle(pal.skin, outline, outer, inner, light));

  // Hair cap / fringe on top.
  if (!bald) {
    const Point cap_c{hc.x - yaw * 10.0f * S, hc.y - head_r * 0.62f};
    if (spec.hair_style == "spiky") {
      drawEllipse(fb, cap_c, head_rx * 0.96f, head_r * 0.42f,
                  rigStyle(hair_col, outline, outer, inner, light));
      for (int i = -2; i <= 2; ++i) {
        const float bx = hc.x + static_cast<float>(i) * head_rx * 0.34f;
        const float tip_x = bx - yaw * 12.0f * S;
        const float base_y = hc.y - head_r * 0.66f;
        drawPolygon(fb,
                    {Point{bx - 28.0f * S, base_y + 8.0f * S},
                     Point{bx + 28.0f * S, base_y + 8.0f * S},
                     Point{tip_x + static_cast<float>(i) * 8.0f * S,
                           base_y - 62.0f * S}},
                    rigStyle(hair_col, outline, outer * 0.85f, inner * 0.7f,
                             light));
      }
    } else if (spec.hair_style == "short") {
      drawEllipse(fb, Point{hc.x - yaw * 10.0f * S, hc.y - head_r * 0.70f},
                  head_rx * 0.96f, head_r * 0.36f,
                  rigStyle(hair_col, outline, outer, inner, light));
    } else if (spec.hair_style == "bun") {
      drawEllipse(fb, cap_c, head_rx * 0.96f, head_r * 0.44f,
                  rigStyle(hair_col, outline, outer, inner, light));
    } else {
      drawEllipse(fb, cap_c, head_rx * 0.98f, head_r * 0.48f,
                  rigStyle(hair_col, outline, outer, inner, light));
      drawBezierStroke(
          fb, Point{hc.x - head_rx * 0.72f, hc.y - head_r * 0.36f},
          Point{hc.x - head_rx * 0.22f, hc.y - head_r * 0.62f},
          Point{hc.x + head_rx * 0.26f, hc.y - head_r * 0.24f},
          Point{hc.x + head_rx * 0.66f, hc.y - head_r * 0.42f},
          5.0f * S, darkenColor(hair_col, 0.22f), outline, detail);
    }
  }

  // Hat trait: bowler / cap / helm / none.
  if (hat_kind == "bowler") {
    drawRoundedRect(fb, Point{hc.x, hc.y - head_r * 0.78f},
                    head_rx * 1.30f, 20.0f * S, 14.0f * S,
                    rigStyle(darkenColor(accent, 0.22f), outline, outer, 0.0f,
                             light));
    drawRoundedRect(fb, Point{hc.x, hc.y - head_r * 1.10f},
                    head_rx * 0.82f, 74.0f * S, 34.0f * S,
                    rigStyle(primary, outline, outer, inner, light));
    drawRoundedRect(fb, Point{hc.x, hc.y - head_r * 0.90f},
                    head_rx * 0.86f, 18.0f * S, 8.0f * S,
                    rigStyle(accent, outline, outer * 0.6f, 0.0f, light));
  } else if (hat_kind == "cap") {
    drawRoundedRect(fb, Point{hc.x - yaw * 8.0f * S, hc.y - head_r * 0.92f},
                    head_rx * 0.92f, 54.0f * S, 42.0f * S,
                    rigStyle(accent, outline, outer, inner, light));
    drawRoundedRect(fb,
                    Point{hc.x + head_rx * 0.62f + yaw * 20.0f * S,
                          hc.y - head_r * 0.62f},
                    head_rx * 0.58f, 14.0f * S, 10.0f * S,
                    rigStyle(darkenColor(accent, 0.18f), outline, outer, 0.0f,
                             light), 0.12f);
    drawCircle(fb, Point{hc.x - yaw * 8.0f * S, hc.y - head_r * 1.22f},
               9.0f * S,
               rigStyle(primary, outline, outer * 0.5f, 0.0f, light, false));
  } else if (hat_kind == "helm") {
    drawEllipse(fb, Point{hc.x, hc.y - head_r * 0.82f},
                head_rx * 1.06f, head_r * 0.66f,
                rigStyle(darkenColor(primary, 0.12f), outline, outer, inner,
                         light));
    drawRoundedRect(fb, Point{hc.x, hc.y - head_r * 0.50f},
                    head_rx * 1.04f, 14.0f * S, 8.0f * S,
                    rigStyle(accent, outline, outer * 0.65f, 0.0f, light));
    drawBezierStroke(
        fb, Point{hc.x - head_rx * 0.10f, hc.y - head_r * 1.42f},
        Point{hc.x + head_rx * 0.34f, hc.y - head_r * 1.52f},
        Point{hc.x + head_rx * 0.42f, hc.y - head_r * 1.10f},
        Point{hc.x + head_rx * 0.26f, hc.y - head_r * 0.78f},
        16.0f * S, accent, outline, outer * 0.6f, 14);
  }

  // ---- Separated face pieces ------------------------------------------------
  ExpressionCombo combo = expressionCombo(expression);
  applyBrowControl(&combo, spec.brow);
  applyMouthControl(&combo, spec.mouth);
  const float feature_x = hc.x + yaw * 22.0f * S;
  const float feature_shift = yaw * 16.0f * S;
  const float eye_y = hc.y - 12.0f * S;
  const float brow_y = hc.y - 78.0f * S;
  const bool blink = isBlinking(time);
  const float blink_squash = blink ? 0.12f : 1.0f;

  // Eyes: whites + pupils with gaze offset (eye-leads-head).
  Point eye_centers[2];
  for (int side = -1; side <= 1; side += 2) {
    const float sx = static_cast<float>(side);
    const Point eye_c{feature_x + sx * 56.0f * S + feature_shift, eye_y};
    eye_centers[(side + 1) / 2] = eye_c;
    const float ex = 38.0f * S * combo.eye_scale_x;
    const float ey = 46.0f * S * combo.eye_scale_y * blink_squash;
    if (blink) {
      drawBezierStroke(
          fb, Point{eye_c.x - ex * 0.85f, eye_c.y},
          Point{eye_c.x - ex * 0.30f, eye_c.y + 8.0f * S},
          Point{eye_c.x + ex * 0.30f, eye_c.y + 8.0f * S},
          Point{eye_c.x + ex * 0.85f, eye_c.y},
          10.0f * S, outline, outline, 2.0f * S);
    } else {
      const Color eye_white = mixColor(pal.skin, pal.bg_top, 0.78f);
      drawEllipse(fb, eye_c, ex, ey,
                  rigStyle(eye_white, outline, 4.4f * S, 0.0f, light, false));
      const Point pupil_c{eye_c.x + gaze_x * 17.0f * S,
                          eye_c.y + gaze_y * 14.0f * S};
      drawCircle(fb, pupil_c, 20.0f * S * combo.pupil_scale,
                 rigStyle(outline, outline, 0.0f, 0.0f, light, false));
      drawCircle(fb, Point{pupil_c.x - 6.0f * S, pupil_c.y - 7.0f * S},
                 6.5f * S,
                 rigStyle(lightenColor(pal.bg_top, 0.7f), outline, 0.0f,
                          0.0f, light, false));
    }
  }

  // Glasses trait: round / square frames drawn as open outlines so the eyes
  // and brows remain readable behind them.
  if (spec.glasses == "round" || spec.glasses == "square") {
    const float frame_w = std::max(4.2f * S, inner * 0.55f);
    const Color frame_col = pal.outline;
    for (int i = 0; i < 2; ++i) {
      if (spec.glasses == "round") {
        drawArcStroke(fb, eye_centers[i], 52.0f * S, 0.0f, 6.2831853f,
                      frame_w, frame_col, frame_col, 0.0f, 28);
      } else {
        const float hw = 52.0f * S;
        const float hh = 44.0f * S;
        const float rad = 15.0f * S;
        std::vector<Point> pts;
        const Point c = eye_centers[i];
        struct Corner {
          float cx;
          float cy;
          float a0;
        };
        const Corner corners[4] = {
            {-(hw - rad), -(hh - rad), 3.14159265f},
            {(hw - rad), -(hh - rad), 4.71238898f},
            {(hw - rad), (hh - rad), 0.0f},
            {-(hw - rad), (hh - rad), 1.57079633f},
        };
        for (const Corner& corner : corners) {
          for (int k = 0; k <= 4; ++k) {
            const float a =
                corner.a0 + (static_cast<float>(k) / 4.0f) * 1.57079633f;
            pts.push_back(Point{c.x + corner.cx + std::cos(a) * rad,
                                c.y + corner.cy + std::sin(a) * rad});
          }
        }
        pts.push_back(pts.front());
        ShapeStyle frame_style;
        frame_style.fill = frame_col;
        frame_style.outline = frame_col;
        frame_style.outer_stroke_px = 0.0f;
        frame_style.toon = false;
        drawPolylineStroke(fb, pts, frame_w, frame_style);
      }
      // Subtle lens glint on the upper-left of each lens.
      drawCapsule(fb, Point{eye_centers[i].x - 26.0f * S,
                            eye_centers[i].y - 30.0f * S},
                  Point{eye_centers[i].x - 10.0f * S,
                        eye_centers[i].y - 38.0f * S},
                  2.6f * S,
                  rigStyle(lightenColor(pal.bg_top, 0.7f), outline, 0.0f, 0.0f,
                           light, false));
    }
    // Bridge + temple arms.
    drawCapsule(fb, Point{eye_centers[0].x + 50.0f * S, eye_centers[0].y - 4.0f * S},
                Point{eye_centers[1].x - 50.0f * S, eye_centers[1].y - 4.0f * S},
                4.4f * S, rigStyle(frame_col, frame_col, 0.0f, 0.0f, light, false));
    drawCapsule(fb, Point{eye_centers[0].x - 52.0f * S, eye_centers[0].y - 4.0f * S},
                Point{hc.x - head_rx * 0.94f - yaw * 10.0f * S, eye_y - 6.0f * S},
                4.4f * S, rigStyle(frame_col, frame_col, 0.0f, 0.0f, light, false));
    drawCapsule(fb, Point{eye_centers[1].x + 52.0f * S, eye_centers[1].y - 4.0f * S},
                Point{hc.x + head_rx * 0.94f - yaw * 10.0f * S, eye_y - 6.0f * S},
                4.4f * S, rigStyle(frame_col, frame_col, 0.0f, 0.0f, light, false));
  }

  // Eyebrows.
  for (int side = -1; side <= 1; side += 2) {
    const float sx = static_cast<float>(side);
    const float raise = sx < 0 ? combo.brow_raise_left : combo.brow_raise_right;
    const float tilt = sx < 0 ? combo.brow_tilt_left : combo.brow_tilt_right;
    const float outer_x = feature_x + sx * 92.0f * S + feature_shift;
    const float inner_x = feature_x + sx * 26.0f * S + feature_shift;
    const float y = brow_y + raise * S;
    const float inner_y = y + tilt * S;
    drawBezierStroke(fb, Point{outer_x, y - 4.0f * S},
                     Point{outer_x - sx * 24.0f * S, y},
                     Point{inner_x + sx * 22.0f * S, inner_y},
                     Point{inner_x, inner_y}, 12.0f * S,
                     pal.secondary, outline, 2.4f * S, 10);
  }

  // Small nose detail.
  drawBezierStroke(
      fb, Point{feature_x - 10.0f * S, hc.y + 28.0f * S},
      Point{feature_x, hc.y + 42.0f * S},
      Point{feature_x + 14.0f * S, hc.y + 38.0f * S},
      Point{feature_x + 16.0f * S, hc.y + 28.0f * S},
      5.0f * S, darkenColor(pal.skin, 0.28f), outline, 1.2f * S, 8);

  // Mustache trait.
  if (spec.mustache) {
    const Color stache = darkenColor(hair_col, 0.12f);
    for (int side = -1; side <= 1; side += 2) {
      drawEllipse(fb,
                  Point{feature_x + static_cast<float>(side) * 32.0f * S,
                        hc.y + 62.0f * S},
                  36.0f * S, 15.0f * S,
                  rigStyle(stache, outline, outer * 0.65f, 0.0f, light));
    }
    drawBezierStroke(fb, Point{feature_x - 68.0f * S, hc.y + 64.0f * S},
                     Point{feature_x - 46.0f * S, hc.y + 80.0f * S},
                     Point{feature_x - 22.0f * S, hc.y + 74.0f * S},
                     Point{feature_x, hc.y + 58.0f * S}, 6.0f * S, stache,
                     outline, outer * 0.25f, 10);
    drawBezierStroke(fb, Point{feature_x + 68.0f * S, hc.y + 64.0f * S},
                     Point{feature_x + 46.0f * S, hc.y + 80.0f * S},
                     Point{feature_x + 22.0f * S, hc.y + 74.0f * S},
                     Point{feature_x, hc.y + 58.0f * S}, 6.0f * S, stache,
                     outline, outer * 0.25f, 10);
  }

  // Mouth (combinable parts), scaled by bounce pop.
  const Point mouth_c{feature_x, hc.y + 88.0f * S};
  const float mouth_scale = 0.94f + 0.12f * (pop - 1.0f) + 0.06f * expression_bounce;
  const Color mouth_dark = darkenColor(outline, 0.0f);
  const Color teeth_white = lightenColor(pal.skin, 0.72f);
  switch (combo.mouth) {
    case MouthKind::Flat:
      drawBezierStroke(fb, Point{mouth_c.x - 44.0f * S, mouth_c.y},
                       Point{mouth_c.x - 14.0f * S, mouth_c.y + 3.0f * S},
                       Point{mouth_c.x + 14.0f * S, mouth_c.y + 3.0f * S},
                       Point{mouth_c.x + 44.0f * S, mouth_c.y},
                       11.0f * S, mouth_dark, outline, 2.0f * S);
      break;
    case MouthKind::Smile: {
      const float w = 68.0f * S * mouth_scale;
      drawBezierStroke(fb, Point{mouth_c.x - w, mouth_c.y - 6.0f * S},
                       Point{mouth_c.x - w * 0.42f, mouth_c.y + 48.0f * S},
                       Point{mouth_c.x + w * 0.42f, mouth_c.y + 48.0f * S},
                       Point{mouth_c.x + w, mouth_c.y - 6.0f * S},
                       12.0f * S, mouth_dark, outline, 2.2f * S);
      if (combo.show_teeth) {
        drawRoundedRect(fb, Point{mouth_c.x, mouth_c.y + 11.0f * S},
                        w * 0.58f, 10.0f * S, 6.0f * S,
                        rigStyle(teeth_white, outline, 1.8f * S, 0.0f, light,
                                 false));
      }
      break;
    }
    case MouthKind::Frown: {
      const float w = 56.0f * S * mouth_scale;
      drawBezierStroke(fb, Point{mouth_c.x - w, mouth_c.y + 22.0f * S},
                       Point{mouth_c.x - w * 0.4f, mouth_c.y - 20.0f * S},
                       Point{mouth_c.x + w * 0.4f, mouth_c.y - 20.0f * S},
                       Point{mouth_c.x + w, mouth_c.y + 22.0f * S},
                       11.0f * S, mouth_dark, outline, 2.0f * S);
      break;
    }
    case MouthKind::ShockedO: {
      const float rx = 31.0f * S * mouth_scale;
      const float ry = 43.0f * S * mouth_scale;
      drawEllipse(fb, Point{mouth_c.x, mouth_c.y + 12.0f * S}, rx, ry,
                  rigStyle(mouth_dark, outline, 4.4f * S, 0.0f, light, false));
      drawEllipse(fb, Point{mouth_c.x, mouth_c.y + 30.0f * S},
                  rx * 0.55f, ry * 0.30f,
                  rigStyle(darkenColor(pal.accent, 0.18f), outline, 0.0f,
                           0.0f, light, false));
      break;
    }
    case MouthKind::Grit: {
      drawRoundedRect(fb, Point{mouth_c.x, mouth_c.y + 10.0f * S},
                      66.0f * S * mouth_scale, 22.0f * S, 15.0f * S,
                      rigStyle(teeth_white, outline, 3.6f * S, 0.0f, light,
                               false));
      for (int i = -1; i <= 1; ++i) {
        drawCapsule(fb,
                    Point{mouth_c.x + static_cast<float>(i) * 24.0f * S,
                          mouth_c.y - 10.0f * S},
                    Point{mouth_c.x + static_cast<float>(i) * 24.0f * S,
                          mouth_c.y + 30.0f * S},
                    2.5f * S,
                    rigStyle(outline, outline, 0.0f, 0.0f, light, false));
      }
      break;
    }
    case MouthKind::Smirk: {
      const float w = 54.0f * S * mouth_scale;
      drawBezierStroke(fb, Point{mouth_c.x - w, mouth_c.y + 8.0f * S},
                       Point{mouth_c.x - w * 0.25f, mouth_c.y + 14.0f * S},
                       Point{mouth_c.x + w * 0.45f, mouth_c.y - 2.0f * S},
                       Point{mouth_c.x + w, mouth_c.y - 22.0f * S},
                       11.0f * S, mouth_dark, outline, 2.0f * S);
      break;
    }
    case MouthKind::VillainGrin: {
      const float w = 74.0f * S * mouth_scale;
      drawBezierStroke(fb, Point{mouth_c.x - w, mouth_c.y - 4.0f * S},
                       Point{mouth_c.x - w * 0.42f, mouth_c.y + 44.0f * S},
                       Point{mouth_c.x + w * 0.42f, mouth_c.y + 44.0f * S},
                       Point{mouth_c.x + w, mouth_c.y - 14.0f * S},
                       14.0f * S, mouth_dark, outline, 2.4f * S);
      for (int i = -1; i <= 1; ++i) {
        const float tx = mouth_c.x + static_cast<float>(i) * 27.0f * S;
        const float ty = mouth_c.y + 12.0f * S + (i == 0 ? 7.0f * S : 0.0f);
        drawPolygon(fb,
                    {Point{tx - 11.0f * S, ty - 4.0f * S},
                     Point{tx + 11.0f * S, ty - 4.0f * S},
                     Point{tx, ty + 18.0f * S}},
                    rigStyle(teeth_white, outline, 1.8f * S, 0.0f, light,
                             false));
      }
      break;
    }
    case MouthKind::TalkA: {
      const float w = 36.0f * S * mouth_scale;
      drawRoundedRect(fb, Point{mouth_c.x, mouth_c.y + 8.0f * S}, w,
                      20.0f * S, 12.0f * S,
                      rigStyle(mouth_dark, outline, 3.6f * S, 0.0f, light,
                               false));
      drawRoundedRect(fb, Point{mouth_c.x, mouth_c.y - 1.0f * S},
                      w * 0.70f, 5.0f * S, 3.0f * S,
                      rigStyle(teeth_white, outline, 0.0f, 0.0f, light,
                               false));
      break;
    }
    case MouthKind::TalkO: {
      const float rx = 21.0f * S * mouth_scale;
      const float ry = 28.0f * S * mouth_scale;
      drawEllipse(fb, Point{mouth_c.x, mouth_c.y + 8.0f * S}, rx, ry,
                  rigStyle(mouth_dark, outline, 3.8f * S, 0.0f, light, false));
      drawEllipse(fb, Point{mouth_c.x, mouth_c.y + 20.0f * S},
                  rx * 0.55f, ry * 0.34f,
                  rigStyle(darkenColor(pal.accent, 0.16f), outline, 0.0f,
                           0.0f, light, false));
      break;
    }
  }

  // Reusable procedural props held by the character (library props[]).
  for (const std::string& p : spec.props) {
    if (!isProceduralProp(p)) continue;
    Point pc = hand_r;
    float prop_scale = S * 0.62f;
    if (p == "briefcase") {
      pc = Point{hand_l.x - 6.0f * S, hand_l.y + 92.0f * S};
      prop_scale = S * 0.72f;
    } else if (p == "chart_card") {
      pc = Point{anchor.x - 176.0f * S + lean, body_center.y + 18.0f * S};
      prop_scale = S * 0.78f;
    } else if (p == "magnifying_glass") {
      pc = Point{hand_r.x + 34.0f * S, hand_r.y - 26.0f * S};
      prop_scale = S * 0.62f;
    } else if (p == "microphone") {
      pc = Point{hand_r.x - 8.0f * S, hand_r.y - 44.0f * S};
      prop_scale = S * 0.56f;
    } else if (p == "coin") {
      pc = Point{hand_r.x + 10.0f * S, hand_r.y - 10.0f * S};
      prop_scale = S * 0.55f;
    } else if (p == "scroll") {
      pc = Point{hand_l.x - 18.0f * S, hand_l.y - 38.0f * S};
      prop_scale = S * 0.68f;
    }
    drawProceduralProp(fb, pal, p, pc, prop_scale, light, outer, inner,
                       draw_shadow, time);
  }
}

}  // namespace artgen
