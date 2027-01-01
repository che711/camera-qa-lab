// Runs firmware/testcard/src/scene.h on the computer. In: the background, the figure, the places to go through.
// Out: after every place the whole screen and how many points were redrawn for it.
#include "scene.h"

#include <cstdio>
#include <vector>

static int number() {
  int n = 0;
  return fread(&n, 4, 1, stdin) == 1 ? n : 0;
}

static std::vector<uint8_t> bytes(size_t size) {
  std::vector<uint8_t> data(size);
  data.resize(fread(data.data(), 1, size, stdin));
  return data;
}

int main() {
  const std::vector<uint8_t> room = bytes(3 * SCENE_W * SCENE_H);
  Figure f = {number(), number(), nullptr};
  std::vector<uint8_t> argb = bytes(4 * f.w * f.h), screen = room, line(3 * SCENE_H);
  f.argb = argb.data();
  const Figure* before = nullptr;
  int px = 0, py = 0;
  for (int left = number(); left > 0; left--) {
    const int x = number(), y = number();
    int points = 0;
    for (int row = 0; row < SCENE_W; row++) {
      const Span s = together(figureSpan(before, px, py, row), figureSpan(&f, x, y, row));
      if (s.empty()) continue;
      sceneRow(room.data(), &f, x, y, row, s, line.data());
      for (int i = 0; i < 3 * (s.to - s.from); i++) screen[3 * (row * SCENE_H + s.from) + i] = line[i];
      points += s.to - s.from;
    }
    before = &f;
    px = x;
    py = y;
    fwrite(screen.data(), 1, screen.size(), stdout);
    fwrite(&points, 4, 1, stdout);
  }
}
