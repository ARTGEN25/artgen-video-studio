// ARTGEN Video Studio — Phase V1 engine self-test.
//
// Exercises the palette validator, every easing curve (including bounce
// overshoot and continuous camera velocity), the SDF rasterizer, caption text
// rasterization, character expression combos + blinks, and scene composition.
#include <chrono>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <string>
#include <vector>

#include "camera.hpp"
#include "easing.hpp"
#include "palette.hpp"
#include "rasterizer.hpp"
#include "rig.hpp"
#include "scene.hpp"
#include "text.hpp"

namespace {

int g_checks = 0;
int g_failures = 0;

void check(bool cond, const char* label) {
  ++g_checks;
  if (!cond) {
    ++g_failures;
    std::fprintf(stderr, "SELFTEST_FAIL check: %s\n", label);
  }
}

template <typename Fn>
float max_over_range(Fn fn, float lo, float hi, int steps, float* at_out) {
  float best = -1e9f;
  float at = lo;
  for (int i = 0; i <= steps; ++i) {
    const float t = lo + (hi - lo) * static_cast<float>(i) /
                             static_cast<float>(steps);
    const float v = fn(t);
    if (v > best) {
      best = v;
      at = t;
    }
  }
  if (at_out) *at_out = at;
  return best;
}

uint64_t hash_pixels(const artgen::Framebuffer& fb) {
  uint64_t h = 1469598103934665603ull;
  for (uint8_t b : fb.pixels) {
    h ^= b;
    h *= 1099511628211ull;
  }
  return h;
}

void test_palette() {
  artgen::Color c;
  check(artgen::parseHexColor("#12ABef", &c), "parse valid #RRGGBB");
  check(c.r == 0x12 && c.g == 0xAB && c.b == 0xEF && c.a == 255,
        "parse channel values");
  check(!artgen::parseHexColor("#12345", &c), "reject short hex");
  check(!artgen::parseHexColor("12ABEF", &c), "reject missing #");
  check(!artgen::parseHexColor("#GGGGGG", &c), "reject non-hex digits");
  const auto& keys = artgen::paletteKeys();
  check(artgen::kPaletteKeyCount == 10, "locked palette key count");
  check(std::string(keys[0]) == "bg_top" && std::string(keys[9]) == "shadow",
        "locked palette key order");
  std::array<std::string, artgen::kPaletteKeyCount> good = {
      "#7EC8E3", "#F7D9A8", "#5DA9A6", "#3F6B57", "#F26B4E",
      "#2E4057", "#FFD166", "#F2B48C", "#1B1B24", "#24313F"};
  artgen::Palette pal;
  std::string err;
  check(artgen::validateStrictPalette(good, &pal, &err),
        "validate strict palette");
  check(pal.primary.r == 0xF2 && pal.accent.g == 0xD1, "palette fields");
  std::array<std::string, artgen::kPaletteKeyCount> bad = good;
  bad[4] = "orange";
  check(!artgen::validateStrictPalette(bad, &pal, &err),
        "reject non-hex palette color");
}

void test_easing() {
  using namespace artgen;
  check(std::fabs(easeLinear(0.0f)) < 1e-6f &&
            std::fabs(easeLinear(1.0f) - 1.0f) < 1e-6f &&
            std::fabs(easeLinear(0.5f) - 0.5f) < 1e-6f,
        "linear endpoints + midpoint");

  check(std::fabs(easeInOutCubic(0.0f)) < 1e-6f &&
            std::fabs(easeInOutCubic(1.0f) - 1.0f) < 1e-6f &&
            std::fabs(easeInOutCubic(0.5f) - 0.5f) < 1e-5f,
        "ease_in_out endpoints + midpoint");
  check(std::fabs(easeInOutCubic(0.25f) + easeInOutCubic(0.75f) - 1.0f) <
            1e-5f,
        "ease_in_out symmetry");

  check(std::fabs(easePicoSuave(0.0f)) < 1e-6f &&
            std::fabs(easePicoSuave(1.0f) - 1.0f) < 1e-6f &&
            std::fabs(easePicoSuave(0.5f) - 0.5f) < 1e-6f,
        "pico_suave endpoints + midpoint");
  const float pico_slow = easePicoSuave(0.1f) - easePicoSuave(0.05f);
  const float pico_fast = easePicoSuave(0.525f) - easePicoSuave(0.475f);
  check(pico_fast > pico_slow * 2.0f, "pico_suave peak velocity mid");

  float bounce_at = 0.0f;
  const float bounce_max = max_over_range(easeBounce, 0.0f, 1.0f, 400,
                                          &bounce_at);
  check(bounce_max > 1.05f, "bounce overshoot above 1.0");
  check(bounce_at > 0.35f && bounce_at < 0.75f, "bounce overshoot timing");
  check(std::fabs(easeBounce(0.0f)) < 1e-6f &&
            std::fabs(easeBounce(1.0f) - 1.0f) < 1e-6f,
        "bounce endpoints settle");
  check(easeBounce(0.5f) > 0.85f && easeBounce(0.95f) > 0.99f,
        "bounce settles toward 1");

  const float spring_at = 0.0f;
  float spring_peak = -1e9f;
  float spring_peak_at = 0.0f;
  for (int i = 0; i <= 400; ++i) {
    const float t = static_cast<float>(i) / 400.0f;
    const float v = easeSpring(t);
    if (v > spring_peak) {
      spring_peak = v;
      spring_peak_at = t;
    }
  }
  (void)spring_at;
  check(std::fabs(easeSpring(0.0f)) < 1e-6f &&
            std::fabs(easeSpring(1.0f) - 1.0f) < 1e-6f,
        "spring endpoints");
  check(spring_peak > 1.001f && spring_peak_at > 0.1f &&
            spring_peak_at < 1.0f,
        "spring overshoots and settles");

  check(easingValue(Easing::Linear, 0.3f) == easeLinear(0.3f),
        "easingValue linear dispatch");
  check(parseEasing("pico_suave") == Easing::PicoSuave,
        "parseEasing pico_suave");
  check(parseEasing("bounce") == Easing::Bounce, "parseEasing bounce");
  check(parseEasing("spring") == Easing::Spring, "parseEasing spring");

  // continuous_camera must never freeze: finite-difference velocity is
  // non-zero for zoom, pan, slide, shake and roll.
  const float ts[3] = {0.40f, 1.30f, 2.75f};
  for (float t : ts) {
    const CameraMotion a = continuous_camera(t);
    const CameraMotion b = continuous_camera(t + 0.02f);
    const CameraMotion c = continuous_camera(t + 0.04f);
    const float vzoom = std::fabs((c.zoom - a.zoom) / 0.04f);
    const float vpanx = std::fabs((c.pan_x - a.pan_x) / 0.04f);
    const float vpany = std::fabs((c.pan_y - a.pan_y) / 0.04f);
    const float vslide = std::fabs((c.slide - a.slide) / 0.04f);
    const float vshake = std::fabs((c.shake_x - a.shake_x) / 0.04f) +
                         std::fabs((c.shake_y - a.shake_y) / 0.04f);
    const float vroll = std::fabs((c.roll - a.roll) / 0.04f);
    check(vzoom + vpanx + vpany + vslide + vshake + vroll > 1e-3f,
          "continuous_camera non-zero velocity");
    check(a.zoom > 0.95f && a.zoom < 1.15f, "continuous_camera zoom range");
    (void)b;
  }
  const CameraMotion m0 = continuous_camera(0.0f);
  const CameraMotion m1 = continuousCamera(0.25f);
  check(std::fabs(m0.pan_x - m1.pan_x) > 1e-5f ||
            std::fabs(m0.zoom - m1.zoom) > 1e-5f ||
            std::fabs(m0.slide - m1.slide) > 1e-5f,
        "continuous_camera alias moves");
}

void test_rasterizer() {
  using namespace artgen;
  Palette pal = defaultPalette();
  Framebuffer fb(320, 480);
  fb.fillVerticalGradient(pal.bg_top, pal.bg_bottom);
  const uint64_t bg_hash = hash_pixels(fb);
  check(bg_hash != 0, "gradient framebuffer populated");
  ShapeStyle st;
  st.fill = pal.primary;
  st.outline = pal.outline;
  st.outer_stroke_px = 5.0f;
  st.inner_stroke_px = 2.0f;
  st.light_angle_deg = 45.0f;
  st.toon = true;
  drawCircle(fb, Point{160, 150}, 70, st);
  drawRoundedRect(fb, Point{100, 300}, 60, 40, 14, st, 0.25f);
  drawCapsule(fb, Point{210, 250}, Point{260, 350}, 18, st);
  drawPolygon(fb, {Point{40, 420}, Point{120, 380}, Point{160, 450}}, st);
  drawBezierStroke(fb, Point{20, 40}, Point{90, 10}, Point{170, 70},
                   Point{240, 30}, 8.0f, pal.accent, pal.outline, 2.0f);
  drawArcStroke(fb, Point{180, 80}, 45, 0.2f, 3.0f, 7.0f, pal.accent,
                pal.outline, 2.0f);
  drawContactShadow(fb, Point{160, 440}, 90, 18, 0.5f, pal.shadow);
  const uint64_t art_hash = hash_pixels(fb);
  check(art_hash != bg_hash, "rasterizer shapes modify framebuffer");

  // Verify 3-tone cel shading produces highlight/base/shadow variation.
  int distinct = 0;
  Color samples[16];
  for (int y = 80; y < 230 && distinct < 16; y += 3) {
    for (int x = 90; x < 230 && distinct < 16; x += 3) {
      const size_t i =
          (static_cast<size_t>(y) * fb.width + static_cast<size_t>(x)) * 4;
      const Color c{fb.pixels[i], fb.pixels[i + 1], fb.pixels[i + 2], 255};
      bool seen = false;
      for (int k = 0; k < distinct; ++k) {
        if (samples[k].r == c.r && samples[k].g == c.g &&
            samples[k].b == c.b) {
          seen = true;
          break;
        }
      }
      if (!seen) samples[distinct++] = c;
    }
  }
  check(distinct >= 3, "toon shading produces multiple tones");

  // Variable stroke weights: outer stroke pixels exist outside the fill edge.
  Framebuffer thin(120, 120);
  thin.fillVerticalGradient(pal.bg_top, pal.bg_top);
  ShapeStyle no_outline = st;
  no_outline.outer_stroke_px = 0.0f;
  no_outline.inner_stroke_px = 0.0f;
  Framebuffer with_outer = thin;
  drawCircle(thin, Point{60, 60}, 30, no_outline);
  drawCircle(with_outer, Point{60, 60}, 30, st);
  check(hash_pixels(thin) != hash_pixels(with_outer),
        "outer stroke weight changes output");
}

void test_text_and_rig() {
  using namespace artgen;
  Palette pal = defaultPalette();
  Framebuffer text_fb(540, 960);
  text_fb.fillVerticalGradient(pal.bg_top, pal.bg_bottom);
  const uint64_t before = hash_pixels(text_fb);
  drawCaption(text_fb, pal, {"PHASE V1 CAPTION TEST", "MULTI LINE"}, 540, 960);
  check(hash_pixels(text_fb) != before, "caption text rasterized");

  // All seven expressions must render distinct mobile-readable faces.
  std::vector<uint64_t> hashes;
  const char* expressions[] = {"neutral", "happy", "angry", "shocked",
                               "sad", "suspicious", "villain"};
  for (const char* expr : expressions) {
    Framebuffer fb(360, 640);
    fb.fillVerticalGradient(pal.bg_top, pal.bg_bottom);
    CameraContext cam(360, 640, 0.6f);
    CharacterSpec spec;
    spec.x = 0.5f;
    spec.y = 0.82f;
    spec.scale = 0.62f;
    spec.yaw = 0.25f;
    spec.props = {"coat", "tie", "hat"};
    drawCharacter(fb, cam, pal, spec, 0.6f, expr, 1.0f, 45.0f);
    hashes.push_back(hash_pixels(fb));
  }
  int distinct = 0;
  for (size_t i = 0; i < hashes.size(); ++i) {
    bool dup = false;
    for (size_t j = 0; j < i; ++j) {
      if (hashes[i] == hashes[j]) dup = true;
    }
    if (!dup) ++distinct;
  }
  check(distinct == 7, "all 7 expression presets render distinctly");

  check(isBlinking(0.20f), "blink fires at phase 0.04s");
  check(!isBlinking(1.00f), "blink off mid-cycle");
  check(kBlinkPeriodSec >= 3.0f && kBlinkPeriodSec <= 4.0f,
        "blink period 3-4s");
}

void test_scene() {
  using namespace artgen;
  SceneSpec scene;
  scene.id = "selftest";
  scene.duration = 1.0f;
  scene.palette = defaultPalette();
  scene.background = "city";
  scene.midground = "buildings";
  scene.caption = "ENGINE SELFTEST";
  scene.transition = "fade";
  scene.transition_sec = 0.18f;
  SceneCharacter ch;
  ch.spec.x = 0.5f;
  ch.spec.y = 0.80f;
  ch.spec.scale = 0.9f;
  ch.spec.props = {"coat", "tie", "hat"};
  ch.expressions = {{0.20f, "neutral"}, {0.55f, "shocked"}};
  scene.characters.push_back(ch);
  MotionGraphic mg;
  mg.shape = "star";
  mg.x = 0.16f;
  mg.y = 0.24f;
  mg.size = 34.0f;
  mg.color = "accent";
  scene.motion_graphics.push_back(mg);

  Framebuffer a(270, 480);
  renderSceneFrame(a, scene, 270, 480, 24, 10, 24);
  uint64_t sum = 0;
  size_t count = 0;
  for (size_t i = 0; i + 2 < a.pixels.size(); i += 4 * 31) {
    const float l = 0.299f * a.pixels[i] + 0.587f * a.pixels[i + 1] +
                    0.114f * a.pixels[i + 2];
    sum += static_cast<uint64_t>(l * 10.0f);
    ++count;
  }
  check(count > 0 && sum > 0, "scene frame has pixels");
  Framebuffer b(270, 480);
  renderSceneFrame(b, scene, 270, 480, 24, 12, 24);
  check(hash_pixels(a) != hash_pixels(b), "scene frames animate over time");

  // 1080x1920 single-frame timing probe.
  Framebuffer full(1080, 1920);
  const auto t0 = std::chrono::steady_clock::now();
  renderSceneFrame(full, scene, 1080, 1920, 24, 12, 24);
  const auto t1 = std::chrono::steady_clock::now();
  const double ms =
      std::chrono::duration<double, std::milli>(t1 - t0).count();
  std::printf("render_1080p_ms=%.1f\n", ms);
}

}  // namespace

int main() {
  test_palette();
  test_easing();
  test_rasterizer();
  test_text_and_rig();
  test_scene();
  if (g_failures > 0) {
    std::fprintf(stderr, "SELFTEST_FAIL checks=%d failures=%d\n", g_checks,
                 g_failures);
    return 1;
  }
  std::printf("SELFTEST_OK checks=%d failures=0\n", g_checks);
  return 0;
}
