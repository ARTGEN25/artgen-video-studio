// ARTGEN Video Studio — Phase V1 motion curve engine.
#pragma once

#include <cmath>
#include <string>

namespace artgen {

enum class Easing {
  Linear,
  EaseInOut,
  PicoSuave,
  Bounce,
  Spring,
};

inline float clampUnit(float t) {
  return t < 0.0f ? 0.0f : (t > 1.0f ? 1.0f : t);
}

inline float easeLinear(float t) {
  return clampUnit(t);
}

inline float easeInOutCubic(float t) {
  t = clampUnit(t);
  return t < 0.5f ? 4.0f * t * t * t
                  : 1.0f - std::pow(-2.0f * t + 2.0f, 3.0f) / 2.0f;
}

// Smooth velocity profile peaking once at t=0.5 with zero endpoint velocity
// (cycloid-like pico suave motion).
inline float easePicoSuave(float t) {
  t = clampUnit(t);
  const float kPi = 3.14159265358979323846f;
  return t - std::sin(2.0f * kPi * t) / (2.0f * kPi);
}

// Overshoot + settle curve for expression changes and pop-ins.
// Derivative and value overshoot 1.0 before settling exactly at 1.0.
inline float easeBounce(float t) {
  t = clampUnit(t);
  const float c1 = 1.70158f;
  const float c3 = c1 + 1.0f;
  const float u = t - 1.0f;
  return 1.0f + c3 * u * u * u + c1 * u * u;
}

inline float easeSpring(float t) {
  t = clampUnit(t);
  if (t <= 0.0f) return 0.0f;
  if (t >= 1.0f) return 1.0f;
  const float omega = 9.0f;
  const float zeta = 6.0f;
  return 1.0f - std::exp(-zeta * t) * std::cos(omega * t);
}

inline float easingValue(Easing type, float t) {
  switch (type) {
    case Easing::Linear:
      return easeLinear(t);
    case Easing::EaseInOut:
      return easeInOutCubic(t);
    case Easing::PicoSuave:
      return easePicoSuave(t);
    case Easing::Bounce:
      return easeBounce(t);
    case Easing::Spring:
      return easeSpring(t);
  }
  return easeLinear(t);
}

inline Easing parseEasing(const std::string& name, Easing fallback = Easing::EaseInOut) {
  if (name == "linear") return Easing::Linear;
  if (name == "ease_in_out" || name == "easeInOut") return Easing::EaseInOut;
  if (name == "pico_suave" || name == "picoSuave") return Easing::PicoSuave;
  if (name == "bounce") return Easing::Bounce;
  if (name == "spring") return Easing::Spring;
  return fallback;
}

inline float easingValue(const std::string& name, float t) {
  return easingValue(parseEasing(name), t);
}

struct CameraMotion {
  float zoom = 1.05f;
  float pan_x = 0.0f;
  float pan_y = 0.0f;
  float slide = 0.0f;
  float shake_x = 0.0f;
  float shake_y = 0.0f;
  float roll = 0.0f;
};

// Continuous camera: sum of incommensurate sinusoids so zoom/pan/slide never
// freeze in a static hold. Values are normalized to frame width/height.
inline CameraMotion continuousCamera(float t) {
  const float tau = 6.28318530717958647692f;
  CameraMotion m;
  m.zoom = 1.055f + 0.028f * std::sin(tau * 0.110f * t) +
           0.014f * std::cos(tau * 0.173f * t + 0.4f);
  m.pan_x = 0.032f * std::sin(tau * 0.137f * t) +
            0.012f * std::sin(tau * 0.317f * t + 0.8f);
  m.pan_y = 0.020f * std::cos(tau * 0.163f * t + 0.3f) +
            0.008f * std::sin(tau * 0.271f * t);
  m.slide = 0.018f * std::sin(tau * 0.093f * t + 1.0f);
  m.shake_x = 0.0025f * std::sin(tau * 3.10f * t);
  m.shake_y = 0.0020f * std::cos(tau * 2.70f * t + 0.6f);
  m.roll = 0.012f * std::sin(tau * 0.119f * t + 0.5f);
  return m;
}

inline CameraMotion continuous_camera(float t) { return continuousCamera(t); }

}  // namespace artgen
