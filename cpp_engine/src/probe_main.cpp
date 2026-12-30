// ARTGEN Video Studio — V0 frame probe engine.
//
// Generates deterministic RGBA frames with OpenMP and pipes them into
// ffmpeg (rawvideo -> libx264/yuv420p MP4). The resulting clip is the
// foundation smoke test for the C++ rendering path: valid, short, and
// verifiable with ffprobe.

#include <omp.h>

#include <algorithm>
#include <cerrno>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <filesystem>
#include <string>
#include <sys/wait.h>
#include <vector>

namespace {

struct Options {
  std::string out = "out/probe.mp4";
  int width = 320;
  int height = 180;
  int fps = 30;
  double seconds = 1.0;
};

void usage(const char* argv0) {
  std::fprintf(stderr,
               "usage: %s [--out PATH] [--width N] [--height N] [--fps N] "
               "[--seconds S]\n",
               argv0);
}

bool parse_int(const char* text, int* value) {
  if (!text || !*text) return false;
  errno = 0;
  char* end = nullptr;
  long parsed = std::strtol(text, &end, 10);
  if (errno != 0 || !end || *end != '\0' || parsed <= 0 || parsed > 8192) {
    return false;
  }
  *value = static_cast<int>(parsed);
  return true;
}

bool parse_double(const char* text, double* value) {
  if (!text || !*text) return false;
  errno = 0;
  char* end = nullptr;
  double parsed = std::strtod(text, &end);
  if (errno != 0 || !end || *end != '\0' || !std::isfinite(parsed) ||
      parsed <= 0.0 || parsed > 600.0) {
    return false;
  }
  *value = parsed;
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
    if (arg == "--out") {
      const char* value = need_value("--out");
      if (!value || !*value) return false;
      opts->out = value;
    } else if (arg == "--width") {
      const char* value = need_value("--width");
      if (!value || !parse_int(value, &opts->width)) return false;
    } else if (arg == "--height") {
      const char* value = need_value("--height");
      if (!value || !parse_int(value, &opts->height)) return false;
    } else if (arg == "--fps") {
      const char* value = need_value("--fps");
      if (!value || !parse_int(value, &opts->fps)) return false;
    } else if (arg == "--seconds") {
      const char* value = need_value("--seconds");
      if (!value || !parse_double(value, &opts->seconds)) return false;
    } else if (arg == "--help" || arg == "-h") {
      usage(argv[0]);
      std::exit(0);
    } else {
      std::fprintf(stderr, "unknown argument: %s\n", arg.c_str());
      return false;
    }
  }
  if (opts->width > 3840 || opts->height > 3840 || opts->fps > 120) {
    std::fprintf(stderr, "dimensions/fps out of range\n");
    return false;
  }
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

void render_frame(std::vector<unsigned char>* frame, int width, int height,
                  int frame_index, int total_frames) {
  const double t = total_frames > 0
                       ? static_cast<double>(frame_index) /
                             static_cast<double>(total_frames)
                       : 0.0;
  unsigned char* pixels = frame->data();
#pragma omp parallel for schedule(static)
  for (int y = 0; y < height; ++y) {
    const double ny = (static_cast<double>(y) + 0.5) / height;
    for (int x = 0; x < width; ++x) {
      const double nx = (static_cast<double>(x) + 0.5) / width;
      // Diagonal gradient with an animated sweep band.
      const double band =
          std::exp(-std::pow((nx + ny * 0.35) - (0.15 + t * 0.9), 2.0) / 0.02);
      const double r = 0.10 + 0.55 * nx + 0.25 * band;
      const double g = 0.16 + 0.45 * ny + 0.30 * band;
      const double b = 0.28 + 0.35 * (1.0 - nx * ny) + 0.20 * band;
      const size_t idx =
          (static_cast<size_t>(y) * width + static_cast<size_t>(x)) * 4;
      pixels[idx + 0] = static_cast<unsigned char>(
          std::clamp(r, 0.0, 1.0) * 255.0 + 0.5);
      pixels[idx + 1] = static_cast<unsigned char>(
          std::clamp(g, 0.0, 1.0) * 255.0 + 0.5);
      pixels[idx + 2] = static_cast<unsigned char>(
          std::clamp(b, 0.0, 1.0) * 255.0 + 0.5);
      pixels[idx + 3] = 255;
    }
  }
}

}  // namespace

int main(int argc, char** argv) {
  Options opts;
  if (!parse_args(argc, argv, &opts)) {
    usage(argv[0]);
    return 2;
  }

  const std::filesystem::path out_path(opts.out);
  if (out_path.has_parent_path()) {
    std::error_code ec;
    std::filesystem::create_directories(out_path.parent_path(), ec);
    if (ec) {
      std::fprintf(stderr, "PROBE_FAIL: cannot create output directory: %s\n",
                   ec.message().c_str());
      return 1;
    }
  }

  const int total_frames = std::max(
      1, static_cast<int>(std::lround(opts.seconds * opts.fps)));
  const size_t frame_bytes =
      static_cast<size_t>(opts.width) * static_cast<size_t>(opts.height) * 4;
  std::vector<unsigned char> frame(frame_bytes);

  std::string command;
  command += "ffmpeg -hide_banner -loglevel error -y";
  command += " -f rawvideo -pix_fmt rgba";
  command += " -s " + std::to_string(opts.width) + "x" +
             std::to_string(opts.height);
  command += " -r " + std::to_string(opts.fps);
  command += " -i - -an -c:v libx264 -preset veryfast -pix_fmt yuv420p";
  command += " -movflags +faststart ";
  command += shell_quote(opts.out);

  FILE* pipe = popen(command.c_str(), "w");
  if (!pipe) {
    std::fprintf(stderr, "PROBE_FAIL: cannot start ffmpeg: %s\n",
                 std::strerror(errno));
    return 1;
  }

  for (int i = 0; i < total_frames; ++i) {
    render_frame(&frame, opts.width, opts.height, i, total_frames);
    const size_t written = std::fwrite(frame.data(), 1, frame_bytes, pipe);
    if (written != frame_bytes) {
      std::fprintf(stderr, "PROBE_FAIL: frame write failed at %d\n", i);
      pclose(pipe);
      return 1;
    }
  }

  const int status = pclose(pipe);
  if (status == -1) {
    std::fprintf(stderr, "PROBE_FAIL: ffmpeg wait failed\n");
    return 1;
  }
  if (!WIFEXITED(status) || WEXITSTATUS(status) != 0) {
    std::fprintf(stderr, "PROBE_FAIL: ffmpeg exited with status %d\n",
                 WIFEXITED(status) ? WEXITSTATUS(status) : status);
    return 1;
  }

  std::printf(
      "PROBE_OK out=%s width=%d height=%d fps=%d frames=%d seconds=%.2f "
      "threads=%d\n",
      opts.out.c_str(), opts.width, opts.height, opts.fps, total_frames,
      opts.seconds, omp_get_max_threads());
  return 0;
}
