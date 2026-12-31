// ARTGEN Video Studio — Phase V1 procedural scene renderer.
//
// Usage:
//   bin/scene_render --scene scenes.json --scene-id 1 --out scene_01.mp4
//                    --width 1080 --height 1920 --fps 24
//
// The renderer validates the locked palette + scene JSON, composes frames in
// parallel with OpenMP, and pipes raw RGBA frames into ffmpeg/libx264.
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
#include "scene.hpp"

namespace {

using artgen::ExpressionKey;
using artgen::MotionGraphic;
using artgen::Palette;
using artgen::SceneCharacter;
using artgen::SceneSpec;

struct Options {
  std::string scene_file;
  std::string scene_id;
  std::string out = "out/scene.mp4";
  int width = 1080;
  int height = 1920;
  int fps = 24;
};

void usage(const char* argv0) {
  std::fprintf(
      stderr,
      "usage: %s --scene scenes.json --scene-id <id> --out scene_01.mp4 "
      "[--width 1080] [--height 1920] [--fps 24]\n",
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
    } else if (arg == "--width") {
      const char* value = need_value("--width");
      if (!value || !parse_positive_int(value, &opts->width, 3840)) {
        return false;
      }
    } else if (arg == "--height") {
      const char* value = need_value("--height");
      if (!value || !parse_positive_int(value, &opts->height, 3840)) {
        return false;
      }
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
  if (opts->scene_file.empty() || opts->scene_id.empty() ||
      opts->out.empty()) {
    std::fprintf(stderr, "--scene, --scene-id and --out are required\n");
    return false;
  }
  if (opts->width < 16 || opts->height < 16 || (opts->width % 2) != 0 ||
      (opts->height % 2) != 0) {
    std::fprintf(stderr, "width/height must be even and at least 16\n");
    return false;
  }
  return true;
}

bool isKnownExpression(const std::string& name) {
  return name == "neutral" || name == "happy" || name == "angry" ||
         name == "shocked" || name == "sad" || name == "suspicious" ||
         name == "villain";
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
    if (!isKnownExpression(key.expression)) {
      *err = "unknown expression '" + key.expression + "'";
      return false;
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

bool parse_character(const artgen::json::Value& item, SceneCharacter* out,
                     std::string* err) {
  if (!item.isObject()) {
    *err = "characters must be objects";
    return false;
  }
  SceneCharacter ch;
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
  if (!isKnownExpression(ch.spec.expression)) {
    *err = "unknown character expression '" + ch.spec.expression + "'";
    return false;
  }
  if (ch.spec.x < -0.5f || ch.spec.x > 1.5f || ch.spec.y < 0.1f ||
      ch.spec.y > 1.2f || ch.spec.scale <= 0.1f || ch.spec.scale > 3.0f ||
      ch.spec.yaw < -1.5f || ch.spec.yaw > 1.5f) {
    *err = "character transform out of range";
    return false;
  }
  const artgen::json::Value* props = item.find("props");
  if (!props) {
    ch.spec.props = {"coat", "tie", "hat"};
  } else {
    if (!props->isArray()) {
      *err = "character props must be an array of strings";
      return false;
    }
    ch.spec.props.clear();
    for (const artgen::json::Value& p : props->array) {
      if (!p.isString()) {
        *err = "character prop entries must be strings";
        return false;
      }
      if (p.string != "coat" && p.string != "tie" && p.string != "hat") {
        *err = "unknown character prop '" + p.string + "'";
        return false;
      }
      ch.spec.props.push_back(p.string);
    }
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

bool parse_scene(const artgen::json::Value& item, SceneSpec* out,
                 std::string* err) {
  if (!item.isObject()) {
    *err = "scene entry must be an object";
    return false;
  }
  SceneSpec scene;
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
    *err = "scene missing required locked 'palette' object";
    return false;
  }
  if (!parse_palette(*pal, &scene.palette, err)) return false;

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
  if (!read_number(item, "light_angle_deg", 45.0f, false,
                   &scene.light_angle_deg, err)) {
    return false;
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
      if (!parse_character(c, &ch, err)) return false;
      scene.characters.push_back(ch);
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

}  // namespace

int main(int argc, char** argv) {
  Options opts;
  if (!parse_args(argc, argv, &opts)) {
    usage(argv[0]);
    return 2;
  }
  std::signal(SIGPIPE, SIG_IGN);

  std::ifstream in(opts.scene_file, std::ios::binary);
  if (!in) {
    std::fprintf(stderr, "SCENE_RENDER_FAIL: cannot open scene file: %s\n",
                 opts.scene_file.c_str());
    return 1;
  }
  std::ostringstream buffer;
  buffer << in.rdbuf();
  const std::string text = buffer.str();

  artgen::json::Value root;
  std::string err;
  if (!artgen::json::parse(text, &root, &err)) {
    std::fprintf(stderr, "SCENE_RENDER_FAIL: JSON parse error: %s\n",
                 err.c_str());
    return 1;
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
    if (!parse_scene(scenes_v->array[i], &scene, &perr)) {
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
