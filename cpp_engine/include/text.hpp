// ARTGEN Video Studio — Phase V1 caption / text rasterization.
//
// A compact 5x7 block font rendered with anti-aliased rounded caption plates.
// Text uses the scene's locked palette (outline, fill, accent) so captions read
// clearly on mobile screens without any external font dependency.
#pragma once

#include <algorithm>
#include <array>
#include <cmath>
#include <cstdint>
#include <string>
#include <vector>

#include "palette.hpp"
#include "rasterizer.hpp"

namespace artgen {

struct Glyph {
  char ch;
  std::array<uint8_t, 7> rows;
};

inline const Glyph* findGlyph(char raw) {
  char c = raw;
  if (c >= 'a' && c <= 'z') c = static_cast<char>(c - 'a' + 'A');
  static const Glyph kGlyphs[] = {
      {'A', {0x0E, 0x11, 0x11, 0x1F, 0x11, 0x11, 0x11}},
      {'B', {0x1E, 0x11, 0x11, 0x1E, 0x11, 0x11, 0x1E}},
      {'C', {0x0E, 0x11, 0x10, 0x10, 0x10, 0x11, 0x0E}},
      {'D', {0x1E, 0x11, 0x11, 0x11, 0x11, 0x11, 0x1E}},
      {'E', {0x1F, 0x10, 0x10, 0x1E, 0x10, 0x10, 0x1F}},
      {'F', {0x1F, 0x10, 0x10, 0x1E, 0x10, 0x10, 0x10}},
      {'G', {0x0E, 0x11, 0x10, 0x17, 0x11, 0x11, 0x0F}},
      {'H', {0x11, 0x11, 0x11, 0x1F, 0x11, 0x11, 0x11}},
      {'I', {0x0E, 0x04, 0x04, 0x04, 0x04, 0x04, 0x0E}},
      {'J', {0x07, 0x02, 0x02, 0x02, 0x02, 0x12, 0x0C}},
      {'K', {0x11, 0x12, 0x14, 0x18, 0x14, 0x12, 0x11}},
      {'L', {0x10, 0x10, 0x10, 0x10, 0x10, 0x10, 0x1F}},
      {'M', {0x11, 0x1B, 0x15, 0x15, 0x11, 0x11, 0x11}},
      {'N', {0x11, 0x19, 0x15, 0x13, 0x11, 0x11, 0x11}},
      {'O', {0x0E, 0x11, 0x11, 0x11, 0x11, 0x11, 0x0E}},
      {'P', {0x1E, 0x11, 0x11, 0x1E, 0x10, 0x10, 0x10}},
      {'Q', {0x0E, 0x11, 0x11, 0x11, 0x15, 0x12, 0x0D}},
      {'R', {0x1E, 0x11, 0x11, 0x1E, 0x14, 0x12, 0x11}},
      {'S', {0x0F, 0x10, 0x10, 0x0E, 0x01, 0x01, 0x1E}},
      {'T', {0x1F, 0x04, 0x04, 0x04, 0x04, 0x04, 0x04}},
      {'U', {0x11, 0x11, 0x11, 0x11, 0x11, 0x11, 0x0E}},
      {'V', {0x11, 0x11, 0x11, 0x11, 0x11, 0x0A, 0x04}},
      {'W', {0x11, 0x11, 0x11, 0x15, 0x15, 0x1B, 0x11}},
      {'X', {0x11, 0x11, 0x0A, 0x04, 0x0A, 0x11, 0x11}},
      {'Y', {0x11, 0x11, 0x0A, 0x04, 0x04, 0x04, 0x04}},
      {'Z', {0x1F, 0x01, 0x02, 0x04, 0x08, 0x10, 0x1F}},
      {'0', {0x0E, 0x11, 0x13, 0x15, 0x19, 0x11, 0x0E}},
      {'1', {0x04, 0x0C, 0x04, 0x04, 0x04, 0x04, 0x0E}},
      {'2', {0x0E, 0x11, 0x01, 0x02, 0x04, 0x08, 0x1F}},
      {'3', {0x1E, 0x01, 0x01, 0x0E, 0x01, 0x01, 0x1E}},
      {'4', {0x02, 0x06, 0x0A, 0x12, 0x1F, 0x02, 0x02}},
      {'5', {0x1F, 0x10, 0x1E, 0x01, 0x01, 0x11, 0x0E}},
      {'6', {0x06, 0x08, 0x10, 0x1E, 0x11, 0x11, 0x0E}},
      {'7', {0x1F, 0x01, 0x02, 0x04, 0x08, 0x08, 0x08}},
      {'8', {0x0E, 0x11, 0x11, 0x0E, 0x11, 0x11, 0x0E}},
      {'9', {0x0E, 0x11, 0x11, 0x0F, 0x01, 0x02, 0x0C}},
      {'!', {0x04, 0x04, 0x04, 0x04, 0x04, 0x00, 0x04}},
      {'?', {0x0E, 0x11, 0x01, 0x02, 0x04, 0x00, 0x04}},
      {'.', {0x00, 0x00, 0x00, 0x00, 0x00, 0x0C, 0x0C}},
      {',', {0x00, 0x00, 0x00, 0x00, 0x0C, 0x04, 0x08}},
      {'-', {0x00, 0x00, 0x00, 0x1F, 0x00, 0x00, 0x00}},
      {'\'', {0x04, 0x04, 0x00, 0x00, 0x00, 0x00, 0x00}},
      {':', {0x00, 0x0C, 0x0C, 0x00, 0x0C, 0x0C, 0x00}},
      {';', {0x00, 0x0C, 0x0C, 0x00, 0x0C, 0x04, 0x08}},
      {'/', {0x01, 0x02, 0x02, 0x04, 0x08, 0x08, 0x10}},
      {'(', {0x02, 0x04, 0x08, 0x08, 0x08, 0x04, 0x02}},
      {')', {0x08, 0x04, 0x02, 0x02, 0x02, 0x04, 0x08}},
      {'&', {0x0C, 0x12, 0x14, 0x08, 0x15, 0x12, 0x0D}},
      {'%', {0x19, 0x1A, 0x02, 0x04, 0x08, 0x0B, 0x13}},
      {'+', {0x00, 0x04, 0x04, 0x1F, 0x04, 0x04, 0x00}},
      {'_', {0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x1F}},
      {'=', {0x00, 0x00, 0x1F, 0x00, 0x1F, 0x00, 0x00}},
  };
  for (const Glyph& g : kGlyphs) {
    if (g.ch == c) return &g;
  }
  return nullptr;
}

inline int captionCells(const std::string& text) {
  int cells = 0;
  bool any = false;
  for (char c : text) {
    if (c == '\n' || c == '\r') continue;
    if (c == ' ') {
      cells += 6;
      continue;
    }
    any = true;
    cells += 6;
  }
  if (any && cells >= 6) cells -= 1;
  return cells;
}

// Anti-aliased solid rectangle blend (fractional bounds supported).
inline void blendRectAA(Framebuffer& fb, float x0, float y0, float x1, float y1,
                        const Color& c) {
  if (x1 <= x0 || y1 <= y0) return;
  const int ix0 = std::max(0, static_cast<int>(std::floor(x0)));
  const int iy0 = std::max(0, static_cast<int>(std::floor(y0)));
  const int ix1 = std::min(fb.width - 1, static_cast<int>(std::ceil(x1)));
  const int iy1 = std::min(fb.height - 1, static_cast<int>(std::ceil(y1)));
  for (int y = iy0; y <= iy1; ++y) {
    const float py0 = static_cast<float>(y);
    const float cy = std::max(0.0f, std::min(y1, py0 + 1.0f) - std::max(y0, py0));
    if (cy <= 0.0f) continue;
    for (int x = ix0; x <= ix1; ++x) {
      const float px0 = static_cast<float>(x);
      const float cx = std::max(0.0f, std::min(x1, px0 + 1.0f) - std::max(x0, px0));
      if (cx <= 0.0f) continue;
      fb.blendPixel(x, y, c, cx * cy);
    }
  }
}

inline void drawTextLine(Framebuffer& fb, const std::string& text, float x0,
                         float y0, float scale, const Color& fill,
                         const Color& outline) {
  const float outline_px = std::max(1.0f, scale * 0.20f);
  float cursor = x0;
  // Pass 1: outline halo around glyph boundary cells.
  for (char raw : text) {
    if (raw == ' ') {
      cursor += 6.0f * scale;
      continue;
    }
    const Glyph* g = findGlyph(raw);
    if (!g) {
      cursor += 6.0f * scale;
      continue;
    }
    for (int row = 0; row < 7; ++row) {
      for (int col = 0; col < 5; ++col) {
        const bool lit = ((g->rows[static_cast<size_t>(row)] >> (4 - col)) & 1) != 0;
        if (!lit) continue;
        bool boundary = false;
        for (int dr = -1; dr <= 1 && !boundary; ++dr) {
          for (int dc = -1; dc <= 1; ++dc) {
            if (dr == 0 && dc == 0) continue;
            const int nr = row + dr;
            const int nc = col + dc;
            if (nr < 0 || nr >= 7 || nc < 0 || nc >= 5) {
              boundary = true;
              break;
            }
            const bool nlit =
                ((g->rows[static_cast<size_t>(nr)] >> (4 - nc)) & 1) != 0;
            if (!nlit) {
              boundary = true;
              break;
            }
          }
        }
        if (boundary) {
          const float gx = cursor + static_cast<float>(col) * scale;
          const float gy = y0 + static_cast<float>(row) * scale;
          blendRectAA(fb, gx - outline_px, gy - outline_px,
                      gx + scale + outline_px, gy + scale + outline_px, outline);
        }
      }
    }
    cursor += 6.0f * scale;
  }
  // Pass 2: filled runs.
  cursor = x0;
  for (char raw : text) {
    if (raw == ' ') {
      cursor += 6.0f * scale;
      continue;
    }
    const Glyph* g = findGlyph(raw);
    if (!g) {
      cursor += 6.0f * scale;
      continue;
    }
    for (int row = 0; row < 7; ++row) {
      const uint8_t bits = g->rows[static_cast<size_t>(row)];
      int col = 0;
      while (col < 5) {
        while (col < 5 && ((bits >> (4 - col)) & 1) == 0) ++col;
        if (col >= 5) break;
        int end = col;
        while (end < 5 && ((bits >> (4 - end)) & 1) != 0) ++end;
        const float rx0 = cursor + static_cast<float>(col) * scale;
        const float rx1 = cursor + static_cast<float>(end) * scale;
        const float ry0 = y0 + static_cast<float>(row) * scale;
        blendRectAA(fb, rx0, ry0, rx1, ry0 + scale, fill);
        col = end;
      }
    }
    cursor += 6.0f * scale;
  }
}

inline void drawCaption(Framebuffer& fb, const Palette& pal,
                        const std::vector<std::string>& lines, int width,
                        int height) {
  std::vector<std::string> clean;
  int max_cells = 0;
  for (const std::string& raw : lines) {
    std::string s = raw;
    while (!s.empty() && (s.back() == ' ' || s.back() == '\t')) s.pop_back();
    if (s.empty()) continue;
    clean.push_back(s);
    max_cells = std::max(max_cells, captionCells(s));
  }
  if (clean.empty() || max_cells <= 0) return;

  const float S = static_cast<float>(width) / 1080.0f;
  const float pad_x = 38.0f * S;
  const float pad_y = 24.0f * S;
  const float avail_w = 0.88f * static_cast<float>(width) - 2.0f * pad_x;
  const float cap_scale = 9.0f * S;
  const float fit_scale = avail_w / static_cast<float>(max_cells);
  const float scale = std::max(0.6f * S, std::min(cap_scale, fit_scale));

  const int nlines = static_cast<int>(clean.size());
  const float line_h = 7.0f * scale;
  const float line_gap = 3.0f * scale;
  const float text_h = static_cast<float>(nlines) * line_h +
                       static_cast<float>(nlines - 1) * line_gap;
  const float text_w = static_cast<float>(max_cells) * scale;
  const float plate_w = text_w + 2.0f * pad_x;
  const float plate_h = text_h + 2.0f * pad_y;
  const float plate_cx = static_cast<float>(width) * 0.5f;
  float plate_cy = static_cast<float>(height) * 0.905f;
  plate_cy = clampf(plate_cy, plate_h * 0.5f + 10.0f * S,
                    static_cast<float>(height) - plate_h * 0.5f - 10.0f * S);

  ShapeStyle plate_style;
  plate_style.fill = withAlpha(darkenColor(pal.secondary, 0.12f), 0.94f);
  plate_style.outline = pal.outline;
  plate_style.outer_stroke_px = 5.0f * S;
  plate_style.inner_stroke_px = 0.0f;
  plate_style.toon = false;
  drawRoundedRect(fb, Point{plate_cx, plate_cy}, plate_w * 0.5f,
                  plate_h * 0.5f, 34.0f * S, plate_style);

  // Accent underline tab for a mobile-readable caption card.
  ShapeStyle tab_style;
  tab_style.fill = pal.accent;
  tab_style.outline = pal.outline;
  tab_style.outer_stroke_px = 2.5f * S;
  tab_style.inner_stroke_px = 0.0f;
  tab_style.toon = false;
  drawRoundedRect(fb,
                  Point{plate_cx - plate_w * 0.5f + plate_w * 0.16f,
                        plate_cy - plate_h * 0.5f + pad_y * 0.42f},
                  plate_w * 0.11f, 4.2f * S, 4.0f * S, tab_style);

  const Color text_fill = mixColor(Color{255, 255, 255, 255}, pal.skin, 0.10f);
  const Color text_outline = pal.outline;
  float y = plate_cy - text_h * 0.5f;
  for (const std::string& line : clean) {
    const float lw = static_cast<float>(captionCells(line)) * scale;
    const float x = plate_cx - lw * 0.5f;
    drawTextLine(fb, line, x, y, scale, text_fill, text_outline);
    y += line_h + line_gap;
  }
}

}  // namespace artgen
