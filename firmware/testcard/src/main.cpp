// TestCard: a screen that is the picture source for the camera. ESP32-S3 + 3.5" ILI9488 (SPI) + XPT2046 + microSD.
// The measuring screen (an AprilTag with the frame number and the time it was shown), still pictures for
// setting up the camera, a figure that moves over a picture, a check of a camera on guard, brightness and a board test. All of it
// is also available over HTTP, see net.cpp.
//
// The screen loop never waits for a touch: every pass takes commands from the network, so any screen can be left
// from the browser. Only this loop draws on the display (and the Measure task, while it is alive).
#include <Arduino.h>
#include <SD.h>
#include <SPI.h>
#include <lgfx/utility/lgfx_pngle.h>

#include "app.h"
#include "camera_view.h"
#include "lgfx_setup.h"
#include "pins.h"
#include "scene.h"
#include "tag36h11.h"

static LGFX lcd;
static SPIClass sdSPI(HSPI);  // on the S3 this is SPI3: the display and touch are on SPI2
Preferences prefs;

// On the stand the screen is upright with its left edge at the top, and in height the camera sees only a part of it: this
// many pixels starting from this one. The menu and the text are drawn upright too and fit into that part.
static const int VIEW_TOP = 84, VIEW_H = 368, VIEW_MID = VIEW_TOP + VIEW_H / 2;
static const int UPRIGHT = LCD_ROTATION & 1 ? (LCD_ROTATION + 3) & 3 : LCD_ROTATION;

static const int HDR_H = 40;
static const uint16_t HDR_BG = 0x2129;  // dark blue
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

// ---------------- commands from the network ----------------

struct Command {
  enum Type : uint8_t { Show, TestSd, Restart, SetFigure, MoveFigure, GuardScene } type;
  Screen screen;
  int picture;
  uint32_t id;
  Figure* figure;
  Move move;
  bool repeat;
};
static QueueHandle_t commands;
static std::atomic<uint32_t> commandDone{0};  // number of the last one that was carried out

// Called only by the HTTP server task, so the counter has no protection.
static uint32_t sendCommand(Command c) {
  static uint32_t lastId = 0;
  c.id = lastId + 1;
  return xQueueSend(commands, &c, 0) == pdTRUE ? ++lastId : 0;
}

// id: 0 if the command was not accepted.
static bool waitDone(uint32_t id) {
  if (!id) return false;
  for (const uint32_t t0 = millis(); int32_t(commandDone - id) < 0; delay(5))
    if (millis() - t0 > 2000) return false;
  return true;
}

bool showScreen(Screen next, int pic) { return waitDone(sendCommand({Command::Show, next, pic, 0})); }

void requestRestart() { sendCommand({Command::Restart, Screen::Menu, 0, 0}); }

bool showGuardScene(int i, bool repeat) {
  Command c = {Command::GuardScene};
  c.picture = i;
  c.repeat = repeat;
  return waitDone(sendCommand(c));
}

// ---------------- backlight ----------------

static std::atomic<int> blPercent{LCD_BRIGHTNESS};
static std::atomic<uint32_t> blChangedAt{0};  // 0: already saved

int backlight() { return blPercent; }

static void applyBacklight() { lcd.setBrightness((blPercent * 255 + 50) / 100); }

void setBacklight(int percent) {
  percent = constrain(percent, 1, 100);
  if (percent == blPercent) return;
  blPercent = percent;
  applyBacklight();  // a separate PWM pin: does not disturb the display and touch
  blChangedAt = millis() | 1;
}

// Write to flash when the slider is released, not on every step.
static void saveBacklight(bool now = false) {
  const uint32_t at = blChangedAt;
  if (!at || (!now && millis() - at < 2000)) return;
  blChangedAt = 0;
  prefs.putUChar("bl", blPercent);
}

// ---------------- touch screen ----------------

struct Touch {
  int x, y;
  bool down;     // a finger is on the screen
  bool pressed;  // has just touched
};
static int touchEmpty = 3;  // empty polls in a row: fewer than three is bounce, the finger is still there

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

// ---------------- buttons and text ----------------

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

static void header(const char* title) {
  lcd.fillScreen(TFT_BLACK);
  lcd.fillRect(0, VIEW_TOP, lcd.width(), HDR_H, HDR_BG);
  lcd.setFont(&fonts::FreeSansBold12pt7b);
  lcd.setTextDatum(textdatum_t::middle_left);
  lcd.setTextColor(TFT_WHITE);
  lcd.drawString(title, 10, VIEW_TOP + HDR_H / 2);
}

// A line over the previous one: what is left of the old text is painted over.
static void textLine(int y, uint16_t color, const String& text, const lgfx::IFont* font = &fonts::FreeSans9pt7b) {
  lcd.setFont(font);
  lcd.setTextDatum(textdatum_t::top_left);
  lcd.setTextColor(color, TFT_BLACK);
  lcd.setTextPadding(lcd.width() - 20);
  lcd.drawString(text, 10, y);
  lcd.setTextPadding(0);
}

// ---------------- menu: five tiles and brightness ----------------

static struct MenuLayout {
  Button measure, pictures, coco, guard, service, minus, plus;
  int16_t barX, barY, barW, barH;
} menu;
static int menuBrightness;  // what is drawn on the bar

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
  const int16_t W = lcd.width(), m = 10, bw = 60, bh = 54, by = VIEW_TOP + VIEW_H - bh - 18;
  const int16_t tw = (W - 3 * m) / 2, th = 65, x2 = 2 * m + tw, y1 = VIEW_TOP + HDR_H + m, y2 = y1 + th + m, y3 = y2 + th + m;
  menu.measure = {m, y1, tw, th, "Measure", BTN_BLUE};
  menu.pictures = {x2, y1, tw, th, "Pictures", 0x03A0};
  menu.coco = {m, y2, tw, th, "COCO", BTN_PURPLE};
  menu.guard = {x2, y2, tw, th, "Guard", 0xA145};
  menu.service = {m, y3, int16_t(W - 2 * m), th, "Service", 0x630C};
  menu.minus = {m, by, bw, bh, "-", BTN_GREY};
  menu.plus = {int16_t(W - m - bw), by, bw, bh, "+", BTN_GREY};
  menu.barX = 2 * m + bw;
  menu.barY = by;
  menu.barW = W - 2 * menu.barX;
  menu.barH = bh;
  header("Test card");
  for (const Button* b : {&menu.measure, &menu.pictures, &menu.coco, &menu.guard, &menu.service, &menu.minus, &menu.plus})
    drawButton(*b);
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
  if (opened || millis() - statusAt > 250) {  // the address appears in the header when Wi-Fi connects
    statusAt = millis();
    const String status = netStatus();
    if (status != shownStatus) {
      shownStatus = status;
      lcd.fillRect(lcd.width() / 2, VIEW_TOP, lcd.width() / 2, HDR_H, HDR_BG);
      lcd.setFont(&fonts::FreeSans9pt7b);
      lcd.setTextDatum(textdatum_t::middle_right);
      lcd.setTextColor(TFT_LIGHTGREY);
      lcd.drawString(status, lcd.width() - 10, VIEW_TOP + HDR_H / 2);
    }
  }
  if (t.pressed) {
    if (menu.measure.hit(t)) return openScreen(Screen::Measure);
    if (menu.pictures.hit(t)) return openScreen(Screen::Picture, 0, true);
    if (menu.coco.hit(t)) return openScreen(Screen::Coco);
    if (menu.guard.hit(t)) return openScreen(Screen::Guard);
    if (menu.service.hit(t)) return openScreen(Screen::Service);
    dragging = t.y >= menu.barY && t.x >= menu.barX && t.x < menu.barX + menu.barW;
  }
  if (t.down) {
    const int step = menu.plus.hit(t) - menu.minus.hit(t);
    if (dragging) {  // a finger cannot aim any better, so the step is 5 %
      setBacklight((t.x - menu.barX) * 20 / (menu.barW - 1) * 5);
    } else if (step && (t.pressed || int32_t(millis() - stepAt) > 0)) {  // holding repeats
      stepAt = millis() + (t.pressed ? 400 : 60);
      setBacklight(backlight() + step);
    }
  }
  if (menuBrightness != backlight()) drawBrightness();  // it may have been changed from the browser too
}

// ---------------- pictures ----------------

static bool readJpeg(LGFX_Sprite& image, const uint8_t* jpg, size_t size, int& w, int& h) {
  image.setPsram(true);
  image.setColorDepth(24);
  return jpg && imageSize(jpg, size, w, h) && image.createSprite(w, h) && image.drawJpg(jpg, size);
}

// Where a picture of this height starts on the screen. One that is higher than the visible part is in the middle of the screen.
static int jpegLeft(int h) { return h <= VIEW_H ? VIEW_TOP + (VIEW_H - h) / 2 : (lcd.width() - h) / 2; }

// A JPEG in the middle of the visible part, in the colors that the camera will see. The top of the picture is on the left:
// so it is level in the camera's frame.
// false: could not be read.
static bool drawJpeg(const uint8_t* jpg, size_t size) {
  int w = 0, h = 0;
  LGFX_Sprite image;
  const bool ok = readJpeg(image, jpg, size, w, h);
  lcd.fillScreen(TFT_BLACK);
  if (!ok) return false;
  const int left = jpegLeft(h), top = (lcd.height() - w) / 2;
  static lgfx::bgr888_t line[480];
  lcd.startWrite();
  for (int y = 0; y < w; y++) {  // a row of the screen is a column of the picture, starting from the right one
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

// A COCO picture from the board's memory or one sent over the network.
static uint32_t sentDrawn = 0;  // number of the sent picture that was drawn last
static void drawImage(int i) {
  size_t size = 0;
  if (i == SENT_PICTURE) sentDrawn = sentId();
  uint8_t* jpg = i == SENT_PICTURE ? loadSent(size) : loadImage(i - PICTURE_COUNT, size);
  jpegOk = drawJpeg(jpg, size);
  free(jpg);
  if (jpegOk) return;
  const bool sent = i == SENT_PICTURE;
  lcd.setFont(&fonts::FreeSans9pt7b);
  lcd.setTextDatum(textdatum_t::middle_center);
  lcd.setTextColor(TFT_WHITE);
  lcd.setRotation(UPRIGHT);
  lcd.drawString(sent || imageCount() ? "Cannot read this picture" : "No pictures yet", lcd.width() / 2, VIEW_MID - 12);
  if (!sent) lcd.drawString("On the computer: make coco", lcd.width() / 2, VIEW_MID + 12);
  lcd.setRotation(LCD_ROTATION);
}

static void drawTag(int number, int x, int y, int cell) {
  lcd.fillRect(x, y, TAG_BORDER * cell, TAG_BORDER * cell, TFT_BLACK);
  for (int i = 0; i < TAG_BITS; i++)
    if (tagBitWhite(TAG_CODES[number], i)) lcd.fillRect(x + TAG_BIT_X[i] * cell, y + TAG_BIT_Y[i] * cell, cell, cell, TFT_WHITE);
}

// The calibration screen: tags 0…3 in the corners of the part that the camera sees, clockwise from the top left one on the
// upright screen. By them the stand finds a picture in the camera's frame, see stand/detection/screen.py: it knows these
// sizes too. The margin leaves room for the white border of a tag (one cell) and for a camera that has moved a little.
static const int CORNER_CELL = 8, CORNER_MARGIN = 16;
static void drawCornerTags() {
  const int side = TAG_BORDER * CORNER_CELL, left = CORNER_MARGIN, right = lcd.height() - CORNER_MARGIN - side;
  const int top = CORNER_MARGIN, bottom = VIEW_H - CORNER_MARGIN - side;
  const int along[] = {left, right, right, left}, down[] = {top, top, bottom, bottom};
  lcd.fillScreen(TFT_WHITE);
  for (int i = 0; i < 4; i++) drawTag(i, VIEW_TOP + down[i], lcd.height() - along[i] - side, CORNER_CELL);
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
    case 6: {  // smoothness: the bands must not break up into steps; the levels are what the camera sees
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
    case 7: {  // geometry: a border along the outermost pixels, the circle must be a circle
      lcd.fillScreen(TFT_BLACK);
      for (int x = 0; x < W; x += 20) lcd.drawFastVLine(x, 0, H, TFT_DARKGREY);
      for (int y = 0; y < H; y += 20) lcd.drawFastHLine(0, y, W, TFT_DARKGREY);
      lcd.drawRect(0, 0, W, H, TFT_WHITE);
      lcd.drawFastHLine(0, H / 2, W, TFT_YELLOW);
      lcd.drawFastVLine(W / 2, 0, H, TFT_YELLOW);
      lcd.drawCircle(W / 2, H / 2, min(W, H) / 2 - 10, TFT_GREEN);
      lcd.fillTriangle(1, 1, 40, 1, 1, 40, TFT_RED);  // corner (0,0)
      break;
    }
    case 8: drawCornerTags(); break;
  }
  if (!label) return;  // a command from the network gives a clean picture: a caption would get into the camera's frame
  const bool coco = i >= PICTURE_COUNT;
  String text = String("  < ") + (coco ? i - PICTURE_COUNT + 1 : i + 1) + "/" + (coco ? imageCount() : PICTURE_COUNT) + " " +
                pictureName(i) + " >  ";
  lcd.setFont(&fonts::Font2);
  lcd.setTextDatum(textdatum_t::bottom_center);
  lcd.setTextColor(TFT_WHITE, TFT_BLACK);
  lcd.setRotation(UPRIGHT);
  lcd.drawString(text, lcd.width() / 2, VIEW_TOP + VIEW_H - 10);
  lcd.setRotation(LCD_ROTATION);
}

static int touchStep(const Touch& t) {  // 1: on the right half of the upright screen, -1: on the left one
  return (LCD_ROTATION & 1 ? t.y >= lcd.height() / 2 : t.x < lcd.width() / 2) ? -1 : 1;
}

// A touch on the right is the next one, on the left the previous one, past the ends is the menu. A sent one is single, nothing to page through.
static void tickPicture(const Touch& t) {
  if (!t.pressed) return;
  if (picture == SENT_PICTURE) return openScreen(Screen::Menu);
  const int step = touchStep(t), first = picture < PICTURE_COUNT ? 0 : PICTURE_COUNT;
  const int end = first ? PICTURE_COUNT + imageCount() : PICTURE_COUNT;
  int next = picture + step;
  while (next >= first && next < end && !*pictureName(next)) next += step;  // deleted
  if (next < first || next >= end) return openScreen(Screen::Menu);
  openScreen(Screen::Picture, next, true);
}

// ---------------- COCO pictures in a loop ----------------

static std::atomic<int> cocoSeconds{COCO_INTERVAL_S};
int cocoInterval() { return cocoSeconds; }

void setCocoInterval(int seconds) {
  if (seconds == cocoSeconds) return;
  cocoSeconds = seconds;
  prefs.putUShort("coco", seconds);
}

// The picture after i, after the last one the first again. If there are none, 0: drawImage will say so.
static int nextImage(int i) {
  const int n = imageCount();
  for (int k = 1; k <= n; k++)
    if (*imageName((i + k) % n)) return (i + k) % n;
  return 0;
}

// The interval is how long the whole picture stays on the screen, the drawing time does not count.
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

// ---------------- the scene: a figure over a still background ----------------

static struct {
  Figure* figure;    // the one that moves now: sentFigure or the one of the Guard screen
  Figure* sentFigure;
  uint8_t* room;     // the background in its own colors, see scene.h
  uint32_t roomId;   // number of the sent picture that it was made from, 0: it is a room of the Guard screen
  bool placed;       // the figure has a place: it is at state.x, state.y
  Move move;
  int64_t start;     // esp_timer, the beginning of the move
  uint32_t drawnAt;  // millis, when the last frame was begun
} scene;

static SceneState sceneShared;
static portMUX_TYPE sceneMux = portMUX_INITIALIZER_UNLOCKED;  // written by the screen loop, read by the HTTP server task
SceneState sceneState() {
  portENTER_CRITICAL(&sceneMux);
  const SceneState s = sceneShared;
  portEXIT_CRITICAL(&sceneMux);
  return s;
}
static void setSceneState(const SceneState& s) {
  portENTER_CRITICAL(&sceneMux);
  sceneShared = s;
  portEXIT_CRITICAL(&sceneMux);
}

static void freeFigure(Figure* f) {
  if (!f) return;
  free(f->argb);
  delete f;
}

struct PngInput {
  const uint8_t *data, *end;
  Figure* figure;
};

Figure* readFigure(const uint8_t* png, size_t size) {
  Figure* f = new Figure{};
  PngInput in = {png, png + size, f};
  pngle_t* decoder = lgfx_pngle_new();
  auto read = [](void* user, uint8_t* buf, uint32_t len) -> uint32_t {  // buf: nullptr to skip
    PngInput* in = (PngInput*)user;
    len = min(len, uint32_t(in->end - in->data));
    if (buf) memcpy(buf, in->data, len);
    in->data += len;
    return len;
  };
  auto draw = [](void* user, uint32_t x, uint32_t y, uint_fast8_t step, size_t len, const uint8_t* argb) {
    const Figure& f = *((PngInput*)user)->figure;
    for (; len && x < uint32_t(f.w) && y < uint32_t(f.h); len--, x += step, argb += 4)
      memcpy(f.argb + 4 * ((f.w - 1 - x) * f.h + y), argb, 4);
  };
  bool ok = decoder && lgfx_pngle_prepare(decoder, read, &in) >= 0;
  if (ok) {
    const uint32_t w = lgfx_pngle_get_width(decoder), h = lgfx_pngle_get_height(decoder);
    ok = w > 0 && h > 0 && w <= uint32_t(SCENE_W) && h <= uint32_t(SCENE_H);
    if (ok) {
      f->w = w;
      f->h = h;
      f->argb = (uint8_t*)ps_calloc(w * h, 4);
      ok = f->argb && lgfx_pngle_decomp(decoder, draw) >= 0;
    }
  }
  if (decoder) lgfx_pngle_destroy(decoder);
  if (ok) return f;
  freeFigure(f);
  return nullptr;
}

bool setFigure(Figure* f) {
  Command c = {Command::SetFigure};
  c.figure = f;
  const uint32_t id = sendCommand(c);
  if (!id) freeFigure(f);
  return waitDone(id);
}

static std::atomic<bool> moveOk{false};
bool moveFigure(const Move& m) {
  Command c = {Command::MoveFigure};
  c.move = m;
  return waitDone(sendCommand(c)) && moveOk;
}

// The rows in which a was or b is. nullptr: no figure there.
static void drawScene(const Figure* a, int ax, int ay, const Figure* b, int bx, int by, bool everything = false) {
  alignas(4) static lgfx::bgr888_t lines[2][SCENE_H];  // one is on its way to the display while the other is being calculated
  lcd.startWrite();
  for (int row = 0, k = 0; row < SCENE_W; row++) {
    const Span s = everything ? Span{0, SCENE_H} : together(figureSpan(a, ax, ay, row), figureSpan(b, bx, by, row));
    if (s.empty()) continue;
    lgfx::bgr888_t* line = lines[k ^= 1];
    sceneRow(scene.room, b, bx, by, row, s, (uint8_t*)line);
    for (int i = 0; i < s.to - s.from; i++) {
      const uint32_t c = cameraColor(VIEW_TOP + s.from + i, line[i].r, line[i].g, line[i].b);
      line[i] = lgfx::bgr888_t(uint8_t(c >> 16), uint8_t(c >> 8), uint8_t(c));
    }
    lcd.waitDMA();
    lcd.pushImageDMA(VIEW_TOP + s.from, row, s.to - s.from, 1, line);
  }
  lcd.endWrite();
  lcd.waitDMA();
}

// The JPEG becomes the background; frees its memory. false: could not be read, the old background stays.
static bool setRoom(uint8_t* jpg, size_t size, uint32_t id) {
  if (!scene.room) scene.room = (uint8_t*)ps_malloc(3 * SCENE_W * SCENE_H);
  int w = 0, h = 0;
  LGFX_Sprite image;
  const bool ok = scene.room && readJpeg(image, jpg, size, w, h);
  free(jpg);
  if (!ok) return false;
  memset(scene.room, 0, 3 * SCENE_W * SCENE_H);
  const int left = jpegLeft(h) - VIEW_TOP, top = (SCENE_W - w) / 2, cut = max(0, -left);
  for (int y = 0; y < w; y++)  // as in drawJpeg
    image.readRectRGB(w - 1 - y, cut, 1, min(h - cut, SCENE_H - max(0, left)),
                      (lgfx::bgr888_t*)(scene.room + 3 * ((top + y) * SCENE_H + max(0, left))));
  scene.roomId = id;
  return true;
}

// The last picture that was sent becomes the background.
static bool loadRoom() {
  const uint32_t id = sentId();
  if (scene.room && scene.roomId == id) return true;
  size_t size = 0;
  uint8_t* jpg = loadSent(size);
  return setRoom(jpg, size, id);
}

// One frame of the move: the figure goes to the place where it must be by now.
static void stepScene() {
  scene.drawnAt = millis();  // from the beginning: the period includes the drawing
  SceneState s = sceneState();
  const uint32_t t0 = micros(), passed = (esp_timer_get_time() - scene.start) / 1000;
  const bool wasThere = scene.placed && figureInView(*scene.figure, s.x, s.y);
  const int x = onTheWay(scene.move.x0, scene.move.x, passed, scene.move.ms);
  const int y = onTheWay(scene.move.y0, scene.move.y, passed, scene.move.ms);
  drawScene(scene.placed ? scene.figure : nullptr, s.x, s.y, scene.figure, x, y);
  scene.placed = true;

  const int64_t us = clockUs();  // the figure is already on the screen
  s.x = x;
  s.y = y;
  if (!s.frames++) s.startedUs = us;
  s.drawUs = max(s.drawUs, uint32_t(micros() - t0));
  const bool there = figureInView(*scene.figure, x, y);
  if (there && !wasThere) {
    s.enteredUs = us;
    s.leftUs = 0;
  }
  if (!there && wasThere) s.leftUs = us;
  s.moving = passed < scene.move.ms;
  if (!s.moving) s.finishedUs = us;
  setSceneState(s);
}

static void takeFigure(Figure* f) {
  if (screen == Screen::Scene && scene.placed) {  // the old one leaves the screen
    const SceneState s = sceneState();
    drawScene(scene.figure, s.x, s.y, nullptr, 0, 0);
    setSceneState({});
    scene.placed = false;
  }
  freeFigure(scene.sentFigure);
  scene.sentFigure = f;
}

static void beginMove(const Move& m) {
  SceneState s = sceneState();
  s.move++;
  s.moving = true;
  s.startedUs = s.finishedUs = 0;
  s.frames = s.drawUs = 0;
  setSceneState(s);
  scene.move = m;
  scene.start = esp_timer_get_time();
  stepScene();
}

static bool startMove(Move m) {
  if (!scene.sentFigure || (!m.placed && (screen != Screen::Scene || !scene.placed)) || !loadRoom()) return false;
  openScreen(Screen::Scene, SENT_PICTURE);
  scene.figure = scene.sentFigure;
  if (!m.placed) {
    const SceneState s = sceneState();
    m.x0 = s.x;
    m.y0 = s.y;
  }
  beginMove(m);
  return true;
}

// The way depends on the time and not on the number of frames: a slow redraw does not make the figure slower.
static void tickScene(const Touch& t) {
  if (t.pressed) return openScreen(Screen::Menu);
  if (sceneState().moving && millis() - scene.drawnAt >= SCENE_PERIOD_MS) stepScene();
}

// ---------------- the Guard screen: somebody comes into an empty room ----------------
// To check a camera that is on guard without a computer: it must raise the alarm at every visit and keep silent in between.
// A circle: every scene of the pack and then darkness, where the camera has only the signal of the motion sensor. Or one of them
// again and again. A touch turns the scenes over like the pictures.

static const uint32_t GUARD_WAY_MS = 6000, GUARD_AFTER_MS = 3000;  // from edge to edge; then the empty room, no longer than the pause
static const int GUARD_FLOOR = SCENE_H - 10;                       // they walk along this line

static std::atomic<int> guardSeconds{GUARD_INTERVAL_S};
int guardInterval() { return guardSeconds; }

void setGuardInterval(int seconds) {
  if (seconds == guardSeconds) return;
  guardSeconds = seconds;
  prefs.putUShort("guard", seconds);
}

static struct {
  uint32_t pack;
  int scenes;
  Figure* figure;
  int first;                    // the scene to open the screen with
  std::atomic<int> scene;
  std::atomic<bool> repeat;
  std::atomic<bool> came;       // they have already come in, the time is counted from that moment
  std::atomic<uint32_t> since;  // millis
} guard;

GuardState guardState() {
  const uint32_t passed = millis() - guard.since, wait = guardInterval() * 1000u;
  const bool came = guard.came;
  return {guard.scene, came && passed < GUARD_WAY_MS, came || passed >= wait ? 0 : wait - passed, guard.pack,
          guard.repeat};
}

// Above the part that the camera sees, so it gets the clean scene. Changes only together with the scene.
static void guardText() {
  char who[PACK_NAME];
  const bool dark = !guardName(guard.scene, who, sizeof who);
  if (dark) strlcpy(who, "somebody", sizeof who);
  lcd.setRotation(UPRIGHT);
  textLine(14, TFT_LIGHTGREY, guard.came ? "Alarm expected now" : dark ? "Dark and quiet: no alarm" : "Nobody here: no alarm");
  textLine(38, TFT_LIGHTGREY, String(guard.came ? "Now: " : "Next: ") + who + (dark ? ", only the sensor" : ""));
  lcd.setTextDatum(textdatum_t::top_center);  // below what the camera sees
  lcd.setTextColor(TFT_DARKGREY, TFT_BLACK);
  lcd.setTextPadding(200);
  lcd.drawString(String("<   ") + (guard.scene + 1) + " / " + (guard.scenes + 1) + "   >", lcd.width() / 2, VIEW_TOP + VIEW_H + 6);
  lcd.setTextPadding(0);
  lcd.setRotation(LCD_ROTATION);
}

static void waitForGuest() {
  scene.placed = false;
  setSceneState({});
  guard.came = false;
  guard.since = millis();
  guardText();
}

// The next room, still empty. There is no black screen in between: for the camera everything changes once, as with the light.
static void openGuardScene(int i) {
  freeFigure(guard.figure);
  guard.figure = nullptr;
  size_t roomSize = 0, figureSize = 0;
  uint8_t *room = guardFile(i, false, roomSize), *png = guardFile(i, true, figureSize);
  if (png) guard.figure = readFigure(png, figureSize);
  free(png);
  if (setRoom(room, roomSize, 0)) drawScene(nullptr, 0, 0, nullptr, 0, 0, true);
  else lcd.fillRect(VIEW_TOP, 0, VIEW_H, lcd.height(), TFT_BLACK);
  guard.scene = i;
  waitForGuest();
}

static void startGuard() {
  lcd.fillScreen(TFT_BLACK);
  guard.pack = guardPack();
  guard.scenes = guardScenes();
  guard.repeat = false;
  const int first = guard.first <= guard.scenes ? guard.first : 0;
  guard.first = 0;
  if (guard.scenes) return openGuardScene(first);
  lcd.setRotation(UPRIGHT);
  lcd.setFont(&fonts::FreeSans9pt7b);
  lcd.setTextDatum(textdatum_t::middle_center);
  lcd.setTextColor(TFT_WHITE);
  lcd.drawString("No scenes yet", lcd.width() / 2, VIEW_MID - 12);
  lcd.drawString("On the computer: make guard", lcd.width() / 2, VIEW_MID + 12);
  lcd.setRotation(LCD_ROTATION);
}

static void switchGuardScene(int i) {
  signalFor(0);  // the visit is cut short
  openGuardScene(i);
}

// A command from the network, see showGuardScene().
static void setGuardScene(int i, bool repeat) {
  if (screen != Screen::Guard) {
    guard.first = max(i, 0);
    openScreen(Screen::Guard);
  } else if (i >= 0 && i <= guard.scenes && guard.scenes) {
    switchGuardScene(i);
  }
  guard.repeat = repeat;
}

static void tickGuard(const Touch& t) {
  if (t.pressed) {
    const int next = guard.scene + touchStep(t);
    if (!guard.scenes || next < 0 || next > guard.scenes) return openScreen(Screen::Menu);
    return switchGuardScene(next);
  }
  if (guard.pack != guardPack()) return startGuard();  // other scenes have just been uploaded
  if (!guard.scenes) return;
  if (sceneState().moving) {
    if (millis() - scene.drawnAt >= SCENE_PERIOD_MS) stepScene();
    return;
  }
  const uint32_t passed = millis() - guard.since;
  if (guard.came) {
    if (passed < GUARD_WAY_MS + min(GUARD_AFTER_MS, guardInterval() * uint32_t(1000))) return;
    if (guard.repeat) waitForGuest();  // the room is on the screen already, and it is empty
    else openGuardScene((guard.scene + 1) % (guard.scenes + 1));
    return;
  }
  if (passed < guardInterval() * 1000u) return;
  guard.came = true;
  guard.since = millis();
  signalFor(GUARD_WAY_MS);  // a real sensor would feel them too
  guardText();
  if (!guard.figure) return;  // darkness
  scene.figure = guard.figure;
  const int y = GUARD_FLOOR - guard.figure->h;
  beginMove({true, -guard.figure->w, y, SCENE_W, y, GUARD_WAY_MS});
}

// ---------------- microSD card microSD ----------------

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

// Writing and reading 512 KB with a check of the contents.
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

// ---------------- the Service screen: network, clock, memory, touch, card ----------------

static const int SERVICE_Y = VIEW_TOP + HDR_H + 12, SERVICE_ROW = 27;
static const Button SERVICE_BACK = {216, VIEW_TOP + 4, 100, 32, "Back", BTN_GREY},
                    SERVICE_CALIBRATE = {10, VIEW_TOP + VIEW_H - 54, 145, 44, "Calibrate", BTN_GREY},
                    SERVICE_SD = {165, VIEW_TOP + VIEW_H - 54, 145, 44, "SD test", BTN_GREY};

static void drawSdState() {
  const int y = SERVICE_Y + 7 * SERVICE_ROW;
  switch (sdState) {
    case SdTest::None: textLine(y, TFT_DARKGREY, "SD card: not tested"); break;
    case SdTest::Running: textLine(y, TFT_YELLOW, "SD card: testing..."); break;
    case SdTest::Ok: textLine(y, TFT_GREEN, "SD card: OK"); break;
    case SdTest::Failed: textLine(y, TFT_RED, "SD card: FAILED"); break;
  }
  // The report with speeds is wider than the screen: the second half goes to the next line.
  const String report = sdState == SdTest::Running ? "" : sdReport;
  const int cut = report.indexOf(", read");
  textLine(y + SERVICE_ROW - 4, TFT_LIGHTGREY, cut < 0 ? report : report.substring(0, cut), &fonts::Font2);
  textLine(y + SERVICE_ROW + 13, TFT_LIGHTGREY, cut < 0 ? String() : report.substring(cut + 2), &fonts::Font2);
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
  for (const Button* b : {&SERVICE_BACK, &SERVICE_CALIBRATE, &SERVICE_SD}) drawButton(*b);
  drawSdState();
}

static void tickService(const Touch& t, bool opened) {
  static uint32_t at = 0;
  if (t.pressed) {
    if (SERVICE_BACK.hit(t)) return openScreen(Screen::Menu);
    if (SERVICE_CALIBRATE.hit(t)) return openScreen(Screen::Calibrate);
    if (SERVICE_SD.hit(t)) return runSdTest();
  }
  if (!opened && !t.pressed && millis() - at < 500) return;
  at = millis();
  int y = SERVICE_Y;
  auto row = [&](uint16_t color, const String& text) {
    textLine(y, color, text);
    y += SERVICE_ROW;
  };
  row(TFT_WHITE, "Wi-Fi: " + netDetails());
  row(TFT_WHITE, "Address: " + netStatus());
  const long age = clockAge();
  row(age < 0 ? TFT_ORANGE : TFT_WHITE, "Time: " + (age < 0 ? String("waiting for the network") : clockDetails()));
  row(TFT_WHITE, age < 0 ? String() : String("Clock checked ") + age + " s ago");
  row(TFT_WHITE, String("Uptime ") + millis() / 60000 + " min, free memory " + ESP.getFreeHeap() / 1024 + " KB");
  row(shown ? TFT_WHITE : TFT_RED, shown ? "Frame log: ready" : "Frame log: NO PSRAM");
  lgfx::touch_point_t raw;
  if (t.down && lcd.getTouchRaw(&raw))
    row(TFT_CYAN, String("Touch: ") + t.x + ", " + t.y + "   raw " + raw.x + ", " + raw.y);
  else
    row(TFT_DARKGREY, "Touch: press anywhere");
}

// ---------------- touch screen calibration ----------------
// Our own instead of calibrateTouch() from LovyanGFX: that one holds up the program until all the corners are touched.

static struct {
  int corner, samples, empty;
  int32_t sumX, sumY;
  uint16_t raw[8];     // corners in the LovyanGFX order: (0,0), (0,H), (W,0), (W,H) without rotation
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
  lcd.drawString("Touch the tip of each arrow", lcd.width() / 2, VIEW_MID - 12);
  lcd.drawString("(a stylus works best)", lcd.width() / 2, VIEW_MID + 12);
  lcd.setRotation(0);  // the corners are counted without rotation; openScreen brings the old one back
  cal = {};
  cal.deadline = millis() + 60000;
  drawCorner(TFT_MAGENTA);
}

static void tickCalibrate() {
  if (int32_t(millis() - cal.deadline) > 0) return openScreen(Screen::Menu);  // the previous calibration stays
  lgfx::touch_point_t tp;
  if (!lcd.getTouchRaw(&tp)) {
    cal.samples = cal.sumX = cal.sumY = 0;
    cal.empty++;
    return;
  }
  if (cal.empty < 10) {  // the finger has not left the previous place yet
    cal.empty = 0;
    return;
  }
  if (cal.samples && (abs(tp.x - cal.sumX / cal.samples) > 40 || abs(tp.y - cal.sumY / cal.samples) > 40))
    cal.samples = cal.sumX = cal.sumY = 0;  // the finger is still moving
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
    cal.corner = 0;  // it was not the corners that were touched: with such a calibration the buttons cannot be hit
    return drawCorner(TFT_MAGENTA);
  }
  lcd.setTouchCalibrate(cal.raw);
  prefs.putBytes("cal", cal.raw, sizeof cal.raw);
  Serial.println("touch calibrated");
  touchEmpty = 0;  // the finger is still on the screen
  openScreen(Screen::Menu);
}

// ---------------- the Measure screen ----------------
// The only picture by which the stand measures the latency. It is drawn by a separate task with a priority above
// the main loop: commands from the network do not disturb the frames. While it is alive, only this task touches
// the display and the touch screen.

ShownFrame* shown = nullptr;
std::atomic<uint32_t> shownNext{0}, measureSession{0};
static std::atomic<bool> measureRunning{false}, measureStopReq{false}, measureTouched{false};

// Text in the middle of a white w × h box. along and down are where the box starts on the upright screen: from the left edge
// and from the top.
static void drawBox(const char* text, const lgfx::IFont* font, uint16_t color, int along, int down, int w, int h) {
  const bool upright = lcd.width() > lcd.height();
  LGFX_Sprite box;
  box.setColorDepth(16);
  if (!box.createSprite(upright ? h : w, upright ? w : h)) return;
  box.setRotation(upright ? 3 : 0);
  box.fillScreen(TFT_WHITE);
  box.setFont(font);
  box.setTextColor(color);
  box.setTextDatum(textdatum_t::baseline_center);
  box.drawString(text, w / 2, h - 2);
  if (upright) box.pushSprite(&lcd, down, lcd.height() - along - w);
  else box.pushSprite(&lcd, along, down);
  lcd.waitDMA();  // the display reads the memory of the box, and it is freed right here
}

// "12:34:56.789" and "28.12.2026" by the clock of the board; dashes until the clock is set.
static void measureClock(int64_t us, bool synced, char* time, size_t timeSize, char* date, size_t dateSize) {
  if (!synced) {
    strlcpy(time, "--:--:--.---", timeSize);
    strlcpy(date, "--.--.----", dateSize);
    return;
  }
  const time_t seconds = us / 1000000;
  struct tm t;
  localtime_r(&seconds, &t);
  snprintf(time, timeSize, "%02d:%02d:%02d.%03d", t.tm_hour, t.tm_min, t.tm_sec, int(us / 1000 % 1000));
  strftime(date, dateSize, "%d.%m.%Y", &t);
}

static void measureTask(void*) {
  const int S = min(lcd.width(), lcd.height());
  const int m = S * 7 / 80;                // cell of the tag: 28 px at 320
  const int q = (S - TAG_BORDER * m) / 2;  // margin of the black square: 48 px, room to spare for the border
  // The time is 276 × 37 px, in the middle between the tag and the end of what the camera sees. The white margin of the tag
  // goes up to pixel VIEW_TOP + 272.
  static const int DIGIT_W = 26, SIGN_W = 14, TIME_H = 37, TIME_DOWN = VIEW_TOP + 288;
  // The date is below the time, half its size and gray: it is only for people who look at a recording later.
  static const int DATE_W = 140, DATE_H = 20, DATE_DOWN = TIME_DOWN + TIME_H + 5;
  const bool upright = lcd.width() > lcd.height();
  const int tagX = upright ? VIEW_TOP + 20 : q, tagY = upright ? q : VIEW_TOP + 20;

  lcd.fillRect(tagX, tagY, TAG_BORDER * m, TAG_BORDER * m, TFT_BLACK);
  bool white[TAG_BITS] = {};
  char shownTime[24] = "", shownDate[16] = "";

  TickType_t wake = xTaskGetTickCount();
  for (uint32_t n = 0; !measureStopReq; n++) {
    const uint32_t t0 = micros();
    const uint64_t code = TAG_CODES[n % TAG_COUNT];
    lcd.startWrite();
    for (int i = 0; i < TAG_BITS; i++) {  // only the cells that changed: the whole screen would take >100 ms to draw
      const bool w = tagBitWhite(code, i);
      if (w == white[i]) continue;
      white[i] = w;
      lcd.fillRect(tagX + TAG_BIT_X[i] * m, tagY + TAG_BIT_Y[i] * m, m, m, w ? TFT_WHITE : TFT_BLACK);
    }
    lcd.waitDMA();
    // The tag is already on the screen; the digits show this same moment, and the log keeps it too.
    const int64_t us = clockUs();
    const bool synced = clockSynced();
    char time[sizeof shownTime], date[sizeof shownDate];
    measureClock(us, synced, time, sizeof time, date, sizeof date);
    for (int i = 0, along = (S - 9 * DIGIT_W - 3 * SIGN_W) / 2; time[i]; i++) {  // only the digits that changed
      const int w = time[i] == ':' || time[i] == '.' ? SIGN_W : DIGIT_W;
      const char digit[] = {time[i], 0};
      if (time[i] != shownTime[i]) drawBox(digit, &fonts::FreeSansBold24pt7b, TFT_BLACK, along, TIME_DOWN, w, TIME_H);
      along += w;
    }
    memcpy(shownTime, time, sizeof shownTime);
    if (strcmp(date, shownDate)) {  // when the screen opens, when the clock is set and at midnight
      drawBox(date, &fonts::FreeSans12pt7b, TFT_DARKGREY, (S - DATE_W) / 2, DATE_DOWN, DATE_W, DATE_H);
      strlcpy(shownDate, date, sizeof shownDate);
    }
    lcd.endWrite();
    lcd.waitDMA();

    shown[n % SHOWN_CAP] = {us, uint32_t(micros() - t0), synced};
    shownNext.store(n + 1, std::memory_order_release);

    lgfx::touch_point_t tp;
    if (lcd.getTouch(&tp)) measureTouched = true;

    const TickType_t period = pdMS_TO_TICKS(MEASURE_PERIOD_MS), now = xTaskGetTickCount();
    if (now - wake >= period) {  // too late: do not catch up in a burst, go on from the current moment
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
  if (xTaskCreatePinnedToCore(measureTask, "measure", 8192, nullptr, 5, nullptr, 1) == pdPASS) return true;
  measureRunning = false;
  return false;
}

// ---------------- switching screens ----------------

static bool screenOpened;  // the first pass of the loop on a new screen

// label: put a caption on the picture, it is being paged by a finger.
static void openScreen(Screen next, int pic, bool label) {
  static bool labelled = false;
  // A COCO picture and a sent one are drawn anew even when the command repeats: the file may be another one now.
  const bool fixed = pic >= 0 && pic < PICTURE_COUNT;
  if (next == screen && (next != Screen::Picture || (pic == picture && fixed && label == labelled))) return;
  measureStop();
  if (screen == Screen::Guard) signalFor(0);  // the visit is cut short
  scene.placed = false;
  setSceneState({});
  lcd.setRotation(LCD_ROTATION);
  if (next == Screen::Measure && !measureStart()) next = Screen::Menu;  // the reason is on the Service screen
  if (next == Screen::Menu || next == Screen::Service || next == Screen::Calibrate) lcd.setRotation(UPRIGHT);
  switch (next) {
    case Screen::Menu: drawMenu(); break;
    case Screen::Measure: break;
    case Screen::Picture: drawPicture(pic, label); break;
    case Screen::Coco: drawPicture(pic = PICTURE_COUNT + nextImage(-1), false); break;
    case Screen::Service: drawService(); break;
    case Screen::Calibrate: drawCalibrate(); break;
    case Screen::Scene:  // the background is already on the screen if it has just been sent: no flash before the move
      if (screen == Screen::Picture && picture == SENT_PICTURE && sentDrawn == scene.roomId) break;
      lcd.fillScreen(TFT_BLACK);
      drawScene(nullptr, 0, 0, nullptr, 0, 0, true);
      break;
    case Screen::Guard: startGuard(); break;
  }
  picture = pic;
  labelled = label;
  screen = next;
  screenOpened = true;
  Serial.printf("screen: %s\n", next == Screen::Picture ? pictureName(pic) : SCREEN_NAMES[int(next)]);
}

// ---------------- firmware over the air ----------------
// It all runs inside netLoop(), that is in the main loop, so drawing is allowed here.

static void otaText(const char* line1, const char* line2, uint16_t color) {
  const int W = lcd.width();
  lcd.fillRect(0, VIEW_MID - 60, W, 50, TFT_BLACK);
  lcd.setFont(&fonts::FreeSansBold12pt7b);
  lcd.setTextDatum(textdatum_t::middle_center);
  lcd.setTextColor(color);
  lcd.drawString(line1, W / 2, VIEW_MID - 45);
  lcd.setFont(&fonts::FreeSans9pt7b);
  lcd.drawString(line2, W / 2, VIEW_MID - 20);
}

void otaBegin() {
  measureStop();
  lcd.setRotation(UPRIGHT);
  lcd.fillScreen(TFT_BLACK);
  otaText("OTA update", "do not power off", TFT_WHITE);
  lcd.drawRect(39, VIEW_MID + 9, lcd.width() - 78, 32, TFT_WHITE);
}

void otaProgress(int percent) {
  static int last = -1;
  if (percent == last) return;
  last = percent;
  lcd.fillRect(41, VIEW_MID + 11, (lcd.width() - 82) * percent / 100, 28, TFT_GREEN);
}

void otaEnd(const char* error) {
  otaText(error ? "OTA error" : "Done", error ? error : "rebooting...", error ? TFT_RED : TFT_GREEN);
  if (!error) return;  // ArduinoOTA will restart the board
  delay(3000);
  ESP.restart();  // the screen that was open when the update started is already painted over
}

// ---------------- startup ----------------

// Whether a finger is held on the screen: this starts the calibration when the buttons can no longer be hit.
static bool heldAtStart() {
  int held = 0;
  for (const uint32_t t0 = millis(); millis() - t0 < 1200; delay(10)) {
    lgfx::touch_point_t tp;
    held = lcd.getTouchRaw(&tp) ? held + 1 : 0;
    if (held >= 20) return true;  // 0.2 s in a row: a single glitch does not count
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
  lcd.setRotation(UPRIGHT);
  blPercent = constrain(prefs.getUChar("bl", LCD_BRIGHTNESS), 1, 100);
  applyBacklight();
  cocoSeconds = constrain(prefs.getUShort("coco", COCO_INTERVAL_S), 1, COCO_INTERVAL_MAX);
  guardSeconds = constrain(prefs.getUShort("guard", GUARD_INTERVAL_S), GUARD_INTERVAL_MIN, GUARD_INTERVAL_MAX);
  netBegin();  // the connection goes on in the background

  lcd.fillScreen(TFT_BLACK);
  lcd.setTextDatum(textdatum_t::middle_center);
  lcd.setTextColor(TFT_WHITE);
  lcd.setFont(&fonts::FreeSansBold18pt7b);
  lcd.drawString("TEST CARD", lcd.width() / 2, VIEW_MID - 30);
  lcd.setFont(&fonts::FreeSans9pt7b);
  lcd.setTextColor(TFT_LIGHTGREY);
  lcd.drawString("Hold the screen now", lcd.width() / 2, VIEW_MID + 15);
  lcd.drawString("to recalibrate touch", lcd.width() / 2, VIEW_MID + 39);
  const bool held = heldAtStart();

  uint16_t saved[8];
  const bool calibrated = prefs.getBytesLength("cal") == sizeof saved;  // good for any LCD_ROTATION
  if (calibrated) {
    prefs.getBytes("cal", saved, sizeof saved);
    lcd.setTouchCalibrate(saved);
  }
  drawMenu();  // screen is already Menu, openScreen would not draw it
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
      case Command::SetFigure: takeFigure(c.figure); break;
      case Command::MoveFigure: moveOk = startMove(c.move); break;
      case Command::GuardScene: setGuardScene(c.picture, c.repeat); break;
      case Command::Restart:
        saveBacklight(true);
        delay(300);  // the answer to the request is still on its way out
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
    case Screen::Scene: tickScene(readTouch()); break;
    case Screen::Guard: tickGuard(readTouch()); break;
    case Screen::Measure:
      if (!measureTouched) break;
      touchEmpty = 0;  // the finger is still on the screen: this is not a press in the menu
      openScreen(Screen::Menu);
  }
  delay(5);
}
