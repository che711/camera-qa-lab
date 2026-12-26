// Картинки COCO для проверки модели: JPEG во flash платы. Раздел «spiffs» на 3,4 МБ прошивка раньше не
// занимала, поэтому карта памяти не нужна, а обновление прошивки по сети картинки не трогает.
// Загружает их с компьютера `make coco`, показывает main.cpp.
// Картинки, которых на плате нет, компьютер присылает по одной прямо на показ: см. keepSent().
#include <LittleFS.h>

#include "app.h"

static const int MAX_IMAGES = 200;
static const char TEMP_FILE[] = "/upload.tmp";

// Меняет список только задача сервера HTTP. Картинка не переезжает на другой номер, пока плата включена:
// у удалённой пустое имя, её место займёт новая.
static struct {
  char name[IMAGE_NAME_SIZE];
  uint32_t bytes;
} images[MAX_IMAGES];
static std::atomic<int> count{0};
static bool ready = false;

// Пишет задача сервера HTTP, читает и цикл экрана: если он был занят, картинку могли уже сменить.
static SemaphoreHandle_t sentLock;
static struct {
  char name[IMAGE_NAME_SIZE];
  uint8_t* jpg;
  size_t size;
  uint32_t id;
} sent;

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

void imagesBegin() {
  sentLock = xSemaphoreCreateMutex();
  ready = LittleFS.begin(true);  // в первый раз разметит раздел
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
  Serial.printf("images: %d, free %u KB\n", imageCount(), unsigned(imagesFree() / 1024));
}

uint32_t imagesTotal() { return ready ? LittleFS.totalBytes() : 0; }
uint32_t imagesFree() { return ready ? LittleFS.totalBytes() - LittleFS.usedBytes() : 0; }

bool imageSize(const uint8_t* jpg, size_t size, int& w, int& h) {
  if (size < 4 || jpg[0] != 0xFF || jpg[1] != 0xD8) return false;
  for (size_t i = 2; i + 9 < size && jpg[i] == 0xFF;) {
    if (jpg[i + 1] == 0xC0) {  // начало кадра обычного JPEG; у «прогрессивного» C2, такой плата не читает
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
  File f = LittleFS.open(pathOf(imageName(i)));
  size = f ? f.size() : 0;
  uint8_t* data = size ? (uint8_t*)ps_malloc(size) : nullptr;
  if (data && f.read(data, size) != size) {
    free(data);
    data = nullptr;
  }
  return data;
}

bool saveImage(const char* name, const uint8_t* data, size_t size) {
  if (!ready || (findImage(name) < 0 && imageCount() >= MAX_IMAGES && *imageName(MAX_IMAGES - 1))) return false;
  File f = LittleFS.open(TEMP_FILE, FILE_WRITE);  // сразу под своим именем нельзя: обрыв испортил бы прежнюю
  const bool written = f && f.write(data, size) == size;
  f.close();
  if (written && LittleFS.rename(TEMP_FILE, pathOf(name)) && addImage(name, size)) return true;
  LittleFS.remove(TEMP_FILE);
  return false;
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
