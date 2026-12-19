// test_card: проверка связки ESP32-S3 + 3.5" ILI9488 (SPI) + XPT2046 + microSD.
// Меню из шести плиток: цвета, рисование, SD-карта, сведения, скорость, калибровка.
// Если есть src/secrets.h — Wi-Fi, прошивка по воздуху (ArduinoOTA, tcard.local)
// и веб-страница http://tcard.local/ с часами и кнопками.
#include <Arduino.h>
#include <ArduinoOTA.h>
#include <SD.h>
#include <SPI.h>
#include <Preferences.h>
#include <WebServer.h>
#include <WiFi.h>
#include <stdarg.h>
#include <time.h>

#include "lgfx_setup.h"
#include "pins.h"

#if __has_include("secrets.h")
#include "secrets.h"
#endif
#ifdef WIFI_SSID
#define HAVE_WIFI 1
#else
#define HAVE_WIFI 0
#endif

static LGFX lcd;
static SPIClass sdSPI(HSPI);  // на S3 это SPI3: дисплей и тач на SPI2
static Preferences prefs;

static const int HDR_H = 40;
static const uint16_t HDR_BG = 0x2129;   // тёмно-синий
static const uint16_t BTN_GREY = 0x4208;

// ---------------- Wi-Fi и OTA ----------------

static bool otaReady = false;

static void otaScreen(const char* line1, const char* line2, uint16_t color) {
  const int W = lcd.width(), H = lcd.height();
  lcd.fillRect(0, H / 2 - 60, W, 50, TFT_BLACK);
  lcd.setFont(&fonts::FreeSansBold12pt7b);
  lcd.setTextDatum(textdatum_t::middle_center);
  lcd.setTextColor(color);
  lcd.drawString(line1, W / 2, H / 2 - 45);
  lcd.setFont(&fonts::FreeSans9pt7b);
  lcd.drawString(line2, W / 2, H / 2 - 20);
}

static void netBegin() {
#if HAVE_WIFI
  WiFi.setHostname(OTA_HOSTNAME);
  WiFi.mode(WIFI_STA);
  WiFi.begin(WIFI_SSID, WIFI_PASS);
  Serial.printf("Wi-Fi: connecting to \"%s\"\n", WIFI_SSID);

  ArduinoOTA.setHostname(OTA_HOSTNAME);
  if (strlen(OTA_PASSWORD)) ArduinoOTA.setPassword(OTA_PASSWORD);
  // Обновление идёт целиком внутри ArduinoOTA.handle() в главном цикле, так что рисовать здесь безопасно.
  ArduinoOTA.onStart([]() {
    Serial.println("OTA: start");
    lcd.fillScreen(TFT_BLACK);
    otaScreen("OTA update", "do not power off", TFT_WHITE);
    lcd.drawRect(39, lcd.height() / 2 + 9, lcd.width() - 78, 32, TFT_WHITE);
  });
  ArduinoOTA.onProgress([](unsigned done, unsigned total) {
    static int last = -1;
    int pct = total ? done * 100ULL / total : 0;
    if (pct == last) return;
    last = pct;
    const int w = lcd.width() - 82;
    lcd.fillRect(41, lcd.height() / 2 + 11, w * pct / 100, 28, TFT_GREEN);
    char buf[8];
    snprintf(buf, sizeof buf, "%d%%", pct);
    lcd.setFont(&fonts::FreeSansBold9pt7b);
    lcd.setTextDatum(textdatum_t::top_center);
    lcd.setTextColor(TFT_WHITE, TFT_BLACK);
    lcd.drawString(buf, lcd.width() / 2, lcd.height() / 2 + 50);
    if (pct % 10 == 0) Serial.printf("OTA: %d%%\n", pct);
  });
  ArduinoOTA.onEnd([]() {
    Serial.println("OTA: done, rebooting");
    otaScreen("Done", "rebooting...", TFT_GREEN);
  });
  ArduinoOTA.onError([](ota_error_t err) {
    static const char* names[] = {"auth failed", "begin failed", "connect failed", "receive failed", "end failed"};
    const char* why = err <= OTA_END_ERROR ? names[err] : "unknown";
    Serial.printf("OTA: error %u (%s)\n", err, why);
    otaScreen("OTA error", why, TFT_RED);
    delay(3000);
    ESP.restart();  // экран, на котором шло обновление, уже затёрт
  });
#endif
}

// ---------------- веб-страница ----------------
// Обработчики вызываются из netService(), то есть из цикла любого экрана. Поэтому кнопки
// не рисуют на дисплее, а трогают только подсветку: текущий экран остаётся как был.

#if HAVE_WIFI
static WebServer http(80);
static uint8_t brightness = LCD_BRIGHTNESS;

static const char PAGE[] PROGMEM = R"HTML(<!DOCTYPE html>
<html lang="ru"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>test_card</title>
<style>
 body{font-family:system-ui,sans-serif;background:#111;color:#eee;margin:0;padding:24px;text-align:center}
 #clock{font-size:clamp(48px,16vw,120px);font-variant-numeric:tabular-nums;font-weight:600;margin:8px 0}
 #date,#info{color:#999}
 .row{display:flex;gap:12px;justify-content:center;flex-wrap:wrap;margin:24px 0}
 button{font-size:18px;padding:14px 22px;border:0;border-radius:10px;background:#2a5bd7;color:#fff;cursor:pointer}
 button:active{transform:scale(.97)} button.warn{background:#b33}
 #msg{min-height:1.4em;color:#8c8}
</style></head><body>
<div id="clock">--:--:--</div><div id="date">время ещё не получено</div>
<div class="row">
 <button onclick="act('blink')">Мигнуть подсветкой</button>
 <button onclick="act('brightness?delta=-40')">Темнее</button>
 <button onclick="act('brightness?delta=40')">Ярче</button>
 <button class="warn" onclick="confirm('Перезагрузить плату?')&&act('restart')">Перезагрузить</button>
</div>
<div id="msg"></div><div id="info"></div>
<script>
const $=id=>document.getElementById(id);
async function tick(){
 try{
  const s=await (await fetch('/api/status')).json();
  $('clock').textContent=s.synced?s.time:'--:--:--';
  $('date').textContent=s.synced?s.date:'время ещё не получено (NTP)';
  $('info').textContent=`${s.ip} · сигнал ${s.rssi} дБм · свободно ${(s.heap/1024).toFixed(0)} КБ · `+
    `подсветка ${s.brightness}/255 · работает ${Math.floor(s.uptime/60)} мин`;
 }catch(e){$('info').textContent='плата не отвечает'}
}
async function act(path){
 try{const r=await fetch('/api/'+path,{method:'POST'});$('msg').textContent=await r.text();}
 catch(e){$('msg').textContent='ошибка: '+e}
 tick();
}
tick();setInterval(tick,1000);
</script></body></html>)HTML";

static void httpSetup() {
  http.on("/", HTTP_GET, []() { http.send_P(200, "text/html; charset=utf-8", PAGE); });

  http.on("/api/status", HTTP_GET, []() {
    time_t now = time(nullptr);
    struct tm t;
    localtime_r(&now, &t);
    bool synced = t.tm_year + 1900 >= 2024;  // до первой синхронизации часы стоят в 1970
    char clock[16], date[16], json[256];
    strftime(clock, sizeof clock, "%H:%M:%S", &t);
    strftime(date, sizeof date, "%d.%m.%Y", &t);
    snprintf(json, sizeof json,
             "{\"synced\":%s,\"time\":\"%s\",\"date\":\"%s\",\"uptime\":%lu,\"rssi\":%d,"
             "\"heap\":%u,\"brightness\":%u,\"ip\":\"%s\"}",
             synced ? "true" : "false", clock, date, (unsigned long)(millis() / 1000), WiFi.RSSI(),
             (unsigned)ESP.getFreeHeap(), brightness, WiFi.localIP().toString().c_str());
    http.send(200, "application/json", json);
  });

  http.on("/api/blink", HTTP_POST, []() {
    for (int i = 0; i < 3; i++) {
      lcd.setBrightness(0);
      delay(150);
      lcd.setBrightness(brightness);
      delay(150);
    }
    http.send(200, "text/plain; charset=utf-8", "мигнул");
  });

  http.on("/api/brightness", HTTP_POST, []() {
    int v = http.hasArg("value") ? http.arg("value").toInt() : brightness + http.arg("delta").toInt();
    brightness = constrain(v, 10, 255);  // совсем в ноль не гасим: иначе экран выглядит мёртвым
    lcd.setBrightness(brightness);
    http.send(200, "text/plain; charset=utf-8", "подсветка " + String(brightness) + "/255");
  });

  http.on("/api/restart", HTTP_POST, []() {
    http.send(200, "text/plain; charset=utf-8", "перезагружаюсь...");
    delay(300);
    ESP.restart();
  });

  http.onNotFound([]() { http.send(404, "text/plain; charset=utf-8", "нет такой страницы"); });
  http.begin();
}
#endif

// Вызывается из опроса тача, то есть из цикла любого экрана.
static void netService() {
#if HAVE_WIFI
  if (WiFi.status() != WL_CONNECTED) return;
  if (!otaReady) {
    ArduinoOTA.begin();
    httpSetup();
    configTzTime(TIME_ZONE, "pool.ntp.org", "time.google.com");
    otaReady = true;
    Serial.printf("Wi-Fi: %s, OTA: %s.local, web: http://%s.local/\n", WiFi.localIP().toString().c_str(),
                  OTA_HOSTNAME, OTA_HOSTNAME);
  }
  ArduinoOTA.handle();
  http.handleClient();
#endif
}

// Короткая строка состояния сети для шапки и экрана Info.
static String netStatus() {
#if HAVE_WIFI
  if (WiFi.status() == WL_CONNECTED) return WiFi.localIP().toString();
  return "Wi-Fi: connecting...";
#else
  return "Wi-Fi off (no secrets.h)";
#endif
}

// ---------------- тачскрин ----------------

static bool touchNow(int& x, int& y) {
  netService();
  lgfx::touch_point_t tp;
  if (lcd.getTouch(&tp)) {
    x = tp.x;
    y = tp.y;
    return true;
  }
  return false;
}

// Ждать, пока палец не уберут (три пустых опроса подряд — от дребезга).
static void waitRelease() {
  int x, y, freeCount = 0;
  while (freeCount < 3) {
    freeCount = touchNow(x, y) ? 0 : freeCount + 1;
    delay(10);
  }
}

// Касание: координаты первой точки, возврат после отпускания.
static bool tap(int& x, int& y) {
  if (!touchNow(x, y)) return false;
  waitRelease();
  return true;
}

// ---------------- кнопки и текст ----------------

struct Button {
  int16_t x, y, w, h;
  const char* label;
  uint16_t color;
};

static void drawButton(const Button& b) {
  lcd.fillRoundRect(b.x, b.y, b.w, b.h, 8, b.color);
  lcd.setFont(&fonts::FreeSansBold9pt7b);
  lcd.setTextDatum(textdatum_t::middle_center);
  lcd.setTextColor(TFT_WHITE);
  lcd.drawString(b.label, b.x + b.w / 2, b.y + b.h / 2);
}

static bool hit(const Button& b, int x, int y) {
  return x >= b.x && x < b.x + b.w && y >= b.y && y < b.y + b.h;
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

static int logY;
static bool logToSerial = true;

static void logStart() { logY = HDR_H + 8; }

static void logf(uint16_t color, const char* fmt, ...) {
  char buf[112];
  va_list ap;
  va_start(ap, fmt);
  vsnprintf(buf, sizeof buf, fmt, ap);
  va_end(ap);
  lcd.setFont(&fonts::Font2);
  lcd.setTextDatum(textdatum_t::top_left);
  lcd.setTextColor(color, TFT_BLACK);
  lcd.drawString(buf, 10, logY);
  logY += 18;
  if (logToSerial) Serial.println(buf);
}

// ---------------- калибровка ----------------

static void calibrate() {
  lcd.fillScreen(TFT_BLACK);
  lcd.setFont(&fonts::FreeSans9pt7b);
  lcd.setTextDatum(textdatum_t::middle_center);
  lcd.setTextColor(TFT_WHITE);
  lcd.drawString("Touch the tips of the arrows", lcd.width() / 2, lcd.height() / 2 - 12);
  lcd.drawString("(a stylus works best)", lcd.width() / 2, lcd.height() / 2 + 12);
  uint16_t cal[8];
  lcd.calibrateTouch(cal, TFT_MAGENTA, TFT_BLACK, 20);
  prefs.putBytes("cal", cal, sizeof cal);
  prefs.putUChar("rot", LCD_ROTATION);
  Serial.printf("touch calibrated: %u %u %u %u %u %u %u %u\n", cal[0], cal[1], cal[2], cal[3],
                cal[4], cal[5], cal[6], cal[7]);
  waitRelease();
}

// ---------------- экран «Colors» ----------------

static void screenColors() {
  const int W = lcd.width(), H = lcd.height();
  static const char* names[] = {"RED", "GREEN", "BLUE", "WHITE", "BLACK", "BARS", "GRADIENTS", "GRID"};
  const int N = sizeof names / sizeof names[0];

  for (int i = 0; i < N; i++) {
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
      case 6: {  // плавность: полосы не должны распадаться на ступеньки
        const int bh = H / 4;
        lcd.startWrite();
        for (int x = 0; x < W; x++) {
          uint8_t v = x * 255 / (W - 1);
          lcd.drawFastVLine(x, 0, bh, lcd.color888(v, 0, 0));
          lcd.drawFastVLine(x, bh, bh, lcd.color888(0, v, 0));
          lcd.drawFastVLine(x, 2 * bh, bh, lcd.color888(0, 0, v));
          lcd.drawFastVLine(x, 3 * bh, H - 3 * bh, lcd.color888(v, v, v));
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
    char lbl[40];
    snprintf(lbl, sizeof lbl, " %d/%d %s - tap ", i + 1, N, names[i]);
    lcd.setFont(&fonts::Font2);
    lcd.setTextDatum(textdatum_t::bottom_right);
    lcd.setTextColor(TFT_WHITE, TFT_BLACK);
    lcd.drawString(lbl, W - 30, H - 30);
    Serial.printf("colors: %s\n", names[i]);

    int x, y;
    while (!tap(x, y)) delay(10);
  }
}

// ---------------- экран «Paint» ----------------

static void screenPaint() {
  const int W = lcd.width(), H = lcd.height();
  static const uint16_t pal[] = {TFT_WHITE, TFT_RED, TFT_GREEN, TFT_BLUE, TFT_YELLOW, TFT_CYAN};
  const int NP = W >= 480 ? 6 : 3, SW = 30, SG = 6;
  const Button back = headerBtn(0, "Back");
  const Button clr = headerBtn(1, "Clear", 0x7A00);
  uint16_t color = TFT_WHITE;

  auto drawSwatches = [&]() {
    lcd.fillRect(0, 0, 8 + NP * (SW + SG), HDR_H, HDR_BG);
    for (int i = 0; i < NP; i++) {
      int x = 8 + i * (SW + SG);
      lcd.fillRect(x, 6, SW, 28, pal[i]);
      if (pal[i] == color) lcd.drawRect(x - 3, 3, SW + 6, 34, TFT_WHITE);
    }
  };

  lcd.fillScreen(TFT_BLACK);
  lcd.fillRect(0, 0, W, HDR_H, HDR_BG);
  drawSwatches();
  drawButton(clr);
  drawButton(back);

  int lx = -1, ly = -1, miss = 0;
  for (;;) {
    int x, y;
    if (!touchNow(x, y)) {
      if (++miss > 3) lx = -1;  // короткий пропуск не рвёт линию
      delay(5);
      continue;
    }
    miss = 0;
    if (y < HDR_H) {
      if (lx < 0) {  // нажатие началось в шапке
        if (hit(back, x, y)) {
          waitRelease();
          return;
        }
        if (hit(clr, x, y)) lcd.fillRect(0, HDR_H, W, H - HDR_H, TFT_BLACK);
        for (int i = 0; i < NP; i++) {
          int sx = 8 + i * (SW + SG);
          if (x >= sx - SG / 2 && x < sx + SW + SG / 2) {
            color = pal[i];
            drawSwatches();
          }
        }
        waitRelease();
      }
      lx = -1;
      continue;
    }
    if (lx >= 0)
      lcd.drawWideLine(lx, ly, x, y, 3, color);
    else
      lcd.fillCircle(x, y, 3, color);
    lx = x;
    ly = y;

    char buf[16];
    snprintf(buf, sizeof buf, " %3d,%3d ", x, y);
    lcd.setFont(&fonts::Font2);
    lcd.setTextDatum(textdatum_t::bottom_left);
    lcd.setTextColor(TFT_DARKGREY, TFT_BLACK);
    lcd.drawString(buf, 2, H - 2);
    delay(5);
  }
}

// ---------------- экран «SD card» ----------------

static void runSdTest() {
  lcd.fillRect(0, HDR_H, lcd.width(), lcd.height() - HDR_H, TFT_BLACK);
  logStart();
  logToSerial = true;

  sdSPI.begin(PIN_SD_SCK, PIN_SD_MISO, PIN_SD_MOSI, PIN_SD_CS);
  if (!SD.begin(PIN_SD_CS, sdSPI, SD_SPI_FREQ)) {
    logf(TFT_RED, "Mount failed: no card, wrong wiring or not FAT.");
    logf(TFT_LIGHTGREY, "Pins: CS=%d SCK=%d MOSI=%d MISO=%d", PIN_SD_CS, PIN_SD_SCK, PIN_SD_MOSI,
         PIN_SD_MISO);
    logf(TFT_LIGHTGREY, "Card must be FAT32 (FAT16), SDHC up to 32 GB works best.");
    SD.end();
    sdSPI.end();
    return;
  }

  static const char* types[] = {"NONE", "MMC", "SDSC", "SDHC/SDXC", "UNKNOWN"};
  uint8_t t = SD.cardType();
  logf(TFT_GREEN, "Card: %s, %llu MB, SPI %d MHz", types[t > 4 ? 4 : t], SD.cardSize() >> 20,
       SD_SPI_FREQ / 1000000);
  logf(TFT_WHITE, "FAT: %llu MB total, %llu MB used", SD.totalBytes() >> 20, SD.usedBytes() >> 20);

  logf(TFT_CYAN, "Root directory:");
  File root = SD.open("/");
  int n = 0;
  for (File f = root.openNextFile(); f; f = root.openNextFile()) {
    if (n < 5)
      logf(TFT_LIGHTGREY, "   %s%s   %lu", f.name(), f.isDirectory() ? "/" : "",
           (unsigned long)f.size());
    n++;
    f.close();
  }
  root.close();
  if (n == 0) logf(TFT_LIGHTGREY, "   (empty)");
  if (n > 5) logf(TFT_LIGHTGREY, "   ... and %d more", n - 5);

  // Запись и чтение 512 КБ с проверкой содержимого.
  const size_t CH = 4096, TOTAL = 512 * 1024;
  const char* path = "/tcard_test.bin";
  uint8_t* buf = (uint8_t*)malloc(CH);
  if (!buf) {
    logf(TFT_RED, "malloc failed");
    SD.end();
    sdSPI.end();
    return;
  }
  auto fill = [&](size_t k) {
    for (size_t i = 0; i < CH; i++) buf[i] = uint8_t(i * 7 + k * 13);
  };

  size_t wr = 0, rd = 0, bad = 0;
  uint32_t tw = 0, tr = 0;
  File f = SD.open(path, FILE_WRITE);
  if (f) {
    uint32_t t0 = millis();
    for (size_t k = 0; k < TOTAL / CH; k++) {
      fill(k);
      wr += f.write(buf, CH);
    }
    f.close();
    tw = millis() - t0;
  }
  f = SD.open(path, FILE_READ);
  if (f) {
    uint32_t t0 = millis();
    for (size_t k = 0; k < TOTAL / CH; k++) {
      size_t r = f.read(buf, CH);
      rd += r;
      for (size_t i = 0; i < r; i++)
        if (buf[i] != uint8_t(i * 7 + k * 13)) bad++;
    }
    f.close();
    tr = millis() - t0;
  }
  SD.remove(path);
  free(buf);

  auto kbps = [](size_t bytes, uint32_t ms) { return (unsigned long)(bytes / 1024 * 1000 / (ms ? ms : 1)); };
  logf(wr == TOTAL ? TFT_GREEN : TFT_RED, "Write %u KB: %lu KB/s", (unsigned)(wr / 1024), kbps(wr, tw));
  logf(rd == TOTAL ? TFT_GREEN : TFT_RED, "Read  %u KB: %lu KB/s", (unsigned)(rd / 1024), kbps(rd, tr));
  logf(bad == 0 && rd == TOTAL ? TFT_GREEN : TFT_RED, bad == 0 && rd == TOTAL ? "Verify: OK" : "Verify: %u bad bytes",
       (unsigned)bad);

  SD.end();
  sdSPI.end();
}

static void screenSd() {
  header("SD card");
  const Button back = headerBtn(0, "Back");
  const Button again = headerBtn(1, "Again", 0x03A0);
  drawButton(back);
  drawButton(again);
  runSdTest();
  for (;;) {
    int x, y;
    if (tap(x, y)) {
      if (hit(back, x, y)) return;
      if (hit(again, x, y)) runSdTest();
    }
    delay(10);
  }
}

// ---------------- экран «Info» ----------------

static void screenInfo() {
  header("Info");
  const Button back = headerBtn(0, "Back");
  drawButton(back);
  logStart();
  logToSerial = true;

  logf(TFT_WHITE, "Chip: %s rev %d, %d cores, %lu MHz", ESP.getChipModel(), ESP.getChipRevision(),
       ESP.getChipCores(), (unsigned long)ESP.getCpuFreqMHz());
  logf(TFT_WHITE, "Flash: %lu MB, %lu MHz", (unsigned long)(ESP.getFlashChipSize() >> 20),
       (unsigned long)(ESP.getFlashChipSpeed() / 1000000));
  logf(ESP.getPsramSize() ? TFT_WHITE : TFT_RED, "PSRAM: %lu KB%s", (unsigned long)(ESP.getPsramSize() / 1024),
       ESP.getPsramSize() ? "" : "  (not found: check memory_type)");
  uint64_t mac = ESP.getEfuseMac();
  logf(TFT_WHITE, "MAC: %02X:%02X:%02X:%02X:%02X:%02X", uint8_t(mac), uint8_t(mac >> 8), uint8_t(mac >> 16),
       uint8_t(mac >> 24), uint8_t(mac >> 32), uint8_t(mac >> 40));
  logf(TFT_WHITE, "SDK: %s, Arduino %d.%d.%d", ESP.getSdkVersion(), ESP_ARDUINO_VERSION_MAJOR,
       ESP_ARDUINO_VERSION_MINOR, ESP_ARDUINO_VERSION_PATCH);
  logf(TFT_WHITE, "Display: %dx%d ILI9488, SPI %d MHz, rotation %d", lcd.width(), lcd.height(),
       LCD_SPI_FREQ / 1000000, lcd.getRotation());
  logf(TFT_LIGHTGREY, "TFT: SCK %d MOSI %d CS %d DC %d RST %d BL %d", PIN_TFT_SCK, PIN_TFT_MOSI, PIN_TFT_CS,
       PIN_TFT_DC, PIN_TFT_RST, PIN_TFT_BL);
  logf(TFT_LIGHTGREY, "Touch: MISO %d CS %d IRQ %d   SD: SCK %d MOSI %d MISO %d CS %d", PIN_TFT_MISO,
       PIN_TOUCH_CS, PIN_TOUCH_IRQ, PIN_SD_SCK, PIN_SD_MOSI, PIN_SD_MISO, PIN_SD_CS);

  const int liveY = logY + 8;
  logToSerial = false;
  uint32_t next = 0;
  for (;;) {
    int x, y;
    bool t = touchNow(x, y);
    if (t && hit(back, x, y)) {
      waitRelease();
      return;
    }
    if (t || millis() >= next) {
      next = millis() + 250;
      logY = liveY;
      logf(TFT_YELLOW, "Uptime %lu s   heap free %lu KB   PSRAM free %lu KB      ",
           (unsigned long)(millis() / 1000), (unsigned long)(ESP.getFreeHeap() / 1024),
           (unsigned long)(ESP.getFreePsram() / 1024));
      lgfx::touch_point_t raw;
      if (t && lcd.getTouchRaw(&raw))
        logf(TFT_CYAN, "Touch: x=%3d y=%3d   raw %4d,%4d          ", x, y, raw.x, raw.y);
      else
        logf(TFT_CYAN, "Touch: none (press anywhere below)        ");
      if (PIN_TOUCH_IRQ >= 0)
        logf(TFT_CYAN, "T_IRQ level: %d (0 = pressed)", digitalRead(PIN_TOUCH_IRQ));
#if HAVE_WIFI
      if (WiFi.status() == WL_CONNECTED)
        logf(TFT_GREEN, "Wi-Fi \"%s\": %s, %d dBm, OTA %s.local      ", WIFI_SSID,
             WiFi.localIP().toString().c_str(), WiFi.RSSI(), OTA_HOSTNAME);
      else
        logf(TFT_ORANGE, "Wi-Fi \"%s\": connecting...                    ", WIFI_SSID);
#else
      logf(TFT_DARKGREY, "Wi-Fi off: copy secrets.example.h to secrets.h");
#endif
      if (t) lcd.fillCircle(x, y, 2, TFT_MAGENTA);
    }
    delay(20);
  }
}

// ---------------- экран «Speed» ----------------

static void runSpeed(const Button& back, const Button& again) {
  const int W = lcd.width(), H = lcd.height();
  const int N = 20;
  static const uint16_t cols[] = {TFT_RED, TFT_GREEN, TFT_BLUE, TFT_BLACK};

  uint32_t t0 = micros();
  for (int i = 0; i < N; i++) lcd.fillScreen(cols[i & 3]);
  float fillMs = (micros() - t0) / 1000.0f / N;

  // Полный кадр 16 бит из PSRAM (480×320×2 = 300 КБ).
  float pushMs = -1;
  {
    LGFX_Sprite spr(&lcd);
    spr.setPsram(true);
    spr.setColorDepth(16);
    if (spr.createSprite(W, H)) {
      for (int y = 0; y < H; y++) spr.drawFastHLine(0, y, W, spr.color888(y * 255 / H, 64, 255 - y * 255 / H));
      for (int i = 0; i < 12; i++) spr.fillCircle(W / 2, H / 2, (12 - i) * 12, i & 1 ? TFT_WHITE : TFT_ORANGE);
      t0 = micros();
      for (int i = 0; i < N; i++) spr.pushSprite(0, 0);
      pushMs = (micros() - t0) / 1000.0f / N;
      spr.deleteSprite();
    }
  }

  header("Speed test");
  drawButton(back);
  drawButton(again);
  logStart();
  logToSerial = true;
  const float bitsPerFrame = float(W) * H * 24;  // ILI9488 по SPI: 3 байта на пиксель
  logf(TFT_WHITE, "SPI clock: %d MHz (ILI9488 over SPI = 18-bit color, 3 bytes/px)", LCD_SPI_FREQ / 1000000);
  logf(TFT_LIGHTGREY, "Theoretical max: %.1f FPS", LCD_SPI_FREQ / bitsPerFrame);
  logf(TFT_GREEN, "fillScreen: %.1f ms/frame = %.1f FPS (%.1f Mbit/s)", fillMs, 1000 / fillMs,
       bitsPerFrame / fillMs / 1000);
  if (pushMs > 0)
    logf(TFT_GREEN, "Sprite %dx%d from PSRAM: %.1f ms = %.1f FPS", W, H, pushMs, 1000 / pushMs);
  else
    logf(TFT_RED, "Sprite: no memory (PSRAM missing?)");
  logf(TFT_LIGHTGREY, "Artifacts or noise? Lower LCD_SPI_FREQ in pins.h.");
}

static void screenSpeed() {
  const Button back = headerBtn(0, "Back");
  const Button again = headerBtn(1, "Again", 0x03A0);
  runSpeed(back, again);
  for (;;) {
    int x, y;
    if (tap(x, y)) {
      if (hit(back, x, y)) return;
      if (hit(again, x, y)) runSpeed(back, again);
    }
    delay(10);
  }
}

// ---------------- меню ----------------

static void menu() {
  static const char* labels[] = {"Colors", "Paint", "SD card", "Info", "Speed", "Calibrate"};
  static const uint16_t colors[] = {0xA800, 0x0398, 0x03A0, 0x630C, 0x7A00, 0x780F};
  const int N = 6;
  const int W = lcd.width(), H = lcd.height();
  const int cols = W > H ? 3 : 2, rows = (N + cols - 1) / cols, m = 10;
  const int tw = (W - m * (cols + 1)) / cols, th = (H - HDR_H - m * (rows + 1)) / rows;

  Button tiles[N];
  for (int i = 0; i < N; i++)
    tiles[i] = {int16_t(m + (i % cols) * (tw + m)), int16_t(HDR_H + m + (i / cols) * (th + m)), int16_t(tw),
                int16_t(th), labels[i], colors[i]};

  header("Test card");
  for (auto& b : tiles) drawButton(b);

  String shown;
  for (;;) {
    String st = netStatus();
    if (st != shown) {  // адрес появится в шапке, когда Wi-Fi подключится
      shown = st;
      lcd.fillRect(W / 2, 0, W / 2, HDR_H, HDR_BG);
      lcd.setFont(&fonts::Font2);
      lcd.setTextDatum(textdatum_t::middle_right);
      lcd.setTextColor(TFT_LIGHTGREY);
      lcd.drawString(st, W - 10, HDR_H / 2);
    }
    int x, y;
    if (!tap(x, y)) {
      delay(10);
      continue;
    }
    for (int i = 0; i < N; i++) {
      if (!hit(tiles[i], x, y)) continue;
      Serial.printf("menu: %s\n", labels[i]);
      switch (i) {
        case 0: screenColors(); break;
        case 1: screenPaint(); break;
        case 2: screenSd(); break;
        case 3: screenInfo(); break;
        case 4: screenSpeed(); break;
        case 5: calibrate(); break;
      }
      return;  // loop() перерисует меню
    }
  }
}

// ---------------- запуск ----------------

void setup() {
  Serial.begin(115200);
  delay(300);
  Serial.println("\n[test_card] ESP32-S3 + ILI9488 + XPT2046 + SD");

  prefs.begin("tcard", false);
  netBegin();  // подключение идёт в фоне, OTA включится само
  lcd.init();
  lcd.setRotation(LCD_ROTATION);
  lcd.setBrightness(LCD_BRIGHTNESS);
  Serial.printf("display %dx%d, SPI %d MHz\n", lcd.width(), lcd.height(), LCD_SPI_FREQ / 1000000);

  // Заставка: R, G, B — сразу видно, жив ли дисплей и не перепутаны ли цвета.
  for (uint16_t c : {TFT_RED, TFT_GREEN, TFT_BLUE}) {
    lcd.fillScreen(c);
    delay(250);
  }
  lcd.fillScreen(TFT_BLACK);
  lcd.setTextDatum(textdatum_t::middle_center);
  lcd.setTextColor(TFT_WHITE);
  lcd.setFont(&fonts::FreeSansBold18pt7b);
  lcd.drawString("TEST CARD", lcd.width() / 2, lcd.height() / 2 - 20);
  lcd.setFont(&fonts::FreeSans9pt7b);
  lcd.setTextColor(TFT_LIGHTGREY);
  lcd.drawString("Hold the screen now to recalibrate touch", lcd.width() / 2, lcd.height() / 2 + 25);

  bool force = false;
  for (uint32_t t0 = millis(); millis() - t0 < 1500;) {
    lgfx::touch_point_t tp;
    if (lcd.getTouchRaw(&tp)) {
      force = true;
      break;
    }
    delay(10);
  }

  uint16_t cal[8];
  if (!force && prefs.getBytesLength("cal") == sizeof cal && prefs.getUChar("rot", 255) == LCD_ROTATION) {
    prefs.getBytes("cal", cal, sizeof cal);
    lcd.setTouchCalibrate(cal);
    Serial.println("touch calibration loaded");
  } else {
    if (force) waitRelease();
    calibrate();
  }
}

void loop() { menu(); }
