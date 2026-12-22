// test_card: проверка связки ESP32-S3 + 3.5" ILI9488 (SPI) + XPT2046 + microSD.
// Меню из семи плиток: цвета, рисование, SD-карта, сведения, скорость, калибровка
// и измерительный экран для камеры (AprilTag с номером кадра и точка, оборот за секунду).
// Если есть src/secrets.h — Wi-Fi, прошивка по воздуху (ArduinoOTA, tcard.local)
// и веб-страница http://tcard.local/ с часами и кнопками.
#include <Arduino.h>
#include <ArduinoOTA.h>
#include <SD.h>
#include <SPI.h>
#include <Preferences.h>
#include <WebServer.h>
#include <WiFi.h>
#include <esp_sntp.h>
#include <stdarg.h>
#include <sys/time.h>
#include <time.h>

#include <atomic>

#include "lgfx_setup.h"
#include "pins.h"
#include "tag36h11.h"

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

// ---------------- зеркало экрана для веб-страницы ----------------
// Прошивка запоминает, что сейчас на дисплее: заголовок, кнопки и строки текста.
// Страница рисует то же самое, а нажатие в браузере приходит как виртуальное касание
// и обрабатывается тем же кодом экранов, что и палец (см. touchNow).

struct UiButton {
  int16_t x, y, w, h;
  const char* label;  // строковые литералы: указатель живёт всё время
  uint16_t color;
};

static struct {
  uint32_t rev = 0;  // растёт при каждом изменении: странице есть смысл перерисоваться
  char title[24] = "";
  char hint[48] = "";
  int32_t bg = -1;  // заливка всего экрана (RGB565) или -1
  int8_t hdr = 1;   // шапка: 0 — нет, 1 — с заголовком, 2 — пустая (в ней свои кнопки)
  UiButton btn[16];
  int nbtn = 0;
  struct {
    char text[112];
    uint16_t color;
  } line[16];
  int nline = 0;
} ui;

static void uiScreen(const char* title, const char* hint = "", int32_t bg = -1, int8_t hdr = 1) {
  strlcpy(ui.title, title, sizeof ui.title);
  strlcpy(ui.hint, hint, sizeof ui.hint);
  ui.bg = bg;
  ui.hdr = hdr;
  ui.nbtn = 0;
  ui.nline = 0;
  ui.rev++;
}

static void uiButton(int16_t x, int16_t y, int16_t w, int16_t h, const char* label, uint16_t color) {
  int i = 0;
  while (i < ui.nbtn && !(ui.btn[i].x == x && ui.btn[i].y == y)) i++;  // перерисовка той же кнопки
  if (i == ui.nbtn) {
    if (ui.nbtn == 16) return;
    ui.nbtn++;
  }
  ui.btn[i] = {x, y, w, h, label, color};
  ui.rev++;
}

static void uiLine(int row, const char* text, uint16_t color) {
  if (row < 0 || row >= 16) return;
  for (int i = ui.nline; i < row; i++) ui.line[i].text[0] = 0;
  if (row >= ui.nline) ui.nline = row + 1;
  strlcpy(ui.line[row].text, text, sizeof ui.line[row].text);
  ui.line[row].color = color;
  ui.rev++;
}

// Виртуальное касание из браузера: точка считается нажатой до vtUntil (millis).
static int vtX, vtY;
static uint32_t vtUntil = 0;
static bool vtPressed() { return vtUntil && int32_t(vtUntil - millis()) > 0; }

// ---------------- часы (NTP) ----------------

static int64_t clockUs() {
  struct timeval tv;
  gettimeofday(&tv, nullptr);
  return tv.tv_sec * 1000000LL + tv.tv_usec;
}

struct NtpState {
  uint32_t syncs = 0;    // сколько раз сверились с текущим сервером; 0 — времени верить нельзя
  int64_t lastUs = 0;    // когда (esp_timer)
  int32_t offsetUs = 0;  // насколько часы платы отставали перед последней сверкой (со второй)
};
static NtpState ntp;
static portMUX_TYPE ntpMux = portMUX_INITIALIZER_UNLOCKED;  // пишет задача lwIP, читают остальные

static NtpState ntpState() {
  portENTER_CRITICAL(&ntpMux);
  NtpState s = ntp;
  portEXIT_CRITICAL(&ntpMux);
  return s;
}

#if HAVE_WIFI
static char ntpServer[64] = NTP_SERVER;  // SNTP хранит указатель, поэтому буфер статический

static void onNtpSync(struct timeval* tv) {
  // В плавном режиме часы к этому моменту ещё не подведены: разница и есть накопленная ошибка.
  const int64_t diff = tv->tv_sec * 1000000LL + tv->tv_usec - clockUs();
  portENTER_CRITICAL(&ntpMux);
  ntp.offsetUs = ntp.syncs ? int32_t(constrain(diff, (int64_t)INT32_MIN, (int64_t)INT32_MAX)) : 0;
  ntp.syncs++;
  ntp.lastUs = esp_timer_get_time();
  portEXIT_CRITICAL(&ntpMux);
  sntp_set_sync_mode(SNTP_SYNC_MODE_SMOOTH);  // дальше без скачков: точка и лог идут ровно
}

// Запустить сверку заново. server: nullptr — оставить прежний.
static void ntpStart(const char* server = nullptr) {
  if (sntp_enabled()) sntp_stop();
  if (server) strlcpy(ntpServer, server, sizeof ntpServer);
  portENTER_CRITICAL(&ntpMux);
  ntp = NtpState();
  portEXIT_CRITICAL(&ntpMux);
  const bool own = ntpServer[0];
  sntp_set_time_sync_notification_cb(onNtpSync);
  sntp_set_sync_mode(SNTP_SYNC_MODE_IMMED);  // первая сверка ставит часы сразу
  sntp_set_sync_interval(own ? NTP_INTERVAL_S * 1000 : 3600 * 1000);  // публичные серверы часто не опрашиваем
  // Со своим сервером запасного нет: смешивать разные часы в одном замере нельзя.
  configTzTime(TIME_ZONE, own ? ntpServer : "pool.ntp.org", own ? nullptr : "time.google.com");
  Serial.printf("NTP: %s\n", own ? ntpServer : "pool.ntp.org, time.google.com");
}
#endif

// ---------------- Wi-Fi и OTA ----------------

static void measureStop();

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
  WiFi.setSleep(false);  // со сном ответы NTP задерживаются до сотен мс, и часы уходят на столько же
  if (prefs.isKey("ntp")) prefs.getString("ntp", ntpServer, sizeof ntpServer);
  WiFi.begin(WIFI_SSID, WIFI_PASS);
  Serial.printf("Wi-Fi: connecting to \"%s\"\n", WIFI_SSID);

  ArduinoOTA.setHostname(OTA_HOSTNAME);
  if (strlen(OTA_PASSWORD)) ArduinoOTA.setPassword(OTA_PASSWORD);
  // Обновление идёт целиком внутри ArduinoOTA.handle() в главном цикле, так что рисовать здесь безопасно.
  ArduinoOTA.onStart([]() {
    measureStop();  // иначе измерительный экран рисовал бы одновременно с OTA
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

// ---------------- лог показа кадров ----------------
// Кольцо в PSRAM: пишет задача измерительного экрана, читает обработчик /api/frames.
// Запись кадра n готова, когда shownNext > n.

struct ShownFrame {
  int64_t us;       // время показа: микросекунды Unix (UTC) по часам платы
  uint32_t drawUs;  // сколько длилась перерисовка кадра
  uint8_t synced;   // часы к этому моменту были сверены по NTP
};
static const uint32_t SHOWN_CAP = 131072;               // 2 МБ, около 1.8 ч при 20 кадрах/с
static const uint32_t SHOWN_KEEP = SHOWN_CAP - 1024;    // запас, чтобы не затереть кадры во время отдачи
static ShownFrame* shown = nullptr;
static std::atomic<uint32_t> shownNext{0};
static std::atomic<bool> measureRunning{false}, measureStopReq{false}, measureTouched{false};
static uint32_t measureSession = 0;  // меняется при каждом запуске экрана: номера кадров начинаются с нуля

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
 body{font-family:system-ui,sans-serif;background:#111;color:#eee;margin:0;padding:16px;text-align:center}
 #clock{font-size:clamp(36px,10vw,72px);font-variant-numeric:tabular-nums;font-weight:600}
 #date,#info,#note{color:#999;font-size:14px}
 #screen{position:relative;margin:16px auto;width:min(100%,720px);aspect-ratio:480/320;background:#000;
  border:6px solid #333;border-radius:10px;overflow:hidden;touch-action:none;user-select:none;cursor:crosshair}
 #hdr{position:absolute;left:0;top:0;right:0;height:12.5%;background:#212c4a;display:flex;align-items:center;
  padding-left:2%;font-weight:700;pointer-events:none}
 #hint{position:absolute;right:2%;bottom:3%;color:#ccc;background:#0008;padding:0 .4em;pointer-events:none}
 .b{position:absolute;border-radius:.5em;display:flex;align-items:center;justify-content:center;font-weight:700;
  color:#fff;cursor:pointer;box-sizing:border-box}
 .b:active{filter:brightness(1.4)}
 #lines{position:absolute;left:2%;top:15%;text-align:left;white-space:pre;font-family:monospace;pointer-events:none}
 canvas{position:absolute;inset:0;width:100%;height:100%;pointer-events:none}
 .row{display:flex;gap:10px;justify-content:center;flex-wrap:wrap;margin:12px 0}
 button{font-size:16px;padding:10px 18px;border:0;border-radius:10px;background:#2a5bd7;color:#fff;cursor:pointer}
 input{font-size:16px;padding:9px;border:1px solid #444;border-radius:10px;background:#222;color:#eee}
 button.warn{background:#b33}
</style></head><body>
<div id="clock">--:--:--</div><div id="date">время ещё не получено</div>
<div id="screen"><canvas id="ink" width="480" height="320"></canvas><div id="hdr"></div><div id="lines"></div>
 <div id="hint"></div></div>
<div id="note">Это копия дисплея: нажатие здесь — то же, что касание пальцем. Калибровка — только на самом экране.</div>
<div class="row">
 <button onclick="act('blink')">Мигнуть подсветкой</button>
 <button onclick="act('brightness?delta=-40')">Темнее</button>
 <button onclick="act('brightness?delta=40')">Ярче</button>
 <button class="warn" onclick="confirm('Перезагрузить плату?')&&act('restart')">Перезагрузить</button>
</div>
<div class="row"><label>NTP-сервер: <input id="ntp" maxlength="63" placeholder="публичные серверы"></label>
 <button onclick="saveNtp()">Сохранить</button></div>
<div id="info"></div>
<script>
const $=id=>document.getElementById(id), scr=$('screen'), ink=$('ink').getContext('2d');
let W=480,H=320,rev=-1,title='',inkColor='#fff',busy=false,pending=null,down=false;
const k=()=>scr.clientWidth/W;

async function tick(){
 try{
  const s=await (await fetch('/api/status')).json();
  $('clock').textContent=s.synced?s.time:'--:--:--';
  $('date').textContent=s.synced?s.date:'время ещё не получено (NTP)';
  $('info').textContent=`${s.ip} · сигнал ${s.rssi} дБм · свободно ${(s.heap/1024).toFixed(0)} КБ · `+
   `подсветка ${s.brightness}/255 · работает ${Math.floor(s.uptime/60)} мин · `+
   (s.ntp_syncs?`NTP: сверка ${s.ntp_age} с назад, поправка ${(s.ntp_offset_us/1000).toFixed(1)} мс`:'NTP: сверки ещё не было');
 }catch(e){$('info').textContent='плата не отвечает'}
}
async function loadNtp(){try{$('ntp').value=(await (await fetch('/api/settings')).json()).ntp}catch(e){}}
async function saveNtp(){
 try{const r=await fetch('/api/settings?ntp='+encodeURIComponent($('ntp').value.trim()),{method:'POST'});
  if(!r.ok)alert(await r.text())}catch(e){alert('плата не отвечает')}
 loadNtp();
}
async function act(path){
 try{await fetch('/api/'+path,{method:'POST'})}catch(e){}
 tick();
}
function render(u){
 if(u.title!==title){ink.clearRect(0,0,W,H);title=u.title}
 W=u.w;H=u.h;const s=k();
 scr.style.background=u.bg||'#000';
 const hdr=$('hdr');hdr.style.display=u.header?'flex':'none';hdr.textContent=u.title;hdr.style.fontSize=18*s+'px';
 $('hint').textContent=u.hint;$('hint').style.fontSize=13*s+'px';
 scr.querySelectorAll('.b').forEach(e=>e.remove());
 for(const b of u.buttons){
  const e=document.createElement('div');e.className='b';e.textContent=b.label;
  Object.assign(e.style,{left:b.x*s+'px',top:b.y*s+'px',width:b.w*s+'px',height:b.h*s+'px',
   background:b.color,fontSize:14*s+'px',borderRadius:(b.label?8:0)*s+'px'});
  e.dataset.x=b.x+b.w/2;e.dataset.y=b.y+b.h/2;e.dataset.label=b.label;e.dataset.color=b.color;
  scr.appendChild(e);
 }
 const L=$('lines');L.style.fontSize=13*s+'px';L.style.lineHeight=18*s+'px';L.innerHTML='';
 for(const l of u.lines){const d=document.createElement('div');d.textContent=l.t||' ';d.style.color=l.c;L.appendChild(d)}
}
async function ui(){
 try{const u=await (await fetch('/api/ui')).json();if(u.rev!==rev){rev=u.rev;render(u)}}catch(e){}
}
async function touch(x,y,mode){
 pending={x:Math.round(x),y:Math.round(y),mode};
 if(busy)return;
 busy=true;
 while(pending){const p=pending;pending=null;
  try{await fetch(`/api/touch?x=${p.x}&y=${p.y}&mode=${p.mode}`,{method:'POST'})}catch(e){}}
 busy=false;setTimeout(ui,120);
}
function pos(ev){const r=scr.getBoundingClientRect();return[(ev.clientX-r.left)/r.width*W,(ev.clientY-r.top)/r.height*H]}
let last=null;
scr.addEventListener('pointerdown',ev=>{
 const b=ev.target.closest('.b');
 if(b){
  if(b.dataset.label==='Calibrate'&&!confirm('Калибровка делается только пальцем на самом экране. Запустить?'))return;
  if(title==='Paint'&&!b.dataset.label)inkColor=b.dataset.color;
  if(b.dataset.label==='Clear')ink.clearRect(0,0,W,H);
  touch(+b.dataset.x,+b.dataset.y,'tap');return;
 }
 const [x,y]=pos(ev);
 if(title==='Paint'&&y>40){down=true;last=[x,y];scr.setPointerCapture(ev.pointerId);
  ink.fillStyle=inkColor;ink.beginPath();ink.arc(x,y,3,0,7);ink.fill();touch(x,y,'hold');}
 else touch(x,y,'tap');
});
scr.addEventListener('pointermove',ev=>{
 if(!down)return;const [x,y]=pos(ev);if(y<=40)return;
 ink.strokeStyle=inkColor;ink.lineWidth=6;ink.lineCap='round';ink.beginPath();ink.moveTo(...last);ink.lineTo(x,y);ink.stroke();
 last=[x,y];touch(x,y,'hold');
});
const up=ev=>{if(!down)return;down=false;const [x,y]=pos(ev);touch(x,y,'up')};
scr.addEventListener('pointerup',up);scr.addEventListener('pointercancel',up);
window.addEventListener('resize',()=>{rev=-1;ui()});
loadNtp();tick();ui();setInterval(tick,1000);setInterval(ui,500);
</script></body></html>)HTML";

static void sendSettings() {
  http.send(200, "application/json",
            String("{\"ntp\":\"") + ntpServer + "\",\"ntp_default\":\"" NTP_SERVER "\"}");
}

// Лог показа: from — с какого кадра (по умолчанию самый старый), limit — сколько (до 5000).
// Следующий запрос — с from, равным номеру последнего полученного кадра плюс один.
static void sendFrames() {
  const uint32_t next = shownNext.load(std::memory_order_acquire);
  const uint32_t first = next > SHOWN_KEEP ? next - SHOWN_KEEP : 0;
  uint32_t from = http.hasArg("from") ? strtoul(http.arg("from").c_str(), nullptr, 10) : first;
  uint32_t limit = http.hasArg("limit") ? strtoul(http.arg("limit").c_str(), nullptr, 10) : 1000;
  from = constrain(from, first, next);
  const uint32_t end = from + min(min(limit, (uint32_t)5000), next - from);
  const NtpState ns = ntpState();

  char b[400];
  snprintf(b, sizeof b,
           "{\"session\":\"%08lx\",\"running\":%s,\"period_ms\":%d,\"tag_family\":\"tag36h11\",\"tag_count\":%d,"
           "\"first\":%lu,\"next\":%lu,\"ntp\":{\"server\":\"%s\",\"syncs\":%lu,\"age_s\":%ld,\"offset_us\":%ld},"
           "\"columns\":[\"frame\",\"tag\",\"shown_us\",\"draw_us\",\"synced\"],\"frames\":[",
           (unsigned long)measureSession, measureRunning ? "true" : "false", MEASURE_PERIOD_MS, TAG_COUNT,
           (unsigned long)first, (unsigned long)next, ntpServer, (unsigned long)ns.syncs,
           ns.syncs ? long((esp_timer_get_time() - ns.lastUs) / 1000000) : -1L, (long)ns.offsetUs);
  http.setContentLength(CONTENT_LENGTH_UNKNOWN);  // ответ частями
  http.send(200, "application/json", b);
  String o;
  o.reserve(4096);
  for (uint32_t n = from; n < end && http.client().connected(); n++) {
    const ShownFrame& f = shown[n % SHOWN_CAP];
    snprintf(b, sizeof b, "%s[%lu,%lu,%lld,%lu,%d]", n == from ? "" : ",", (unsigned long)n,
             (unsigned long)(n % TAG_COUNT), (long long)f.us, (unsigned long)f.drawUs, f.synced);
    o += b;
    if (o.length() > 3900) {
      http.sendContent(o);
      o = "";
    }
  }
  o += "]}";
  http.sendContent(o);
  http.sendContent("");
}

static void httpSetup() {
  http.on("/", HTTP_GET, []() { http.send_P(200, "text/html; charset=utf-8", PAGE); });

  http.on("/api/status", HTTP_GET, []() {
    time_t now = time(nullptr);
    struct tm t;
    localtime_r(&now, &t);
    bool synced = t.tm_year + 1900 >= 2024;  // до первой синхронизации часы стоят в 1970
    char clock[16], date[16], json[384];
    const NtpState ns = ntpState();
    strftime(clock, sizeof clock, "%H:%M:%S", &t);
    strftime(date, sizeof date, "%d.%m.%Y", &t);
    snprintf(json, sizeof json,
             "{\"synced\":%s,\"time\":\"%s\",\"date\":\"%s\",\"uptime\":%lu,\"rssi\":%d,"
             "\"heap\":%u,\"brightness\":%u,\"ip\":\"%s\","
             "\"ntp_syncs\":%lu,\"ntp_age\":%ld,\"ntp_offset_us\":%ld}",
             synced ? "true" : "false", clock, date, (unsigned long)(millis() / 1000), WiFi.RSSI(),
             (unsigned)ESP.getFreeHeap(), brightness, WiFi.localIP().toString().c_str(), (unsigned long)ns.syncs,
             ns.syncs ? long((esp_timer_get_time() - ns.lastUs) / 1000000) : -1L, (long)ns.offsetUs);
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

  http.on("/api/settings", HTTP_GET, sendSettings);

  // ntp=адрес — сверять часы с ним; пустая строка — вернуться к NTP_SERVER из pins.h.
  http.on("/api/settings", HTTP_POST, []() {
    if (!http.hasArg("ntp")) {
      http.send(400, "text/plain; charset=utf-8", "нужен параметр ntp");
      return;
    }
    const String v = http.arg("ntp");
    bool ok = v.length() < sizeof ntpServer;
    for (size_t i = 0; i < v.length(); i++) ok = ok && (isalnum((uint8_t)v[i]) || v[i] == '.' || v[i] == '-');
    if (!ok) {
      http.send(400, "text/plain; charset=utf-8", "ntp: имя или IPv4-адрес, до 63 знаков");
      return;
    }
    if (v.length() ? prefs.putString("ntp", v) != v.length() : prefs.isKey("ntp") && !prefs.remove("ntp")) {
      http.send(500, "text/plain; charset=utf-8", "не удалось сохранить");
      return;
    }
    ntpStart(v.length() ? v.c_str() : NTP_SERVER);
    sendSettings();
  });

  http.on("/api/frames", HTTP_GET, sendFrames);

  http.on("/api/restart", HTTP_POST, []() {
    http.send(200, "text/plain; charset=utf-8", "перезагружаюсь...");
    delay(300);
    ESP.restart();
  });

  // Что сейчас на дисплее — для копии экрана на странице.
  http.on("/api/ui", HTTP_GET, []() {
    auto str = [](String& o, const char* t) {
      o += '"';
      for (; *t; ++t) {
        if (*t == '"' || *t == '\\') o += '\\';
        o += (uint8_t)*t < 0x20 ? ' ' : *t;
      }
      o += '"';
    };
    auto color = [](String& o, uint16_t c) {
      char b[10];
      snprintf(b, sizeof b, "\"#%02x%02x%02x\"", ((c >> 11) & 31) * 255 / 31, ((c >> 5) & 63) * 255 / 63,
               (c & 31) * 255 / 31);
      o += b;
    };
    String o;
    o.reserve(3072);
    o += "{\"rev\":" + String(ui.rev) + ",\"w\":" + String(lcd.width()) + ",\"h\":" + String(lcd.height());
    o += ",\"title\":";
    str(o, ui.title);
    o += ",\"header\":";
    if (ui.hdr == 0) o += "false";
    else if (ui.hdr == 2) o += "\"\"";
    else str(o, ui.title);
    o += ",\"hint\":";
    str(o, ui.hint);
    o += ",\"bg\":";
    if (ui.bg < 0) o += "null";
    else color(o, ui.bg);
    o += ",\"buttons\":[";
    for (int i = 0; i < ui.nbtn; i++) {
      const UiButton& b = ui.btn[i];
      if (i) o += ',';
      o += "{\"x\":" + String(b.x) + ",\"y\":" + String(b.y) + ",\"w\":" + String(b.w) + ",\"h\":" + String(b.h);
      o += ",\"label\":";
      str(o, b.label);
      o += ",\"color\":";
      color(o, b.color);
      o += '}';
    }
    o += "],\"lines\":[";
    for (int i = 0; i < ui.nline; i++) {
      if (i) o += ',';
      o += "{\"t\":";
      str(o, ui.line[i].text);
      o += ",\"c\":";
      color(o, ui.line[i].color);
      o += '}';
    }
    o += "]}";
    http.send(200, "application/json", o);
  });

  // Касание из браузера: tap — короткое нажатие, hold — держать (рисование), up — отпустить.
  http.on("/api/touch", HTTP_POST, []() {
    vtX = constrain(http.arg("x").toInt(), 0, lcd.width() - 1);
    vtY = constrain(http.arg("y").toInt(), 0, lcd.height() - 1);
    String mode = http.arg("mode");
    if (mode == "up")
      vtUntil = 0;
    else
      vtUntil = (millis() + (mode == "hold" ? 300 : 60)) | 1;  // 0 значит «не нажато»
    http.send(200, "text/plain", "ok");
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
    ntpStart();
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
  if (vtPressed()) {
    x = vtX;
    y = vtY;
    return true;
  }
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
  uiButton(b.x, b.y, b.w, b.h, b.label, b.color);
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
  uiScreen(title);
}

static int logY;
static bool logToSerial = true;

static void logStart() {
  logY = HDR_H + 8;
  ui.nline = 0;
  ui.rev++;
}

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
  uiLine((logY - (HDR_H + 8)) / 18, buf, color);
  logY += 18;
  if (logToSerial) Serial.println(buf);
}

// ---------------- калибровка ----------------

static void calibrate() {
  uiScreen("Calibrate", "only on the device: touch the arrow tips", -1, 0);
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
    static const int32_t solid[] = {TFT_RED, TFT_GREEN, TFT_BLUE, TFT_WHITE, TFT_BLACK};
    uiScreen("Colors", lbl, i < 5 ? solid[i] : -1, 0);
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
      uiButton(x, 6, SW, 28, "", pal[i]);
      if (pal[i] == color) lcd.drawRect(x - 3, 3, SW + 6, 34, TFT_WHITE);
    }
  };

  uiScreen("Paint", "draw with the mouse", -1, 2);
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

// ---------------- экран «Measure» ----------------
// Единственная картинка, по которой стенд меряет задержку. Рисует отдельная задача с приоритетом
// выше основного цикла: ответы по HTTP не сбивают кадры. Пока она жива, дисплей и тачскрин
// трогает только она, основной цикл занят сетью.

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

    const bool synced = ntpState().syncs > 0;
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

static void screenMeasure() {
  if (!shown) shown = (ShownFrame*)ps_malloc(SHOWN_CAP * sizeof(ShownFrame));
  bool ok = shown;
  if (ok) {
    uiScreen("Measure", "tap to exit", TFT_WHITE, 0);
    lcd.fillScreen(TFT_WHITE);
    measureSession = esp_random();
    shownNext = 0;
    measureStopReq = measureTouched = false;
    measureRunning = true;
    ok = xTaskCreatePinnedToCore(measureTask, "measure", 4096, nullptr, 5, nullptr, 1) == pdPASS;
    if (!ok) measureRunning = false;
  }
  if (!ok) {
    header("Measure");
    logStart();
    logf(TFT_RED, "No memory for the frame log (PSRAM missing?). Tap to exit.");
    int x, y;
    while (!tap(x, y)) delay(10);
    return;
  }
  while (!measureTouched && !vtPressed()) {
    netService();
    delay(2);
  }
  measureStop();
  Serial.printf("measure: %lu frames\n", (unsigned long)shownNext.load());
  waitRelease();
}

// ---------------- меню ----------------

static void menu() {
  static const char* labels[] = {"Colors", "Paint", "SD card", "Info", "Speed", "Calibrate", "Measure"};
  static const uint16_t colors[] = {0xA800, 0x0398, 0x03A0, 0x630C, 0x7A00, 0x780F, 0x0451};
  const int N = 7;
  const int W = lcd.width(), H = lcd.height();
  const int cols = W > H ? 4 : 2, rows = (N + cols - 1) / cols, m = 10;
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
        case 6: screenMeasure(); break;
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
