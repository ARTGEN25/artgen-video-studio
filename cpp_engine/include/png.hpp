// ARTGEN Video Studio — Phase V2 dependency-free PNG writer + stored-deflate
// reader (used for single-frame, turnaround sheet and comparison PNGs).
#pragma once

#include <algorithm>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <fstream>
#include <string>
#include <vector>

#include "rasterizer.hpp"

namespace artgen {

inline uint32_t pngCrc32(const uint8_t* data, size_t len) {
  static uint32_t table[256];
  static bool ready = false;
  if (!ready) {
    for (uint32_t n = 0; n < 256; ++n) {
      uint32_t c = n;
      for (int k = 0; k < 8; ++k) {
        c = (c & 1u) ? (0xEDB88320u ^ (c >> 1)) : (c >> 1);
      }
      table[n] = c;
    }
    ready = true;
  }
  uint32_t c = 0xFFFFFFFFu;
  for (size_t i = 0; i < len; ++i) {
    c = table[(c ^ data[i]) & 0xFFu] ^ (c >> 8);
  }
  return c ^ 0xFFFFFFFFu;
}

inline uint32_t pngAdler32(const uint8_t* data, size_t len) {
  uint32_t a = 1;
  uint32_t b = 0;
  for (size_t i = 0; i < len; ++i) {
    a = (a + data[i]) % 65521u;
    b = (b + a) % 65521u;
  }
  return (b << 16) | a;
}

inline void pngAppendU32(std::vector<uint8_t>& out, uint32_t v) {
  out.push_back(static_cast<uint8_t>((v >> 24) & 0xFF));
  out.push_back(static_cast<uint8_t>((v >> 16) & 0xFF));
  out.push_back(static_cast<uint8_t>((v >> 8) & 0xFF));
  out.push_back(static_cast<uint8_t>(v & 0xFF));
}

inline void pngAppendChunk(std::vector<uint8_t>& out, const char type[4],
                           const std::vector<uint8_t>& data) {
  pngAppendU32(out, static_cast<uint32_t>(data.size()));
  const size_t start = out.size();
  out.insert(out.end(), type, type + 4);
  out.insert(out.end(), data.begin(), data.end());
  const uint32_t crc =
      pngCrc32(out.data() + start, 4 + data.size());
  pngAppendU32(out, crc);
}

// Writes a valid RGB PNG using uncompressed (stored) deflate blocks so the
// engine remains completely dependency-free.
inline bool writePng(const std::string& path, const Framebuffer& fb) {
  if (fb.width <= 0 || fb.height <= 0 ||
      fb.pixels.size() <
          static_cast<size_t>(fb.width) * static_cast<size_t>(fb.height) * 4) {
    return false;
  }
  const int w = fb.width;
  const int h = fb.height;
  const size_t stride = static_cast<size_t>(w) * 3 + 1;
  std::vector<uint8_t> raw(stride * static_cast<size_t>(h), 0);
  for (int y = 0; y < h; ++y) {
    uint8_t* row = &raw[static_cast<size_t>(y) * stride];
    row[0] = 0;  // filter: none
    for (int x = 0; x < w; ++x) {
      const size_t si =
          (static_cast<size_t>(y) * static_cast<size_t>(w) +
           static_cast<size_t>(x)) * 4;
      row[1 + static_cast<size_t>(x) * 3 + 0] = fb.pixels[si + 0];
      row[1 + static_cast<size_t>(x) * 3 + 1] = fb.pixels[si + 1];
      row[1 + static_cast<size_t>(x) * 3 + 2] = fb.pixels[si + 2];
    }
  }

  std::vector<uint8_t> z;
  z.push_back(0x78);
  z.push_back(0x01);
  size_t off = 0;
  while (off < raw.size()) {
    const size_t chunk = std::min<size_t>(65535, raw.size() - off);
    const bool final_block = (off + chunk >= raw.size());
    z.push_back(final_block ? 1 : 0);
    z.push_back(static_cast<uint8_t>(chunk & 0xFF));
    z.push_back(static_cast<uint8_t>((chunk >> 8) & 0xFF));
    const uint16_t nlen = static_cast<uint16_t>(~chunk);
    z.push_back(static_cast<uint8_t>(nlen & 0xFF));
    z.push_back(static_cast<uint8_t>((nlen >> 8) & 0xFF));
    z.insert(z.end(), raw.begin() + static_cast<std::ptrdiff_t>(off),
             raw.begin() + static_cast<std::ptrdiff_t>(off + chunk));
    off += chunk;
  }
  pngAppendU32(z, pngAdler32(raw.data(), raw.size()));

  std::vector<uint8_t> png = {0x89, 0x50, 0x4E, 0x47,
                              0x0D, 0x0A, 0x1A, 0x0A};
  std::vector<uint8_t> ihdr;
  pngAppendU32(ihdr, static_cast<uint32_t>(w));
  pngAppendU32(ihdr, static_cast<uint32_t>(h));
  ihdr.push_back(8);  // bit depth
  ihdr.push_back(2);  // color type RGB
  ihdr.push_back(0);  // compression
  ihdr.push_back(0);  // filter
  ihdr.push_back(0);  // interlace
  pngAppendChunk(png, "IHDR", ihdr);
  pngAppendChunk(png, "IDAT", z);
  pngAppendChunk(png, "IEND", {});

  std::ofstream out(path, std::ios::binary);
  if (!out) return false;
  out.write(reinterpret_cast<const char*>(png.data()),
            static_cast<std::streamsize>(png.size()));
  return out.good();
}

inline uint32_t pngReadU32(const uint8_t* p) {
  return (static_cast<uint32_t>(p[0]) << 24) |
         (static_cast<uint32_t>(p[1]) << 16) |
         (static_cast<uint32_t>(p[2]) << 8) |
         static_cast<uint32_t>(p[3]);
}

inline int pngPaeth(int a, int b, int c) {
  const int p = a + b - c;
  const int pa = std::abs(p - a);
  const int pb = std::abs(p - b);
  const int pc = std::abs(p - c);
  if (pa <= pb && pa <= pc) return a;
  if (pb <= pc) return b;
  return c;
}

// Reads PNGs written by writePng (8-bit RGB/RGBA, stored deflate blocks).
// Returns false for compressed/exotic PNGs so callers can fall back to ffmpeg.
inline bool readPngStored(const std::string& path, Framebuffer* out) {
  std::ifstream in(path, std::ios::binary);
  if (!in) return false;
  std::vector<uint8_t> buf((std::istreambuf_iterator<char>(in)),
                           std::istreambuf_iterator<char>());
  static const uint8_t sig[8] = {0x89, 0x50, 0x4E, 0x47,
                                 0x0D, 0x0A, 0x1A, 0x0A};
  if (buf.size() < 33 || std::memcmp(buf.data(), sig, 8) != 0) return false;
  int width = 0, height = 0, color_type = 0, bit_depth = 0, interlace = 0;
  std::vector<uint8_t> idat;
  size_t pos = 8;
  while (pos + 12 <= buf.size()) {
    const uint32_t len = pngReadU32(&buf[pos]);
    if (pos + 12 + len > buf.size()) return false;
    const char* type = reinterpret_cast<const char*>(&buf[pos + 4]);
    const uint8_t* data = &buf[pos + 8];
    if (std::memcmp(type, "IHDR", 4) == 0 && len >= 13) {
      width = static_cast<int>(pngReadU32(data));
      height = static_cast<int>(pngReadU32(data + 4));
      bit_depth = data[8];
      color_type = data[9];
      interlace = data[12];
    } else if (std::memcmp(type, "IDAT", 4) == 0) {
      idat.insert(idat.end(), data, data + len);
    } else if (std::memcmp(type, "IEND", 4) == 0) {
      break;
    }
    pos += 12 + len;
  }
  if (width <= 0 || height <= 0 || bit_depth != 8 || interlace != 0 ||
      (color_type != 2 && color_type != 6) || idat.size() < 6) {
    return false;
  }
  if (idat[0] != 0x78) return false;
  const size_t bpp = (color_type == 2) ? 3 : 4;
  const size_t stride = static_cast<size_t>(width) * bpp;
  std::vector<uint8_t> raw;
  raw.reserve(stride * static_cast<size_t>(height));
  size_t zpos = 2;
  bool done = false;
  while (zpos + 5 <= idat.size() && !done) {
    const uint8_t header = idat[zpos];
    const bool final_block = (header & 1) != 0;
    const int btype = (header >> 1) & 3;
    if (btype != 0) return false;
    const uint16_t len = static_cast<uint16_t>(
        idat[zpos + 1] | (static_cast<uint16_t>(idat[zpos + 2]) << 8));
    const uint16_t nlen = static_cast<uint16_t>(
        idat[zpos + 3] | (static_cast<uint16_t>(idat[zpos + 4]) << 8));
    if (static_cast<uint16_t>(len ^ 0xFFFFu) != nlen) return false;
    zpos += 5;
    if (zpos + len > idat.size()) return false;
    raw.insert(raw.end(), idat.begin() + static_cast<std::ptrdiff_t>(zpos),
               idat.begin() + static_cast<std::ptrdiff_t>(zpos + len));
    zpos += len;
    if (final_block) done = true;
  }
  if (!done) return false;
  const size_t row_bytes = stride + 1;
  if (raw.size() < row_bytes * static_cast<size_t>(height)) return false;

  std::vector<uint8_t> pixels(stride * static_cast<size_t>(height), 0);
  for (int y = 0; y < height; ++y) {
    const uint8_t* src = &raw[static_cast<size_t>(y) * row_bytes];
    const uint8_t filter = src[0];
    uint8_t* dst = &pixels[static_cast<size_t>(y) * stride];
    const uint8_t* prev =
        y > 0 ? &pixels[static_cast<size_t>(y - 1) * stride] : nullptr;
    for (size_t i = 0; i < stride; ++i) {
      const int x = static_cast<int>(src[1 + i]);
      const int a = i >= bpp ? dst[i - bpp] : 0;
      const int b = prev ? prev[i] : 0;
      const int c = (prev && i >= bpp) ? prev[i - bpp] : 0;
      int v = x;
      if (filter == 1) {
        v = x + a;
      } else if (filter == 2) {
        v = x + b;
      } else if (filter == 3) {
        v = x + ((a + b) >> 1);
      } else if (filter == 4) {
        v = x + pngPaeth(a, b, c);
      } else if (filter != 0) {
        return false;
      }
      dst[i] = static_cast<uint8_t>(v & 0xFF);
    }
  }
  out->width = width;
  out->height = height;
  out->pixels.assign(static_cast<size_t>(width) *
                         static_cast<size_t>(height) * 4,
                     0);
  for (int y = 0; y < height; ++y) {
    for (int x = 0; x < width; ++x) {
      const size_t si = (static_cast<size_t>(y) * static_cast<size_t>(width) +
                         static_cast<size_t>(x)) * bpp;
      const size_t di = (static_cast<size_t>(y) * static_cast<size_t>(width) +
                         static_cast<size_t>(x)) * 4;
      out->pixels[di + 0] = pixels[si + 0];
      out->pixels[di + 1] = pixels[si + 1];
      out->pixels[di + 2] = pixels[si + 2];
      out->pixels[di + 3] = (bpp == 4) ? pixels[si + 3] : 255;
    }
  }
  return true;
}

inline void blitFramebuffer(Framebuffer& dst, const Framebuffer& src, int ox,
                            int oy) {
  for (int y = 0; y < src.height; ++y) {
    const int dy = oy + y;
    if (dy < 0 || dy >= dst.height) continue;
    for (int x = 0; x < src.width; ++x) {
      const int dx = ox + x;
      if (dx < 0 || dx >= dst.width) continue;
      const size_t si = (static_cast<size_t>(y) * src.width +
                         static_cast<size_t>(x)) * 4;
      const size_t di = (static_cast<size_t>(dy) * dst.width +
                         static_cast<size_t>(dx)) * 4;
      dst.pixels[di + 0] = src.pixels[si + 0];
      dst.pixels[di + 1] = src.pixels[si + 1];
      dst.pixels[di + 2] = src.pixels[si + 2];
      dst.pixels[di + 3] = 255;
    }
  }
}

inline Framebuffer scaleNearest(const Framebuffer& src, int w, int h) {
  Framebuffer out(w, h);
  if (src.width <= 0 || src.height <= 0) {
    out.pixels.assign(static_cast<size_t>(w) * static_cast<size_t>(h) * 4, 0);
    return out;
  }
  for (int y = 0; y < h; ++y) {
    const int sy = std::min(
        src.height - 1,
        static_cast<int>((static_cast<float>(y) + 0.5f) *
                         static_cast<float>(src.height) / static_cast<float>(h)));
    for (int x = 0; x < w; ++x) {
      const int sx = std::min(
          src.width - 1,
          static_cast<int>((static_cast<float>(x) + 0.5f) *
                           static_cast<float>(src.width) / static_cast<float>(w)));
      const size_t si =
          (static_cast<size_t>(sy) * src.width + static_cast<size_t>(sx)) * 4;
      const size_t di =
          (static_cast<size_t>(y) * w + static_cast<size_t>(x)) * 4;
      out.pixels[di + 0] = src.pixels[si + 0];
      out.pixels[di + 1] = src.pixels[si + 1];
      out.pixels[di + 2] = src.pixels[si + 2];
      out.pixels[di + 3] = 255;
    }
  }
  return out;
}

}  // namespace artgen
