#pragma once
// The scene: a figure that moves over a still background. Only the points that changed are redrawn, so the camera sees
// motion in one place, and not a change of the whole room as with two pictures one after another.
//
// Here is only the arithmetic, without the display: tests/guard/test_scene.py builds it on the computer.
// x and y are as the camera sees them: from the left top corner of the visible part of the screen to the right and down.
// In memory everything lies like on the display, on its side: a row goes from the top of the picture to its bottom, and
// the first row is the right edge of the picture.
#include <stddef.h>
#include <stdint.h>
#include <string.h>

static const int SCENE_W = 320, SCENE_H = 368;  // the visible part of the screen, VIEW_H in main.cpp

struct Figure {
  int w, h;
  uint8_t* argb;  // w rows of h points, 4 bytes each: how opaque it is (255: completely), red, green, blue
};

struct Span {  // points of a row: from the first one to the last one, not including it
  int from, to;
  bool empty() const { return from >= to; }
};

// What a figure covers in this row. f: nullptr if there is none.
static inline Span figureSpan(const Figure* f, int x, int y, int row) {
  const int first = SCENE_W - x - (f ? f->w : 0);
  if (!f || row < first || row >= first + f->w) return {0, 0};
  return {y > 0 ? y : 0, y + f->h < SCENE_H ? y + f->h : SCENE_H};
}

static inline Span together(Span a, Span b) {
  if (a.empty()) return b;
  if (b.empty()) return a;
  return {a.from < b.from ? a.from : b.from, a.to > b.to ? a.to : b.to};
}

// Is any part of the figure in what the camera sees.
static inline bool figureInView(const Figure& f, int x, int y) {
  return x < SCENE_W && y < SCENE_H && x + f.w > 0 && y + f.h > 0;
}

// The colors (red, green, blue) of these points of a row: the background and the figure over it.
// room: the background, SCENE_W rows of SCENE_H points.
static inline void sceneRow(const uint8_t* room, const Figure* f, int x, int y, int row, Span s, uint8_t* out) {
  const uint8_t* back = room + 3 * (row * SCENE_H + s.from);
  for (int i = 0; i < 3 * (s.to - s.from); i++) out[i] = back[i];
  const Span over = figureSpan(f, x, y, row);
  const int from = over.from > s.from ? over.from : s.from, to = over.to < s.to ? over.to : s.to;
  if (from >= to) return;
  const uint8_t* p = f->argb + 4 * ((row - (SCENE_W - x - f->w)) * f->h + from - y);
  for (uint8_t* o = out + 3 * (from - s.from); o < out + 3 * (to - s.from); o += 3, p += 4)
    for (int c = 0; c < 3; c++) o[c] = (p[1 + c] * p[0] + o[c] * (255 - p[0]) + 127) / 255;
}

// Where the figure is after this much of the way.
static inline int onTheWay(int from, int to, uint32_t passed, uint32_t total) {
  return passed >= total ? to : from + int(int64_t(to - from) * passed / total);
}

// ---------------- the scenes of the Guard screen ----------------
// All of them are in one file, stand/guard/pictures.py writes it: "SCN1" and how many there are; for each one its name and the
// sizes of its files; then the files in the same order: the room (a JPEG) and who comes into it (a PNG).

static const int PACK_MAX = 8, PACK_NAME = 16, PACK_ENTRY = PACK_NAME + 8;

struct PackedScene {
  const char* name;
  const uint8_t *room, *figure;
  uint32_t roomSize, figureSize;
};

static inline uint32_t packNumber(const uint8_t* p) { return p[0] | p[1] << 8 | p[2] << 16 | uint32_t(p[3]) << 24; }

// How many scenes there are. 0: the file is damaged.
static inline int packCount(const uint8_t* pack, size_t size) {
  if (size < 8 || memcmp(pack, "SCN1", 4)) return 0;
  const uint32_t n = packNumber(pack + 4);
  if (!n || n > uint32_t(PACK_MAX) || size < 8 + n * PACK_ENTRY) return 0;
  uint64_t end = 8 + n * PACK_ENTRY;
  for (uint32_t i = 0; i < n; i++) {
    const uint8_t* entry = pack + 8 + i * PACK_ENTRY;
    int letters = 0;  // the name gets into JSON and onto the screen
    while (letters < PACK_NAME && entry[letters] >= 'a' && entry[letters] <= 'z') letters++;
    if (!letters || letters == PACK_NAME || entry[letters]) return 0;
    end += uint64_t(packNumber(entry + PACK_NAME)) + packNumber(entry + PACK_NAME + 4);
  }
  return end == size ? int(n) : 0;
}

// i: below packCount().
static inline PackedScene packedScene(const uint8_t* pack, int i) {
  const uint8_t* file = pack + 8 + packNumber(pack + 4) * PACK_ENTRY;
  for (const uint8_t* entry = pack + 8;; entry += PACK_ENTRY, i--) {
    const uint32_t room = packNumber(entry + PACK_NAME), figure = packNumber(entry + PACK_NAME + 4);
    if (!i) return {(const char*)entry, file, file + room, room, figure};
    file += room + figure;
  }
}
