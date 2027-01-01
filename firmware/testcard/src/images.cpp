// COCO pictures for checking the model: JPEG files in the board's flash. The firmware did not use the 3.4 MB "spiffs"
// partition before, so no memory card is needed, and a firmware update over the network does not touch the pictures.
// `make coco` uploads them from the computer, main.cpp shows them.
// Pictures that are not on the board are sent by the computer one by one, straight to the screen: see keepSent().
#include <LittleFS.h>

#include "app.h"
#include "scene.h"

static const int MAX_IMAGES = 200;
static const char TEMP_FILE[] = "/upload.tmp", GUARD_FILE[] = "/guard.bin";

// Only the HTTP server task changes the list. A picture never moves to another number while the board is on:
// a deleted one has an empty name, and a new one takes its place.
static struct {
  char name[IMAGE_NAME_SIZE];
  uint32_t bytes;
} images[MAX_IMAGES];
static std::atomic<int> count{0};
static bool ready = false;

// Written by the HTTP server task, read by the screen loop too: if the loop was busy, the picture may have been replaced.
static SemaphoreHandle_t sentLock;
static struct {
  char name[IMAGE_NAME_SIZE];
  uint8_t* jpg;
  size_t size;
  uint32_t id;
} sent;

// The scenes of the Guard screen. Replaced by the HTTP server task, read by the screen loop too.
static SemaphoreHandle_t guardLock;
static struct {
  uint8_t* data;
  size_t size;
  int count;
  uint32_t id;
} guard;

int imageCount() { return count; }
const char* imageName(int i) { return i >= 0 && i < count ? images[i].name : ""; }
uint32_t imageBytes(int i) { return images[i].bytes; }

static String pathOf(const char* name) { return String("/") + name + ".jpg"; }

int findImage(const char* name) {
  for (int i = 0; i < count; i++)
    if (*name && !strcmp(images[i].name, name)) return i;
  return -1;
}

static bool addImage(const char* name, uint32_t bytes) {
  int i = findImage(name);
  for (int k = 0; k < count && i < 0; k++)
    if (!*images[k].name) i = k;
  if (i < 0) i = count;
  if (i >= MAX_IMAGES) return false;
  strlcpy(images[i].name, name, sizeof images[i].name);
  images[i].bytes = bytes;
  if (i == count) count++;
  return true;
}

static uint8_t* readFile(const String& path, size_t& size) {
  File f = LittleFS.exists(path) ? LittleFS.open(path) : File();
  size = f ? f.size() : 0;
  uint8_t* data = size ? (uint8_t*)ps_malloc(size) : nullptr;
  if (data && f.read(data, size) != size) {
    free(data);
    data = nullptr;
  }
  return data;
}

// Not under its own name right away: a break would spoil the previous one.
static bool writeFile(const String& path, const uint8_t* data, size_t size) {
  File f = LittleFS.open(TEMP_FILE, FILE_WRITE);
  const bool written = f && f.write(data, size) == size;
  f.close();
  if (written && LittleFS.rename(TEMP_FILE, path)) return true;
  LittleFS.remove(TEMP_FILE);
  return false;
}

// Takes over the memory. A damaged file is the same as none.
static void setGuard(uint8_t* data, size_t size) {
  const int n = data ? packCount(data, size) : 0;
  if (!n) {
    free(data);
    data = nullptr;
    size = 0;
  }
  xSemaphoreTake(guardLock, portMAX_DELAY);
  free(guard.data);
  guard = {data, size, n, guard.id + 1};
  xSemaphoreGive(guardLock);
}

void imagesBegin() {
  sentLock = xSemaphoreCreateMutex();
  guardLock = xSemaphoreCreateMutex();
  ready = LittleFS.begin(true);  // formats the partition the first time
  if (!ready) {
    Serial.println("images: no storage");
    return;
  }
  LittleFS.remove(TEMP_FILE);
  File root = LittleFS.open("/");
  while (File f = root.openNextFile()) {
    String name = f.name();
    if (!name.endsWith(".jpg")) continue;
    name.remove(name.length() - 4);
    if (name.length() < IMAGE_NAME_SIZE) addImage(name.c_str(), f.size());
  }
  size_t size = 0;
  if (uint8_t* data = readFile(GUARD_FILE, size)) setGuard(data, size);
  Serial.printf("images: %d, guard scenes: %d, free %u KB\n", imageCount(), guardScenes(), unsigned(imagesFree() / 1024));
}

uint32_t imagesTotal() { return ready ? LittleFS.totalBytes() : 0; }
uint32_t imagesFree() { return ready ? LittleFS.totalBytes() - LittleFS.usedBytes() : 0; }

bool imageSize(const uint8_t* jpg, size_t size, int& w, int& h) {
  if (size < 4 || jpg[0] != 0xFF || jpg[1] != 0xD8) return false;
  for (size_t i = 2; i + 9 < size && jpg[i] == 0xFF;) {
    if (jpg[i + 1] == 0xC0) {  // start of frame of an ordinary JPEG; a "progressive" one has C2, the board cannot read those
      h = jpg[i + 5] << 8 | jpg[i + 6];
      w = jpg[i + 7] << 8 | jpg[i + 8];
      return w > 0 && h > 0;
    }
    if (jpg[i + 1] == 0xC2 || jpg[i + 1] == 0xDA) return false;
    i += 2 + (jpg[i + 2] << 8 | jpg[i + 3]);
  }
  return false;
}

uint8_t* loadImage(int i, size_t& size) {
  if (!*imageName(i)) return nullptr;
  return readFile(pathOf(imageName(i)), size);
}

bool saveImage(const char* name, const uint8_t* data, size_t size) {
  if (!ready || (findImage(name) < 0 && imageCount() >= MAX_IMAGES && *imageName(MAX_IMAGES - 1))) return false;
  return writeFile(pathOf(name), data, size) && addImage(name, size);
}

bool removeImage(int i) {
  if (!*imageName(i) || !LittleFS.remove(pathOf(images[i].name))) return false;
  images[i].name[0] = 0;
  return true;
}

const char* sentName() { return sent.name; }
uint32_t sentId() { return sent.id; }

void keepSent(const char* name, uint8_t* jpg, size_t size) {
  xSemaphoreTake(sentLock, portMAX_DELAY);
  free(sent.jpg);
  strlcpy(sent.name, name, sizeof sent.name);
  sent.jpg = jpg;
  sent.size = size;
  sent.id++;
  xSemaphoreGive(sentLock);
}

uint8_t* loadSent(size_t& size) {
  xSemaphoreTake(sentLock, portMAX_DELAY);
  size = sent.size;
  uint8_t* data = size ? (uint8_t*)ps_malloc(size) : nullptr;
  if (data) memcpy(data, sent.jpg, size);
  xSemaphoreGive(sentLock);
  return data;
}

// ---------------- the scenes of the Guard screen ----------------

int guardScenes() {
  xSemaphoreTake(guardLock, portMAX_DELAY);
  const int n = guard.count;
  xSemaphoreGive(guardLock);
  return n;
}

uint32_t guardPack() {
  xSemaphoreTake(guardLock, portMAX_DELAY);
  const uint32_t id = guard.id;
  xSemaphoreGive(guardLock);
  return id;
}

bool guardName(int i, char* name, size_t size) {
  xSemaphoreTake(guardLock, portMAX_DELAY);
  const bool there = i >= 0 && i < guard.count;
  if (there) strlcpy(name, packedScene(guard.data, i).name, size);
  xSemaphoreGive(guardLock);
  return there;
}

uint8_t* guardFile(int i, bool figure, size_t& size) {
  uint8_t* data = nullptr;
  size = 0;
  xSemaphoreTake(guardLock, portMAX_DELAY);
  if (i >= 0 && i < guard.count) {
    const PackedScene s = packedScene(guard.data, i);
    size = figure ? s.figureSize : s.roomSize;
    data = (uint8_t*)ps_malloc(size);
    if (data) memcpy(data, figure ? s.figure : s.room, size);
  }
  xSemaphoreGive(guardLock);
  return data;
}

const char* saveGuard(uint8_t* data, size_t size) {
  const char* wrong = nullptr;
  const int n = packCount(data, size);
  if (!n) wrong = "this is not a file with scenes: send it with make guard\n";
  for (int i = 0; i < n && !wrong; i++) {
    const PackedScene s = packedScene(data, i);
    int w, h;
    Figure* f = readFigure(s.figure, s.figureSize);
    if (!f || !imageSize(s.room, s.roomSize, w, h) || w > SCENE_W || h > SCENE_H)
      wrong = "a scene is an ordinary JPEG and a PNG, both up to 320 x 368\n";
    if (f) free(f->argb);
    delete f;
  }
  if (!wrong && !ready) wrong = "no storage\n";
  if (!wrong) {
    // The old and the new one do not fit together next to the COCO pictures. The copy in PSRAM still works if this fails.
    if (imagesFree() < size + 16 * 1024) LittleFS.remove(GUARD_FILE);
    if (!writeFile(GUARD_FILE, data, size)) wrong = "could not be saved: most likely out of space, see free in /api/images\n";
  }
  if (wrong) free(data);
  else setGuard(data, size);
  return wrong;
}
