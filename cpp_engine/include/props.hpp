// ARTGEN Video Studio — Phase V2 reusable procedural prop library.
//
// Props are rendered with the active style's outer/inner stroke weights,
// directional toon shading and a contact / floor shadow. All colors come from
// the locked scene palette so custom library props stay on-model.
#pragma once

#include <algorithm>
#include <cmath>
#include <string>

#include "palette.hpp"
#include "rasterizer.hpp"

namespace artgen {

inline bool isProceduralProp(const std::string& name) {
  return name == "briefcase" || name == "magnifying_glass" ||
         name == "coin" || name == "chart_card" || name == "scroll" ||
         name == "microphone";
}

inline ShapeStyle propStyle(Color fill, Color outline, Color detail,
                            float outer_px, float inner_px,
                            float light_angle_deg, bool toon = true) {
  ShapeStyle st;
  st.fill = fill;
  st.outline = outline;
  st.detail = detail;
  st.outer_stroke_px = outer_px;
  st.inner_stroke_px = inner_px;
  st.inner_alpha = 0.32f;
  st.light_angle_deg = light_angle_deg;
  st.toon = toon;
  st.toon_strength = 1.0f;
  return st;
}

// Draws a reusable procedural prop centered around `c`. `P` is the pixel
// scale multiplier (1.0 == ~200 px prop at 1080p); outer_px/inner_px are
// already in output pixels.
inline void drawProceduralProp(Framebuffer& fb, const Palette& pal,
                               const std::string& name, Point c, float P,
                               float light_angle_deg, float outer_px,
                               float inner_px, bool floor_shadow,
                               float time = 0.0f) {
  if (P <= 0.0f || !isProceduralProp(name)) return;
  const Color outline = pal.outline;
  const Color detail = darkenColor(pal.outline, 0.12f);
  const float outer = outer_px;
  const float inner = inner_px;

  if (floor_shadow) {
    const float shadow_y =
        c.y + (name == "briefcase" ? 92.0f * P
                 : name == "scroll" ? 108.0f * P
                   : name == "microphone" ? 140.0f * P
                     : name == "chart_card" ? 126.0f * P
                                           : 96.0f * P);
    drawContactShadow(fb, Point{c.x + 8.0f * P, shadow_y}, 112.0f * P,
                      26.0f * P, 0.30f, pal.shadow);
  }

  if (name == "briefcase") {
    drawRoundedRect(fb, Point{c.x, c.y + 12.0f * P}, 96.0f * P, 68.0f * P,
                    18.0f * P,
                    propStyle(pal.primary, outline, detail, outer, inner,
                              light_angle_deg, true));
    // Top handle.
    drawRoundedRect(fb, Point{c.x, c.y - 68.0f * P}, 38.0f * P, 15.0f * P,
                    12.0f * P,
                    propStyle(pal.accent, outline, detail, outer * 0.75f, 0.0f,
                              light_angle_deg, true));
    drawRoundedRect(fb, Point{c.x, c.y - 62.0f * P}, 20.0f * P, 6.0f * P,
                    4.0f * P,
                    propStyle(darkenColor(pal.secondary, 0.2f), outline, detail,
                              0.0f, 0.0f, light_angle_deg, false));
    // Center seam + clasps.
    drawCapsule(fb, Point{c.x - 86.0f * P, c.y + 4.0f * P},
                Point{c.x + 86.0f * P, c.y + 4.0f * P}, 3.0f * P,
                propStyle(detail, outline, detail, 0.0f, 0.0f, light_angle_deg,
                          false));
    for (int side = -1; side <= 1; side += 2) {
      drawRoundedRect(fb,
                      Point{c.x + static_cast<float>(side) * 52.0f * P,
                            c.y - 6.0f * P},
                      12.0f * P, 12.0f * P, 4.0f * P,
                      propStyle(pal.accent, outline, detail, outer * 0.6f,
                                0.0f, light_angle_deg, true));
    }
  } else if (name == "magnifying_glass") {
    const Point lens{c.x - 12.0f * P, c.y - 14.0f * P};
    // Handle.
    drawCapsule(fb, Point{c.x + 52.0f * P, c.y + 54.0f * P},
                Point{c.x + 112.0f * P, c.y + 124.0f * P}, 18.0f * P,
                propStyle(pal.primary, outline, detail, outer, inner,
                          light_angle_deg, true));
    // Lens glass + accent rim.
    ShapeStyle glass =
        propStyle(withAlpha(lightenColor(pal.bg_top, 0.55f), 0.62f), outline,
                  detail, outer, 0.0f, light_angle_deg, false);
    drawCircle(fb, lens, 80.0f * P, glass);
    drawArcStroke(fb, lens, 62.0f * P, 0.0f, 6.28318530718f, 8.0f * P,
                  pal.accent, outline, outer * 0.35f, 28);
    drawArcStroke(fb, lens, 50.0f * P, 3.45f, 4.35f, 5.0f * P,
                  lightenColor(pal.bg_top, 0.85f), outline, 0.0f, 12);
  } else if (name == "coin") {
    const float spin = 1.0f + 0.04f * std::sin(time * 2.4f);
    drawCircle(fb, c, 82.0f * P * spin,
               propStyle(pal.accent, outline, detail, outer, inner,
                         light_angle_deg, true));
    drawArcStroke(fb, c, 60.0f * P * spin, 0.0f, 6.28318530718f, 6.0f * P,
                  darkenColor(pal.accent, 0.22f), outline, 0.0f, 26);
    std::vector<Point> star;
    for (int i = 0; i < 10; ++i) {
      const float a = -1.5707963f + static_cast<float>(i) * 0.62831853f;
      const float r = (i % 2 == 0 ? 34.0f : 15.0f) * P * spin;
      star.push_back(Point{c.x + std::cos(a) * r, c.y + std::sin(a) * r});
    }
    drawPolygon(fb, star,
                propStyle(lightenColor(pal.accent, 0.28f), outline, detail,
                          outer * 0.55f, 0.0f, light_angle_deg, false));
  } else if (name == "chart_card") {
    const Color paper = lightenColor(pal.bg_top, 0.76f);
    drawRoundedRect(fb, c, 88.0f * P, 112.0f * P, 18.0f * P,
                    propStyle(paper, outline, detail, outer, inner,
                              light_angle_deg, true));
    drawRoundedRect(fb, Point{c.x, c.y - 86.0f * P}, 66.0f * P, 11.0f * P,
                    6.0f * P,
                    propStyle(pal.primary, outline, detail, outer * 0.55f,
                              0.0f, light_angle_deg, true));
    const float base_y = c.y + 88.0f * P;
    const float bars[3] = {62.0f, 104.0f, 148.0f};
    const Color bar_cols[3] = {pal.primary, pal.secondary, pal.accent};
    for (int i = 0; i < 3; ++i) {
      const float bx = c.x + (static_cast<float>(i) - 1.0f) * 46.0f * P;
      const float h = bars[i] * P;
      drawRoundedRect(fb, Point{bx, base_y - h * 0.5f}, 16.0f * P, h * 0.5f,
                      7.0f * P,
                      propStyle(bar_cols[i], outline, detail, outer * 0.55f,
                                inner * 0.6f, light_angle_deg, true));
    }
    drawBezierStroke(
        fb, Point{c.x - 58.0f * P, c.y + 20.0f * P},
        Point{c.x - 22.0f * P, c.y - 10.0f * P},
        Point{c.x + 18.0f * P, c.y - 18.0f * P},
        Point{c.x + 58.0f * P, c.y - 62.0f * P}, 6.0f * P,
        darkenColor(pal.primary, 0.18f), outline, outer * 0.28f, 16);
  } else if (name == "scroll") {
    const Color parchment = lightenColor(pal.skin, 0.58f);
    drawRoundedRect(fb, c, 72.0f * P, 96.0f * P, 16.0f * P,
                    propStyle(parchment, outline, detail, outer, inner,
                              light_angle_deg, true));
    for (int row = 0; row < 4; ++row) {
      const float y = c.y - 44.0f * P + static_cast<float>(row) * 26.0f * P;
      const float hw = (row == 3 ? 34.0f : 50.0f) * P;
      drawCapsule(fb, Point{c.x - hw, y}, Point{c.x + hw, y}, 3.2f * P,
                  propStyle(darkenColor(pal.secondary, 0.05f), outline, detail,
                            0.0f, 0.0f, light_angle_deg, false));
    }
    // Rolled top/bottom rods.
    for (int side = -1; side <= 1; side += 2) {
      const float ry = c.y + static_cast<float>(side) * 104.0f * P;
      drawRoundedRect(fb, Point{c.x, ry}, 94.0f * P, 17.0f * P, 14.0f * P,
                      propStyle(pal.secondary, outline, detail, outer * 0.8f,
                                inner * 0.7f, light_angle_deg, true));
      drawCircle(fb, Point{c.x + static_cast<float>(side) * 88.0f * P, ry},
                 16.0f * P,
                 propStyle(lightenColor(pal.secondary, 0.22f), outline, detail,
                           outer * 0.55f, 0.0f, light_angle_deg, true));
    }
    drawCircle(fb, Point{c.x + 44.0f * P, c.y + 56.0f * P}, 15.0f * P,
               propStyle(pal.accent, outline, detail, outer * 0.55f, 0.0f,
                         light_angle_deg, true));
  } else if (name == "microphone") {
    // Handle + collar.
    drawCapsule(fb, Point{c.x, c.y + 114.0f * P}, Point{c.x, c.y + 20.0f * P},
                19.0f * P,
                propStyle(pal.primary, outline, detail, outer, inner,
                          light_angle_deg, true));
    drawRoundedRect(fb, Point{c.x, c.y + 20.0f * P}, 34.0f * P, 11.0f * P,
                    7.0f * P,
                    propStyle(pal.accent, outline, detail, outer * 0.6f, 0.0f,
                              light_angle_deg, true));
    // Head + grille.
    const Point head{c.x, c.y - 42.0f * P};
    drawCircle(fb, head, 60.0f * P,
               propStyle(pal.secondary, outline, detail, outer, inner,
                         light_angle_deg, true));
    for (int i = -1; i <= 1; ++i) {
      drawCapsule(fb, Point{head.x - 40.0f * P, head.y + static_cast<float>(i) * 20.0f * P},
                  Point{head.x + 40.0f * P, head.y + static_cast<float>(i) * 20.0f * P},
                  3.2f * P,
                  propStyle(pal.accent, outline, detail, 0.0f, 0.0f,
                            light_angle_deg, false));
    }
    drawArcStroke(fb, head, 46.0f * P, -1.15f, 1.15f, 5.0f * P,
                  lightenColor(pal.secondary, 0.35f), outline, 0.0f, 14);
  }
}

}  // namespace artgen
