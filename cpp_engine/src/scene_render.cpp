// ARTGEN Video Studio — Phase V2 procedural scene renderer.
//
// Usage:
//   bin/scene_render --scene scenes.json --scene-id 1 --out scene_01.mp4
//                    --width 1080 --height 1920 --fps 24
//                    [--style styles/toon-explainer/style.json]
//                    [--library library/toon-explainer]
//   bin/scene_render --scene scenes.json --scene-id 1 --sheet-out sheet.png
//   bin/scene_render --scene scenes.json --scene-id 1 --frame-out frame.png
//   bin/scene_render --scene scenes.json --scene-id 1 --compare-ref ref.png
//                    --frame-out side_by_side.png
//
// Video mode validates scenes/palette/style JSON, composes OpenMP frame
// batches and pipes raw RGBA into ffmpeg/libx264. PNG modes render a single
// frame, a 12-cell expression + turnaround sheet, or a side-by-side reference
// comparison using a dependency-free PNG writer.
#include <omp.h>

#include <algorithm>
#include <array>
#include <cerrno>
#include <chrono>
#include <cmath>
#include <csignal>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <filesystem>
#include <fstream>
#include <sstream>
#include <string>
#include <sys/wait.h>
#include <vector>

#include "../third_party/json_min.hpp"
#include "palette.hpp"
#include "png.hpp"
#include "props.hpp"
#include "scene.hpp"

namespace {

using artgen::CharacterSpec;
using artgen::ExpressionKey;
using artgen::MotionGraphic;
using artgen::Palette;
using artgen::SceneCharacter;
using artgen::SceneProp;
using artgen::SceneSpec;
using artgen::StyleSpec;

struct Options {
  std::string scene_file;
  std::string scene_id;
  std::string out = "out/scene.mp4";
  std::string style_file;
  std::string library_dir;
  std::string frame_out;
  std::string sheet_out;
  std::string compare_ref;
  float time_sec = -1.0f;
  int width = 1080;
  int height = 1920;
  int fps = 24;
  bool width_set = false;
  bool height_set = false;
};

void usage(const char* argv0) {
  std::fprintf(
      stderr,
      "usage: %s --scene scenes.json --scene-id <id> [--out scene_01.mp4] "
      "[--width 1080] [--height 1920] [--fps 24] [--style style.json] "
      "[--library dir] [--frame-out frame.png] [--sheet-out sheet.png] "
      "[--compare-ref ref.png] [--time sec]\n",
      argv0);
}

bool parse_positive_int(const char* text, int* value, int max_value) {
  if (!text || !*text) return false;
  errno = 0;
  char* end = nullptr;
  const long parsed = std::strtol(text, &end, 10);
  if (errno != 0 || !end || *end != '\0' || parsed <= 0 ||
      parsed > max_value) {
    return false;
  }
  *value = static_cast<int>(parsed);
  return true;
}

bool parse_float_arg(const char* text, float* value) {
  if (!text || !*text) return false;
  errno = 0;
  char* end = nullptr;
  const double parsed = std::strtod(text, &end);
  if (errno != 0 || !end || *end != '\0' || !std::isfinite(parsed)) {
    return false;
  }
  *value = static_cast<float>(parsed);
  return true;
}

bool parse_args(int argc, char** argv, Options* opts) {
  for (int i = 1; i < argc; ++i) {
    const std::string arg = argv[i];
    auto need_value = [&](const char* flag) -> const char* {
      if (i + 1 >= argc) {
        std::fprintf(stderr, "missing value for %s\n", flag);
        return nullptr;
      }
      return argv[++i];
    };
    if (arg == "--scene") {
      const char* value = need_value("--scene");
      if (!value || !*value) return false;
      opts->scene_file = value;
    } else if (arg == "--scene-id") {
      const char* value = need_value("--scene-id");
      if (!value || !*value) return false;
      opts->scene_id = value;
    } else if (arg == "--out") {
      const char* value = need_value("--out");
      if (!value || !*value) return false;
      opts->out = value;
    } else if (arg == "--style") {
      const char* value = need_value("--style");
      if (!value || !*value) return false;
      opts->style_file = value;
    } else if (arg == "--library") {
      const char* value = need_value("--library");
      if (!value || !*value) return false;
      opts->library_dir = value;
    } else if (arg == "--frame-out") {
      const char* value = need_value("--frame-out");
      if (!value || !*value) return false;
      opts->frame_out = value;
    } else if (arg == "--sheet-out") {
      const char* value = need_value("--sheet-out");
      if (!value || !*value) return false;
      opts->sheet_out = value;
    } else if (arg == "--compare-ref") {
      const char* value = need_value("--compare-ref");
      if (!value || !*value) return false;
      opts->compare_ref = value;
    } else if (arg == "--time") {
      const char* value = need_value("--time");
      if (!value || !parse_float_arg(value, &opts->time_sec) ||
          opts->time_sec < 0.0f) {
        return false;
      }
    } else if (arg == "--width") {
      const char* value = need_value("--width");
      if (!value || !parse_positive_int(value, &opts->width, 3840)) {
        return false;
      }
      opts->width_set = true;
    } else if (arg == "--height") {
      const char* value = need_value("--height");
      if (!value || !parse_positive_int(value, &opts->height, 3840)) {
        return false;
      }
      opts->height_set = true;
    } else if (arg == "--fps") {
      const char* value = need_value("--fps");
      if (!value || !parse_positive_int(value, &opts->fps, 120)) return false;
    } else if (arg == "--help" || arg == "-h") {
      usage(argv[0]);
      std::exit(0);
    } else {
      std::fprintf(stderr, "unknown argument: %s\n", arg.c_str());
      return false;
    }
  }
  if (opts->scene_file.empty() || opts->scene_id.empty()) {
    std::fprintf(stderr, "--scene and --scene-id are required\n");
    return false;
  }
  const bool png_mode =
      !opts->frame_out.empty() || !opts->sheet_out.empty();
  if (!png_mode && opts->out.empty()) {
    std::fprintf(stderr, "--out is required for video mode\n");
    return false;
  }
  if (!opts->compare_ref.empty() && opts->frame_out.empty()) {
    std::fprintf(stderr, "--compare-ref requires --frame-out\n");
    return false;
  }
  if (!opts->sheet_out.empty() && !opts->width_set && !opts->height_set) {
    opts->width = 1600;
    opts->height = 1200;
  }
  if (opts->width < 16 || opts->height < 16 || (opts->width % 2) != 0 ||
      (opts->height % 2) != 0) {
    std::fprintf(stderr, "width/height must be even and at least 16\n");
    return false;
  }
  return true;
}

bool isSafeId(const std::string& id) {
  if (id.empty() || id.size() > 64) return false;
  for (char c : id) {
    const bool ok = (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') ||
                    (c >= '0' && c <= '9') || c == '_' || c == '-' ||
                    c == '.';
    if (!ok) return false;
  }
  if (id == "." || id == "..") return false;
  return true;
}

bool isKnownBackground(const std::string& name) {
  return name == "studio" || name == "city" || name == "city_dawn" ||
         name == "skyline" || name == "stage" || name == "hills" ||
         name == "sky";
}

bool isKnownMidground(const std::string& name) {
  return name == "auto" || name == "none" || name == "buildings" ||
         name == "city" || name == "hills" || name == "curtains" ||
         name == "stage";
}

bool isKnownTransition(const std::string& name) {
  return name == "none" || name == "fade" || name == "slide" ||
         name == "zoom" || name == "wipe";
}

bool isKnownShape(const std::string& name) {
  return name == "star" || name == "circle" || name == "triangle" ||
         name == "bar" || name == "ring";
}

bool read_number(const artgen::json::Value& obj, const std::string& key,
                 float fallback, bool required, float* out,
                 std::string* err) {
  const artgen::json::Value* v = obj.find(key);
  if (!v) {
    if (required) {
      *err = "missing required field '" + key + "'";
      return false;
    }
    *out = fallback;
    return true;
  }
  if (!v->isNumber()) {
    *err = "field '" + key + "' must be a number";
    return false;
  }
  *out = static_cast<float>(v->number);
  return true;
}

bool read_bool(const artgen::json::Value& obj, const std::string& key,
               bool fallback, bool* out, std::string* err) {
  const artgen::json::Value* v = obj.find(key);
  if (!v) {
    *out = fallback;
    return true;
  }
  if (!v->isBool()) {
    *err = "field '" + key + "' must be a boolean";
    return false;
  }
  *out = v->boolean;
  return true;
}

bool read_string(const artgen::json::Value& obj, const std::string& key,
                 const std::string& fallback, bool required, std::string* out,
                 std::string* err) {
  const artgen::json::Value* v = obj.find(key);
  if (!v) {
    if (required) {
      *err = "missing required field '" + key + "'";
      return false;
    }
    *out = fallback;
    return true;
  }
  if (!v->isString()) {
    *err = "field '" + key + "' must be a string";
    return false;
  }
  *out = v->string;
  return true;
}

bool parse_palette(const artgen::json::Value& v, Palette* out,
                   std::string* err) {
  if (!v.isObject()) {
    *err = "palette must be an object with the 10 locked color keys";
    return false;
  }
  std::array<std::string, artgen::kPaletteKeyCount> raw;
  std::array<bool, artgen::kPaletteKeyCount> seen{};
  seen.fill(false);
  for (const auto& entry : v.object) {
    const int slot = artgen::paletteSlot(entry.first);
    if (slot < 0) {
      *err = "unknown palette key '" + entry.first +
             "' (locked palette keys only)";
      return false;
    }
    if (!entry.second.isString()) {
      *err = "palette color '" + entry.first + "' must be a #RRGGBB string";
      return false;
    }
    raw[static_cast<size_t>(slot)] = entry.second.string;
    seen[static_cast<size_t>(slot)] = true;
  }
  for (int i = 0; i < artgen::kPaletteKeyCount; ++i) {
    if (!seen[static_cast<size_t>(i)]) {
      *err = std::string("palette missing locked key '") +
             artgen::paletteKeys()[static_cast<size_t>(i)] + "'";
      return false;
    }
  }
  std::string verr;
  if (!artgen::validateStrictPalette(raw, out, &verr)) {
    *err = verr;
    return false;
  }
  return true;
}

bool readJsonFile(const std::string& path, artgen::json::Value* out,
                  std::string* err) {
  std::ifstream in(path, std::ios::binary);
  if (!in) {
    *err = "cannot open " + path;
    return false;
  }
  std::ostringstream buffer;
  buffer << in.rdbuf();
  const std::string text = buffer.str();
  std::string jerr;
  if (!artgen::json::parse(text, out, &jerr)) {
    *err = "JSON parse error in " + path + ": " + jerr;
    return false;
  }
  return true;
}

bool parse_style_file(const std::string& path, StyleSpec* style, Palette* pal,
                      std::string* err) {
  artgen::json::Value root;
  if (!readJsonFile(path, &root, err)) return false;
  if (!root.isObject()) {
    *err = "style file must be a JSON object";
    return false;
  }
  const artgen::json::Value* pal_v = root.find("palette");
  if (!pal_v) {
    *err = "style missing required 'palette' object";
    return false;
  }
  if (!parse_palette(*pal_v, pal, err)) return false;

  StyleSpec st;
  const artgen::json::Value* stroke = root.find("stroke");
  if (stroke) {
    if (!stroke->isObject()) {
      *err = "style 'stroke' must be an object";
      return false;
    }
    if (!read_number(*stroke, "outer_stroke_px", 6.0f, false,
                     &st.outer_stroke_px, err)) {
      return false;
    }
    if (!read_number(*stroke, "inner_stroke_px", 2.0f, false,
                     &st.inner_stroke_px, err)) {
      return false;
    }
    if (st.outer_stroke_px < 1.0f || st.outer_stroke_px > 14.0f ||
        st.inner_stroke_px < 0.5f || st.inner_stroke_px > 6.0f) {
      *err = "style stroke weights out of range";
      return false;
    }
    const float ratio = st.outer_stroke_px / st.inner_stroke_px;
    if (ratio < 2.0f || ratio > 4.0f) {
      *err = "style stroke ratio must be between 2.0x and 4.0x";
      return false;
    }
  }
  const artgen::json::Value* shading = root.find("shading");
  if (shading) {
    if (!shading->isObject()) {
      *err = "style 'shading' must be an object";
      return false;
    }
    if (!read_number(*shading, "light_angle_deg", 49.0f, false,
                     &st.light_angle_deg, err)) {
      return false;
    }
    float tones = 3.0f;
    if (!read_number(*shading, "toon_tones", 3.0f, false, &tones, err)) {
      return false;
    }
    if (tones < 2.0f || tones > 4.0f || std::fabs(tones - std::round(tones)) > 1e-4f) {
      *err = "style toon_tones must be 2, 3 or 4";
      return false;
    }
    st.toon_tones = static_cast<int>(std::lround(tones));
    if (!read_bool(*shading, "floor_shadow", true, &st.floor_shadow, err)) {
      return false;
    }
    if (st.light_angle_deg < -360.0f || st.light_angle_deg > 360.0f) {
      *err = "style light_angle_deg out of range";
      return false;
    }
  }
  *style = st;
  return true;
}

bool parse_expression_sequence(const artgen::json::Value* v,
                               std::vector<ExpressionKey>* out,
                               std::string* err) {
  out->clear();
  if (!v) return true;
  if (!v->isArray()) {
    *err = "expression sequence must be an array";
    return false;
  }
  for (const artgen::json::Value& item : v->array) {
    if (!item.isObject()) {
      *err = "expression sequence entries must be objects";
      return false;
    }
    ExpressionKey key;
    std::string e;
    if (item.find("at")) {
      if (!read_number(item, "at", 0.0f, true, &key.at, &e)) {
        *err = e;
        return false;
      }
    } else if (item.find("time")) {
      if (!read_number(item, "time", 0.0f, true, &key.at, &e)) {
        *err = e;
        return false;
      }
    } else {
      key.at = 0.0f;
    }
    if (item.find("expression")) {
      if (!read_string(item, "expression", "", true, &key.expression, &e)) {
        *err = e;
        return false;
      }
    } else if (item.find("name")) {
      if (!read_string(item, "name", "", true, &key.expression, &e)) {
        *err = e;
        return false;
      }
    } else {
      *err = "expression sequence entry missing 'expression'";
      return false;
    }
    if (!artgen::isKnownExpression(key.expression)) {
      *err = "unknown expression '" + key.expression + "'";
      return false;
    }
    if (item.find("brow")) {
      if (!read_string(item, "brow", "", false, &key.brow, &e)) {
        *err = e;
        return false;
      }
      if (!key.brow.empty() && key.brow != "none" &&
          !artgen::isKnownBrow(key.brow)) {
        *err = "unknown brow '" + key.brow + "'";
        return false;
      }
      if (key.brow == "none") key.brow.clear();
    }
    if (item.find("mouth")) {
      if (!read_string(item, "mouth", "", false, &key.mouth, &e)) {
        *err = e;
        return false;
      }
      if (!key.mouth.empty() && key.mouth != "none" &&
          !artgen::isKnownMouth(key.mouth)) {
        *err = "unknown mouth '" + key.mouth + "'";
        return false;
      }
      if (key.mouth == "none") key.mouth.clear();
    }
    if (item.find("gaze")) {
      if (!read_string(item, "gaze", "", false, &key.gaze, &e)) {
        *err = e;
        return false;
      }
      if (!key.gaze.empty() && key.gaze != "none" &&
          !artgen::isKnownGaze(key.gaze)) {
        *err = "unknown gaze '" + key.gaze + "'";
        return false;
      }
      if (key.gaze == "none") key.gaze.clear();
    }
    if (key.at < 0.0f) {
      *err = "expression sequence 'at' must be >= 0";
      return false;
    }
    out->push_back(key);
  }
  std::stable_sort(out->begin(), out->end(),
                   [](const ExpressionKey& a, const ExpressionKey& b) {
                     return a.at < b.at;
                   });
  return true;
}

bool paletteRefValid(const Palette& pal, const std::string& name) {
  return artgen::rigColorFromName(pal, name, nullptr);
}

bool applyOutfit(const artgen::json::Value& v, CharacterSpec* spec,
                 std::string* err) {
  auto apply_one = [&](const std::string& token) -> bool {
    if (token == "coat") spec->wear_coat = true;
    else if (token == "vest") spec->wear_vest = true;
    else if (token == "tie") spec->wear_tie = true;
    else if (token == "collar") spec->wear_collar = true;
    else if (token == "none") { /* no garment */ }
    else {
      *err = "unknown outfit '" + token +
             "' (coat/vest/tie/collar only)";
      return false;
    }
    return true;
  };
  spec->wear_coat = false;
  spec->wear_vest = false;
  spec->wear_tie = false;
  spec->wear_collar = false;
  if (v.isString()) return apply_one(v.string);
  if (v.isArray()) {
    for (const auto& item : v.array) {
      if (!item.isString()) {
        *err = "outfit entries must be strings";
        return false;
      }
      if (!apply_one(item.string)) return false;
    }
    return true;
  }
  *err = "outfit must be a string or array of strings";
  return false;
}

// Applies declarative character traits (library traits object or inline
// character fields). Only palette keys or exact locked-palette hex values are
// accepted for color traits.
bool applyCharacterTraits(const artgen::json::Value& obj, const Palette& pal,
                          CharacterSpec* spec, std::string* err) {
  if (const auto* outfit = obj.find("outfit")) {
    if (!applyOutfit(*outfit, spec, err)) return false;
  }
  if (const auto* hat = obj.find("hat")) {
    if (!hat->isString() || !artgen::isKnownHat(hat->string)) {
      *err = "hat must be bowler/cap/helm/none";
      return false;
    }
    spec->hat = (hat->string == "none") ? "" : hat->string;
  }
  if (const auto* glasses = obj.find("glasses")) {
    if (!glasses->isString() || !artgen::isKnownGlasses(glasses->string)) {
      *err = "glasses must be round/square/none";
      return false;
    }
    spec->glasses = (glasses->string == "none") ? "" : glasses->string;
  }
  if (const auto* mustache = obj.find("mustache")) {
    if (!mustache->isBool()) {
      *err = "mustache must be a boolean";
      return false;
    }
    spec->mustache = mustache->boolean;
  }
  if (const auto* hair = obj.find("hair_style")) {
    if (!hair->isString() || !artgen::isKnownHairStyle(hair->string)) {
      *err = "hair_style must be swept/short/spiky/bun/bald/long";
      return false;
    }
    spec->hair_style = hair->string;
  }
  for (const char* key : {"primary_color", "accent_color"}) {
    const auto* v = obj.find(key);
    if (!v) continue;
    if (!v->isString() || !paletteRefValid(pal, v->string)) {
      *err = std::string(key) + " '" +
             (v->isString() ? v->string : std::string("<invalid>")) +
             "' must reference a color in the locked style palette";
      return false;
    }
    if (std::string(key) == "primary_color") {
      spec->primary_color = v->string;
    } else {
      spec->accent_color = v->string;
    }
  }
  if (const auto* brow = obj.find("brow")) {
    if (!brow->isString()) {
      *err = "brow must be a string";
      return false;
    }
    if (brow->string == "none" || brow->string.empty()) {
      spec->brow.clear();
    } else if (!artgen::isKnownBrow(brow->string)) {
      *err = "unknown brow '" + brow->string + "'";
      return false;
    } else {
      spec->brow = brow->string;
    }
  }
  if (const auto* mouth = obj.find("mouth")) {
    if (!mouth->isString()) {
      *err = "mouth must be a string";
      return false;
    }
    if (mouth->string == "none" || mouth->string.empty()) {
      spec->mouth.clear();
    } else if (!artgen::isKnownMouth(mouth->string)) {
      *err = "unknown mouth '" + mouth->string + "'";
      return false;
    } else {
      spec->mouth = mouth->string;
    }
  }
  if (const auto* gaze = obj.find("gaze")) {
    if (!gaze->isString()) {
      *err = "gaze must be a string";
      return false;
    }
    if (gaze->string == "none" || gaze->string.empty()) {
      spec->gaze.clear();
    } else if (!artgen::isKnownGaze(gaze->string)) {
      *err = "unknown gaze '" + gaze->string + "'";
      return false;
    } else {
      spec->gaze = gaze->string;
    }
  }
  if (const auto* lead = obj.find("eye_leads_head")) {
    if (!lead->isNumber() || lead->number < 0.0 || lead->number > 2.0) {
      *err = "eye_leads_head must be a number between 0 and 2";
      return false;
    }
    spec->eye_leads_head = static_cast<float>(lead->number);
  }
  return true;
}

bool parseCharacterProps(const artgen::json::Value& v,
                         std::vector<std::string>* out, std::string* err) {
  if (!v.isArray()) {
    *err = "character props must be an array of strings";
    return false;
  }
  out->clear();
  for (const auto& p : v.array) {
    if (!p.isString()) {
      *err = "character prop entries must be strings";
      return false;
    }
    if (!artgen::isWearablePropName(p.string) &&
        !artgen::isProceduralProp(p.string)) {
      *err = "unknown character prop '" + p.string + "'";
      return false;
    }
    out->push_back(p.string);
  }
  return true;
}

bool parse_character(const artgen::json::Value& item, const Palette& pal,
                     const std::string& library_dir, SceneCharacter* out,
                     std::string* err) {
  if (!item.isObject()) {
    *err = "characters must be objects";
    return false;
  }
  SceneCharacter ch;
  ch.spec.props.clear();

  // Optional reference to a reusable library character
  // (<library>/characters/<name>.json).
  const artgen::json::Value* lib_name_v = item.find("character");
  if (!lib_name_v) lib_name_v = item.find("library_character");
  bool had_library = false;
  if (lib_name_v) {
    if (!lib_name_v->isString() || !isSafeId(lib_name_v->string)) {
      *err = "character library reference must be a safe string id";
      return false;
    }
    if (library_dir.empty()) {
      *err = "character '" + lib_name_v->string +
             "' requires --library <dir> or root 'library' field";
      return false;
    }
    const std::string lib_path =
        (std::filesystem::path(library_dir) / "characters" /
         (lib_name_v->string + ".json"))
            .string();
    artgen::json::Value lib_doc;
    if (!readJsonFile(lib_path, &lib_doc, err)) return false;
    if (!lib_doc.isObject()) {
      *err = "library character file must be a JSON object: " + lib_path;
      return false;
    }
    const artgen::json::Value* traits = lib_doc.find("traits");
    if (!traits || !traits->isObject()) traits = &lib_doc;
    if (!applyCharacterTraits(*traits, pal, &ch.spec, err)) return false;
    const artgen::json::Value* dp = traits->find("default_props");
    if (!dp) dp = traits->find("props");
    if (dp) {
      if (!parseCharacterProps(*dp, &ch.spec.props, err)) return false;
    }
    had_library = true;
  }

  if (!read_number(item, "x", 0.5f, false, &ch.spec.x, err)) return false;
  if (!read_number(item, "y", 0.80f, false, &ch.spec.y, err)) return false;
  if (!read_number(item, "scale", 1.0f, false, &ch.spec.scale, err)) {
    return false;
  }
  if (!read_number(item, "yaw", 0.0f, false, &ch.spec.yaw, err)) return false;
  if (!read_string(item, "expression", "happy", false, &ch.spec.expression,
                   err)) {
    return false;
  }
  if (!artgen::isKnownExpression(ch.spec.expression)) {
    *err = "unknown character expression '" + ch.spec.expression + "'";
    return false;
  }
  if (ch.spec.x < -0.5f || ch.spec.x > 1.5f || ch.spec.y < 0.1f ||
      ch.spec.y > 1.2f || ch.spec.scale <= 0.1f || ch.spec.scale > 3.0f ||
      ch.spec.yaw < -1.5f || ch.spec.yaw > 1.5f) {
    *err = "character transform out of range";
    return false;
  }

  // Inline trait overrides (also supports legacy V1 props).
  if (const auto* traits = item.find("traits")) {
    if (!traits->isObject()) {
      *err = "character 'traits' must be an object";
      return false;
    }
    if (!applyCharacterTraits(*traits, pal, &ch.spec, err)) return false;
  }
  if (!applyCharacterTraits(item, pal, &ch.spec, err)) return false;

  const artgen::json::Value* props = item.find("props");
  if (props) {
    if (!parseCharacterProps(*props, &ch.spec.props, err)) return false;
  } else if (!had_library) {
    ch.spec.props = {"coat", "tie", "hat"};
  }

  const artgen::json::Value* seq = item.find("expressions");
  if (!seq) seq = item.find("expression_sequence");
  if (!parse_expression_sequence(seq, &ch.expressions, err)) return false;
  *out = ch;
  return true;
}

bool parse_motion_graphic(const artgen::json::Value& item, MotionGraphic* out,
                          std::string* err) {
  if (!item.isObject()) {
    *err = "motion_graphics entries must be objects";
    return false;
  }
  MotionGraphic mg;
  if (item.find("shape")) {
    if (!read_string(item, "shape", "circle", false, &mg.shape, err)) {
      return false;
    }
  } else if (item.find("type")) {
    if (!read_string(item, "type", "circle", false, &mg.shape, err)) {
      return false;
    }
  }
  if (!isKnownShape(mg.shape)) {
    *err = "unknown motion graphic shape '" + mg.shape + "'";
    return false;
  }
  if (!read_number(item, "x", 0.5f, false, &mg.x, err)) return false;
  if (!read_number(item, "y", 0.28f, false, &mg.y, err)) return false;
  if (!read_number(item, "size", 30.0f, false, &mg.size, err)) return false;
  if (!read_string(item, "color", "accent", false, &mg.color, err)) {
    return false;
  }
  if (artgen::paletteSlot(mg.color) < 0) {
    *err = "unknown motion graphic color key '" + mg.color + "'";
    return false;
  }
  if (!read_number(item, "layer", 0.6f, false, &mg.layer, err)) return false;
  if (!read_number(item, "phase", 0.0f, false, &mg.phase, err)) return false;
  if (!read_number(item, "drift", 0.025f, false, &mg.drift, err)) return false;
  if (!read_number(item, "spin", 0.6f, false, &mg.spin, err)) return false;
  if (mg.x < -0.5f || mg.x > 1.5f || mg.y < -0.5f || mg.y > 1.5f ||
      mg.size <= 1.0f || mg.size > 400.0f || mg.layer < 0.1f ||
      mg.layer > 1.0f || mg.drift < 0.0f || mg.drift > 0.3f) {
    *err = "motion graphic parameters out of range";
    return false;
  }
  *out = mg;
  return true;
}

bool parse_scene_prop(const artgen::json::Value& item, SceneProp* out,
                      std::string* err) {
  if (!item.isObject()) {
    *err = "scene props entries must be objects";
    return false;
  }
  SceneProp sp;
  if (item.find("name")) {
    if (!read_string(item, "name", "", true, &sp.name, err)) return false;
  } else if (item.find("prop")) {
    if (!read_string(item, "prop", "", true, &sp.name, err)) return false;
  } else {
    *err = "scene prop entry missing 'name'";
    return false;
  }
  if (!artgen::isProceduralProp(sp.name)) {
    *err = "unknown scene prop '" + sp.name + "'";
    return false;
  }
  if (!read_number(item, "x", 0.72f, false, &sp.x, err)) return false;
  if (!read_number(item, "y", 0.84f, false, &sp.y, err)) return false;
  if (!read_number(item, "scale", 1.0f, false, &sp.scale, err)) return false;
  if (sp.x < -0.5f || sp.x > 1.5f || sp.y < 0.1f || sp.y > 1.3f ||
      sp.scale <= 0.1f || sp.scale > 3.0f) {
    *err = "scene prop transform out of range";
    return false;
  }
  *out = sp;
  return true;
}

bool parse_scene(const artgen::json::Value& item, const Palette* fallback_pal,
                 const StyleSpec* base_style, const std::string& library_dir,
                 SceneSpec* out, std::string* err) {
  if (!item.isObject()) {
    *err = "scene entry must be an object";
    return false;
  }
  SceneSpec scene;
  if (base_style) {
    scene.style = *base_style;
    scene.light_angle_deg = base_style->light_angle_deg;
  }
  const artgen::json::Value* idv = item.find("id");
  if (!idv) {
    *err = "scene missing required field 'id'";
    return false;
  }
  if (idv->isString()) {
    scene.id = idv->string;
  } else if (idv->isNumber()) {
    std::ostringstream ss;
    ss << static_cast<long long>(std::llround(idv->number));
    scene.id = ss.str();
  } else {
    *err = "scene 'id' must be a string or number";
    return false;
  }
  if (!isSafeId(scene.id)) {
    *err = "scene id contains unsupported characters";
    return false;
  }
  if (!read_number(item, "duration", 1.0f, true, &scene.duration, err)) {
    return false;
  }
  if (scene.duration < 0.05f || scene.duration > 60.0f) {
    *err = "scene 'duration' must be between 0.05 and 60 seconds";
    return false;
  }
  const artgen::json::Value* pal = item.find("palette");
  if (!pal) {
    if (fallback_pal) {
      scene.palette = *fallback_pal;
    } else {
      *err = "scene missing required locked 'palette' object";
      return false;
    }
  } else if (!parse_palette(*pal, &scene.palette, err)) {
    return false;
  }

  if (!read_string(item, "background", "studio", false, &scene.background,
                   err)) {
    return false;
  }
  if (!isKnownBackground(scene.background)) {
    *err = "unknown background '" + scene.background + "'";
    return false;
  }
  if (!read_string(item, "midground", "auto", false, &scene.midground, err)) {
    return false;
  }
  if (!isKnownMidground(scene.midground)) {
    *err = "unknown midground '" + scene.midground + "'";
    return false;
  }
  if (!read_bool(item, "ground", true, &scene.ground, err)) return false;
  if (!read_string(item, "caption", "", false, &scene.caption, err)) {
    return false;
  }
  if (!read_string(item, "subtitle", "", false, &scene.subtitle, err)) {
    return false;
  }
  if (!read_string(item, "transition", "fade", false, &scene.transition,
                   err)) {
    return false;
  }
  if (!isKnownTransition(scene.transition)) {
    *err = "unknown transition '" + scene.transition + "'";
    return false;
  }
  if (!read_number(item, "transition_sec", 0.20f, false, &scene.transition_sec,
                   err)) {
    return false;
  }
  if (scene.transition_sec < 0.0f || scene.transition_sec > 3.0f) {
    *err = "transition_sec out of range";
    return false;
  }
  if (item.find("light_angle_deg")) {
    if (!read_number(item, "light_angle_deg", scene.light_angle_deg, false,
                     &scene.light_angle_deg, err)) {
      return false;
    }
    scene.style.light_angle_deg = scene.light_angle_deg;
  }
  if (scene.light_angle_deg < -360.0f || scene.light_angle_deg > 360.0f) {
    *err = "light_angle_deg out of range";
    return false;
  }
  const artgen::json::Value* cam = item.find("camera");
  if (cam) {
    if (!cam->isObject()) {
      *err = "camera must be an object";
      return false;
    }
    if (!read_number(*cam, "zoom", 1.0f, false, &scene.camera_zoom, err)) {
      return false;
    }
    if (!read_number(*cam, "pan_x", 0.0f, false, &scene.camera_pan_x, err)) {
      return false;
    }
    if (!read_number(*cam, "pan_y", 0.0f, false, &scene.camera_pan_y, err)) {
      return false;
    }
    if (scene.camera_zoom < 0.5f || scene.camera_zoom > 2.0f ||
        scene.camera_pan_x < -0.5f || scene.camera_pan_x > 0.5f ||
        scene.camera_pan_y < -0.5f || scene.camera_pan_y > 0.5f) {
      *err = "camera parameters out of range";
      return false;
    }
  }
  if (!parse_expression_sequence(item.find("expression_sequence"),
                                 &scene.expression_sequence, err)) {
    return false;
  }
  const artgen::json::Value* chars = item.find("characters");
  if (chars) {
    if (!chars->isArray()) {
      *err = "characters must be an array";
      return false;
    }
    for (const artgen::json::Value& c : chars->array) {
      SceneCharacter ch;
      if (!parse_character(c, scene.palette, library_dir, &ch, err)) {
        return false;
      }
      scene.characters.push_back(ch);
    }
  }
  const artgen::json::Value* props = item.find("props");
  if (props) {
    if (!props->isArray()) {
      *err = "scene props must be an array";
      return false;
    }
    for (const artgen::json::Value& p : props->array) {
      SceneProp sp;
      if (!parse_scene_prop(p, &sp, err)) return false;
      scene.props.push_back(sp);
    }
  }
  const artgen::json::Value* mgs = item.find("motion_graphics");
  if (mgs) {
    if (!mgs->isArray()) {
      *err = "motion_graphics must be an array";
      return false;
    }
    if (mgs->array.size() > 32) {
      *err = "too many motion_graphics entries (max 32)";
      return false;
    }
    for (const artgen::json::Value& m : mgs->array) {
      MotionGraphic mg;
      if (!parse_motion_graphic(m, &mg, err)) return false;
      scene.motion_graphics.push_back(mg);
    }
  }
  *out = scene;
  return true;
}

std::string shell_quote(const std::string& value) {
  std::string out = "'";
  for (char c : value) {
    if (c == '\'') {
      out += "'\\''";
    } else {
      out += c;
    }
  }
  out += "'";
  return out;
}

bool loadReferenceImage(const std::string& path, int w, int h,
                        artgen::Framebuffer* out, std::string* err) {
  artgen::Framebuffer raw;
  if (artgen::readPngStored(path, &raw)) {
    artgen::Framebuffer scaled =
        (raw.width == w && raw.height == h) ? raw
                                            : artgen::scaleNearest(raw, w, h);
    *out = scaled;
    return true;
  }
  std::string cmd;
  cmd += "ffmpeg -v error -i " + shell_quote(path);
  cmd += " -vf \"scale=" + std::to_string(w) + ":" + std::to_string(h) +
         ":force_original_aspect_ratio=decrease,pad=" + std::to_string(w) +
         ":" + std::to_string(h) + ":(ow-iw)/2:(oh-ih)/2:color=black\"";
  cmd += " -frames:v 1 -f rawvideo -pix_fmt rgba -";
  FILE* pipe = popen(cmd.c_str(), "r");
  if (!pipe) {
    *err = "cannot decode reference image '" + path + "'";
    return false;
  }
  const size_t bytes = static_cast<size_t>(w) * static_cast<size_t>(h) * 4;
  artgen::Framebuffer fb(w, h);
  const size_t got = std::fread(fb.pixels.data(), 1, bytes, pipe);
  const int status = pclose(pipe);
  if (got != bytes || status != 0) {
    *err = "cannot decode reference image '" + path + "' (ffmpeg failed)";
    return false;
  }
  *out = fb;
  return true;
}

void renderTurnaroundSheet(artgen::Framebuffer& sheet, const SceneSpec& scene,
                           const CharacterSpec& base) {
  const Palette& pal = scene.palette;
  sheet.fillVerticalGradient(pal.outline, darkenColor(pal.secondary, 0.45f));
  const int cols = 4;
  const int rows = 3;
  const int cw = std::max(1, sheet.width / cols);
  const int chh = std::max(1, sheet.height / rows);

  struct Variant {
    const char* label;
    const char* expression;
    const char* brow;
    const char* mouth;
    const char* gaze;
    float yaw;
  };
  static const Variant kVariants[12] = {
      {"FRONT NEUTRAL", "neutral", "neutral", "neutral", "center", 0.0f},
      {"FRONT HAPPY", "happy", "happy", "smile", "center", 0.0f},
      {"FRONT ANGRY", "angry", "angry", "frown", "center", 0.0f},
      {"FRONT SHOCKED", "shocked", "raised", "open_shock", "center", 0.0f},
      {"FRONT SAD", "sad", "sad", "frown", "center", 0.0f},
      {"FRONT SUSPICIOUS", "suspicious", "suspicious", "smirk", "right", 0.0f},
      {"VILLAIN COMBO", "neutral", "angry", "smile", "center", 0.0f},
      {"TALK A", "neutral", "neutral", "talk_a", "left", 0.0f},
      {"THREE QUARTER L", "happy", "happy", "smile", "center", -0.55f},
      {"THREE QUARTER R", "happy", "happy", "smile", "center", 0.55f},
      {"LOOK UP", "neutral", "raised", "talk_o", "up", 0.0f},
      {"VILLAIN GRIN", "villain", "angry", "villain_grin", "center", 0.12f},
  };

  for (int idx = 0; idx < 12; ++idx) {
    const Variant& v = kVariants[idx];
    artgen::Framebuffer cell(cw, chh);
    cell.fillVerticalGradient(pal.bg_top, pal.bg_bottom);
    const artgen::CameraContext cam(cw, chh, 0.42f);
    // Soft halo backdrop behind the character pose.
    artgen::ShapeStyle halo = artgen::flatStyle(
        artgen::withAlpha(pal.accent, 0.18f), pal.outline, 0.0f);
    artgen::drawCircle(cell, artgen::Point{cw * 0.5f, chh * 0.52f},
                       cw * 0.40f, halo);

    CharacterSpec cs = base;
    cs.x = 0.5f;
    cs.y = 0.87f;
    cs.scale = 1.0f;
    cs.yaw = v.yaw;
    cs.expression = v.expression;
    cs.brow = v.brow;
    cs.mouth = v.mouth;
    cs.gaze = v.gaze;
    cs.eye_leads_head = 1.0f;
    artgen::drawCharacter(cell, cam, pal, cs, 0.42f, v.expression, 1.05f,
                          scene.style.light_angle_deg, &scene.style);

    const std::string label = v.label;
    const float label_w =
        static_cast<float>(artgen::captionCells(label));
    const float text_scale = std::max(
        1.1f, std::min(2.3f, static_cast<float>(cw) /
                                (6.0f * std::max(1.0f, label_w) + 70.0f)));
    const float tw = label_w * text_scale;
    const float plate_w = tw + 26.0f;
    const float plate_h = 7.0f * text_scale + 16.0f;
    const float plate_cy = 12.0f + plate_h * 0.5f;
    artgen::ShapeStyle plate = artgen::flatStyle(
        artgen::withAlpha(artgen::darkenColor(pal.secondary, 0.18f), 0.92f),
        pal.outline, 3.0f);
    artgen::drawRoundedRect(cell, artgen::Point{cw * 0.5f, plate_cy},
                            plate_w * 0.5f, plate_h * 0.5f, 10.0f, plate);
    artgen::drawTextLine(cell, label, cw * 0.5f - tw * 0.5f,
                         plate_cy - 3.5f * text_scale, text_scale,
                         artgen::lightenColor(pal.skin, 0.55f), pal.outline);

    const int col = idx % cols;
    const int row = idx / cols;
    artgen::blitFramebuffer(sheet, cell, col * cw, row * chh);
  }
}

}  // namespace

int main(int argc, char** argv) {
  Options opts;
  if (!parse_args(argc, argv, &opts)) {
    usage(argv[0]);
    return 2;
  }
  std::signal(SIGPIPE, SIG_IGN);

  artgen::json::Value root;
  std::string err;
  if (!readJsonFile(opts.scene_file, &root, &err)) {
    std::fprintf(stderr, "SCENE_RENDER_FAIL: %s\n", err.c_str());
    return 1;
  }
  const std::filesystem::path scene_path(opts.scene_file);
  const std::filesystem::path scene_dir =
      scene_path.has_parent_path() ? scene_path.parent_path()
                                   : std::filesystem::path(".");
  std::string library_dir = opts.library_dir;
  std::string style_file = opts.style_file;
  if (root.isObject()) {
    if (library_dir.empty()) {
      const auto* libv = root.find("library");
      if (libv && libv->isString()) {
        std::filesystem::path lp(libv->string);
        if (lp.is_relative()) lp = scene_dir / lp;
        library_dir = lp.string();
      }
    }
    if (style_file.empty()) {
      const auto* stv = root.find("style");
      if (stv && stv->isString()) {
        std::filesystem::path sp(stv->string);
        if (sp.is_relative()) sp = scene_dir / sp;
        style_file = sp.string();
      }
    }
  }

  StyleSpec base_style;
  Palette style_palette = artgen::defaultPalette();
  bool has_style = false;
  if (!style_file.empty()) {
    if (!parse_style_file(style_file, &base_style, &style_palette, &err)) {
      std::fprintf(stderr, "SCENE_RENDER_FAIL: style: %s\n", err.c_str());
      return 1;
    }
    has_style = true;
  }

  const artgen::json::Value* scenes_v = nullptr;
  if (root.isArray()) {
    scenes_v = &root;
  } else if (root.isObject()) {
    scenes_v = root.find("scenes");
  }
  if (!scenes_v || !scenes_v->isArray()) {
    std::fprintf(stderr,
                 "SCENE_RENDER_FAIL: scene file must be an array or object "
                 "with a 'scenes' array\n");
    return 1;
  }
  std::vector<SceneSpec> scenes;
  for (size_t i = 0; i < scenes_v->array.size(); ++i) {
    SceneSpec scene;
    std::string perr;
    if (!parse_scene(scenes_v->array[i], has_style ? &style_palette : nullptr,
                     has_style ? &base_style : nullptr, library_dir, &scene,
                     &perr)) {
      std::fprintf(stderr, "SCENE_RENDER_FAIL: scene #%zu: %s\n", i + 1,
                   perr.c_str());
      return 1;
    }
    scenes.push_back(scene);
  }
  if (scenes.empty()) {
    std::fprintf(stderr, "SCENE_RENDER_FAIL: no scenes found\n");
    return 1;
  }
  const SceneSpec* selected = nullptr;
  for (const SceneSpec& scene : scenes) {
    if (scene.id == opts.scene_id) {
      selected = &scene;
      break;
    }
  }
  if (!selected) {
    std::fprintf(stderr, "SCENE_RENDER_FAIL: scene id '%s' not found\n",
                 opts.scene_id.c_str());
    return 1;
  }

  // ---- PNG sheet mode ------------------------------------------------------
  if (!opts.sheet_out.empty()) {
    const std::filesystem::path out_path(opts.sheet_out);
    if (out_path.has_parent_path()) {
      std::error_code ec;
      std::filesystem::create_directories(out_path.parent_path(), ec);
      if (ec) {
        std::fprintf(stderr,
                     "SCENE_RENDER_FAIL: cannot create output directory: %s\n",
                     ec.message().c_str());
        return 1;
      }
    }
    CharacterSpec base;
    if (!selected->characters.empty()) {
      base = selected->characters.front().spec;
    }
    artgen::Framebuffer sheet(opts.width, opts.height);
    const auto t0 = std::chrono::steady_clock::now();
    renderTurnaroundSheet(sheet, *selected, base);
    if (!artgen::writePng(opts.sheet_out, sheet)) {
      std::fprintf(stderr, "SCENE_RENDER_FAIL: cannot write PNG %s\n",
                   opts.sheet_out.c_str());
      return 1;
    }
    const double elapsed =
        std::chrono::duration<double>(std::chrono::steady_clock::now() - t0)
            .count();
    std::printf(
        "SCENE_RENDER_OK mode=sheet scene=%s width=%d height=%d cells=12 "
        "elapsed=%.3f out=%s\n",
        selected->id.c_str(), opts.width, opts.height, elapsed,
        opts.sheet_out.c_str());
    return 0;
  }

  // ---- Single-frame / comparison PNG mode ----------------------------------
  if (!opts.frame_out.empty()) {
    const std::filesystem::path out_path(opts.frame_out);
    if (out_path.has_parent_path()) {
      std::error_code ec;
      std::filesystem::create_directories(out_path.parent_path(), ec);
      if (ec) {
        std::fprintf(stderr,
                     "SCENE_RENDER_FAIL: cannot create output directory: %s\n",
                     ec.message().c_str());
        return 1;
      }
    }
    const int total_frames = std::max(
        1, static_cast<int>(std::lround(selected->duration * opts.fps)));
    const float t =
        opts.time_sec >= 0.0f
            ? opts.time_sec
            : selected->duration * 0.5f;
    const int frame_index = std::max(
        0, std::min(total_frames - 1,
                    static_cast<int>(std::lround(t * opts.fps))));
    artgen::Framebuffer frame(opts.width, opts.height);
    const auto t0 = std::chrono::steady_clock::now();
    artgen::renderSceneFrame(frame, *selected, opts.width, opts.height,
                             opts.fps, frame_index, total_frames);
    if (opts.compare_ref.empty()) {
      if (!artgen::writePng(opts.frame_out, frame)) {
        std::fprintf(stderr, "SCENE_RENDER_FAIL: cannot write PNG %s\n",
                     opts.frame_out.c_str());
        return 1;
      }
      const double elapsed =
          std::chrono::duration<double>(std::chrono::steady_clock::now() - t0)
              .count();
      std::printf(
          "SCENE_RENDER_OK mode=frame scene=%s width=%d height=%d "
          "time=%.3f elapsed=%.3f out=%s\n",
          selected->id.c_str(), opts.width, opts.height,
          static_cast<float>(frame_index) / static_cast<float>(opts.fps),
          elapsed, opts.frame_out.c_str());
      return 0;
    }
    artgen::Framebuffer ref;
    if (!loadReferenceImage(opts.compare_ref, opts.width, opts.height, &ref,
                            &err)) {
      std::fprintf(stderr, "SCENE_RENDER_FAIL: %s\n", err.c_str());
      return 1;
    }
    artgen::Framebuffer combo(opts.width * 2, opts.height);
    combo.fillVerticalGradient(selected->palette.outline,
                               selected->palette.outline);
    artgen::blitFramebuffer(combo, ref, 0, 0);
    artgen::blitFramebuffer(combo, frame, opts.width, 0);
    // Thin divider starts on the generated side so the reference half stays
    // pixel-exact for matching-scale comparisons.
    for (int y = 0; y < opts.height; ++y) {
      for (int x = opts.width;
           x < std::min(opts.width * 2, opts.width + 2); ++x) {
        combo.setOpaque(x, y, selected->palette.accent);
      }
    }
    if (!artgen::writePng(opts.frame_out, combo)) {
      std::fprintf(stderr, "SCENE_RENDER_FAIL: cannot write PNG %s\n",
                   opts.frame_out.c_str());
      return 1;
    }
    const double elapsed =
        std::chrono::duration<double>(std::chrono::steady_clock::now() - t0)
            .count();
    std::printf(
        "SCENE_RENDER_OK mode=compare scene=%s width=%d height=%d "
        "time=%.3f elapsed=%.3f ref=%s out=%s\n",
        selected->id.c_str(), opts.width * 2, opts.height,
        static_cast<float>(frame_index) / static_cast<float>(opts.fps), elapsed,
        opts.compare_ref.c_str(), opts.frame_out.c_str());
    return 0;
  }

  // ---- Video mode ----------------------------------------------------------
  const std::filesystem::path out_path(opts.out);
  if (out_path.has_parent_path()) {
    std::error_code ec;
    std::filesystem::create_directories(out_path.parent_path(), ec);
    if (ec) {
      std::fprintf(stderr,
                   "SCENE_RENDER_FAIL: cannot create output directory: %s\n",
                   ec.message().c_str());
      return 1;
    }
  }

  const int total_frames = std::max(
      1, static_cast<int>(std::lround(selected->duration * opts.fps)));
  const size_t frame_bytes = static_cast<size_t>(opts.width) *
                             static_cast<size_t>(opts.height) * 4;
  const size_t kMaxBatchBytes = 128ull * 1024ull * 1024ull;
  const int threads = std::max(1, omp_get_max_threads());
  const int mem_cap = static_cast<int>(
      std::max<size_t>(1, kMaxBatchBytes / std::max<size_t>(1, frame_bytes)));
  const int batch_size =
      std::max(1, std::min(total_frames,
                           std::min(std::max(threads * 2, 1), mem_cap)));

  std::string command;
  command += "ffmpeg -hide_banner -loglevel error -y";
  command += " -f rawvideo -pix_fmt rgba";
  command += " -s " + std::to_string(opts.width) + "x" +
             std::to_string(opts.height);
  command += " -r " + std::to_string(opts.fps);
  command += " -i - -an -c:v libx264 -preset veryfast -crf 20 -pix_fmt yuv420p";
  command += " -movflags +faststart ";
  command += shell_quote(opts.out);

  const auto t0 = std::chrono::steady_clock::now();
  FILE* pipe = popen(command.c_str(), "w");
  if (!pipe) {
    std::fprintf(stderr, "SCENE_RENDER_FAIL: cannot start ffmpeg: %s\n",
                 std::strerror(errno));
    return 1;
  }

  std::vector<artgen::Framebuffer> batch;
  batch.reserve(static_cast<size_t>(batch_size));
  for (int i = 0; i < batch_size; ++i) {
    batch.emplace_back(opts.width, opts.height);
  }

  bool write_ok = true;
  for (int start = 0; start < total_frames && write_ok; start += batch_size) {
    const int count = std::min(batch_size, total_frames - start);
#pragma omp parallel for schedule(dynamic, 1)
    for (int b = 0; b < count; ++b) {
      artgen::renderSceneFrame(batch[static_cast<size_t>(b)], *selected,
                               opts.width, opts.height, opts.fps, start + b,
                               total_frames);
    }
    for (int b = 0; b < count; ++b) {
      const size_t written = std::fwrite(
          batch[static_cast<size_t>(b)].pixels.data(), 1, frame_bytes, pipe);
      if (written != frame_bytes) {
        std::fprintf(stderr,
                     "SCENE_RENDER_FAIL: frame write failed at frame %d\n",
                     start + b);
        write_ok = false;
        break;
      }
    }
  }
  const int status = pclose(pipe);
  if (!write_ok || status == -1 || !WIFEXITED(status) ||
      WEXITSTATUS(status) != 0) {
    std::fprintf(stderr,
                 "SCENE_RENDER_FAIL: ffmpeg failed (status=%d)\n",
                 WIFEXITED(status) ? WEXITSTATUS(status) : status);
    return 1;
  }
  const auto t1 = std::chrono::steady_clock::now();
  const double elapsed =
      std::chrono::duration<double>(t1 - t0).count();
  const double actual_duration =
      static_cast<double>(total_frames) / static_cast<double>(opts.fps);
  std::printf(
      "SCENE_RENDER_OK scene=%s width=%d height=%d fps=%d frames=%d "
      "duration=%.3f elapsed=%.3f threads=%d out=%s\n",
      selected->id.c_str(), opts.width, opts.height, opts.fps, total_frames,
      actual_duration, elapsed, threads, opts.out.c_str());
  return 0;
}
