// ARTGEN Video Studio — Phase V1 scene compositor.
//
// Composes layered procedural 2D/2.5D cartoon scenes: parallax backdrop,
// midground, ground plane, motion graphics, modular rig characters with
// expression sequences, mobile-readable caption cards, and scene transitions.
#pragma once

#include <algorithm>
#include <cmath>
#include <cstdio>
#include <cstring>
#include <string>
#include <vector>

#include "camera.hpp"
#include "easing.hpp"
#include "palette.hpp"
#include "rasterizer.hpp"
#include "rig.hpp"
#include "text.hpp"

namespace artgen {

struct ExpressionKey {
  float at = 0.0f;
  std::string expression = "neutral";
  std::string brow;
  std::string mouth;
  std::string gaze;
};

struct SceneCharacter {
  CharacterSpec spec;
  std::vector<ExpressionKey> expressions;
};

struct SceneProp {
  std::string name = "briefcase";
  float x = 0.72f;
  float y = 0.84f;
  float scale = 1.0f;
};

struct MotionGraphic {
  std::string shape = "circle";
  float x = 0.5f;
  float y = 0.28f;
  float size = 30.0f;
  std::string color = "accent";
  float layer = 0.6f;
  float phase = 0.0f;
  float drift = 0.025f;
  float spin = 0.6f;
};

struct SceneSpec {
  std::string id;
  float duration = 1.0f;
  Palette palette = defaultPalette();
  std::string background = "studio";
  std::string midground = "auto";
  bool ground = true;
  std::string caption;
  std::string subtitle;
  std::string transition = "fade";
  float transition_sec = 0.20f;
  float camera_zoom = 1.0f;
  float camera_pan_x = 0.0f;
  float camera_pan_y = 0.0f;
  float light_angle_deg = 49.0f;
  StyleSpec style;
  std::vector<SceneCharacter> characters;
  std::vector<SceneProp> props;
  std::vector<MotionGraphic> motion_graphics;
  std::vector<ExpressionKey> expression_sequence;
};

inline Color paletteColorByName(const Palette& pal, const std::string& name) {
  if (name == "bg_top") return pal.bg_top;
  if (name == "bg_bottom") return pal.bg_bottom;
  if (name == "midground") return pal.midground;
  if (name == "ground") return pal.ground;
  if (name == "primary") return pal.primary;
  if (name == "secondary") return pal.secondary;
  if (name == "accent") return pal.accent;
  if (name == "skin") return pal.skin;
  if (name == "outline") return pal.outline;
  if (name == "shadow") return pal.shadow;
  return pal.accent;
}

inline ShapeStyle flatStyle(Color fill, Color outline, float outer_px,
                            bool toon = false) {
  ShapeStyle st;
  st.fill = fill;
  st.outline = outline;
  st.outer_stroke_px = outer_px;
  st.inner_stroke_px = 0.0f;
  st.toon = toon;
  return st;
}

// Fast anti-aliased trapezoid fill (used for large soft stage light beams so
// their bounding box does not pay the full SDF cost).
inline void fillTrapezoid(Framebuffer& fb, Point top_l, Point top_r,
                          Point bot_l, Point bot_r, const Color& c) {
  const float y_top = top_l.y;
  const float y_bot = bot_l.y;
  if (y_bot <= y_top || y_top >= fb.height || y_bot <= 0.0f) return;
  const int y0 = std::max(0, static_cast<int>(std::floor(y_top)));
  const int y1 = std::min(fb.height - 1, static_cast<int>(std::ceil(y_bot)));
  const float inv_h = 1.0f / (y_bot - y_top);
  for (int y = y0; y <= y1; ++y) {
    const float py = static_cast<float>(y) + 0.5f;
    const float t = clampf((py - y_top) * inv_h, 0.0f, 1.0f);
    const float xl = top_l.x + (bot_l.x - top_l.x) * t;
    const float xr = top_r.x + (bot_r.x - top_r.x) * t;
    const int ix0 = std::max(0, static_cast<int>(std::floor(xl)));
    const int ix1 =
        std::min(fb.width - 1, static_cast<int>(std::ceil(xr)) - 1);
    for (int x = ix0; x <= ix1; ++x) {
      const float px0 = static_cast<float>(x);
      const float cov = std::max(
          0.0f, std::min(xr, px0 + 1.0f) - std::max(xl, px0));
      if (cov > 0.0f) fb.blendPixel(x, y, c, cov);
    }
  }
}

inline void drawBackdrop(Framebuffer& fb, const CameraContext& cam,
                         const Palette& pal, const SceneSpec& scene,
                         float t) {
  const int w = cam.width;
  const int h = cam.height;
  const float S = cam.scaleFor(kBackdropLayer);
  const float tau = 6.28318530717958647692f;

  // Sun / moon halo at the backdrop parallax layer.
  const float drift_x = 0.008f * std::sin(tau * 0.07f * t);
  const Point sun = cam.project(
      Point{(0.20f + drift_x) * static_cast<float>(w),
            (scene.background == "city" ? 0.20f : 0.19f) *
                static_cast<float>(h)},
      kBackdropLayer);
  drawCircle(fb, sun, 150.0f * S,
             flatStyle(withAlpha(pal.accent, 0.22f), pal.outline, 0.0f));
  drawCircle(fb, sun, 96.0f * S,
             flatStyle(lightenColor(pal.accent, 0.22f), pal.outline, 0.0f,
                       true));
  drawCircle(fb, sun, 44.0f * S,
             flatStyle(lightenColor(pal.accent, 0.45f), pal.outline, 0.0f,
                       true));

  if (scene.background == "city" || scene.background == "city_dawn" ||
      scene.background == "skyline") {
    // Wide soft clouds on the backdrop layer.
    for (int i = 0; i < 3; ++i) {
      const float fx = 0.30f + 0.24f * static_cast<float>(i) +
                       0.012f * std::sin(tau * 0.05f * t + i);
      const float fy = 0.15f + 0.07f * static_cast<float>(i % 2);
      const Point c = cam.project(
          Point{fx * static_cast<float>(w), fy * static_cast<float>(h)},
          kBackdropLayer);
      const Color cloud = mixColor(pal.bg_top, Color{255, 255, 255, 255}, 0.42f);
      drawEllipse(fb, c, 128.0f * S, 42.0f * S,
                  flatStyle(withAlpha(cloud, 0.72f), pal.outline, 0.0f));
      drawEllipse(fb, Point{c.x + 74.0f * S, c.y + 8.0f * S}, 84.0f * S,
                  32.0f * S,
                  flatStyle(withAlpha(cloud, 0.62f), pal.outline, 0.0f));
    }
  } else if (scene.background == "stage") {
    // Stage spotlights fanning in from the top corners.
    const Point l = cam.project(Point{0.10f * w, -0.02f * h}, kBackdropLayer);
    const Point r = cam.project(Point{0.90f * w, -0.02f * h}, kBackdropLayer);
    const Color beam = withAlpha(pal.accent, 0.16f);
    const Point lb = cam.project(Point{0.40f * w, 0.72f * h}, kBackdropLayer);
    const Point rb = cam.project(Point{0.60f * w, 0.72f * h}, kBackdropLayer);
    fillTrapezoid(fb, Point{l.x - 22.0f * S, l.y},
                  Point{l.x + 22.0f * S, l.y},
                  Point{lb.x - 130.0f * S, lb.y},
                  Point{lb.x + 70.0f * S, lb.y}, beam);
    fillTrapezoid(fb, Point{r.x - 22.0f * S, r.y},
                  Point{r.x + 22.0f * S, r.y},
                  Point{rb.x - 70.0f * S, rb.y},
                  Point{rb.x + 130.0f * S, rb.y}, beam);
    drawCircle(fb, l, 18.0f * S,
               flatStyle(lightenColor(pal.accent, 0.3f), pal.outline, 0.0f));
    drawCircle(fb, r, 18.0f * S,
               flatStyle(lightenColor(pal.accent, 0.3f), pal.outline, 0.0f));
  } else if (scene.background == "hills" || scene.background == "sky") {
    for (int i = 0; i < 2; ++i) {
      const Point c = cam.project(
          Point{(0.28f + 0.36f * i) * w, (0.26f + 0.04f * i) * h},
          kBackdropLayer);
      const Color cloud = mixColor(pal.bg_top, Color{255, 255, 255, 255}, 0.50f);
      drawEllipse(fb, c, 120.0f * S, 36.0f * S,
                  flatStyle(withAlpha(cloud, 0.70f), pal.outline, 0.0f));
    }
  } else {
    // Studio: big graphic rings behind the character.
    const Point c = cam.project(Point{0.5f * w, 0.36f * h}, kBackdropLayer);
    const float pulse = 1.0f + 0.015f * std::sin(tau * 0.16f * t);
    drawCircle(fb, c, 215.0f * S * pulse,
               flatStyle(withAlpha(pal.midground, 0.26f), pal.outline, 0.0f));
    drawCircle(fb, c, 158.0f * S,
               flatStyle(withAlpha(pal.accent, 0.25f), pal.outline, 0.0f));
  }
}

inline void drawMidground(Framebuffer& fb, const CameraContext& cam,
                          const Palette& pal, const SceneSpec& scene,
                          float t) {
  const int w = cam.width;
  const int h = cam.height;
  const float S = cam.scaleFor(kMidgroundLayer);
  const float horizon_f = 0.765f;
  std::string mg = scene.midground;
  if (mg.empty() || mg == "auto") {
    if (scene.background == "city" || scene.background == "city_dawn" ||
        scene.background == "skyline") {
      mg = "buildings";
    } else if (scene.background == "stage") {
      mg = "stage";
    } else if (scene.background == "hills" || scene.background == "sky") {
      mg = "hills";
    } else {
      mg = "curtains";
    }
  }
  if (mg == "none") return;

  if (mg == "buildings" || mg == "city") {
    static const float kHeights[8] = {310.0f, 230.0f, 380.0f, 270.0f,
                                      430.0f, 250.0f, 340.0f, 200.0f};
    for (int i = 0; i < 8; ++i) {
      const float fx = -0.06f + 0.155f * static_cast<float>(i);
      const Point base = cam.project(
          Point{fx * static_cast<float>(w), horizon_f * static_cast<float>(h)},
          kMidgroundLayer);
      const float bw = 66.0f * S;
      const float bh = kHeights[i] * S * 0.72f;
      const Color body = mixColor(pal.midground, pal.secondary,
                                  0.12f + 0.06f * static_cast<float>(i % 4));
      ShapeStyle st = flatStyle(body, pal.outline, 4.4f * S, true);
      drawRoundedRect(fb, Point{base.x, base.y - bh * 0.5f + 12.0f * S},
                      bw, bh * 0.5f, 10.0f * S, st);
      if (i % 2 == 0) {
        // A few glowing windows (cheap small accent rectangles).
        for (int k = 0; k < 3; ++k) {
          const float wy = base.y - bh * (0.30f + 0.20f * k);
          ShapeStyle win = flatStyle(withAlpha(pal.accent, 0.82f),
                                     pal.outline, 0.0f);
          drawRoundedRect(fb, Point{base.x - bw * 0.36f, wy}, 11.0f * S,
                          14.0f * S, 4.0f * S, win);
          drawRoundedRect(fb, Point{base.x + bw * 0.36f, wy}, 11.0f * S,
                          14.0f * S, 4.0f * S, win);
        }
      }
    }
  } else if (mg == "hills") {
    const Point c1 = cam.project(
        Point{0.32f * w, (horizon_f + 0.06f) * h}, kMidgroundLayer);
    drawEllipse(fb, c1, 360.0f * S, 130.0f * S,
                flatStyle(darkenColor(pal.midground, 0.10f), pal.outline,
                          4.5f * S, true));
    const Point c2 = cam.project(
        Point{0.76f * w, (horizon_f + 0.09f) * h}, kMidgroundLayer);
    drawEllipse(fb, c2, 400.0f * S, 150.0f * S,
                flatStyle(pal.midground, pal.outline, 4.5f * S, true));
  } else if (mg == "curtains") {
    // Stage curtains on both sides with a soft valance.
    const float sway = 10.0f * S * std::sin(t * 1.4f);
    const Point l = cam.project(Point{0.045f * w, 0.43f * h}, kMidgroundLayer);
    const Point r = cam.project(Point{0.955f * w, 0.43f * h}, kMidgroundLayer);
    drawRoundedRect(fb, Point{l.x + sway, l.y}, 80.0f * S, 470.0f * S,
                    38.0f * S,
                    flatStyle(darkenColor(pal.primary, 0.08f), pal.outline,
                              5.0f * S, true));
    drawRoundedRect(fb, Point{r.x - sway, r.y}, 80.0f * S, 470.0f * S,
                    38.0f * S,
                    flatStyle(darkenColor(pal.primary, 0.08f), pal.outline,
                              5.0f * S, true));
    const Point top = cam.project(Point{0.5f * w, 0.055f * h}, kMidgroundLayer);
    drawRoundedRect(fb, top, 390.0f * S, 52.0f * S, 28.0f * S,
                    flatStyle(pal.primary, pal.outline, 5.0f * S, true));
    for (int i = -1; i <= 1; ++i) {
      drawRoundedRect(fb, Point{top.x + static_cast<float>(i) * 150.0f * S,
                                top.y + 10.0f * S},
                      42.0f * S, 44.0f * S, 20.0f * S,
                      flatStyle(pal.accent, pal.outline, 0.0f));
    }
  } else if (mg == "stage") {
    // Centered stage frame with an accent star emblem.
    const Point c = cam.project(Point{0.5f * w, 0.34f * h}, kMidgroundLayer);
    drawRoundedRect(fb, c, 265.0f * S, 152.0f * S, 40.0f * S,
                    flatStyle(darkenColor(pal.midground, 0.06f), pal.outline,
                              5.0f * S, true));
    drawRoundedRect(fb, Point{c.x, c.y + 10.0f * S}, 205.0f * S, 104.0f * S,
                    28.0f * S,
                    flatStyle(withAlpha(pal.secondary, 0.55f), pal.outline,
                              3.0f * S, false));
    std::vector<Point> star;
    const float R = 76.0f * S;
    for (int i = 0; i < 10; ++i) {
      const float a = -1.57079632679f + static_cast<float>(i) * 0.6283185307f +
                      0.18f * std::sin(t * 1.1f);
      const float rr = (i % 2 == 0) ? R : R * 0.46f;
      star.push_back(Point{c.x + std::cos(a) * rr, c.y + std::sin(a) * rr});
    }
    drawPolygon(fb, star,
                flatStyle(pal.accent, pal.outline, 4.5f * S, true));
  }
}

inline void drawGroundPlane(Framebuffer& fb, const CameraContext& cam,
                            const Palette& pal, const SceneSpec& scene) {
  if (!scene.ground) return;
  const int w = cam.width;
  const int h = cam.height;
  const float S = cam.scaleFor(kForegroundLayer);
  const Point hz = cam.project(
      Point{0.5f * static_cast<float>(w), 0.765f * static_cast<float>(h)},
      0.65f);
  int top = static_cast<int>(std::floor(hz.y));
  if (top >= h) return;
  top = std::max(0, top);
  const Color top_col = darkenColor(pal.ground, 0.14f);
  const Color bot_col = lightenColor(pal.ground, 0.05f);
  const int span = std::max(1, h - top);
  const float stripe = std::max(18.0f, 64.0f * S);
  for (int y = top; y < h; ++y) {
    const float ty = static_cast<float>(y - top) / static_cast<float>(span);
    Color c = mixColor(top_col, bot_col, ty);
    const float row_in_band = std::fmod(static_cast<float>(y - top), stripe);
    if (row_in_band < std::max(1.5f, 2.5f * S)) {
      c = darkenColor(c, 0.09f);
    }
    if (y - top < static_cast<int>(std::max(2.0f, 4.0f * S))) {
      c = mixColor(c, pal.accent, 0.30f);
    }
    for (int x = 0; x < w; ++x) fb.setOpaque(x, y, c);
  }
}

inline void drawMotionGraphic(Framebuffer& fb, const CameraContext& cam,
                              const Palette& pal, const MotionGraphic& mg,
                              float t) {
  const float tau = 6.28318530717958647692f;
  const float layer = clampf(mg.layer, 0.2f, 1.0f);
  const float S = cam.scaleFor(layer);
  const float fx = mg.x + mg.drift * std::sin(tau * 0.33f * t + mg.phase);
  const float fy = mg.y +
                   mg.drift * 0.55f * std::cos(tau * 0.27f * t + mg.phase * 1.3f);
  const Point c = cam.project(
      Point{fx * static_cast<float>(cam.width),
            fy * static_cast<float>(cam.height)},
      layer);
  const float size = mg.size * S;
  const float angle = mg.phase + t * mg.spin;
  const Color fill = paletteColorByName(pal, mg.color);
  const ShapeStyle st = flatStyle(fill, pal.outline, 3.2f * S, true);

  if (mg.shape == "star") {
    std::vector<Point> pts;
    for (int i = 0; i < 10; ++i) {
      const float a = angle - 1.57079632679f +
                      static_cast<float>(i) * 0.6283185307f;
      const float rr = (i % 2 == 0) ? size : size * 0.46f;
      pts.push_back(Point{c.x + std::cos(a) * rr, c.y + std::sin(a) * rr});
    }
    drawPolygon(fb, pts, st);
  } else if (mg.shape == "triangle") {
    std::vector<Point> pts;
    for (int i = 0; i < 3; ++i) {
      const float a = angle - 1.57079632679f +
                      static_cast<float>(i) * 2.09439510239f;
      pts.push_back(Point{c.x + std::cos(a) * size,
                          c.y + std::sin(a) * size});
    }
    drawPolygon(fb, pts, st);
  } else if (mg.shape == "bar") {
    drawRoundedRect(fb, c, size, size * 0.34f, size * 0.28f, st, angle);
  } else if (mg.shape == "ring") {
    drawArcStroke(fb, c, size, 0.0f, tau, std::max(2.0f, size * 0.28f), fill,
                  pal.outline, 2.5f * S, 22);
  } else {
    drawCircle(fb, c, size, st);
  }
}

inline void resolveExpression(const SceneCharacter& ch, const SceneSpec& scene,
                              float t, std::string* expression,
                              float* bounce_pop, std::string* brow = nullptr,
                              std::string* mouth = nullptr,
                              std::string* gaze = nullptr) {
  const std::vector<ExpressionKey>& seq =
      !ch.expressions.empty() ? ch.expressions : scene.expression_sequence;
  *expression = ch.spec.expression;
  if (brow) *brow = ch.spec.brow;
  if (mouth) *mouth = ch.spec.mouth;
  if (gaze) *gaze = ch.spec.gaze;
  float latest_at = -1.0f;
  bool found = false;
  for (const ExpressionKey& key : seq) {
    if (key.at <= t + 1e-5f && key.at >= latest_at) {
      latest_at = key.at;
      *expression = key.expression;
      if (brow && !key.brow.empty()) *brow = key.brow;
      if (mouth && !key.mouth.empty()) *mouth = key.mouth;
      if (gaze && !key.gaze.empty()) *gaze = key.gaze;
      found = true;
    }
  }
  if (found) {
    const float p = clampf((t - latest_at) / 0.32f, 0.0f, 1.0f);
    const float b = easeBounce(p);
    *bounce_pop = clampf(1.0f + 2.8f * (b - 1.0f), 0.78f, 1.28f);
  } else {
    *bounce_pop = 1.0f;
  }
}

// Applies a scene's transition envelope in-place. Each scene segment fades /
// slides / zooms / wipes in at the head and out at the tail so concatenated
// per-scene renders show clear animated transitions at every cut.
inline void applySceneTransition(Framebuffer& fb, const SceneSpec& scene,
                                 float t, float duration) {
  if (scene.transition.empty() || scene.transition == "none") return;
  if (duration <= 0.0f) return;
  const float tr = std::min(std::max(0.0f, scene.transition_sec),
                            0.30f * duration);
  if (tr <= 1e-4f) return;
  const float p_in = clampf(t / tr, 0.0f, 1.0f);
  const float p_out = clampf((duration - t) / tr, 0.0f, 1.0f);
  if (p_in >= 0.999f && p_out >= 0.999f) return;
  const Color edge = darkenColor(scene.palette.outline, 0.10f);

  if (scene.transition == "fade") {
    const float e = easeInOutCubic(p_in) * easeInOutCubic(p_out);
    if (e >= 0.999f) return;
    const float inv = 1.0f - e;
    for (size_t i = 0; i < fb.pixels.size(); i += 4) {
      fb.pixels[i + 0] = static_cast<uint8_t>(clampf(
          fb.pixels[i + 0] * e + edge.r * inv, 0.0f, 255.0f) + 0.5f);
      fb.pixels[i + 1] = static_cast<uint8_t>(clampf(
          fb.pixels[i + 1] * e + edge.g * inv, 0.0f, 255.0f) + 0.5f);
      fb.pixels[i + 2] = static_cast<uint8_t>(clampf(
          fb.pixels[i + 2] * e + edge.b * inv, 0.0f, 255.0f) + 0.5f);
      fb.pixels[i + 3] = 255;
    }
    return;
  }

  std::vector<uint8_t> src = fb.pixels;
  const int w = fb.width;
  const int h = fb.height;
  const float e_in = easePicoSuave(p_in);
  const float e_out = easePicoSuave(p_out);

  if (scene.transition == "slide") {
    const float dx = -(1.0f - e_in) * 0.5f * static_cast<float>(w) +
                     (1.0f - e_out) * 0.5f * static_cast<float>(w);
    const int off = static_cast<int>(std::lround(dx));
    for (int y = 0; y < h; ++y) {
      for (int x = 0; x < w; ++x) {
        const int sx = x - off;
        const size_t di = (static_cast<size_t>(y) * w +
                           static_cast<size_t>(x)) * 4;
        if (sx >= 0 && sx < w) {
          const size_t si = (static_cast<size_t>(y) * w +
                             static_cast<size_t>(sx)) * 4;
          std::memcpy(&fb.pixels[di], &src[si], 4);
        } else {
          fb.pixels[di + 0] = edge.r;
          fb.pixels[di + 1] = edge.g;
          fb.pixels[di + 2] = edge.b;
          fb.pixels[di + 3] = 255;
        }
      }
    }
  } else if (scene.transition == "zoom") {
    const float e = easeInOutCubic(p_in) * easeInOutCubic(p_out);
    const float scale = 0.72f + 0.28f * e;
    const float cx = static_cast<float>(w) * 0.5f;
    const float cy = static_cast<float>(h) * 0.5f;
    for (int y = 0; y < h; ++y) {
      for (int x = 0; x < w; ++x) {
        const float sx =
            cx + (static_cast<float>(x) + 0.5f - cx) / scale;
        const float sy =
            cy + (static_cast<float>(y) + 0.5f - cy) / scale;
        const int ix = static_cast<int>(std::floor(sx));
        const int iy = static_cast<int>(std::floor(sy));
        const size_t di = (static_cast<size_t>(y) * w +
                           static_cast<size_t>(x)) * 4;
        if (ix >= 0 && ix < w && iy >= 0 && iy < h) {
          const size_t si = (static_cast<size_t>(iy) * w +
                             static_cast<size_t>(ix)) * 4;
          std::memcpy(&fb.pixels[di], &src[si], 4);
        } else {
          fb.pixels[di + 0] = edge.r;
          fb.pixels[di + 1] = edge.g;
          fb.pixels[di + 2] = edge.b;
          fb.pixels[di + 3] = 255;
        }
      }
    }
  } else if (scene.transition == "wipe") {
    const float e = std::min(easePicoSuave(p_in), easePicoSuave(p_out));
    const int limit = static_cast<int>(std::lround(e * static_cast<float>(w)));
    for (int y = 0; y < h; ++y) {
      for (int x = 0; x < w; ++x) {
        const size_t di = (static_cast<size_t>(y) * w +
                           static_cast<size_t>(x)) * 4;
        if (x < limit) {
          const size_t si = (static_cast<size_t>(y) * w +
                             static_cast<size_t>(x)) * 4;
          std::memcpy(&fb.pixels[di], &src[si], 4);
        } else {
          fb.pixels[di + 0] = edge.r;
          fb.pixels[di + 1] = edge.g;
          fb.pixels[di + 2] = edge.b;
          fb.pixels[di + 3] = 255;
        }
      }
    }
  }
}

inline void renderSceneFrame(Framebuffer& fb, const SceneSpec& scene,
                             int width, int height, int fps, int frameIndex,
                             int totalFrames) {
  if (fb.width != width || fb.height != height ||
      fb.pixels.size() !=
          static_cast<size_t>(width) * static_cast<size_t>(height) * 4) {
    fb.width = width;
    fb.height = height;
    fb.pixels.assign(
        static_cast<size_t>(width) * static_cast<size_t>(height) * 4, 0);
  }
  const float duration = static_cast<float>(totalFrames) /
                         static_cast<float>(std::max(1, fps));
  const float t = static_cast<float>(frameIndex) /
                  static_cast<float>(std::max(1, fps));
  CameraContext cam(width, height, t, scene.camera_zoom, scene.camera_pan_x,
                    scene.camera_pan_y);

  fb.fillVerticalGradient(scene.palette.bg_top, scene.palette.bg_bottom);
  drawBackdrop(fb, cam, scene.palette, scene, t);
  drawMidground(fb, cam, scene.palette, scene, t);
  drawGroundPlane(fb, cam, scene.palette, scene);

  // Motion graphics behind the characters.
  for (const MotionGraphic& mg : scene.motion_graphics) {
    if (mg.layer <= 0.86f) {
      drawMotionGraphic(fb, cam, scene.palette, mg, t);
    }
  }

  // Standalone reusable props (scene-level props[]).
  const float fg_scale = cam.scaleFor(kForegroundLayer);
  for (const SceneProp& sp : scene.props) {
    const Point anchor = cam.project(
        Point{sp.x * static_cast<float>(width), sp.y * static_cast<float>(height)},
        kForegroundLayer);
    drawProceduralProp(fb, scene.palette, sp.name, anchor,
                       fg_scale * sp.scale * 0.72f, scene.style.light_angle_deg,
                       scene.style.outer_stroke_px * fg_scale,
                       scene.style.inner_stroke_px * fg_scale,
                       scene.style.floor_shadow, t);
  }

  for (const SceneCharacter& ch : scene.characters) {
    std::string expression;
    float pop = 1.0f;
    std::string brow, mouth, gaze;
    resolveExpression(ch, scene, t, &expression, &pop, &brow, &mouth, &gaze);
    CharacterSpec spec = ch.spec;
    spec.expression = expression;
    spec.brow = brow;
    spec.mouth = mouth;
    spec.gaze = gaze;
    drawCharacter(fb, cam, scene.palette, spec, t, expression, pop,
                  scene.light_angle_deg, &scene.style);
  }

  // Foreground motion graphics in front of the characters.
  for (const MotionGraphic& mg : scene.motion_graphics) {
    if (mg.layer > 0.86f) {
      drawMotionGraphic(fb, cam, scene.palette, mg, t);
    }
  }

  std::vector<std::string> caption_lines;
  if (!scene.caption.empty()) caption_lines.push_back(scene.caption);
  if (!scene.subtitle.empty()) caption_lines.push_back(scene.subtitle);
  if (!caption_lines.empty()) {
    drawCaption(fb, scene.palette, caption_lines, width, height);
  }

  applySceneTransition(fb, scene, t, duration);
}

}  // namespace artgen
