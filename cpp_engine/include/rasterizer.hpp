// ARTGEN Video Studio — Phase V1 analytical SDF anti-aliased rasterizer.
#pragma once

#include <algorithm>
#include <cmath>
#include <cstddef>
#include <cstdint>
#include <functional>
#include <limits>
#include <vector>

#include "palette.hpp"

namespace artgen {

struct Point {
  float x = 0.0f;
  float y = 0.0f;
};

inline Point operator+(Point a, Point b) { return {a.x + b.x, a.y + b.y}; }
inline Point operator-(Point a, Point b) { return {a.x - b.x, a.y - b.y}; }
inline Point operator*(Point a, float s) { return {a.x * s, a.y * s}; }
inline Point operator/(Point a, float s) { return {a.x / s, a.y / s}; }
inline float dot2(Point a, Point b) { return a.x * b.x + a.y * b.y; }
inline float length2(Point a) { return std::sqrt(dot2(a, a)); }

inline float clampf(float v, float lo, float hi) {
  return std::max(lo, std::min(hi, v));
}

struct Framebuffer {
  int width = 0;
  int height = 0;
  std::vector<uint8_t> pixels;

  Framebuffer() = default;
  Framebuffer(int w, int h)
      : width(w), height(h),
        pixels(static_cast<size_t>(w) * static_cast<size_t>(h) * 4, 0) {}

  inline void blendPixel(int x, int y, const Color& c, float coverage) {
    if (x < 0 || y < 0 || x >= width || y >= height) return;
    const float src_a = clamp01f(c.a / 255.0f) * clamp01f(coverage);
    if (src_a <= 0.0f) return;
    const size_t idx = (static_cast<size_t>(y) * static_cast<size_t>(width) +
                        static_cast<size_t>(x)) * 4;
    uint8_t* dst = &pixels[idx];
    const float inv = 1.0f - src_a;
    dst[0] = static_cast<uint8_t>(clampf(c.r * src_a + dst[0] * inv, 0.0f, 255.0f) + 0.5f);
    dst[1] = static_cast<uint8_t>(clampf(c.g * src_a + dst[1] * inv, 0.0f, 255.0f) + 0.5f);
    dst[2] = static_cast<uint8_t>(clampf(c.b * src_a + dst[2] * inv, 0.0f, 255.0f) + 0.5f);
    dst[3] = 255;
  }

  inline void setOpaque(int x, int y, const Color& c) {
    if (x < 0 || y < 0 || x >= width || y >= height) return;
    const size_t idx = (static_cast<size_t>(y) * static_cast<size_t>(width) +
                        static_cast<size_t>(x)) * 4;
    pixels[idx + 0] = c.r;
    pixels[idx + 1] = c.g;
    pixels[idx + 2] = c.b;
    pixels[idx + 3] = 255;
  }

  void fillVerticalGradient(const Color& top, const Color& bottom) {
    for (int y = 0; y < height; ++y) {
      const float t = height > 1
                          ? static_cast<float>(y) / static_cast<float>(height - 1)
                          : 0.0f;
      const Color row = mixColor(top, bottom, t);
      for (int x = 0; x < width; ++x) {
        setOpaque(x, y, row);
      }
    }
  }
};

struct ShapeStyle {
  Color fill{255, 255, 255, 255};
  Color outline{0, 0, 0, 255};
  Color detail{0, 0, 0, 255};
  float outer_stroke_px = 0.0f;
  float inner_stroke_px = 0.0f;
  float inner_alpha = 0.35f;
  float light_angle_deg = 45.0f;
  float toon_strength = 1.0f;
  bool toon = true;
};

struct StyleBuilder {
  Color fill;
  Color outline;
  float outer = 0.0f;
  float inner = 0.0f;
  float light_angle = 45.0f;
  bool toon = true;
  float inner_alpha = 0.35f;

  ShapeStyle build() const {
    ShapeStyle s;
    s.fill = fill;
    s.outline = outline;
    s.detail = darkenColor(outline, 0.15f);
    s.outer_stroke_px = outer;
    s.inner_stroke_px = inner;
    s.inner_alpha = inner_alpha;
    s.light_angle_deg = light_angle;
    s.toon = toon;
    s.toon_strength = 1.0f;
    return s;
  }
};

// ---- Signed distance primitives -------------------------------------------
inline float sdCircle(Point p, Point c, float r) {
  return length2(p - c) - r;
}

inline float sdEllipseApprox(Point p, Point c, float rx, float ry) {
  const float dx = (p.x - c.x) / std::max(1e-4f, rx);
  const float dy = (p.y - c.y) / std::max(1e-4f, ry);
  const float k = std::sqrt(dx * dx + dy * dy);
  return (k - 1.0f) * std::min(rx, ry);
}

inline float sdRoundedBox(Point p, Point c, float hw, float hh, float radius,
                          float angle_rad = 0.0f) {
  float dx = p.x - c.x;
  float dy = p.y - c.y;
  if (angle_rad != 0.0f) {
    const float ca = std::cos(-angle_rad);
    const float sa = std::sin(-angle_rad);
    const float rx = dx * ca - dy * sa;
    const float ry = dx * sa + dy * ca;
    dx = rx;
    dy = ry;
  }
  const float r = std::min(radius, std::min(hw, hh));
  const float qx = std::fabs(dx) - hw + r;
  const float qy = std::fabs(dy) - hh + r;
  const float ax = std::max(qx, 0.0f);
  const float ay = std::max(qy, 0.0f);
  return std::sqrt(ax * ax + ay * ay) + std::min(std::max(qx, qy), 0.0f) - r;
}

inline float sdCapsule(Point p, Point a, Point b, float r) {
  const Point pa = p - a;
  const Point ba = b - a;
  const float denom = std::max(1e-6f, dot2(ba, ba));
  const float h = clampf(dot2(pa, ba) / denom, 0.0f, 1.0f);
  return length2(pa - ba * h) - r;
}

inline float sdSegment(Point p, Point a, Point b) {
  const Point pa = p - a;
  const Point ba = b - a;
  const float denom = std::max(1e-6f, dot2(ba, ba));
  const float h = clampf(dot2(pa, ba) / denom, 0.0f, 1.0f);
  return length2(pa - ba * h);
}

inline float sdPolygon(Point p, const std::vector<Point>& v) {
  const size_t n = v.size();
  if (n == 0) return 1e9f;
  if (n == 1) return length2(p - v[0]);
  if (n == 2) return sdSegment(p, v[0], v[1]);
  float d = dot2(p - v[0], p - v[0]);
  bool inside = false;
  for (size_t i = 0, j = n - 1; i < n; j = i++) {
    const Point vi = v[i];
    const Point vj = v[j];
    const Point e = vj - vi;
    const Point w = p - vi;
    const float denom = std::max(1e-6f, dot2(e, e));
    const float b = clampf(dot2(w, e) / denom, 0.0f, 1.0f);
    const Point q = w - e * b;
    d = std::min(d, dot2(q, q));
    const bool cond = ((vi.y > p.y) != (vj.y > p.y)) &&
                      (p.x < (vj.x - vi.x) * (p.y - vi.y) /
                                 ((vj.y - vi.y) != 0.0f ? (vj.y - vi.y) : 1e-6f) +
                             vi.x);
    if (cond) inside = !inside;
  }
  const float dist = std::sqrt(d);
  return inside ? -dist : dist;
}

inline float sdPolyline(Point p, const std::vector<Point>& pts) {
  if (pts.empty()) return 1e9f;
  if (pts.size() == 1) return length2(p - pts[0]);
  float d = 1e9f;
  for (size_t i = 0; i + 1 < pts.size(); ++i) {
    d = std::min(d, sdSegment(p, pts[i], pts[i + 1]));
  }
  return d;
}

// Analytical SDF renderer with variable-weight outer contour, thin inner
// detail stroke, and 2-3 tone toon shading driven by light_angle_deg.
template <typename SDF>
inline void drawSDF(Framebuffer& fb, SDF sdf, int x0, int y0, int x1, int y1,
                    const ShapeStyle& style) {
  x0 = std::max(0, x0);
  y0 = std::max(0, y0);
  x1 = std::min(fb.width - 1, x1);
  y1 = std::min(fb.height - 1, y1);
  if (x0 > x1 || y0 > y1) return;

  const float outer = std::max(0.0f, style.outer_stroke_px);
  const float inner = std::max(0.0f, style.inner_stroke_px);
  const float rad = style.light_angle_deg * 0.017453292519943295f;
  const float lx = std::cos(rad);
  const float ly = -std::sin(rad);
  const float cx = 0.5f * static_cast<float>(x0 + x1);
  const float cy = 0.5f * static_cast<float>(y0 + y1);
  const float bw = static_cast<float>(x1 - x0 + 1);
  const float bh = static_cast<float>(y1 - y0 + 1);
  const float half_diag = std::max(1.0f, 0.5f * std::sqrt(bw * bw + bh * bh));
  const Color outline_col = style.outline;
  const Color base_col = style.fill;
  const bool draw_outer = outer > 0.01f && outline_col.a > 0;
  const bool draw_inner = inner > 0.01f && style.inner_alpha > 0.01f;
  const bool opaque_fill = base_col.a >= 255;
  const Color hi_col =
      lightenColor(base_col, 0.20f * style.toon_strength);
  const Color lo_col = darkenColor(base_col, 0.20f * style.toon_strength);
  const Color detail_col = style.detail;
  const float detail_alpha = clamp01f(style.inner_alpha);
  const float detail_a = detail_alpha * clamp01f(detail_col.a / 255.0f);
  const float inv_half_diag = 1.0f / half_diag;

  for (int y = y0; y <= y1; ++y) {
    const float py = static_cast<float>(y) + 0.5f;
    for (int x = x0; x <= x1; ++x) {
      const float px = static_cast<float>(x) + 0.5f;
      const Point p{px, py};
      const float d = sdf(p);
      const float cov_fill = clamp01f(0.5f - d);

      if (cov_fill >= 0.999f && opaque_fill) {
        // Opaque interior fast path: the fill completely hides the outer
        // stroke, so write the shaded pixel directly.
        const float shade = ((px - cx) * lx + (py - cy) * ly) * inv_half_diag;
        uint8_t r = base_col.r;
        uint8_t g = base_col.g;
        uint8_t b = base_col.b;
        if (style.toon) {
          if (shade > 0.18f) {
            r = hi_col.r;
            g = hi_col.g;
            b = hi_col.b;
          } else if (shade < -0.16f) {
            r = lo_col.r;
            g = lo_col.g;
            b = lo_col.b;
          }
        }
        if (draw_inner) {
          const float cov_band =
              cov_fill - clamp01f(0.5f - (d + inner));
          if (cov_band > 0.0f) {
            const float a = cov_band * detail_a;
            const float inv = 1.0f - a;
            r = static_cast<uint8_t>(
                clampf(r * inv + detail_col.r * a, 0.0f, 255.0f) + 0.5f);
            g = static_cast<uint8_t>(
                clampf(g * inv + detail_col.g * a, 0.0f, 255.0f) + 0.5f);
            b = static_cast<uint8_t>(
                clampf(b * inv + detail_col.b * a, 0.0f, 255.0f) + 0.5f);
          }
        }
        const size_t idx =
            (static_cast<size_t>(y) * static_cast<size_t>(fb.width) +
             static_cast<size_t>(x)) * 4;
        fb.pixels[idx + 0] = r;
        fb.pixels[idx + 1] = g;
        fb.pixels[idx + 2] = b;
        fb.pixels[idx + 3] = 255;
        continue;
      }

      if (draw_outer) {
        const float cov_outer = clamp01f(0.5f - (d - outer));
        if (cov_outer > 0.0f) {
          fb.blendPixel(x, y, outline_col, cov_outer);
        }
      }
      if (cov_fill <= 0.0f) continue;

      Color col = base_col;
      if (style.toon) {
        // Fast 3-tone cel shading driven by the requested light direction:
        // highlight on the lit side, base in the middle, shadow opposite.
        const float shade =
            ((px - cx) * lx + (py - cy) * ly) * inv_half_diag;
        if (shade > 0.18f) {
          col = hi_col;
        } else if (shade < -0.16f) {
          col = lo_col;
        }
      }
      fb.blendPixel(x, y, col, cov_fill);

      if (draw_inner) {
        const float cov_band =
            cov_fill - clamp01f(0.5f - (d + inner));
        if (cov_band > 0.0f) {
          fb.blendPixel(x, y, detail_col, cov_band * detail_alpha);
        }
      }
    }
  }
}

inline void padBounds(float bx0, float by0, float bx1, float by1, float pad,
                      int* x0, int* y0, int* x1, int* y1) {
  *x0 = static_cast<int>(std::floor(bx0 - pad));
  *y0 = static_cast<int>(std::floor(by0 - pad));
  *x1 = static_cast<int>(std::ceil(bx1 + pad));
  *y1 = static_cast<int>(std::ceil(by1 + pad));
}

inline void drawCircle(Framebuffer& fb, Point c, float r, const ShapeStyle& style) {
  const float pad = style.outer_stroke_px + 2.0f;
  int x0, y0, x1, y1;
  padBounds(c.x - r, c.y - r, c.x + r, c.y + r, pad, &x0, &y0, &x1, &y1);
  const auto sdf = [c, r](Point p) { return sdCircle(p, c, r); };
  drawSDF(fb, sdf, x0, y0, x1, y1, style);
}

inline void drawEllipse(Framebuffer& fb, Point c, float rx, float ry,
                        const ShapeStyle& style) {
  const float pad = style.outer_stroke_px + 2.0f;
  int x0, y0, x1, y1;
  padBounds(c.x - rx, c.y - ry, c.x + rx, c.y + ry, pad, &x0, &y0, &x1, &y1);
  const auto sdf = [c, rx, ry](Point p) { return sdEllipseApprox(p, c, rx, ry); };
  drawSDF(fb, sdf, x0, y0, x1, y1, style);
}

inline void drawRoundedRect(Framebuffer& fb, Point c, float hw, float hh,
                            float radius, const ShapeStyle& style,
                            float angle_rad = 0.0f) {
  const float extent = std::sqrt(hw * hw + hh * hh);
  const float pad = style.outer_stroke_px + 2.0f;
  int x0, y0, x1, y1;
  padBounds(c.x - extent, c.y - extent, c.x + extent, c.y + extent, pad,
            &x0, &y0, &x1, &y1);
  const auto sdf = [c, hw, hh, radius, angle_rad](Point p) {
    return sdRoundedBox(p, c, hw, hh, radius, angle_rad);
  };
  drawSDF(fb, sdf, x0, y0, x1, y1, style);
}

inline void drawCapsule(Framebuffer& fb, Point a, Point b, float r,
                        const ShapeStyle& style) {
  const float pad = r + style.outer_stroke_px + 2.0f;
  int x0, y0, x1, y1;
  padBounds(std::min(a.x, b.x), std::min(a.y, b.y),
            std::max(a.x, b.x), std::max(a.y, b.y), pad, &x0, &y0, &x1, &y1);
  const auto sdf = [a, b, r](Point p) { return sdCapsule(p, a, b, r); };
  drawSDF(fb, sdf, x0, y0, x1, y1, style);
}

inline void drawPolygon(Framebuffer& fb, const std::vector<Point>& pts,
                        const ShapeStyle& style) {
  if (pts.empty()) return;
  float minx = pts[0].x, maxx = pts[0].x, miny = pts[0].y, maxy = pts[0].y;
  for (const auto& p : pts) {
    minx = std::min(minx, p.x);
    maxx = std::max(maxx, p.x);
    miny = std::min(miny, p.y);
    maxy = std::max(maxy, p.y);
  }
  const float pad = style.outer_stroke_px + 2.0f;
  int x0, y0, x1, y1;
  padBounds(minx, miny, maxx, maxy, pad, &x0, &y0, &x1, &y1);
  const auto sdf = [&pts](Point p) { return sdPolygon(p, pts); };
  drawSDF(fb, sdf, x0, y0, x1, y1, style);
}

inline std::vector<Point> sampleCubicBezier(Point p0, Point p1, Point p2,
                                            Point p3, int segments = 18) {
  std::vector<Point> pts;
  pts.reserve(static_cast<size_t>(segments) + 1);
  for (int i = 0; i <= segments; ++i) {
    const float t = static_cast<float>(i) / static_cast<float>(segments);
    const float u = 1.0f - t;
    const float b0 = u * u * u;
    const float b1 = 3.0f * u * u * t;
    const float b2 = 3.0f * u * t * t;
    const float b3 = t * t * t;
    pts.push_back(Point{b0 * p0.x + b1 * p1.x + b2 * p2.x + b3 * p3.x,
                        b0 * p0.y + b1 * p1.y + b2 * p2.y + b3 * p3.y});
  }
  return pts;
}

inline void drawPolylineStroke(Framebuffer& fb, const std::vector<Point>& pts,
                               float width_px, const ShapeStyle& style) {
  if (pts.empty()) return;
  float minx = pts[0].x, maxx = pts[0].x, miny = pts[0].y, maxy = pts[0].y;
  for (const auto& p : pts) {
    minx = std::min(minx, p.x);
    maxx = std::max(maxx, p.x);
    miny = std::min(miny, p.y);
    maxy = std::max(maxy, p.y);
  }
  const float half = width_px * 0.5f;
  const float pad = half + style.outer_stroke_px + 2.0f;
  int x0, y0, x1, y1;
  padBounds(minx, miny, maxx, maxy, pad, &x0, &y0, &x1, &y1);
  const auto sdf = [&pts, half](Point p) { return sdPolyline(p, pts) - half; };
  drawSDF(fb, sdf, x0, y0, x1, y1, style);
}

inline void drawBezierStroke(Framebuffer& fb, Point p0, Point p1, Point p2,
                             Point p3, float width_px, Color fill,
                             Color outline, float outline_px,
                             int segments = 18) {
  ShapeStyle st;
  st.fill = fill;
  st.outline = outline;
  st.outer_stroke_px = outline_px;
  st.toon = false;
  const std::vector<Point> pts = sampleCubicBezier(p0, p1, p2, p3, segments);
  drawPolylineStroke(fb, pts, width_px, st);
}

inline void drawArcStroke(Framebuffer& fb, Point c, float radius, float a0,
                          float a1, float width_px, Color fill, Color outline,
                          float outline_px, int segments = 20) {
  std::vector<Point> pts;
  pts.reserve(static_cast<size_t>(segments) + 1);
  for (int i = 0; i <= segments; ++i) {
    const float t = static_cast<float>(i) / static_cast<float>(segments);
    const float a = a0 + (a1 - a0) * t;
    pts.push_back(Point{c.x + std::cos(a) * radius, c.y + std::sin(a) * radius});
  }
  ShapeStyle st;
  st.fill = fill;
  st.outline = outline;
  st.outer_stroke_px = outline_px;
  st.toon = false;
  drawPolylineStroke(fb, pts, width_px, st);
}

// Soft contact / floor shadow ellipse so characters and props never float.
inline void drawContactShadow(Framebuffer& fb, Point c, float rx, float ry,
                              float alpha, Color shadow_color) {
  if (rx <= 0.0f || ry <= 0.0f || alpha <= 0.0f) return;
  const int x0 = std::max(0, static_cast<int>(std::floor(c.x - rx - 1.0f)));
  const int y0 = std::max(0, static_cast<int>(std::floor(c.y - ry - 1.0f)));
  const int x1 = std::min(fb.width - 1, static_cast<int>(std::ceil(c.x + rx + 1.0f)));
  const int y1 = std::min(fb.height - 1, static_cast<int>(std::ceil(c.y + ry + 1.0f)));
  for (int y = y0; y <= y1; ++y) {
    for (int x = x0; x <= x1; ++x) {
      const float dx = (static_cast<float>(x) + 0.5f - c.x) / rx;
      const float dy = (static_cast<float>(y) + 0.5f - c.y) / ry;
      const float r = std::sqrt(dx * dx + dy * dy);
      if (r >= 1.0f) continue;
      const float falloff = (1.0f - r) * (1.0f - r);
      fb.blendPixel(x, y, shadow_color, alpha * falloff);
    }
  }
}

}  // namespace artgen
