// TestCard: экран — источник картинки для камеры. ESP32-S3 + 3.5" ILI9488 (SPI) + XPT2046 + microSD.
// Измерительный экран (AprilTag с номером кадра и точка, оборот за секунду), неподвижные картинки
// для настройки камеры, яркость и проверка платы. Всё то же доступно по HTTP, см. net.cpp.
//
// Цикл экрана нигде не ждёт касания: каждый проход принимает команды из сети, поэтому с любого
// экрана можно уйти из браузера. Дисплей рисует только он (и задача Measure, пока она жива).
#include <Arduino.h>
#include <SD.h>
#include <SPI.h>

#include "app.h"
#include "camera_view.h"
#include "lgfx_setup.h"
#include "pins.h"
#include "tag36h11.h"

static LGFX lcd;
static SPIClass sdSPI(HSPI);  // на S3 это SPI3: дисплей и тач на SPI2
Preferences prefs;

static const int HDR_H = 40;
static const uint16_t HDR_BG = 0x2129;  // тёмно-синий
static const uint16_t BTN_GREY = 0x4208;
static const uint16_t BTN_BLUE = 0x0451;
static const uint16_t BTN_PURPLE = 0x7213;

static std::atomic<Screen> screen{Screen::Menu};
static std::atomic<int> picture{0};
static std::atomic<bool> jpegOk{true};
Screen screenNow() { return screen; }
int pictureNow() { return picture; }
bool pictureOk() { return jpegOk; }
const char* pictureName(int i) {
  if (i == SENT_PICTURE) return sentName();
  return i < PICTURE_COUNT ? PICTURES[i] : imageName(i - PICTURE_COUNT);
}

static void openScreen(Screen next, int pic = 0, bool label = false);

// ---------------- команды из сети ----------------

struct Command {
  enum Type : uint8_t { Show, TestSd, Restart } type;
  Screen screen;
  int picture;
  uint32_t id;
};
static QueueHandle_t commands;
static std::atomic<uint32_t> commandDone{0};  // номер последней выполненной

// Зовёт только задача сервера HTTP, поэтому счётчик без защиты.
static uint32_t sendCommand(Command c) {
  static uint32_t lastId = 0;
  c.id = lastId + 1;
  return xQueueSend(commands, &c, 0) == pdTRUE ? ++lastId : 0;
}

bool showScreen(Screen next, int pic) {
  const uint32_t id = sendCommand({Command::Show, next, pic, 0});
  if (!id) return false;
  for (const uint32_t t0 = millis(); int32_t(commandDone - id) < 0; delay(5))
    if (millis() - t0 > 2000) return false;
  return true;
}

void requestRestart() { sendCommand({Command::Restart, Screen::Menu, 0, 0}); }

// ---------------- подсветка ----------------

static std::atomic<int> blPercent{LCD_BRIGHTNESS};
static std::atomic<uint32_t> blChangedAt{0};  // 0 — уже записана

int backlight() { return blPercent; }

static void applyBacklight() { lcd.setBrightness((blPercent * 255 + 50) / 100); }

void setBacklight(int percent) {
  percent = constrain(percent, 1, 100);
  if (percent == blPercent) return;
  blPercent = percent;
  applyBacklight();  // отдельный вывод ШИМ: дисплею и тачу не мешает
  blChangedAt = millis() | 1;
}

// Запись во flash — когда ползунок отпустили, а не на каждый шаг.
static void saveBacklight(bool now = false) {
  const uint32_t at = blChangedAt;
  if (!at || (!now && millis() - at < 2000)) return;
  blChangedAt = 0;
  prefs.putUChar("bl", blPercent);
}

// ---------------- тачскрин ----------------

struct Touch {
  int x, y;
  bool down;     // палец на экране
  bool pressed;  // только что коснулся
};
static int touchEmpty = 3;  // пустых опросов подряд: меньше трёх — дребезг, палец ещё не убрали

static Touch readTouch() {
  Touch t = {};
  lgfx::touch_point_t tp;
  if (lcd.getTouch(&tp)) {
    t = {tp.x, tp.y, true, touchEmpty >= 3};
    touchEmpty = 0;
  } else if (touchEmpty < 3) {
    touchEmpty++;
  }
  return t;
}

// ---------------- кнопки и текст ----------------

struct Button {
  int16_t x, y, w, h;
  const char* label;
  uint16_t color;
  bool hit(const Touch& t) const { return t.x >= x && t.x < x + w && t.y >= y && t.y < y + h; }
};

static void drawButton(const Button& b) {
  lcd.fillRoundRect(b.x, b.y, b.w, b.h, 8, b.color);
  lcd.setFont(&fonts::FreeSansBold9pt7b);
  lcd.setTextDatum(textdatum_t::middle_center);
  lcd.setTextColor(TFT_WHITE);
  lcd.drawString(b.label, b.x + b.w / 2, b.y + b.h / 2);
}

// Кнопки в шапке справа: 0 — крайняя правая.
static Button headerBtn(int slot, const char* label, uint16_t color = BTN_GREY) {
  return {int16_t(lcd.width() - 104 * (slot + 1)), 4, 100, 32, label, color};
}

static void header(const char* title) {
  lcd.fillScreen(TFT_BLACK);
  lcd.fillRect(0, 0, lcd.width(), HDR_H, HDR_BG);
  lcd.setFont(&fonts::FreeSansBold12pt7b);
  lcd.setTextDatum(textdatum_t::middle_left);
  lcd.setTextColor(TFT_WHITE);
  lcd.drawString(title, 10, HDR_H / 2);
}

// Строка поверх прежней: остаток старого текста закрашивается.
static void textLine(int y, uint16_t color, const String& text, const lgfx::IFont* font = &fonts::FreeSans9pt7b) {
  lcd.setFont(font);
  lcd.setTextDatum(textdatum_t::top_left);
  lcd.setTextColor(color, TFT_BLACK);
  lcd.setTextPadding(lcd.width() - 20);
  lcd.drawString(text, 10, y);
  lcd.setTextPadding(0);
}

// ---------------- меню: четыре плитки и яркость ----------------

static struct MenuLayout {
  Button measure, pictures, coco, service, minus, plus;
  int16_t barX, barY, barW, barH;
} menu;
static int menuBrightness;  // что нарисовано на полосе

static void drawBrightness() {
  menuBrightness = backlight();
  const int fill = menu.barW * menuBrightness / 100;
  lcd.fillRect(menu.barX, menu.barY, fill, menu.barH, TFT_WHITE);
  lcd.fillRect(menu.barX + fill, menu.barY, menu.barW - fill, menu.barH, BTN_GREY);
  char text[24];
  snprintf(text, sizeof text, "Brightness %d%%", menuBrightness);
  textLine(menu.barY - 26, TFT_WHITE, text);
}

static void drawMenu() {
  const int16_t W = lcd.width(), H = lcd.height(), m = 10;
  const int16_t tw = (W - 5 * m) / 4, ty = HDR_H + m, th = H - ty - 100 - m, by = H - 64, bh = 54, bw = 60;
  menu.measure = {m, ty, tw, th, "Measure", BTN_BLUE};
  menu.pictures = {int16_t(2 * m + tw), ty, tw, th, "Pictures", 0x03A0};
  menu.coco = {int16_t(3 * m + 2 * tw), ty, tw, th, "COCO", BTN_PURPLE};
  menu.service = {int16_t(4 * m + 3 * tw), ty, tw, th, "Service", 0x630C};
  menu.minus = {m, by, bw, bh, "-", BTN_GREY};
  menu.plus = {int16_t(W - m - bw), by, bw, bh, "+", BTN_GREY};
  menu.barX = 2 * m + bw;
  menu.barY = by;
  menu.barW = W - 2 * menu.barX;
  menu.barH = bh;
  header("Test card");
  for (const Button* b : {&menu.measure, &menu.pictures, &menu.coco, &menu.service, &menu.minus, &menu.plus}) drawButton(*b);
  drawBrightness();
}

static void tickMenu(const Touch& t, bool opened) {
  static String shownStatus;
  static uint32_t statusAt = 0, stepAt = 0;
  static bool dragging = false;
  if (opened) {
    shownStatus = "";
    dragging = false;
  }
  if (opened || millis() - statusAt > 250) {  // адрес появится в шапке, когда Wi-Fi подключится
    statusAt = millis();
    const String status = netStatus();
    if (status != shownStatus) {
      shownStatus = status;
      lcd.fillRect(lcd.width() / 2, 0, lcd.width() / 2, HDR_H, HDR_BG);
      lcd.setFont(&fonts::FreeSans9pt7b);
      lcd.setTextDatum(textdatum_t::middle_right);
      lcd.setTextColor(TFT_LIGHTGREY);
      lcd.drawString(status, lcd.width() - 10, HDR_H / 2);
    }
  }
  if (t.pressed) {
    if (menu.measure.hit(t)) return openScreen(Screen::Measure);
    if (menu.pictures.hit(t)) return openScreen(Screen::Picture, 0, true);
    if (menu.coco.hit(t)) return openScreen(Screen::Coco);
    if (menu.service.hit(t)) return openScreen(Screen::Service);
    dragging = t.y >= menu.barY && t.x >= menu.barX && t.x < menu.barX + menu.barW;
  }
  if (t.down) {
    const int step = menu.plus.hit(t) - menu.minus.hit(t);
    if (dragging) {  // пальцем точнее не попасть, поэтому шаг 5 %
      setBacklight((t.x - menu.barX) * 20 / (menu.barW - 1) * 5);
    } else if (step && (t.pressed || int32_t(millis() - stepAt) > 0)) {  // удержание — повтор
      stepAt = millis() + (t.pressed ? 400 : 60);
      setBacklight(backlight() + step);
    }
  }
  if (menuBrightness != backlight()) drawBrightness();  // могли поменять и из браузера
}

// ---------------- картинки ----------------

// Часть экрана, которую видит камера стенда; по высоте видно всё.
static const int VIEW_X = 28, VIEW_W = 368;

// JPEG в середине видимой части, цвета — какими их увидит камера. На стенде экран стоит вертикально, его
// левый край сверху, поэтому и верх картинки — слева: в кадре камеры она стоит ровно. false — не прочитался.
static bool drawJpeg(const uint8_t* jpg, size_t size) {
  int w = 0, h = 0;
  LGFX_Sprite image;
  image.setPsram(true);
  image.setColorDepth(24);
  const bool ok = jpg && imageSize(jpg, size, w, h) && image.createSprite(w, h) && image.drawJpg(jpg, size);
  lcd.fillScreen(TFT_BLACK);
  if (!ok) return false;
  const int left = h <= VIEW_W ? VIEW_X + (VIEW_W - h) / 2 : (lcd.width() - h) / 2, top = (lcd.height() - w) / 2;
  static lgfx::bgr888_t line[480];
  lcd.startWrite();
  for (int y = 0; y < w; y++) {  // строка экрана — столбец картинки, начиная с правого
    image.readRectRGB(w - 1 - y, 0, 1, h, line);
    for (int x = 0; x < h; x++) {
      const uint32_t c = cameraColor(left + x, line[x].r, line[x].g, line[x].b);
      line[x] = lgfx::bgr888_t(uint8_t(c >> 16), uint8_t(c >> 8), uint8_t(c));
    }
    lcd.pushImage(left, top + y, h, 1, line);
  }
  lcd.endWrite();
  return true;
}

// Картинка COCO из памяти платы или присланная по сети.
static void drawImage(int i) {
  size_t size = 0;
  uint8_t* jpg = i == SENT_PICTURE ? loadSent(size) : loadImage(i - PICTURE_COUNT, size);
  jpegOk = drawJpeg(jpg, size);
  free(jpg);
  if (jpegOk) return;
  const bool sent = i == SENT_PICTURE;
  lcd.setFont(&fonts::FreeSans9pt7b);
  lcd.setTextDatum(textdatum_t::middle_center);
  lcd.setTextColor(TFT_WHITE);
  lcd.drawString(sent || imageCount() ? "Cannot read this picture" : "No pictures yet", lcd.width() / 2, lcd.height() / 2 - 12);
  if (!sent) lcd.drawString("On the computer: make coco", lcd.width() / 2, lcd.height() / 2 + 12);
}

static void drawPicture(int i, bool label) {
  if (i == SENT_PICTURE || i >= PICTURE_COUNT) drawImage(i);
  const int W = lcd.width(), H = lcd.height();
  switch (i) {
    case 0: lcd.fillScreen(TFT_RED); break;
    case 1: lcd.fillScreen(TFT_GREEN); break;
    case 2: lcd.fillScreen(TFT_BLUE); break;
    case 3: lcd.fillScreen(TFT_WHITE); break;
    case 4: lcd.fillScreen(TFT_BLACK); break;
    case 5: {
      static const uint16_t c[8] = {TFT_WHITE, TFT_YELLOW, TFT_CYAN, TFT_GREEN,
                                    TFT_MAGENTA, TFT_RED, TFT_BLUE, TFT_BLACK};
      for (int k = 0; k < 8; k++) lcd.fillRect(k * W / 8, 0, (k + 1) * W / 8 - k * W / 8, H, c[k]);
      break;
    }
    case 6: {  // плавность: полосы не должны распадаться на ступеньки; уровни — какими их видит камера
      const int bh = H / 4;
      lcd.startWrite();
      for (int x = 0; x < W; x++) {
        uint8_t v = x * 255 / (W - 1);
        lcd.drawFastVLine(x, 0, bh, cameraColor(x, v, 0, 0));
        lcd.drawFastVLine(x, bh, bh, cameraColor(x, 0, v, 0));
        lcd.drawFastVLine(x, 2 * bh, bh, cameraColor(x, 0, 0, v));
        lcd.drawFastVLine(x, 3 * bh, H - 3 * bh, cameraColor(x, v, v, v));
      }
      lcd.endWrite();
      break;
    }
    case 7: {  // геометрия: рамка по крайним пикселям, круг должен быть кругом
      lcd.fillScreen(TFT_BLACK);
      for (int x = 0; x < W; x += 20) lcd.drawFastVLine(x, 0, H, TFT_DARKGREY);
      for (int y = 0; y < H; y += 20) lcd.drawFastHLine(0, y, W, TFT_DARKGREY);
      lcd.drawRect(0, 0, W, H, TFT_WHITE);
      lcd.drawFastHLine(0, H / 2, W, TFT_YELLOW);
      lcd.drawFastVLine(W / 2, 0, H, TFT_YELLOW);
      lcd.drawCircle(W / 2, H / 2, min(W, H) / 2 - 10, TFT_GREEN);
      lcd.fillTriangle(1, 1, 40, 1, 1, 40, TFT_RED);  // угол (0,0)
      break;
    }
  }
  if (!label) return;  // по команде из сети — чистая картинка: надпись попала бы в кадр камеры
  const bool coco = i >= PICTURE_COUNT;
  String text = String("  < ") + (coco ? i - PICTURE_COUNT + 1 : i + 1) + "/" + (coco ? imageCount() : PICTURE_COUNT) + " " +
                pictureName(i) + " >  ";
  lcd.setFont(&fonts::Font2);
  lcd.setTextDatum(textdatum_t::bottom_right);
  lcd.setTextColor(TFT_WHITE, TFT_BLACK);
  lcd.drawString(text, W - 30, H - 30);
}

// Касание справа — следующая, слева — предыдущая, за крайними — меню. Присланная одна, листать нечего.
static void tickPicture(const Touch& t) {
  if (!t.pressed) return;
  if (picture == SENT_PICTURE) return openScreen(Screen::Menu);
  const int step = t.x < lcd.width() / 2 ? -1 : 1, first = picture < PICTURE_COUNT ? 0 : PICTURE_COUNT;
  const int end = first ? PICTURE_COUNT + imageCount() : PICTURE_COUNT;
  int next = picture + step;
  while (next >= first && next < end && !*pictureName(next)) next += step;  // удалённая
  if (next < first || next >= end) return openScreen(Screen::Menu);
  openScreen(Screen::Picture, next, true);
}

// ---------------- картинки COCO по кругу ----------------

static std::atomic<int> cocoSeconds{COCO_INTERVAL_S};
int cocoInterval() { return cocoSeconds; }

void setCocoInterval(int seconds) {
  if (seconds == cocoSeconds) return;
  cocoSeconds = seconds;
  prefs.putUShort("coco", seconds);
}

// Картинка после i, за последней — снова первая. Нет ни одной — 0: drawImage так и напишет.
static int nextImage(int i) {
  const int n = imageCount();
  for (int k = 1; k <= n; k++)
    if (*imageName((i + k) % n)) return (i + k) % n;
  return 0;
}

// Интервал — сколько картинка стоит на экране целиком, время рисования в него не входит.
static void tickCoco(const Touch& t, bool opened) {
  static uint32_t shownAt = 0;
  if (t.pressed) return openScreen(Screen::Menu);
  if (opened) shownAt = millis();
  if (millis() - shownAt < cocoInterval() * 1000u) return;
  const int next = PICTURE_COUNT + nextImage(picture - PICTURE_COUNT);
  drawPicture(next, false);
  picture = next;
  shownAt = millis();
}

// ---------------- карта microSD ----------------

static std::atomic<SdTest> sdState{SdTest::None};
static char sdReport[96] = "";
SdTest sdTestState() { return sdState; }
const char* sdTestReport() { return sdReport; }

bool startSdTest() {
  if (sdState == SdTest::Running) return true;
  const SdTest before = sdState.exchange(SdTest::Running);
  if (sendCommand({Command::TestSd, Screen::Service, 0, 0})) return true;
  sdState = before;
  return false;
}

// Запись и чтение 512 КБ с проверкой содержимого.
static bool testSdCard() {
  if (!SD.begin(PIN_SD_CS, sdSPI, SD_SPI_FREQ)) {
    strlcpy(sdReport, "no card, wrong wiring or not FAT32", sizeof sdReport);
    return false;
  }
  static uint8_t buf[4096];
  const size_t TOTAL = 512 * 1024;
  const char* path = "/tcard_test.bin";
  size_t written = 0, good = 0;
  auto pattern = [](size_t pos) { return uint8_t(pos * 7 + pos / sizeof buf * 13); };

  uint32_t t0 = millis();
  if (File f = SD.open(path, FILE_WRITE)) {
    for (size_t pos = 0; pos < TOTAL; pos += sizeof buf) {
      for (size_t i = 0; i < sizeof buf; i++) buf[i] = pattern(pos + i);
      written += f.write(buf, sizeof buf);
    }
    f.close();
  }
  const uint32_t writeMs = millis() - t0;
  t0 = millis();
  if (File f = SD.open(path, FILE_READ)) {
    for (size_t pos = 0; pos < TOTAL; pos += sizeof buf) {
      const size_t n = f.read(buf, sizeof buf);
      for (size_t i = 0; i < n; i++) good += buf[i] == pattern(pos + i);
    }
    f.close();
  }
  const uint32_t readMs = millis() - t0;
  SD.remove(path);

  auto speed = [](size_t bytes, uint32_t ms) { return (unsigned long)(bytes / 1024 * 1000 / (ms ? ms : 1)); };
  snprintf(sdReport, sizeof sdReport, "%llu MB, write %lu KB/s, read %lu KB/s, %s", SD.cardSize() >> 20,
           speed(written, writeMs), speed(TOTAL, readMs),
           written < TOTAL ? "WRITE FAILED" : good < TOTAL ? "DATA CORRUPTED" : "data OK");
  return written == TOTAL && good == TOTAL;
}

// ---------------- экран «Service»: сеть, часы, память, тач, карта ----------------

static const int SERVICE_Y = HDR_H + 14, SERVICE_ROW = 28;

static void drawSdState() {
  const int y = SERVICE_Y + 5 * SERVICE_ROW;
  switch (sdState) {
    case SdTest::None: textLine(y, TFT_DARKGREY, "SD card: not tested"); break;
    case SdTest::Running: textLine(y, TFT_YELLOW, "SD card: testing..."); break;
    case SdTest::Ok: textLine(y, TFT_GREEN, "SD card: OK"); break;
    case SdTest::Failed: textLine(y, TFT_RED, "SD card: FAILED"); break;
  }
  textLine(y + SERVICE_ROW, TFT_LIGHTGREY, sdState == SdTest::Running ? "" : sdReport, &fonts::Font2);
}

static void runSdTest() {
  sdState = SdTest::Running;
  openScreen(Screen::Service);
  drawSdState();
  sdSPI.begin(PIN_SD_SCK, PIN_SD_MISO, PIN_SD_MOSI, PIN_SD_CS);
  const bool ok = testSdCard();
  SD.end();
  sdSPI.end();
  sdState = ok ? SdTest::Ok : SdTest::Failed;
  Serial.printf("SD: %s\n", sdReport);
  drawSdState();
}

static void drawService() {
  header("Service");
  drawButton(headerBtn(0, "Back"));
  drawButton(headerBtn(1, "Calibrate"));
  drawButton(headerBtn(2, "SD test"));
  drawSdState();
}

static void tickService(const Touch& t, bool opened) {
  static uint32_t at = 0;
  if (t.pressed) {
    if (headerBtn(0, "").hit(t)) return openScreen(Screen::Menu);
    if (headerBtn(1, "").hit(t)) return openScreen(Screen::Calibrate);
    if (headerBtn(2, "").hit(t)) return runSdTest();
  }
  if (!opened && !t.pressed && millis() - at < 500) return;
  at = millis();
  int y = SERVICE_Y;
  auto row = [&](uint16_t color, const String& text) {
    textLine(y, color, text);
    y += SERVICE_ROW;
  };
  row(TFT_WHITE, "Wi-Fi: " + netDetails());
  row(clockSynced() ? TFT_WHITE : TFT_ORANGE, "Time: " + clockDetails());
  row(TFT_WHITE, String("Uptime ") + millis() / 60000 + " min, free memory " + ESP.getFreeHeap() / 1024 + " KB");
  row(shown ? TFT_WHITE : TFT_RED, shown ? "Frame log: ready" : "Frame log: NO PSRAM, check memory_type");
  lgfx::touch_point_t raw;
  if (t.down && lcd.getTouchRaw(&raw))
    row(TFT_CYAN, String("Touch: ") + t.x + ", " + t.y + "   raw " + raw.x + ", " + raw.y);
  else
    row(TFT_DARKGREY, "Touch: press anywhere");
}

// ---------------- калибровка тачскрина ----------------
// Своя, а не calibrateTouch() из LovyanGFX: та не отпускает программу, пока не коснутся всех углов.

static struct {
  int corner, samples, empty;
  int32_t sumX, sumY;
  uint16_t raw[8];     // углы в порядке LovyanGFX: (0,0), (0,H), (W,0), (W,H) без поворота
  uint32_t deadline;
} cal;

static void drawCorner(uint16_t color) {
  const int x = (lcd.width() - 1) * (cal.corner >> 1), y = (lcd.height() - 1) * (cal.corner & 1);
  const int dx = x ? -1 : 1, dy = y ? -1 : 1;
  lcd.drawWideLine(x, y, x + dx * 40, y + dy * 40, 2, color);
  lcd.drawWideLine(x, y, x + dx * 22, y, 3, color);
  lcd.drawWideLine(x, y, x, y + dy * 22, 3, color);
}

static void drawCalibrate() {
  lcd.fillScreen(TFT_BLACK);
  lcd.setFont(&fonts::FreeSans9pt7b);
  lcd.setTextDatum(textdatum_t::middle_center);
  lcd.setTextColor(TFT_WHITE);
  lcd.drawString("Touch the tip of each arrow", lcd.width() / 2, lcd.height() / 2 - 12);
  lcd.drawString("(a stylus works best)", lcd.width() / 2, lcd.height() / 2 + 12);
  lcd.setRotation(0);  // углы считаются без поворота; прежний вернёт openScreen
  cal = {};
  cal.deadline = millis() + 60000;
  drawCorner(TFT_MAGENTA);
}

static void tickCalibrate() {
  if (int32_t(millis() - cal.deadline) > 0) return openScreen(Screen::Menu);  // прежняя калибровка остаётся
  lgfx::touch_point_t tp;
  if (!lcd.getTouchRaw(&tp)) {
    cal.samples = cal.sumX = cal.sumY = 0;
    cal.empty++;
    return;
  }
  if (cal.empty < 10) {  // палец ещё не убрали с прошлого места
    cal.empty = 0;
    return;
  }
  if (cal.samples && (abs(tp.x - cal.sumX / cal.samples) > 40 || abs(tp.y - cal.sumY / cal.samples) > 40))
    cal.samples = cal.sumX = cal.sumY = 0;  // палец ещё едет
  cal.sumX += tp.x;
  cal.sumY += tp.y;
  if (++cal.samples < 16) return;

  cal.raw[cal.corner * 2] = cal.sumX / cal.samples;
  cal.raw[cal.corner * 2 + 1] = cal.sumY / cal.samples;
  cal.samples = cal.sumX = cal.sumY = cal.empty = 0;
  drawCorner(TFT_BLACK);
  if (++cal.corner < 4) return drawCorner(TFT_MAGENTA);

  auto distance = [](int a, int b) {
    return abs(cal.raw[a * 2] - cal.raw[b * 2]) + abs(cal.raw[a * 2 + 1] - cal.raw[b * 2 + 1]);
  };
  if (distance(0, 1) < 1000 || distance(0, 2) < 1000 || distance(3, 1) < 1000 || distance(3, 2) < 1000) {
    cal.corner = 0;  // касались не углов: с такой калибровкой в кнопки не попасть
    return drawCorner(TFT_MAGENTA);
  }
  lcd.setTouchCalibrate(cal.raw);
  prefs.putBytes("cal", cal.raw, sizeof cal.raw);
  prefs.putUChar("rot", LCD_ROTATION);
  Serial.println("touch calibrated");
  touchEmpty = 0;  // палец ещё на экране
  openScreen(Screen::Menu);
}

// ---------------- экран «Measure» ----------------
// Единственная картинка, по которой стенд меряет задержку. Рисует отдельная задача с приоритетом
// выше основного цикла: команды из сети не сбивают кадры. Пока она жива, дисплей и тачскрин
// трогает только она.

ShownFrame* shown = nullptr;
std::atomic<uint32_t> shownNext{0}, measureSession{0};
static std::atomic<bool> measureRunning{false}, measureStopReq{false}, measureTouched{false};

static void measureTask(void*) {
  const int W = lcd.width(), H = lcd.height(), S = min(W, H);
  const int m = S * 7 / 80;                      // клетка метки: 28 px при 320
  const int q = (S - TAG_BORDER * m) / 2;        // отступ чёрного квадрата: 48 px, рамка с запасом
  const int R = S * 23 / 100, r = S * 11 / 320;  // радиус круга и точки: 73 и 11 px
  const int cx = W > H ? W - R - r - 6 : W / 2, cy = W > H ? H / 2 : H - R - r - 6;

  lcd.fillRect(q, q, TAG_BORDER * m, TAG_BORDER * m, TFT_BLACK);
  bool white[TAG_BITS] = {};
  int dotX = -1, dotY = -1, shownSync = -1;

  TickType_t wake = xTaskGetTickCount();
  for (uint32_t n = 0; !measureStopReq; n++) {
    const uint32_t t0 = micros();
    const uint64_t code = TAG_CODES[n % TAG_COUNT];
    lcd.startWrite();
    for (int i = 0; i < TAG_BITS; i++) {  // только изменившиеся клетки: весь экран рисовался бы >100 мс
      const bool w = tagBitWhite(code, i);
      if (w == white[i]) continue;
      white[i] = w;
      lcd.fillRect(q + TAG_BIT_X[i] * m, q + TAG_BIT_Y[i] * m, m, m, w ? TFT_WHITE : TFT_BLACK);
    }
    lcd.waitDMA();
    // Метка уже на экране; угол точки — доля секунды этого же момента (0 — вверху, по часовой).
    const int64_t us = clockUs();
    const float a = float(us % 1000000) * (2 * PI / 1e6f);
    if (dotX >= 0) lcd.fillCircle(dotX, dotY, r, TFT_WHITE);
    dotX = cx + lroundf(R * sinf(a));
    dotY = cy - lroundf(R * cosf(a));
    lcd.fillCircle(dotX, dotY, r, TFT_BLACK);
    lcd.endWrite();
    lcd.waitDMA();

    const bool synced = clockSynced();
    shown[n % SHOWN_CAP] = {us, uint32_t(micros() - t0), synced};
    shownNext.store(n + 1, std::memory_order_release);

    if (shownSync != synced) {  // в центре круга: точка и метка сюда не заходят
      shownSync = synced;
      lcd.setFont(&fonts::Font2);
      lcd.setTextDatum(textdatum_t::middle_center);
      lcd.setTextColor(synced ? TFT_DARKGREY : TFT_RED, TFT_WHITE);
      lcd.drawString(synced ? "  NTP ok  " : "NO NTP", cx, cy);
    }
    lgfx::touch_point_t tp;
    if (lcd.getTouch(&tp)) measureTouched = true;

    const TickType_t period = pdMS_TO_TICKS(MEASURE_PERIOD_MS), now = xTaskGetTickCount();
    if (now - wake >= period) {  // не успели: не догоняем пачкой, а продолжаем от текущего момента
      wake = now;
      vTaskDelay(1);
    } else {
      vTaskDelayUntil(&wake, period);
    }
  }
  measureRunning = false;
  vTaskDelete(nullptr);
}

static void measureStop() {
  measureStopReq = true;
  while (measureRunning) delay(1);
}

static bool measureStart() {
  if (!shown) return false;
  lcd.fillScreen(TFT_WHITE);
  measureSession = esp_random();
  shownNext = 0;
  measureStopReq = measureTouched = false;
  measureRunning = true;
  if (xTaskCreatePinnedToCore(measureTask, "measure", 4096, nullptr, 5, nullptr, 1) == pdPASS) return true;
  measureRunning = false;
  return false;
}

// ---------------- переключение экранов ----------------

static bool screenOpened;  // первый проход цикла на новом экране

// label — подписать картинку: её листают пальцем.
static void openScreen(Screen next, int pic, bool label) {
  static bool labelled = false;
  // Картинку COCO и присланную рисуем заново и по повторной команде: файл мог стать другим.
  const bool fixed = pic >= 0 && pic < PICTURE_COUNT;
  if (next == screen && (next != Screen::Picture || (pic == picture && fixed && label == labelled))) return;
  measureStop();
  lcd.setRotation(LCD_ROTATION);
  if (next == Screen::Measure && !measureStart()) next = Screen::Menu;  // причина — на экране Service
  switch (next) {
    case Screen::Menu: drawMenu(); break;
    case Screen::Measure: break;
    case Screen::Picture: drawPicture(pic, label); break;
    case Screen::Coco: drawPicture(pic = PICTURE_COUNT + nextImage(-1), false); break;
    case Screen::Service: drawService(); break;
    case Screen::Calibrate: drawCalibrate(); break;
  }
  picture = pic;
  labelled = label;
  screen = next;
  screenOpened = true;
  Serial.printf("screen: %s\n", next == Screen::Picture ? pictureName(pic) : SCREEN_NAMES[int(next)]);
}

// ---------------- прошивка по воздуху ----------------
// Идёт целиком внутри netLoop(), то есть в основном цикле, поэтому рисовать здесь можно.

static void otaText(const char* line1, const char* line2, uint16_t color) {
  const int W = lcd.width(), H = lcd.height();
  lcd.fillRect(0, H / 2 - 60, W, 50, TFT_BLACK);
  lcd.setFont(&fonts::FreeSansBold12pt7b);
  lcd.setTextDatum(textdatum_t::middle_center);
  lcd.setTextColor(color);
  lcd.drawString(line1, W / 2, H / 2 - 45);
  lcd.setFont(&fonts::FreeSans9pt7b);
  lcd.drawString(line2, W / 2, H / 2 - 20);
}

void otaBegin() {
  measureStop();
  lcd.setRotation(LCD_ROTATION);
  lcd.fillScreen(TFT_BLACK);
  otaText("OTA update", "do not power off", TFT_WHITE);
  lcd.drawRect(39, lcd.height() / 2 + 9, lcd.width() - 78, 32, TFT_WHITE);
}

void otaProgress(int percent) {
  static int last = -1;
  if (percent == last) return;
  last = percent;
  lcd.fillRect(41, lcd.height() / 2 + 11, (lcd.width() - 82) * percent / 100, 28, TFT_GREEN);
}

void otaEnd(const char* error) {
  otaText(error ? "OTA error" : "Done", error ? error : "rebooting...", error ? TFT_RED : TFT_GREEN);
  if (!error) return;  // перезагрузит ArduinoOTA
  delay(3000);
  ESP.restart();  // экран, на котором шло обновление, уже затёрт
}

// ---------------- запуск ----------------

// Держат ли палец на экране: так запускают калибровку, когда в кнопки уже не попасть.
static bool heldAtStart() {
  int held = 0;
  for (const uint32_t t0 = millis(); millis() - t0 < 1200; delay(10)) {
    lgfx::touch_point_t tp;
    held = lcd.getTouchRaw(&tp) ? held + 1 : 0;
    if (held >= 20) return true;  // 0.2 с подряд: одиночная помеха не считается
  }
  return false;
}

void setup() {
  Serial.begin(115200);
  Serial.printf("\n[TestCard] %s, %s, start: %s\n", FIRMWARE_VERSION, FIRMWARE_BUILT, resetReason());
  boardBegin();
  prefs.begin("tcard", false);
  imagesBegin();
  commands = xQueueCreate(8, sizeof(Command));
  shown = (ShownFrame*)ps_malloc(SHOWN_CAP * sizeof(ShownFrame));

  lcd.init();
  lcd.setRotation(LCD_ROTATION);
  blPercent = constrain(prefs.getUChar("bl", LCD_BRIGHTNESS), 1, 100);
  applyBacklight();
  cocoSeconds = constrain(prefs.getUShort("coco", COCO_INTERVAL_S), 1, COCO_INTERVAL_MAX);
  netBegin();  // подключение идёт в фоне

  lcd.fillScreen(TFT_BLACK);
  lcd.setTextDatum(textdatum_t::middle_center);
  lcd.setTextColor(TFT_WHITE);
  lcd.setFont(&fonts::FreeSansBold18pt7b);
  lcd.drawString("TEST CARD", lcd.width() / 2, lcd.height() / 2 - 20);
  lcd.setFont(&fonts::FreeSans9pt7b);
  lcd.setTextColor(TFT_LIGHTGREY);
  lcd.drawString("Hold the screen now to recalibrate touch", lcd.width() / 2, lcd.height() / 2 + 25);
  const bool held = heldAtStart();

  uint16_t saved[8];
  const bool calibrated =
      prefs.getBytesLength("cal") == sizeof saved && prefs.getUChar("rot", 255) == LCD_ROTATION;
  if (calibrated) {
    prefs.getBytes("cal", saved, sizeof saved);
    lcd.setTouchCalibrate(saved);
  }
  drawMenu();  // screen уже Menu, openScreen не стал бы рисовать
  screenOpened = true;
  if (held || !calibrated) openScreen(Screen::Calibrate);
}

void loop() {
  netLoop();
  saveBacklight();

  Command c;
  if (xQueueReceive(commands, &c, 0) == pdTRUE) {
    switch (c.type) {
      case Command::Show: openScreen(c.screen, c.picture); break;
      case Command::TestSd: runSdTest(); break;
      case Command::Restart:
        saveBacklight(true);
        delay(300);  // ответ на запрос ещё уходит
        ESP.restart();
    }
    commandDone = c.id;
  }

  const bool opened = screenOpened;
  screenOpened = false;
  switch (screen) {
    case Screen::Menu: tickMenu(readTouch(), opened); break;
    case Screen::Picture: tickPicture(readTouch()); break;
    case Screen::Coco: tickCoco(readTouch(), opened); break;
    case Screen::Service: tickService(readTouch(), opened); break;
    case Screen::Calibrate: tickCalibrate(); break;
    case Screen::Measure:
      if (!measureTouched) break;
      touchEmpty = 0;  // палец ещё на экране: это не нажатие в меню
      openScreen(Screen::Menu);
  }
  delay(5);
}
