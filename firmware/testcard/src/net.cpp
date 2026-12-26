// Сеть: Wi-Fi, часы по NTP, прошивка по воздуху, веб-страница и HTTP API.
// Без src/secrets.h собирается пустой: экран работает сам по себе.
#include <sys/time.h>

#include "app.h"
#include "pins.h"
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
String netStatus() { return "Wi-Fi off (no secrets.h)"; }
String netDetails() { return netStatus(); }
String clockDetails() { return "not set"; }
bool clockSynced() { return false; }

#else

#include <ArduinoOTA.h>
#include <WiFi.h>
#include <esp_http_server.h>
#include <esp_ota_ops.h>
#include <esp_sntp.h>
#include <esp_wifi.h>
#include <time.h>

// ---------------- часы ----------------

struct NtpState {
  uint32_t syncs = 0;    // сколько раз сверились; 0 — времени верить нельзя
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

bool clockSynced() { return ntpState().syncs > 0; }

static long ntpAge(const NtpState& s) {
  return s.syncs ? long((esp_timer_get_time() - s.lastUs) / 1000000) : -1;
}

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

static void ntpStart() {
  if (sntp_enabled()) sntp_stop();
  sntp_set_time_sync_notification_cb(onNtpSync);
  sntp_set_sync_mode(SNTP_SYNC_MODE_IMMED);  // первая сверка ставит часы сразу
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
  const NtpState s = ntpState();
  if (!s.syncs) return "waiting for the time from the network";
  char time[16], date[16], out[64];
  clockText(time, sizeof time, date, sizeof date);
  snprintf(out, sizeof out, "%s  %s, checked %ld s ago", time, date, ntpAge(s));
  return out;
}

// ---------------- HTTP ----------------
// Сервер из ESP-IDF, а не WebServer из Arduino: тот держит одного клиента за раз и ждёт молчащее
// соединение 5 с, а браузер открывает такие заранее. Этот обслуживает несколько соединений и не
// закрывает их после ответа, поэтому потерянный пакет не стоит нового подключения (1–3 с).

extern const uint8_t PAGE_START[] asm("_binary_src_www_index_html_start");
extern const uint8_t PAGE_END[] asm("_binary_src_www_index_html_end");

static std::atomic<uint32_t> wifiDrops{0};  // сколько раз пропадала сеть с запуска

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

static esp_err_t sendStatus(httpd_req_t* req, const char* code = HTTPD_200) {
  char time[16], date[16], picture[IMAGE_NAME_SIZE + 4] = "null", sent[12] = "null", temp[8] = "null", json[1280];
  clockText(time, sizeof time, date, sizeof date);
  const float celsius = chipTemp();
  if (!isnan(celsius)) snprintf(temp, sizeof temp, "%.1f", celsius);
  const esp_partition_t* slot = esp_ota_get_running_partition();
  const NtpState ns = ntpState();
  const Screen screen = screenNow();
  const SdTest sd = sdTestState();
  if (screen == Screen::Picture || screen == Screen::Coco)
    snprintf(picture, sizeof picture, "\"%s\"", pictureName(pictureNow()));
  if (screen == Screen::Picture && pictureNow() == SENT_PICTURE)
    snprintf(sent, sizeof sent, "%lu", (unsigned long)sentId());
  snprintf(json, sizeof json,
           "{\"screen\":\"%s\",\"picture\":%s,\"sent\":%s,\"coco_interval_s\":%d,\"brightness\":%d,"
           "\"time\":\"%s\",\"date\":\"%s\",\"time_us\":%lld,\"synced\":%s,\"ntp_age_s\":%ld,\"ntp_offset_us\":%ld,"
           "\"ip\":\"%s\",\"rssi\":%d,\"wifi_channel\":%d,\"wifi_drops\":%lu,"
           "\"firmware\":\"%s\",\"built\":\"%s\",\"uptime_s\":%lu,\"reset\":\"%s\","
           "\"cpu\":[%d,%d],\"chip_temp_c\":%s,"
           "\"heap\":%u,\"heap_min\":%u,\"heap_total\":%u,\"psram\":%u,\"psram_total\":%u,"
           "\"app_size\":%u,\"app_slot\":\"%s\",\"app_slot_size\":%u,\"flash_total\":%u,"
           "\"images\":%d,\"sd_test\":{\"state\":\"%s\",\"report\":\"%s\"}}",
           SCREEN_NAMES[int(screen)], picture, sent, cocoInterval(), backlight(), time, date, (long long)clockUs(),
           ns.syncs ? "true" : "false", ntpAge(ns), (long)ns.offsetUs, WiFi.localIP().toString().c_str(),
           WiFi.RSSI(), int(WiFi.channel()), (unsigned long)wifiDrops, FIRMWARE_VERSION, FIRMWARE_BUILT,
           (unsigned long)(millis() / 1000), resetReason(), cpuLoad(0), cpuLoad(1), temp, (unsigned)ESP.getFreeHeap(),
           (unsigned)ESP.getMinFreeHeap(), (unsigned)ESP.getHeapSize(), (unsigned)ESP.getFreePsram(),
           (unsigned)ESP.getPsramSize(), (unsigned)appSize(), slot->label, (unsigned)slot->size,
           (unsigned)ESP.getFlashChipSize(), imagesStored(), SD_TEST_NAMES[int(sd)], sd == SdTest::Running ? "" : sdTestReport());
  return sendJson(req, json, code);
}

// Последний кадр измерения, который уже на дисплее. Отдельно от /api/status: страница спрашивает его
// несколько раз в секунду, и ответ должен стоить плате как можно меньше.
static esp_err_t onLive(httpd_req_t* req) {
  char frame[176] = "null", json[288];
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
  snprintf(json, sizeof json, "{\"screen\":\"%s\",\"time_us\":%lld,\"measure\":%s}", SCREEN_NAMES[int(screen)],
           (long long)clockUs(), frame);
  return sendJson(req, json);
}

static esp_err_t sendError(httpd_req_t* req, const char* text) {
  httpd_resp_set_status(req, HTTPD_400);
  httpd_resp_set_type(req, "text/plain; charset=utf-8");
  return httpd_resp_sendstr(req, text);
}

// Команда принята, но экран ещё занят: 202 и состояние, какое есть.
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
      if (!strcmp(name, SCREEN_NAMES[i]) && Screen(i) != Screen::Picture)
        return sendDone(req, showScreen(Screen(i)));
    for (int i = 0; i < PICTURE_COUNT; i++)
      if (!strcmp(name, PICTURES[i])) return sendDone(req, showScreen(Screen::Picture, i));
    const int image = findImage(name);
    if (image >= 0) return sendDone(req, showScreen(Screen::Picture, PICTURE_COUNT + image));
  }
  return sendError(req,
                   "name: menu, measure, coco, service, calibrate "
                   "или картинка: red, green, blue, white, black, bars, gradients, grid "
                   "или имя из /api/images\n");
}

static esp_err_t onBrightness(httpd_req_t* req) {
  long percent;
  if (!queryNumber(req, "percent", percent) || percent < 1 || percent > 100)
    return sendError(req, "percent: целое число от 1 до 100\n");
  setBacklight(percent);
  return sendStatus(req);
}

static esp_err_t onCocoInterval(httpd_req_t* req) {
  long seconds;
  if (!queryNumber(req, "seconds", seconds) || seconds < 1 || seconds > COCO_INTERVAL_MAX)
    return sendError(req, "seconds: целое число от 1 до 3600\n");
  setCocoInterval(seconds);
  return sendStatus(req);
}

static esp_err_t onSdTest(httpd_req_t* req) { return sendDone(req, startSdTest()); }

static esp_err_t onRestart(httpd_req_t* req) {
  const esp_err_t err = sendStatus(req);
  requestRestart();
  return err;
}

// ---------------- картинки COCO ----------------

static char buf[4096];  // для длинных ответов: задача сервера одна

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
      if (httpd_resp_send_chunk(req, buf, len) != ESP_OK) return ESP_FAIL;  // клиент ушёл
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
  if (!jpg) return sendError(req, "name: имя из /api/images\n");
  httpd_resp_set_type(req, "image/jpeg");
  httpd_resp_set_hdr(req, "Cache-Control", "max-age=86400");  // миниатюры на странице
  const esp_err_t err = httpd_resp_send(req, (const char*)jpg, size);
  free(jpg);
  return err;
}

// Имя становится именем файла и попадает в JSON, поэтому только буквы, цифры и дефис.
static bool imageNameOk(const char* name) {
  for (const char* c = name; *c; c++)
    if (!isalnum((unsigned char)*c) && *c != '-') return false;
  for (const char* s : SCREEN_NAMES)
    if (!strcmp(name, s)) return false;
  for (const char* p : PICTURES)
    if (!strcmp(name, p)) return false;
  return *name;
}

// Имя и JPEG из запроса. nullptr — не подошли, ответ уже отправлен, его результат в answer.
static uint8_t* receiveJpeg(httpd_req_t* req, char (&name)[IMAGE_NAME_SIZE], esp_err_t& answer) {
  auto refuse = [&](const char* text) -> uint8_t* {
    answer = sendError(req, text);
    return nullptr;
  };
  if (!query(req, "name", name, sizeof name) || !imageNameOk(name))
    return refuse("name: до 31 латинской буквы, цифры или дефиса; имена экранов заняты\n");
  const size_t size = req->content_len;
  if (!size || size > 256 * 1024) return refuse("тело запроса: JPEG до 256 КБ\n");
  uint8_t* jpg = (uint8_t*)ps_malloc(size);
  if (!jpg) return refuse("не хватает памяти\n");
  size_t got = 0;
  for (int quiet = 0; got < size && quiet < 5;) {  // тишина до 10 с: потери Wi-Fi
    const int n = httpd_req_recv(req, (char*)jpg + got, size - got);
    if (n == HTTPD_SOCK_ERR_TIMEOUT) {
      quiet++;
    } else if (n <= 0) {
      break;
    } else {
      got += n;
      quiet = 0;
    }
  }
  int w = 0, h = 0;
  if (got == size && imageSize(jpg, size, w, h) && w <= 320 && h <= 480) return jpg;
  free(jpg);
  if (got == size) return refuse("нужен обычный (не прогрессивный) JPEG, ширина до 320, высота до 480\n");
  answer = ESP_FAIL;  // соединение закроется
  return nullptr;
}

static esp_err_t onImageSave(httpd_req_t* req) {
  char name[IMAGE_NAME_SIZE];
  esp_err_t answer;
  uint8_t* jpg = receiveJpeg(req, name, answer);
  if (!jpg) return answer;
  const bool saved = saveImage(name, jpg, req->content_len);
  free(jpg);
  return saved ? sendStatus(req) : sendError(req, "не записалось: скорее всего, кончилось место, см. free в /api/images\n");
}

// Показать присланную картинку и не сохранять: так набор может быть любого размера, а flash не изнашивается.
static esp_err_t onShow(httpd_req_t* req) {
  char name[IMAGE_NAME_SIZE];
  esp_err_t answer;
  uint8_t* jpg = receiveJpeg(req, name, answer);
  if (!jpg) return answer;
  keepSent(name, jpg, req->content_len);
  if (!showScreen(Screen::Picture, SENT_PICTURE)) return sendDone(req, false);
  return pictureOk() ? sendStatus(req) : sendError(req, "этот JPEG не прочитался: файл испорчен\n");
}

// Последняя присланная картинка: для живого вида на странице.
static esp_err_t onSent(httpd_req_t* req) {
  size_t size;
  uint8_t* jpg = loadSent(size);
  if (!jpg) return sendError(req, "картинок ещё не присылали\n");
  httpd_resp_set_type(req, "image/jpeg");
  httpd_resp_set_hdr(req, "Cache-Control", "no-store");
  const esp_err_t err = httpd_resp_send(req, (const char*)jpg, size);
  free(jpg);
  return err;
}

static esp_err_t onImageRemove(httpd_req_t* req) {
  return removeImage(queryImage(req)) ? sendStatus(req) : sendError(req, "name: имя из /api/images\n");
}

// Лог показа: from — с какого кадра (по умолчанию самый старый), limit — сколько (до 5000).
// Следующий запрос — с from, равным номеру последнего полученного кадра плюс один.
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
      if (httpd_resp_send_chunk(req, buf, len) != ESP_OK) return ESP_FAIL;  // клиент ушёл
      len = 0;
    }
  }
  len += snprintf(buf + len, sizeof buf - len, "]}");
  if (httpd_resp_send_chunk(req, buf, len) != ESP_OK) return ESP_FAIL;
  return httpd_resp_send_chunk(req, nullptr, 0);
}

static void httpBegin() {
  httpd_config_t cfg = HTTPD_DEFAULT_CONFIG();
  cfg.core_id = 0;  // экран Measure рисуется на ядре 1
  cfg.stack_size = 8192;
  cfg.max_open_sockets = 8;
  cfg.max_uri_handlers = 16;
  cfg.lru_purge_enable = true;  // места нет — закрыть самое давнее соединение, а не отказать новому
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
      {"/api/sd_test", HTTP_POST, onSdTest, nullptr},
      {"/api/restart", HTTP_POST, onRestart, nullptr},
  };
  for (const auto& r : routes) httpd_register_uri_handler(server, &r);
}

// ---------------- Wi-Fi и прошивка по воздуху ----------------

// Новая прошивка остаётся, только если вышла в сеть (см. netLoop). Иначе после перезагрузки
// загрузчик вернёт прежнюю: плата в закрытом корпусе, до USB не добраться.
extern "C" bool verifyRollbackLater() { return true; }

void netBegin() {
  WiFi.setHostname(OTA_HOSTNAME);
  WiFi.mode(WIFI_STA);
  WiFi.setSleep(false);  // со сном ответы приходят с задержкой до сотен мс, и часы уходят на столько же
  // Без 802.11n: с ним эта плата теряла 15–45 % пакетов (сигнал −43 дБм, у камеры рядом потерь нет), с 11g — ни
  // одного. 54 Мбит/с здесь с запасом.
  esp_wifi_set_protocol(WIFI_IF_STA, WIFI_PROTOCOL_11B | WIFI_PROTOCOL_11G);
  WiFi.begin(WIFI_SSID, WIFI_PASS);
  Serial.printf("Wi-Fi: connecting to \"%s\"\n", WIFI_SSID);
  httpBegin();

  ArduinoOTA.setHostname(OTA_HOSTNAME);
  if (strlen(OTA_PASSWORD)) ArduinoOTA.setPassword(OTA_PASSWORD);
  ArduinoOTA.setTimeout(5000);  // пауза в передаче до 20 с (четыре ожидания): с 1 с потери Wi-Fi её обрывали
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
    if (millis() - lostAt > 20000) {  // ядро Arduino переподключается само, но не после каждой ошибки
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
  return String(WIFI_SSID) + ", " + WiFi.localIP().toString() + ", " + WiFi.RSSI() + " dBm";
}

#endif
