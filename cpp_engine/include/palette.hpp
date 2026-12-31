// ARTGEN Video Studio — Phase V1 locked procedural cartoon palette.
//
// The palette is intentionally strict: every scene palette must use only the
// locked keys below and valid #RRGGBB colors, so every rendered scene shares a
// consistent, mobile-readable cartoon look.
#pragma once

#include <algorithm>
#include <array>
#include <cctype>
#include <cmath>
#include <cstdint>
#include <string>

namespace artgen {

struct Color {
  uint8_t r = 0;
  uint8_t g = 0;
  uint8_t b = 0;
  uint8_t a = 255;
};

inline int hexNibble(char c) {
  if (c >= '0' && c <= '9') return c - '0';
  if (c >= 'a' && c <= 'f') return 10 + (c - 'a');
  if (c >= 'A' && c <= 'F') return 10 + (c - 'A');
  return -1;
}

inline bool parseHexColor(const std::string& hex, Color* out) {
  if (hex.size() != 7 || hex[0] != '#') return false;
  int vals[6];
  for (int i = 0; i < 6; ++i) {
    vals[i] = hexNibble(hex[static_cast<size_t>(i + 1)]);
    if (vals[i] < 0) return false;
  }
  if (out) {
    out->r = static_cast<uint8_t>(vals[0] * 16 + vals[1]);
    out->g = static_cast<uint8_t>(vals[2] * 16 + vals[3]);
    out->b = static_cast<uint8_t>(vals[4] * 16 + vals[5]);
    out->a = 255;
  }
  return true;
}

inline float clamp01f(float v) {
  return std::max(0.0f, std::min(1.0f, v));
}

inline Color mixColor(const Color& a, const Color& b, float t) {
  t = clamp01f(t);
  return Color{
      static_cast<uint8_t>(std::lround(a.r + (b.r - a.r) * t)),
      static_cast<uint8_t>(std::lround(a.g + (b.g - a.g) * t)),
      static_cast<uint8_t>(std::lround(a.b + (b.b - a.b) * t)),
      static_cast<uint8_t>(std::lround(a.a + (b.a - a.a) * t)),
  };
}

inline Color lightenColor(const Color& c, float amount) {
  const Color white{255, 255, 255, c.a};
  return mixColor(c, white, amount);
}

inline Color darkenColor(const Color& c, float amount) {
  const Color black{0, 0, 0, c.a};
  return mixColor(c, black, amount);
}

inline Color withAlpha(const Color& c, float alpha) {
  Color out = c;
  out.a = static_cast<uint8_t>(std::lround(clamp01f(alpha) * 255.0f));
  return out;
}

struct Palette {
  Color bg_top;
  Color bg_bottom;
  Color midground;
  Color ground;
  Color primary;
  Color secondary;
  Color accent;
  Color skin;
  Color outline;
  Color shadow;
};

constexpr int kPaletteKeyCount = 10;

inline const std::array<const char*, kPaletteKeyCount>& paletteKeys() {
  static const std::array<const char*, kPaletteKeyCount> keys = {
      "bg_top",   "bg_bottom", "midground", "ground", "primary",
      "secondary", "accent",   "skin",     "outline", "shadow",
  };
  return keys;
}

inline int paletteSlot(const std::string& key) {
  const auto& keys = paletteKeys();
  for (int i = 0; i < kPaletteKeyCount; ++i) {
    if (key == keys[static_cast<size_t>(i)]) return i;
  }
  return -1;
}

inline Palette defaultPalette() {
  Palette p;
  parseHexColor("#7EC8E3", &p.bg_top);
  parseHexColor("#F7D9A8", &p.bg_bottom);
  parseHexColor("#5DA9A6", &p.midground);
  parseHexColor("#3F6B57", &p.ground);
  parseHexColor("#F26B4E", &p.primary);
  parseHexColor("#2E4057", &p.secondary);
  parseHexColor("#FFD166", &p.accent);
  parseHexColor("#F2B48C", &p.skin);
  parseHexColor("#1B1B24", &p.outline);
  parseHexColor("#24313F", &p.shadow);
  return p;
}

// Strict enforcement: exactly the locked keys, each valid #RRGGBB.
inline bool validateStrictPalette(const std::array<std::string, kPaletteKeyCount>& raw,
                                  Palette* out, std::string* error) {
  for (int i = 0; i < kPaletteKeyCount; ++i) {
    Color c;
    if (!parseHexColor(raw[static_cast<size_t>(i)], &c)) {
      if (error) {
        *error = std::string("palette color '") + paletteKeys()[static_cast<size_t>(i)] +
                 "' must be #RRGGBB (got '" + raw[static_cast<size_t>(i)] + "')";
      }
      return false;
    }
  }
  if (out) {
    out->bg_top = Color{};
    parseHexColor(raw[0], &out->bg_top);
    parseHexColor(raw[1], &out->bg_bottom);
    parseHexColor(raw[2], &out->midground);
    parseHexColor(raw[3], &out->ground);
    parseHexColor(raw[4], &out->primary);
    parseHexColor(raw[5], &out->secondary);
    parseHexColor(raw[6], &out->accent);
    parseHexColor(raw[7], &out->skin);
    parseHexColor(raw[8], &out->outline);
    parseHexColor(raw[9], &out->shadow);
  }
  return true;
}

}  // namespace artgen
