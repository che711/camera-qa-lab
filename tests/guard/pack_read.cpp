// Reads a file with the scenes of the Guard screen the way the board does, firmware/testcard/src/scene.h. In: the file.
// Out: for every scene a line with its name and sizes, then its two files.
#include "scene.h"

#include <cstdio>
#include <vector>

int main() {
  std::vector<uint8_t> data;
  for (int c; (c = getchar()) != EOF;) data.push_back(uint8_t(c));
  data.shrink_to_fit();  // the sanitizer must notice a read past the end
  const int n = packCount(data.data(), data.size());
  printf("%d\n", n);
  for (int i = 0; i < n; i++) {
    const PackedScene s = packedScene(data.data(), i);
    printf("%s %u %u\n", s.name, unsigned(s.roomSize), unsigned(s.figureSize));
    fwrite(s.room, 1, s.roomSize, stdout);
    fwrite(s.figure, 1, s.figureSize, stdout);
  }
}
