#pragma once
// Граница между экраном (main.cpp) и сетью (net.cpp).
// Дисплей трогает только основной цикл, а сервер HTTP живёт в своей задаче: он передаёт
// циклу команды и читает состояние. Поэтому сеть отвечает, даже когда экран занят.
#include <Arduino.h>
#include <Preferences.h>

#include <atomic>

extern Preferences prefs;

// ---------------- экран: main.cpp ----------------

enum class Screen : uint8_t { Menu, Measure, Picture, Coco, Service, Calibrate };
static const char* const SCREEN_NAMES[] = {"menu", "measure", "picture", "coco", "service", "calibrate"};

static const char* const PICTURES[] = {"red", "green", "blue", "white", "black", "bars", "gradients", "grid"};
static const int PICTURE_COUNT = sizeof PICTURES / sizeof PICTURES[0];
static const int SENT_PICTURE = -1;  // номер картинки, присланной по сети (keepSent)

enum class SdTest : uint8_t { None, Running, Ok, Failed };
static const char* const SD_TEST_NAMES[] = {"none", "running", "ok", "failed"};

Screen screenNow();
int pictureNow();                  // номер картинки, пока открыт Screen::Picture или Screen::Coco
const char* pictureName(int i);    // до PICTURE_COUNT — из PICTURES, дальше — картинки COCO
bool pictureOk();                  // последний JPEG удалось прочитать и нарисовать
SdTest sdTestState();
const char* sdTestReport();  // читать, только когда проверка не идёт

// Команды из сети. false — цикл экрана занят (идёт проверка карты); команда выполнится, когда освободится.
bool showScreen(Screen screen, int picture = 0);
bool startSdTest();
void requestRestart();

void setBacklight(int percent);  // 1…100, действует сразу, запоминается сама
int backlight();

// Screen::Coco показывает картинки COCO по кругу, каждую столько секунд.
static const int COCO_INTERVAL_MAX = 3600;
void setCocoInterval(int seconds);  // 1…COCO_INTERVAL_MAX, действует сразу, запоминается сама
int cocoInterval();

// Лог экрана Measure: кольцо в PSRAM. Кадр n записан, когда shownNext > n.
struct ShownFrame {
  int64_t us;       // время показа: микросекунды Unix (UTC) по часам платы
  uint32_t drawUs;  // сколько длилась перерисовка кадра
  uint8_t synced;   // часы к этому моменту были сверены по NTP
};
static const uint32_t SHOWN_CAP = 131072;             // 2 МБ, около 1.8 ч при 20 кадрах/с
static const uint32_t SHOWN_KEEP = SHOWN_CAP - 1024;  // запас, чтобы не затереть кадры во время отдачи
extern ShownFrame* shown;
extern std::atomic<uint32_t> shownNext;
extern std::atomic<uint32_t> measureSession;  // новая при каждом входе на экран: номера кадров идут с нуля

void otaBegin();                           // освободить дисплей и нарисовать шкалу
void otaProgress(int percent);
void otaEnd(const char* error = nullptr);  // nullptr — успешно

// ---------------- картинки COCO: images.cpp ----------------

static const int IMAGE_NAME_SIZE = 32;
void imagesBegin();
int imageCount();                // мест в списке; у удалённой картинки имя пустое
const char* imageName(int i);
uint32_t imageBytes(int i);
int findImage(const char* name);  // -1 — нет
uint32_t imagesTotal();
uint32_t imagesFree();
bool imageSize(const uint8_t* jpg, size_t size, int& w, int& h);  // false — не JPEG или плата такой не читает
uint8_t* loadImage(int i, size_t& size);                          // nullptr — не вышло; память вернуть через free()
bool saveImage(const char* name, const uint8_t* data, size_t size);
bool removeImage(int i);

// Картинка, присланная для показа: лежит в PSRAM, во flash не пишется. Хранится только последняя.
void keepSent(const char* name, uint8_t* jpg, size_t size);  // память jpg забирает себе
uint8_t* loadSent(size_t& size);                             // копия, как у loadImage()
const char* sentName();
uint32_t sentId();  // какая по счёту с запуска, 0 — ещё не присылали

// ---------------- плата: board.cpp ----------------

extern const char FIRMWARE_VERSION[];  // «1.0.0»
extern const char FIRMWARE_BUILT[];    // «26.12.2026 10:12», время компьютера, на котором собирали
void boardBegin();
int cpuLoad(int core);      // проценты за последнюю секунду
float chipTemp();           // °C кристалла; NAN — датчик не ответил
const char* resetReason();  // из-за чего плата запустилась
uint32_t appSize();         // байт во flash

// ---------------- сеть и часы: net.cpp ----------------

void netBegin();
void netLoop();  // звать из основного цикла: приём прошивки идёт внутри
String netStatus();
String netDetails();
String clockDetails();
int64_t clockUs();
bool clockSynced();
