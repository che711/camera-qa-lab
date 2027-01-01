// Network: Wi-Fi, the clock over NTP, firmware over the air, the web page and the HTTP API.
// Without src/secrets.h it builds empty: the screen works on its own.
#include <sys/time.h>

#include "app.h"
#include "pins.h"
#include "scene.h"
#include "tag36h11.h"

#if __has_include("secrets.h")
#include "secrets.h"
#endif

int64_t clockUs() {
  struct timeval tv;
  gettimeofday(&tv, nullptr);
  return tv.tv_sec * 1000000LL + tv.tv_usec;
}

#ifndef WIFI_SSID

void netBegin() {}
void netLoop() {}
String netStatus() { return "Wi-Fi off"; }
String netDetails() { return "off (no secrets.h)"; }
String clockDetails() { return "not set"; }
long clockAge() { return -1; }
bool clockSynced() { return false; }

#else

#include <ArduinoOTA.h>
#include <WiFi.h>
#include <esp_http_server.h>
#include <esp_ota_ops.h>
#include <esp_sntp.h>
#include <esp_wifi.h>
#include <time.h>

// ---------------- clock ----------------

struct NtpState {
  uint32_t syncs = 0;    // how many times it was synced; 0: the time cannot be trusted
  int64_t lastUs = 0;    // when (esp_timer)
  int32_t offsetUs = 0;  // how far the board clock was behind before the last sync (from the second one on)
};
static NtpState ntp;
static portMUX_TYPE ntpMux = portMUX_INITIALIZER_UNLOCKED;  // written by the lwIP task, read by the others

static NtpState ntpState() {
  portENTER_CRITICAL(&ntpMux);
  NtpState s = ntp;
  portEXIT_CRITICAL(&ntpMux);
  return s;
}

bool clockSynced() { return ntpState().syncs > 0; }

static long ntpAge(const NtpState& s) {
  return s.syncs ? long((esp_timer_get_time() - s.lastUs) / 1000000) : -1;
}

long clockAge() { return ntpAge(ntpState()); }

static void onNtpSync(struct timeval* tv) {
  // In the smooth mode the clock has not been adjusted yet at this point: the difference is the accumulated error.
  const int64_t diff = tv->tv_sec * 1000000LL + tv->tv_usec - clockUs();
  portENTER_CRITICAL(&ntpMux);
  ntp.offsetUs = ntp.syncs ? int32_t(constrain(diff, (int64_t)INT32_MIN, (int64_t)INT32_MAX)) : 0;
  ntp.syncs++;
  ntp.lastUs = esp_timer_get_time();
  portEXIT_CRITICAL(&ntpMux);
  sntp_set_sync_mode(SNTP_SYNC_MODE_SMOOTH);  // no jumps from now on: the time on the screen and in the log runs evenly
}

static void ntpStart() {
  if (sntp_enabled()) sntp_stop();
  sntp_set_time_sync_notification_cb(onNtpSync);
  sntp_set_sync_mode(SNTP_SYNC_MODE_IMMED);  // the first sync sets the clock at once
  configTzTime(TIME_ZONE, "pool.ntp.org", "time.google.com");
}

static void clockText(char* time, size_t timeSize, char* date, size_t dateSize) {
  time_t now = ::time(nullptr);
  struct tm t;
  localtime_r(&now, &t);
  strftime(time, timeSize, "%H:%M:%S", &t);
  strftime(date, dateSize, "%d.%m.%Y", &t);
}

String clockDetails() {
  char time[16], date[16];
  clockText(time, sizeof time, date, sizeof date);
  return String(time) + "  " + date;
}

// ---------------- HTTP ----------------
// The server from ESP-IDF and not WebServer from Arduino: that one keeps one client at a time and waits 5 s for a silent
// connection, and browsers open those in advance. This one serves several connections and does not close them after an
// answer, so a lost packet does not cost a new connection (1–3 s).

extern const uint8_t PAGE_START[] asm("_binary_src_www_index_html_start");
extern const uint8_t PAGE_END[] asm("_binary_src_www_index_html_end");

static std::atomic<uint32_t> wifiDrops{0};  // how many times the network was lost since startup

static esp_err_t sendJson(httpd_req_t* req, const char* json, const char* code = HTTPD_200) {
  httpd_resp_set_status(req, code);
  httpd_resp_set_type(req, "application/json");
  httpd_resp_set_hdr(req, "Cache-Control", "no-store");
  return httpd_resp_sendstr(req, json);
}

static int imagesStored() {
  int n = 0;
  for (int i = 0; i < imageCount(); i++) n += *imageName(i) != 0;
  return n;
}

// A time that has not come yet is null.
static const char* usText(int64_t us, char (&text)[24]) {
  if (!us) return "null";
  snprintf(text, sizeof text, "%lld", (long long)us);
  return text;
}

static uint32_t figureId = 0;  // number of the last figure since startup, 0: there is none

// The figure of the scene, null on the other screens.
static void sceneText(char* text, size_t size) {
  const SceneState s = sceneState();
  const Screen screen = screenNow();
  if ((screen != Screen::Scene && screen != Screen::Guard) || !s.move) {
    strlcpy(text, "null", size);
    return;
  }
  char id[12] = "null", started[24], finished[24], entered[24], left[24];
  if (screen == Screen::Scene) snprintf(id, sizeof id, "%lu", (unsigned long)figureId);
  snprintf(text, size,
           "{\"figure\":%s,\"move\":%lu,\"moving\":%s,\"x\":%d,\"y\":%d,\"started_us\":%s,\"finished_us\":%s,"
           "\"entered_us\":%s,\"left_us\":%s,\"frames\":%lu,\"draw_us\":%lu}",
           id, (unsigned long)s.move, s.moving ? "true" : "false", s.x, s.y,
           usText(s.startedUs, started), usText(s.finishedUs, finished), usText(s.enteredUs, entered),
           usText(s.leftUs, left), (unsigned long)s.frames, (unsigned long)s.drawUs);
}

// What the Guard screen shows: who and when.
static void guardText(char* text, size_t size) {
  char who[PACK_NAME];
  const GuardState g = guardState();
  const int scenes = guardScenes();
  if (screenNow() != Screen::Guard || !scenes || g.pack != guardPack()) {
    strlcpy(text, "null", size);
    return;
  }
  if (!guardName(g.scene, who, sizeof who)) strlcpy(who, "dark", sizeof who);
  snprintf(text, size, "{\"pack\":%lu,\"scene\":%d,\"who\":\"%s\",\"here\":%s,\"in_s\":%lu,\"repeat\":%s}",
           (unsigned long)g.pack, g.scene, who, g.here ? "true" : "false", (unsigned long)((g.nextMs + 999) / 1000),
           g.repeat ? "true" : "false");
}

static esp_err_t sendStatus(httpd_req_t* req, const char* code = HTTPD_200) {
  char time[16], date[16], picture[IMAGE_NAME_SIZE + 4] = "null", sent[12] = "null", temp[8] = "null", json[2048];
  char scene[384], guard[128], raised[24], lowered[24];
  sceneText(scene, sizeof scene);
  guardText(guard, sizeof guard);
  const Signal signal = signalNow();
  clockText(time, sizeof time, date, sizeof date);
  const float celsius = chipTemp();
  if (!isnan(celsius)) snprintf(temp, sizeof temp, "%.1f", celsius);
  const esp_partition_t* slot = esp_ota_get_running_partition();
  const NtpState ns = ntpState();
  const Screen screen = screenNow();
  const SdTest sd = sdTestState();
  if (screen == Screen::Picture || screen == Screen::Coco || screen == Screen::Scene)
    snprintf(picture, sizeof picture, "\"%s\"", pictureName(pictureNow()));
  if ((screen == Screen::Picture || screen == Screen::Scene) && pictureNow() == SENT_PICTURE)
    snprintf(sent, sizeof sent, "%lu", (unsigned long)sentId());
  snprintf(json, sizeof json,
           "{\"screen\":\"%s\",\"picture\":%s,\"sent\":%s,\"scene\":%s,\"coco_interval_s\":%d,\"brightness\":%d,"
           "\"guard\":%s,\"guard_interval_s\":%d,\"guard_scenes\":%d,"
           "\"signal\":{\"on\":%s,\"raised_us\":%s,\"lowered_us\":%s},"
           "\"time\":\"%s\",\"date\":\"%s\",\"time_us\":%lld,\"synced\":%s,\"ntp_age_s\":%ld,\"ntp_offset_us\":%ld,"
           "\"ip\":\"%s\",\"rssi\":%d,\"wifi_channel\":%d,\"wifi_drops\":%lu,"
           "\"firmware\":\"%s\",\"built\":\"%s\",\"uptime_s\":%lu,\"reset\":\"%s\","
           "\"cpu\":[%d,%d],\"chip_temp_c\":%s,"
           "\"heap\":%u,\"heap_min\":%u,\"heap_total\":%u,\"psram\":%u,\"psram_total\":%u,"
           "\"app_size\":%u,\"app_slot\":\"%s\",\"app_slot_size\":%u,\"flash_total\":%u,"
           "\"images\":%d,\"sd_test\":{\"state\":\"%s\",\"report\":\"%s\"}}",
           SCREEN_NAMES[int(screen)], picture, sent, scene, cocoInterval(), backlight(), guard,
           guardInterval(), guardScenes(), signal.on ? "true" : "false",
           usText(signal.raisedUs, raised), usText(signal.loweredUs, lowered), time, date, (long long)clockUs(),
           ns.syncs ? "true" : "false", ntpAge(ns), (long)ns.offsetUs, WiFi.localIP().toString().c_str(),
           WiFi.RSSI(), int(WiFi.channel()), (unsigned long)wifiDrops, FIRMWARE_VERSION, FIRMWARE_BUILT,
           (unsigned long)(millis() / 1000), resetReason(), cpuLoad(0), cpuLoad(1), temp, (unsigned)ESP.getFreeHeap(),
           (unsigned)ESP.getMinFreeHeap(), (unsigned)ESP.getHeapSize(), (unsigned)ESP.getFreePsram(),
           (unsigned)ESP.getPsramSize(), (unsigned)appSize(), slot->label, (unsigned)slot->size,
           (unsigned)ESP.getFlashChipSize(), imagesStored(), SD_TEST_NAMES[int(sd)], sd == SdTest::Running ? "" : sdTestReport());
  return sendJson(req, json, code);
}

// The last measuring frame that is already on the display, or the place of the figure. Separate from /api/status: the page asks for it several
// times a second, and the answer must cost the board as little as possible.
static esp_err_t onLive(httpd_req_t* req) {
  char frame[176] = "null", scene[384], json[704];
  sceneText(scene, sizeof scene);
  const Screen screen = screenNow();
  const uint32_t next = shownNext.load(std::memory_order_acquire);
  if (screen == Screen::Measure && next) {
    const uint32_t n = next - 1, tag = n % TAG_COUNT;
    const ShownFrame f = shown[n % SHOWN_CAP];
    snprintf(frame, sizeof frame,
             "{\"frame\":%lu,\"tag\":%lu,\"code\":\"%09llx\",\"shown_us\":%lld,\"draw_us\":%lu,\"synced\":%s}",
             (unsigned long)n, (unsigned long)tag, (unsigned long long)TAG_CODES[tag], (long long)f.us,
             (unsigned long)f.drawUs, f.synced ? "true" : "false");
  }
  snprintf(json, sizeof json, "{\"screen\":\"%s\",\"time_us\":%lld,\"measure\":%s,\"scene\":%s}",
           SCREEN_NAMES[int(screen)], (long long)clockUs(), frame, scene);
  return sendJson(req, json);
}

static esp_err_t sendError(httpd_req_t* req, const char* text) {
  httpd_resp_set_status(req, HTTPD_400);
  httpd_resp_set_type(req, "text/plain; charset=utf-8");
  return httpd_resp_sendstr(req, text);
}

// The command is accepted, but the screen is still busy: 202 and the state as it is.
static esp_err_t sendDone(httpd_req_t* req, bool done) { return sendStatus(req, done ? HTTPD_200 : "202 Accepted"); }

static bool query(httpd_req_t* req, const char* key, char* value, size_t size) {
  char q[128];
  return httpd_req_get_url_query_str(req, q, sizeof q) == ESP_OK &&
         httpd_query_key_value(q, key, value, size) == ESP_OK;
}

static bool queryNumber(httpd_req_t* req, const char* key, long& value) {
  char v[16], *end;
  if (!query(req, key, v, sizeof v)) return false;
  const long n = strtol(v, &end, 10);
  if (end == v || *end) return false;
  value = n;
  return true;
}

static esp_err_t onPage(httpd_req_t* req) {
  httpd_resp_set_type(req, "text/html; charset=utf-8");
  httpd_resp_set_hdr(req, "Cache-Control", "no-cache");
  return httpd_resp_send(req, (const char*)PAGE_START, PAGE_END - PAGE_START);
}

static esp_err_t onStatus(httpd_req_t* req) { return sendStatus(req); }

static esp_err_t onScreen(httpd_req_t* req) {
  char name[IMAGE_NAME_SIZE];
  if (query(req, "name", name, sizeof name)) {
    for (int i = 0; i < int(sizeof SCREEN_NAMES / sizeof SCREEN_NAMES[0]); i++)
      if (!strcmp(name, SCREEN_NAMES[i]) && Screen(i) != Screen::Picture && Screen(i) != Screen::Scene)
        return sendDone(req, showScreen(Screen(i)));
    for (int i = 0; i < PICTURE_COUNT; i++)
      if (!strcmp(name, PICTURES[i])) return sendDone(req, showScreen(Screen::Picture, i));
    const int image = findImage(name);
    if (image >= 0) return sendDone(req, showScreen(Screen::Picture, PICTURE_COUNT + image));
  }
  return sendError(req,
                   "name: menu, measure, coco, guard, service, calibrate "
                   "or a picture: red, green, blue, white, black, bars, gradients, grid, tags "
                   "or a name from /api/images\n");
}

static esp_err_t onBrightness(httpd_req_t* req) {
  long percent;
  if (!queryNumber(req, "percent", percent) || percent < 1 || percent > 100)
    return sendError(req, "percent: an integer from 1 to 100\n");
  setBacklight(percent);
  return sendStatus(req);
}

static esp_err_t onCocoInterval(httpd_req_t* req) {
  long seconds;
  if (!queryNumber(req, "seconds", seconds) || seconds < 1 || seconds > COCO_INTERVAL_MAX)
    return sendError(req, "seconds: an integer from 1 to 3600\n");
  setCocoInterval(seconds);
  return sendStatus(req);
}

static esp_err_t onGuardInterval(httpd_req_t* req) {
  long seconds;
  if (!queryNumber(req, "seconds", seconds) || seconds < GUARD_INTERVAL_MIN || seconds > GUARD_INTERVAL_MAX)
    return sendError(req, "seconds: an integer from 1 to 3600\n");
  setGuardInterval(seconds);
  return sendStatus(req);
}

// scene=all: all of them in turn. A number: only this one, again and again; with repeat=0 the circle goes on from it.
static esp_err_t onGuardScene(httpd_req_t* req) {
  char all[8];
  long scene = -1, repeat = 1;
  const int scenes = guardScenes();
  if (query(req, "scene", all, sizeof all) && !strcmp(all, "all")) repeat = 0;
  else if (!scenes || !queryNumber(req, "scene", scene) || scene < 0 || scene > scenes)
    return sendError(req, "scene: all or a number from 0 to guard_scenes from /api/status, the last one is darkness\n");
  queryNumber(req, "repeat", repeat);
  return sendDone(req, showGuardScene(scene, scene >= 0 && repeat));
}

static esp_err_t onSignal(httpd_req_t* req) {
  long ms;
  if (!queryNumber(req, "ms", ms) || ms < 0 || ms > 300000)
    return sendError(req, "ms: an integer from 0 (lower it now) to 300000\n");
  signalFor(ms);
  return sendStatus(req);
}

static esp_err_t onSdTest(httpd_req_t* req) { return sendDone(req, startSdTest()); }

static esp_err_t onRestart(httpd_req_t* req) {
  const esp_err_t err = sendStatus(req);
  requestRestart();
  return err;
}

// ---------------- COCO pictures COCO ----------------

static char buf[4096];  // for long answers: there is only one server task

static esp_err_t onImages(httpd_req_t* req) {
  httpd_resp_set_type(req, "application/json");
  httpd_resp_set_hdr(req, "Cache-Control", "no-store");
  int len = snprintf(buf, sizeof buf, "{\"free\":%u,\"total\":%u,\"images\":[", (unsigned)imagesFree(),
                     (unsigned)imagesTotal());
  const char* comma = "";
  for (int i = 0; i < imageCount(); i++) {
    if (!*imageName(i)) continue;
    len += snprintf(buf + len, sizeof buf - len, "%s{\"name\":\"%s\",\"bytes\":%u}", comma, imageName(i),
                    (unsigned)imageBytes(i));
    comma = ",";
    if (len > int(sizeof buf) - 100) {
      if (httpd_resp_send_chunk(req, buf, len) != ESP_OK) return ESP_FAIL;  // the client has left
      len = 0;
    }
  }
  len += snprintf(buf + len, sizeof buf - len, "]}");
  if (httpd_resp_send_chunk(req, buf, len) != ESP_OK) return ESP_FAIL;
  return httpd_resp_send_chunk(req, nullptr, 0);
}

static int queryImage(httpd_req_t* req) {
  char name[IMAGE_NAME_SIZE];
  return query(req, "name", name, sizeof name) ? findImage(name) : -1;
}

static esp_err_t onImage(httpd_req_t* req) {
  size_t size;
  uint8_t* jpg = loadImage(queryImage(req), size);
  if (!jpg) return sendError(req, "name: a name from /api/images\n");
  httpd_resp_set_type(req, "image/jpeg");
  httpd_resp_set_hdr(req, "Cache-Control", "max-age=86400");  // thumbnails on the page
  const esp_err_t err = httpd_resp_send(req, (const char*)jpg, size);
  free(jpg);
  return err;
}

// The name becomes a file name and gets into JSON, so only letters, digits and hyphens.
static bool imageNameOk(const char* name) {
  for (const char* c = name; *c; c++)
    if (!isalnum((unsigned char)*c) && *c != '-') return false;
  for (const char* s : SCREEN_NAMES)
    if (!strcmp(name, s)) return false;
  for (const char* p : PICTURES)
    if (!strcmp(name, p)) return false;
  return *name;
}

// The file from the request, req->content_len bytes; return the memory with free(). nullptr: it did not fit or did not come
// whole, the answer is already sent, its result is in answer.
static uint8_t* receiveFile(httpd_req_t* req, esp_err_t& answer) {
  const size_t size = req->content_len;
  uint8_t* data = size && size <= 256 * 1024 ? (uint8_t*)ps_malloc(size) : nullptr;
  if (!data) {
    answer = sendError(req, size && size <= 256 * 1024 ? "out of memory\n" : "request body: a file up to 256 KB\n");
    return nullptr;
  }
  size_t got = 0;
  for (int quiet = 0; got < size && quiet < 5;) {  // up to 10 s of silence: Wi-Fi losses
    const int n = httpd_req_recv(req, (char*)data + got, size - got);
    if (n == HTTPD_SOCK_ERR_TIMEOUT) {
      quiet++;
    } else if (n <= 0) {
      break;
    } else {
      got += n;
      quiet = 0;
    }
  }
  if (got == size) return data;
  free(data);
  answer = ESP_FAIL;  // the connection will be closed
  return nullptr;
}

// The name and the JPEG from the request. nullptr: as above.
static uint8_t* receiveJpeg(httpd_req_t* req, char (&name)[IMAGE_NAME_SIZE], esp_err_t& answer) {
  if (!query(req, "name", name, sizeof name) || !imageNameOk(name)) {
    answer = sendError(req, "name: up to 31 Latin letters, digits or hyphens; screen names are taken\n");
    return nullptr;
  }
  uint8_t* jpg = receiveFile(req, answer);
  int w = 0, h = 0;
  if (!jpg || (imageSize(jpg, req->content_len, w, h) && w <= 320 && h <= 480)) return jpg;
  free(jpg);
  answer = sendError(req, "an ordinary (not progressive) JPEG is needed, width up to 320, height up to 480\n");
  return nullptr;
}

static esp_err_t onImageSave(httpd_req_t* req) {
  char name[IMAGE_NAME_SIZE];
  esp_err_t answer;
  uint8_t* jpg = receiveJpeg(req, name, answer);
  if (!jpg) return answer;
  const bool saved = saveImage(name, jpg, req->content_len);
  free(jpg);
  return saved ? sendStatus(req) : sendError(req, "could not be saved: most likely out of space, see free in /api/images\n");
}

// Show the picture that was sent and do not save it: this way a set can be of any size, and the flash does not wear out.
static esp_err_t onShow(httpd_req_t* req) {
  char name[IMAGE_NAME_SIZE];
  esp_err_t answer;
  uint8_t* jpg = receiveJpeg(req, name, answer);
  if (!jpg) return answer;
  keepSent(name, jpg, req->content_len);
  if (!showScreen(Screen::Picture, SENT_PICTURE)) return sendDone(req, false);
  return pictureOk() ? sendStatus(req) : sendError(req, "this JPEG could not be read: the file is damaged\n");
}

// The last picture that was sent: for the live view on the page.
static esp_err_t onSent(httpd_req_t* req) {
  size_t size;
  uint8_t* jpg = loadSent(size);
  if (!jpg) return sendError(req, "no pictures have been sent yet\n");
  httpd_resp_set_type(req, "image/jpeg");
  httpd_resp_set_hdr(req, "Cache-Control", "no-store");
  const esp_err_t err = httpd_resp_send(req, (const char*)jpg, size);
  free(jpg);
  return err;
}

// ---------------- the scene ----------------

static uint8_t* figurePng = nullptr;  // the file as it was sent: for the live view on the page
static size_t figureSize = 0;

// The figure for the next moves. It is not on the screen until it moves.
static esp_err_t onFigure(httpd_req_t* req) {
  esp_err_t answer;
  uint8_t* png = receiveFile(req, answer);
  if (!png) return answer;
  Figure* figure = readFigure(png, req->content_len);
  if (!figure) {
    free(png);
    return sendError(req, "a PNG is needed, width up to 320, height up to 368\n");
  }
  free(figurePng);
  figurePng = png;
  figureSize = req->content_len;
  figureId++;
  return sendDone(req, setFigure(figure));
}

static esp_err_t onFigureFile(httpd_req_t* req) {
  if (!figurePng) return sendError(req, "no figure has been sent yet\n");
  httpd_resp_set_type(req, "image/png");
  httpd_resp_set_hdr(req, "Cache-Control", "no-store");
  return httpd_resp_send(req, (const char*)figurePng, figureSize);
}

static esp_err_t onMove(httpd_req_t* req) {
  long x, y, ms, x0 = 0, y0 = 0;
  auto inside = [](long v) { return v >= -1000 && v <= 1000; };
  const bool from = queryNumber(req, "from_x", x0) && queryNumber(req, "from_y", y0);
  if (!queryNumber(req, "x", x) || !queryNumber(req, "y", y) || !queryNumber(req, "ms", ms) || ms < 0 || ms > 600000 ||
      !inside(x) || !inside(y) || !inside(x0) || !inside(y0))
    return sendError(req, "x, y: where to, ms: how long, from 0 to 600000; from_x, from_y: where from, if not from its place\n");
  if (!sentId()) return sendError(req, "send the background first: /api/show\n");
  if (!figureId) return sendError(req, "send the figure first: /api/figure\n");
  if (!from && (screenNow() != Screen::Scene || !sceneState().move))
    return sendError(req, "the figure is not on the screen yet: from_x and from_y are needed\n");
  return sendDone(req, moveFigure({from, int(x0), int(y0), int(x), int(y), uint32_t(ms)}));
}

// ---------------- the scenes of the Guard screen ----------------

static esp_err_t onGuardSave(httpd_req_t* req) {
  esp_err_t answer;
  uint8_t* data = receiveFile(req, answer);
  if (!data) return answer;
  const char* wrong = saveGuard(data, req->content_len);
  return wrong ? sendError(req, wrong) : sendStatus(req);
}

// Without parameters: who comes in every scene. With them: a room or who comes into it, for the live view on the page.
static esp_err_t onGuardFile(httpd_req_t* req) {
  if (!httpd_req_get_url_query_len(req)) {
    char who[PACK_NAME], text[PACK_MAX * (PACK_NAME + 3) + 32] = "{\"scenes\":[";
    for (int i = 0; guardName(i, who, sizeof who); i++) {
      strlcat(text, i ? ",\"" : "\"", sizeof text);
      strlcat(text, who, sizeof text);
      strlcat(text, "\"", sizeof text);
    }
    strlcat(text, "]}", sizeof text);
    return sendJson(req, text);
  }
  long scene;
  char part[8];
  size_t size = 0;
  const bool figure = query(req, "part", part, sizeof part) && !strcmp(part, "figure");
  uint8_t* data = queryNumber(req, "scene", scene) ? guardFile(scene, figure, size) : nullptr;
  if (!data) return sendError(req, "scene: a number below guard_scenes from /api/status; part: room or figure\n");
  httpd_resp_set_type(req, figure ? "image/png" : "image/jpeg");
  httpd_resp_set_hdr(req, "Cache-Control", "no-store");
  const esp_err_t err = httpd_resp_send(req, (const char*)data, size);
  free(data);
  return err;
}

static esp_err_t onImageRemove(httpd_req_t* req) {
  return removeImage(queryImage(req)) ? sendStatus(req) : sendError(req, "name: a name from /api/images\n");
}

// The log of what was shown: from is the first frame (the oldest by default), limit is how many (up to 5000).
// The next request has from equal to the number of the last received frame plus one.
static esp_err_t onFrames(httpd_req_t* req) {
  const uint32_t session = measureSession, next = shownNext.load(std::memory_order_acquire);
  const uint32_t first = next > SHOWN_KEEP ? next - SHOWN_KEEP : 0;
  long from = first, limit = 1000;
  queryNumber(req, "from", from);
  queryNumber(req, "limit", limit);
  from = constrain(from, (long)first, (long)next);
  const uint32_t end = from + min(constrain(limit, 0L, 5000L), long(next - from));
  const NtpState ns = ntpState();

  int len = snprintf(buf, sizeof buf,
                     "{\"session\":\"%08lx\",\"running\":%s,\"period_ms\":%d,\"tag_family\":\"tag36h11\","
                     "\"tag_count\":%d,\"first\":%lu,\"next\":%lu,"
                     "\"ntp\":{\"syncs\":%lu,\"age_s\":%ld,\"offset_us\":%ld},"
                     "\"columns\":[\"frame\",\"tag\",\"shown_us\",\"draw_us\",\"synced\"],\"frames\":[",
                     (unsigned long)session, screenNow() == Screen::Measure ? "true" : "false", MEASURE_PERIOD_MS,
                     TAG_COUNT, (unsigned long)first, (unsigned long)next, (unsigned long)ns.syncs, ntpAge(ns),
                     (long)ns.offsetUs);
  httpd_resp_set_type(req, "application/json");
  for (uint32_t n = from; n < end && measureSession == session; n++) {
    const ShownFrame& f = shown[n % SHOWN_CAP];
    len += snprintf(buf + len, sizeof buf - len, "%s[%lu,%lu,%lld,%lu,%d]", n == from ? "" : ",", (unsigned long)n,
                    (unsigned long)(n % TAG_COUNT), (long long)f.us, (unsigned long)f.drawUs, f.synced);
    if (len > int(sizeof buf) - 100) {
      if (httpd_resp_send_chunk(req, buf, len) != ESP_OK) return ESP_FAIL;  // the client has left
      len = 0;
    }
  }
  len += snprintf(buf + len, sizeof buf - len, "]}");
  if (httpd_resp_send_chunk(req, buf, len) != ESP_OK) return ESP_FAIL;
  return httpd_resp_send_chunk(req, nullptr, 0);
}

static void httpBegin() {
  httpd_config_t cfg = HTTPD_DEFAULT_CONFIG();
  cfg.core_id = 0;  // the Measure screen is drawn on core 1
  cfg.stack_size = 8192;
  cfg.max_open_sockets = 8;
  cfg.max_uri_handlers = 24;
  cfg.lru_purge_enable = true;  // no room: close the oldest connection instead of refusing the new one
  cfg.recv_wait_timeout = 2;
  cfg.send_wait_timeout = 3;
  httpd_handle_t server = nullptr;
  if (httpd_start(&server, &cfg) != ESP_OK) {
    Serial.println("HTTP: start failed");
    return;
  }
  static const httpd_uri_t routes[] = {
      {"/", HTTP_GET, onPage, nullptr},
      {"/api/status", HTTP_GET, onStatus, nullptr},
      {"/api/live", HTTP_GET, onLive, nullptr},
      {"/api/frames", HTTP_GET, onFrames, nullptr},
      {"/api/screen", HTTP_POST, onScreen, nullptr},
      {"/api/brightness", HTTP_POST, onBrightness, nullptr},
      {"/api/coco_interval", HTTP_POST, onCocoInterval, nullptr},
      {"/api/images", HTTP_GET, onImages, nullptr},
      {"/api/image", HTTP_GET, onImage, nullptr},
      {"/api/image", HTTP_POST, onImageSave, nullptr},
      {"/api/image", HTTP_DELETE, onImageRemove, nullptr},
      {"/api/show", HTTP_POST, onShow, nullptr},
      {"/api/show", HTTP_GET, onSent, nullptr},
      {"/api/figure", HTTP_POST, onFigure, nullptr},
      {"/api/figure", HTTP_GET, onFigureFile, nullptr},
      {"/api/move", HTTP_POST, onMove, nullptr},
      {"/api/signal", HTTP_POST, onSignal, nullptr},
      {"/api/guard", HTTP_POST, onGuardSave, nullptr},
      {"/api/guard", HTTP_GET, onGuardFile, nullptr},
      {"/api/guard_interval", HTTP_POST, onGuardInterval, nullptr},
      {"/api/guard_scene", HTTP_POST, onGuardScene, nullptr},
      {"/api/sd_test", HTTP_POST, onSdTest, nullptr},
      {"/api/restart", HTTP_POST, onRestart, nullptr},
  };
  for (const auto& r : routes) httpd_register_uri_handler(server, &r);
}

// ---------------- Wi-Fi and firmware over the air ----------------

// The new firmware stays only if it has come online (see netLoop). Otherwise the bootloader brings back the previous one
// after a restart: the board is in a closed case, its USB is out of reach.
extern "C" bool verifyRollbackLater() { return true; }

void netBegin() {
  WiFi.setHostname(OTA_HOSTNAME);
  WiFi.mode(WIFI_STA);
  WiFi.setSleep(false);  // with sleep the answers come up to hundreds of ms late, and the clock drifts by as much
  // Without 802.11n: with it this board lost 15–45 % of packets (signal −43 dBm, the camera next to it loses none), with
  // 11g not a single one. 54 Mbit/s is more than enough here.
  esp_wifi_set_protocol(WIFI_IF_STA, WIFI_PROTOCOL_11B | WIFI_PROTOCOL_11G);
  WiFi.begin(WIFI_SSID, WIFI_PASS);
  Serial.printf("Wi-Fi: connecting to \"%s\"\n", WIFI_SSID);
  httpBegin();

  ArduinoOTA.setHostname(OTA_HOSTNAME);
  if (strlen(OTA_PASSWORD)) ArduinoOTA.setPassword(OTA_PASSWORD);
  ArduinoOTA.setTimeout(5000);  // a pause in the transfer of up to 20 s (four waits): with 1 s, Wi-Fi losses used to break it off
  ArduinoOTA.onStart([]() {
    Serial.println("OTA: start");
    otaBegin();
  });
  ArduinoOTA.onProgress([](unsigned done, unsigned total) { otaProgress(total ? done * 100ULL / total : 0); });
  ArduinoOTA.onEnd([]() {
    Serial.println("OTA: done, rebooting");
    otaEnd();
  });
  ArduinoOTA.onError([](ota_error_t err) {
    static const char* names[] = {"auth failed", "begin failed", "connect failed", "receive failed", "end failed"};
    const char* why = err <= OTA_END_ERROR ? names[err] : "unknown";
    Serial.printf("OTA: error %u (%s)\n", err, why);
    otaEnd(why);
  });
}

void netLoop() {
  static bool started = false, online = false;
  static uint32_t lostAt = 0;
  if (WiFi.status() != WL_CONNECTED) {
    if (online) wifiDrops++;
    if (online || !lostAt) lostAt = millis() | 1;
    online = false;
    if (millis() - lostAt > 20000) {  // the Arduino core reconnects by itself, but not after every error
      Serial.println("Wi-Fi: retry");
      WiFi.reconnect();
      lostAt = millis() | 1;
    }
    return;
  }
  if (!online) {
    online = true;
    Serial.printf("Wi-Fi: %s, http://%s.local/\n", WiFi.localIP().toString().c_str(), OTA_HOSTNAME);
    if (!clockSynced()) ntpStart();
  }
  if (!started) {
    started = true;
    ArduinoOTA.begin();
    esp_ota_mark_app_valid_cancel_rollback();
  }
  ArduinoOTA.handle();
}

String netStatus() { return WiFi.status() == WL_CONNECTED ? WiFi.localIP().toString() : "Wi-Fi: connecting..."; }

String netDetails() {
  if (WiFi.status() != WL_CONNECTED) return String("connecting to ") + WIFI_SSID;
  return String(WIFI_SSID) + ", " + WiFi.RSSI() + " dBm";
}

#endif
