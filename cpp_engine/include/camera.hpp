// ARTGEN Video Studio — Phase V1 2.5D multi-layer parallax camera.
#pragma once

#include <cmath>

#include "easing.hpp"
#include "rasterizer.hpp"

namespace artgen {

constexpr float kBackdropLayer = 0.2f;
constexpr float kMidgroundLayer = 0.5f;
constexpr float kForegroundLayer = 1.0f;

struct CameraContext {
  int width = 1080;
  int height = 1920;
  float time = 0.0f;
  float user_zoom = 1.0f;
  float user_pan_x = 0.0f;
  float user_pan_y = 0.0f;
  CameraMotion motion;

  CameraContext() = default;
  CameraContext(int w, int h, float t, float zoom = 1.0f, float pan_x = 0.0f,
                float pan_y = 0.0f)
      : width(w), height(h), time(t), user_zoom(zoom),
        user_pan_x(pan_x), user_pan_y(pan_y), motion(continuous_camera(t)) {}

  float zoomForLayer(float layer) const {
    const float z = motion.zoom * user_zoom;
    // Backdrop and midground move/zoom less than the foreground stage.
    return 1.0f + (z - 1.0f) * (0.35f + 0.65f * layer);
  }

  float scaleFor(float layer = kForegroundLayer) const {
    return (static_cast<float>(width) / 1080.0f) * zoomForLayer(layer);
  }

  Point project(Point world, float layer = kForegroundLayer) const {
    const float cx = static_cast<float>(width) * 0.5f;
    const float cy = static_cast<float>(height) * 0.5f;
    const float z = zoomForLayer(layer);
    const float pan_px =
        (motion.pan_x + motion.slide + motion.shake_x + user_pan_x) *
        static_cast<float>(width) * layer;
    const float pan_py =
        (motion.pan_y + motion.shake_y + user_pan_y) *
        static_cast<float>(height) * layer;
    return Point{cx + (world.x - cx) * z + pan_px,
                 cy + (world.y - cy) * z + pan_py};
  }
};

}  // namespace artgen
