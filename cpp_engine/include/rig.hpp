// ARTGEN Video Studio — Phase V1 modular 2D cartoon character rig.
//
// Supports front / 3/4 yaw, coat / tie / hat props, gesture arms + hands,
// separated face pieces (eyes with gaze + eye-leads-head, eyebrows, combinable
// mouth parts), 7 mobile-readable cartoon expressions with bounce pop-ins, and
// an automatic blink every ~3.4 seconds.
#pragma once

#include <algorithm>
#include <cmath>
#include <string>
#include <vector>

#include "camera.hpp"
#include "palette.hpp"
#include "rasterizer.hpp"

namespace artgen {

constexpr float kBlinkPeriodSec = 3.4f;
constexpr float kBlinkDurationSec = 0.12f;

struct CharacterSpec {
  float x = 0.5f;
  float y = 0.84f;
  float scale = 1.0f;
  float yaw = 0.0f;
  std::string expression = "happy";
  std::vector<std::string> props = {"coat", "tie", "hat"};

  bool hasProp(const std::string& name) const {
    for (const auto& p : props) {
      if (p == name) return true;
    }
    return false;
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
                          float light_angle_deg = 45.0f) {
  const float S = cam.scaleFor(kForegroundLayer) * spec.scale;
  if (S <= 0.0f) return;
  const Point anchor = cam.project(
      Point{static_cast<float>(cam.width) * spec.x,
            static_cast<float>(cam.height) * spec.y},
      kForegroundLayer);
  if (anchor.x < -400.0f * S || anchor.x > cam.width + 400.0f * S) return;

  const Color outline = pal.outline;
  const float outer = 5.6f * S;
  const float inner = 2.0f * S;
  const float detail = 1.8f * S;
  const float pop = clampf(expression_bounce, 0.78f, 1.28f);
  const float bounce_offset = -(pop - 1.0f) * 34.0f * S;
  const float idle = std::sin(time * 2.3f + 0.4f);

  const float yaw = clampf(spec.yaw + 0.14f * std::sin(time * 1.25f + 0.35f), -1.0f, 1.0f);
  const float yaw_abs = std::fabs(yaw);
  const float gaze_x = clampf(yaw * 1.45f + 0.16f * std::sin(time * 2.05f), -1.0f, 1.0f);
  const float gaze_y = 0.10f * std::sin(time * 1.7f + 0.2f);

  const float bob = idle * 7.0f * S + bounce_offset;
  const float lean = yaw * 12.0f * S;
  const Point body_center{anchor.x + lean * 0.4f, anchor.y - 350.0f * S + bob * 0.35f};

  // Automatic floor / contact shadow directly beneath the character.
  drawContactShadow(fb, Point{anchor.x + lean * 0.3f, anchor.y + 12.0f * S},
                    250.0f * S * spec.scale, 48.0f * S * spec.scale, 0.38f,
                    pal.shadow);

  const bool prop_coat = spec.hasProp("coat");
  const bool prop_tie = spec.hasProp("tie");
  const bool prop_hat = spec.hasProp("hat");

  // Legs + shoes.
  const Color pants = prop_coat ? pal.secondary : darkenColor(pal.secondary, 0.08f);
  for (int side = -1; side <= 1; side += 2) {
    const float sx = static_cast<float>(side);
    const Point hip{anchor.x + sx * 62.0f * S, anchor.y - 245.0f * S + bob * 0.5f};
    const Point foot{anchor.x + sx * 72.0f * S, anchor.y - 36.0f * S};
    drawCapsule(fb, hip, foot, 40.0f * S,
                rigStyle(pants, outline, outer, inner, light_angle_deg));
    drawRoundedRect(fb, Point{foot.x + sx * 18.0f * S, foot.y + 8.0f * S},
                    62.0f * S, 25.0f * S, 22.0f * S,
                    rigStyle(darkenColor(pal.secondary, 0.28f), outline,
                             outer, 0.0f, light_angle_deg));
  }

  // Back arm (screen left) swings gently.
  const float arm_sway = std::sin(time * 1.9f + 0.3f);
  const Point shoulder_l{anchor.x - 126.0f * S + lean, body_center.y - 148.0f * S};
  const Point elbow_l{anchor.x - 210.0f * S + lean + arm_sway * 12.0f * S,
                      body_center.y - 25.0f * S};
  const Point hand_l{anchor.x - 242.0f * S + lean + arm_sway * 20.0f * S,
                     body_center.y + 96.0f * S};
  drawCapsule(fb, shoulder_l, elbow_l, 40.0f * S,
              rigStyle(prop_coat ? pal.primary : pal.secondary, outline,
                       outer, inner, light_angle_deg));
  drawCapsule(fb, elbow_l, hand_l, 35.0f * S,
              rigStyle(prop_coat ? pal.primary : pal.secondary, outline,
                       outer, inner, light_angle_deg));
  drawCircle(fb, hand_l, 35.0f * S,
             rigStyle(pal.skin, outline, outer, detail, light_angle_deg));

  // Torso / coat.
  if (prop_coat) {
    const std::vector<Point> coat = {
        Point{body_center.x - 138.0f * S, body_center.y - 170.0f * S},
        Point{body_center.x + 138.0f * S, body_center.y - 170.0f * S},
        Point{body_center.x + 168.0f * S, body_center.y + 150.0f * S},
        Point{body_center.x - 168.0f * S, body_center.y + 150.0f * S},
    };
    drawPolygon(fb, coat,
                rigStyle(pal.primary, outline, outer, inner, light_angle_deg));
    // Coat lapel detail stroke (thin inner detail).
    drawBezierStroke(
        fb, Point{body_center.x - 86.0f * S, body_center.y - 150.0f * S},
        Point{body_center.x - 20.0f * S, body_center.y - 60.0f * S},
        Point{body_center.x - 5.0f * S, body_center.y + 20.0f * S},
        Point{body_center.x, body_center.y + 140.0f * S},
        4.0f * S, darkenColor(pal.primary, 0.28f), outline, 1.8f * S);
  } else {
    drawRoundedRect(fb, body_center, 142.0f * S, 168.0f * S, 58.0f * S,
                    rigStyle(pal.primary, outline, outer, inner,
                             light_angle_deg));
  }

  // Tie / collar accent.
  if (prop_tie) {
    drawPolygon(fb,
                {Point{body_center.x - 26.0f * S, body_center.y - 138.0f * S},
                 Point{body_center.x + 26.0f * S, body_center.y - 138.0f * S},
                 Point{body_center.x + 32.0f * S, body_center.y - 44.0f * S},
                 Point{body_center.x, body_center.y - 20.0f * S},
                 Point{body_center.x - 32.0f * S, body_center.y - 44.0f * S}},
                rigStyle(pal.accent, outline, outer * 0.7f, 0.0f,
                         light_angle_deg));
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
              rigStyle(pal.primary, outline, outer, inner, light_angle_deg));
  drawCapsule(fb, elbow_r, hand_r, 35.0f * S,
              rigStyle(pal.primary, outline, outer, inner, light_angle_deg));
  drawCircle(fb, hand_r, 35.0f * S,
             rigStyle(pal.skin, outline, outer, detail, light_angle_deg));

  // Neck.
  drawCapsule(fb, Point{body_center.x + yaw * 8.0f * S,
                        body_center.y - 160.0f * S},
              Point{body_center.x + yaw * 16.0f * S,
                    body_center.y - 238.0f * S},
              34.0f * S,
              rigStyle(darkenColor(pal.skin, 0.06f), outline, outer * 0.8f,
                       0.0f, light_angle_deg));

  // Head + hair (back side) + ears.
  const Point hc{anchor.x + yaw * 38.0f * S + lean,
                 body_center.y - 302.0f * S + bounce_offset * 0.45f};
  const float head_r = 150.0f * S * (0.98f + 0.05f * (pop - 1.0f));
  const float head_rx = head_r * (1.0f - 0.10f * yaw_abs);

  // Hair back / side mass shifts opposite yaw for 3/4 volume.
  drawEllipse(fb, Point{hc.x - yaw * 22.0f * S, hc.y - 44.0f * S},
              head_rx * 1.02f, head_r * 0.94f,
              rigStyle(pal.secondary, outline, outer, inner, light_angle_deg));

  // Ears.
  for (int side = -1; side <= 1; side += 2) {
    const float sx = static_cast<float>(side);
    const float ear_x = hc.x + sx * (head_rx - 7.0f * S) - yaw * 12.0f * S;
    drawCircle(fb, Point{ear_x, hc.y + 8.0f * S}, 29.0f * S,
               rigStyle(pal.skin, outline, outer * 0.8f, 0.0f, light_angle_deg));
  }

  // Face skin (separate from hair cap).
  drawEllipse(fb, hc, head_rx, head_r,
              rigStyle(pal.skin, outline, outer, inner, light_angle_deg));

  // Hair cap (fringe) on top.
  drawEllipse(fb, Point{hc.x - yaw * 10.0f * S, hc.y - head_r * 0.62f},
              head_rx * 0.98f, head_r * 0.48f,
              rigStyle(pal.secondary, outline, outer, inner, light_angle_deg));
  // Hair fringe sweep detail.
  drawBezierStroke(
      fb, Point{hc.x - head_rx * 0.72f, hc.y - head_r * 0.36f},
      Point{hc.x - head_rx * 0.22f, hc.y - head_r * 0.62f},
      Point{hc.x + head_rx * 0.26f, hc.y - head_r * 0.24f},
      Point{hc.x + head_rx * 0.66f, hc.y - head_r * 0.42f},
      5.0f * S, darkenColor(pal.secondary, 0.22f), outline, detail);

  // Hat prop.
  if (prop_hat) {
    drawRoundedRect(fb, Point{hc.x, hc.y - head_r * 0.78f},
                    head_rx * 1.30f, 20.0f * S, 14.0f * S,
                    rigStyle(darkenColor(pal.accent, 0.22f), outline,
                             outer, 0.0f, light_angle_deg));
    drawRoundedRect(fb, Point{hc.x, hc.y - head_r * 1.10f},
                    head_rx * 0.82f, 74.0f * S, 34.0f * S,
                    rigStyle(pal.primary, outline, outer, inner,
                             light_angle_deg));
    drawRoundedRect(fb, Point{hc.x, hc.y - head_r * 0.90f},
                    head_rx * 0.86f, 18.0f * S, 8.0f * S,
                    rigStyle(pal.accent, outline, outer * 0.6f, 0.0f,
                             light_angle_deg));
  }

  // ---- Separated face pieces ------------------------------------------------
  const ExpressionCombo combo = expressionCombo(expression);
  const float feature_x = hc.x + yaw * 22.0f * S;
  const float feature_shift = yaw * 16.0f * S;
  const float eye_y = hc.y - 12.0f * S;
  const float brow_y = hc.y - 78.0f * S;
  const bool blink = isBlinking(time);
  const float blink_squash = blink ? 0.12f : 1.0f;

  // Eyes: whites + pupils with gaze offset (eye-leads-head).
  for (int side = -1; side <= 1; side += 2) {
    const float sx = static_cast<float>(side);
    const Point eye_c{feature_x + sx * 56.0f * S + feature_shift, eye_y};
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
                  rigStyle(eye_white, outline, 4.4f * S, 0.0f,
                           light_angle_deg, false));
      const Point pupil_c{eye_c.x + gaze_x * 17.0f * S,
                          eye_c.y + gaze_y * 12.0f * S};
      drawCircle(fb, pupil_c, 20.0f * S * combo.pupil_scale,
                 rigStyle(outline, outline, 0.0f, 0.0f, light_angle_deg,
                          false));
      drawCircle(fb, Point{pupil_c.x - 6.0f * S, pupil_c.y - 7.0f * S},
                 6.5f * S,
                 rigStyle(lightenColor(pal.bg_top, 0.7f), outline, 0.0f,
                          0.0f, light_angle_deg, false));
    }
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
                        rigStyle(teeth_white, outline, 1.8f * S, 0.0f,
                                 light_angle_deg, false));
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
                  rigStyle(mouth_dark, outline, 4.4f * S, 0.0f,
                           light_angle_deg, false));
      drawEllipse(fb, Point{mouth_c.x, mouth_c.y + 30.0f * S},
                  rx * 0.55f, ry * 0.30f,
                  rigStyle(darkenColor(pal.accent, 0.18f), outline, 0.0f,
                           0.0f, light_angle_deg, false));
      break;
    }
    case MouthKind::Grit: {
      drawRoundedRect(fb, Point{mouth_c.x, mouth_c.y + 10.0f * S},
                      66.0f * S * mouth_scale, 22.0f * S, 15.0f * S,
                      rigStyle(teeth_white, outline, 3.6f * S, 0.0f,
                               light_angle_deg, false));
      for (int i = -1; i <= 1; ++i) {
        drawCapsule(fb,
                    Point{mouth_c.x + static_cast<float>(i) * 24.0f * S,
                          mouth_c.y - 10.0f * S},
                    Point{mouth_c.x + static_cast<float>(i) * 24.0f * S,
                          mouth_c.y + 30.0f * S},
                    2.5f * S,
                    rigStyle(outline, outline, 0.0f, 0.0f, light_angle_deg,
                             false));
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
      // Sharp teeth triangles (combinable parts).
      for (int i = -1; i <= 1; ++i) {
        const float tx = mouth_c.x + static_cast<float>(i) * 27.0f * S;
        const float ty = mouth_c.y + 12.0f * S + (i == 0 ? 7.0f * S : 0.0f);
        drawPolygon(fb,
                    {Point{tx - 11.0f * S, ty - 4.0f * S},
                     Point{tx + 11.0f * S, ty - 4.0f * S},
                     Point{tx, ty + 18.0f * S}},
                    rigStyle(teeth_white, outline, 1.8f * S, 0.0f,
                             light_angle_deg, false));
      }
      break;
    }
  }
}

}  // namespace artgen
