/*
 * HTTP API камеры.
 *
 *   GET  /              страница просмотра
 *   GET  /stream        MJPEG (multipart/x-mixed-replace), до STREAM_MAX_CLIENTS зрителей
 *   GET  /capture       один кадр JPEG; ?dl=1 — скачать файлом
 *   GET  /api/status    состояние: поток, сеть, память
 *   GET  /api/settings  настройки и что можно менять (режимы, диапазоны)
 *   POST /api/settings  JSON с любыми полями из GET; применяется сразу и сохраняется в NVS
 *   POST /api/defaults  настройки по умолчанию
 *   POST /api/restart   перезагрузка
 */
#include "web.h"

#include <inttypes.h>
#include <stdatomic.h>
#include <string.h>
#include <sys/param.h>

#include "camera.h"
#include "cJSON.h"
#include "esp_app_desc.h"
#include "esp_chip_info.h"
#include "esp_heap_caps.h"
#include "esp_http_server.h"
#include "esp_log.h"
#include "esp_system.h"
#include "esp_timer.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "net.h"
#include "settings.h"

#define STREAM_MAX_CLIENTS 3
#define BOUNDARY           "p4camframe"

static const char *TAG = "web";

extern const char index_html_start[] asm("_binary_index_html_start");
extern const char index_html_end[] asm("_binary_index_html_end");

static atomic_int s_stream_clients;

/* ---------- помощники ---------- */

static esp_err_t send_json(httpd_req_t *req, cJSON *root)
{
    char *txt = cJSON_PrintUnformatted(root);
    cJSON_Delete(root);
    if (!txt) {
        return httpd_resp_send_500(req);
    }
    httpd_resp_set_type(req, "application/json");
    httpd_resp_set_hdr(req, "Cache-Control", "no-store");
    esp_err_t err = httpd_resp_sendstr(req, txt);
    free(txt);
    return err;
}

static cJSON *recv_json(httpd_req_t *req)
{
    if (req->content_len <= 0 || req->content_len > 2048) {
        return NULL;
    }
    char *buf = malloc(req->content_len + 1);
    if (!buf) {
        return NULL;
    }
    int got = 0;
    while (got < req->content_len) {
        int r = httpd_req_recv(req, buf + got, req->content_len - got);
        if (r <= 0) {
            free(buf);
            return NULL;
        }
        got += r;
    }
    buf[got] = 0;
    cJSON *j = cJSON_Parse(buf);
    free(buf);
    return j;
}

static int16_t *ctrl_field(cam_settings_t *s, int i)
{
    switch (i) {
    case CAM_CTRL_BRIGHTNESS: return &s->brightness;
    case CAM_CTRL_CONTRAST: return &s->contrast;
    case CAM_CTRL_SATURATION: return &s->saturation;
    default: return &s->hue;
    }
}

static cJSON *settings_json(void)
{
    cam_settings_t s;
    camera_get_settings(&s);
    cJSON *root = cJSON_CreateObject();

    cJSON *mode = cJSON_AddObjectToObject(root, "mode");
    cJSON_AddNumberToObject(mode, "width", s.width);
    cJSON_AddNumberToObject(mode, "height", s.height);
    cJSON_AddNumberToObject(mode, "fps", s.fps);
    cJSON_AddNumberToObject(root, "quality", s.quality);
    cJSON_AddBoolToObject(root, "vflip", s.vflip);
    cJSON_AddBoolToObject(root, "hmirror", s.hmirror);

    cJSON *ctrls = cJSON_AddObjectToObject(root, "controls");
    for (int i = 0; i < CAM_CTRL_COUNT; i++) {
        const cam_ctrl_info_t *ci = camera_ctrl_info(i);
        cJSON *c = cJSON_AddObjectToObject(ctrls, ci->key);
        cJSON_AddBoolToObject(c, "supported", ci->supported);
        if (ci->supported) {
            int16_t v = *ctrl_field(&s, i);
            cJSON_AddNumberToObject(c, "min", ci->min);
            cJSON_AddNumberToObject(c, "max", ci->max);
            cJSON_AddNumberToObject(c, "step", ci->step);
            cJSON_AddNumberToObject(c, "default", ci->def);
            cJSON_AddNumberToObject(c, "value", v == CAM_CTRL_UNSET ? ci->def : v);
        }
    }

    const cam_mode_t *modes;
    int n = camera_modes(&modes);
    cJSON *arr = cJSON_AddArrayToObject(root, "modes");
    for (int i = 0; i < n; i++) {
        cJSON *m = cJSON_CreateObject();
        cJSON_AddNumberToObject(m, "width", modes[i].width);
        cJSON_AddNumberToObject(m, "height", modes[i].height);
        cJSON_AddNumberToObject(m, "fps", modes[i].fps);
        cJSON_AddItemToArray(arr, m);
    }
    return root;
}

/* ---------- страница ---------- */

static esp_err_t index_handler(httpd_req_t *req)
{
    httpd_resp_set_type(req, "text/html; charset=utf-8");
    httpd_resp_set_hdr(req, "Cache-Control", "no-cache");
    return httpd_resp_send(req, index_html_start, index_html_end - index_html_start - 1);
}

static esp_err_t favicon_handler(httpd_req_t *req)
{
    httpd_resp_set_status(req, "204 No Content");
    return httpd_resp_send(req, NULL, 0);
}

/* ---------- видео ---------- */

static void stream_task(void *arg)
{
    httpd_req_t *req = arg;
    char hdr[160];
    uint32_t seq = 0;
    int64_t idle_since = esp_timer_get_time();

    httpd_resp_set_type(req, "multipart/x-mixed-replace;boundary=" BOUNDARY);
    httpd_resp_set_hdr(req, "Cache-Control", "no-store");
    httpd_resp_set_hdr(req, "Access-Control-Allow-Origin", "*");

    for (;;) {
        cam_frame_t f;
        if (!camera_frame_get(seq, pdMS_TO_TICKS(1000), &f)) {
            if (esp_timer_get_time() - idle_since > 10 * 1000 * 1000) {
                ESP_LOGW(TAG, "stream: no frames for 10 s, closing");
                break;
            }
            continue;
        }
        idle_since = esp_timer_get_time();
        int n = snprintf(hdr, sizeof(hdr),
                         "\r\n--" BOUNDARY "\r\nContent-Type: image/jpeg\r\nContent-Length: %u\r\n"
                         "X-Seq: %" PRIu32 "\r\nX-Timestamp-Us: %" PRId64 "\r\n\r\n",
                         (unsigned)f.len, f.seq, f.ts_us);
        esp_err_t err = httpd_resp_send_chunk(req, hdr, n);
        if (err == ESP_OK) {
            err = httpd_resp_send_chunk(req, (const char *)f.data, f.len);
        }
        seq = f.seq;
        camera_frame_put(&f);
        if (err != ESP_OK) {
            break;  /* зритель ушёл */
        }
    }
    httpd_req_async_handler_complete(req);
    s_stream_clients--;
    ESP_LOGI(TAG, "stream client left, %d left", s_stream_clients);
    vTaskDelete(NULL);
}

static esp_err_t stream_handler(httpd_req_t *req)
{
    if (s_stream_clients >= STREAM_MAX_CLIENTS) {
        httpd_resp_set_status(req, "503 Service Unavailable");
        return httpd_resp_sendstr(req, "too many viewers");
    }
    httpd_req_t *copy = NULL;
    if (httpd_req_async_handler_begin(req, &copy) != ESP_OK) {
        return httpd_resp_send_500(req);
    }
    s_stream_clients++;
    if (xTaskCreatePinnedToCore(stream_task, "stream", 4096, copy, 5, NULL, 0) != pdPASS) {
        s_stream_clients--;
        httpd_req_async_handler_complete(copy);
        return ESP_FAIL;
    }
    ESP_LOGI(TAG, "stream client joined, %d now", s_stream_clients);
    return ESP_OK;
}

static esp_err_t capture_handler(httpd_req_t *req)
{
    cam_frame_t f;
    if (!camera_frame_get(0, pdMS_TO_TICKS(3000), &f)) {
        httpd_resp_set_status(req, "503 Service Unavailable");
        return httpd_resp_sendstr(req, "no frame");
    }
    /* Первый кадр после простоя может быть старым: берём следующий за ним. */
    if (esp_timer_get_time() - f.ts_us > 200 * 1000) {
        uint32_t seq = f.seq;
        camera_frame_put(&f);
        if (!camera_frame_get(seq, pdMS_TO_TICKS(3000), &f)) {
            return httpd_resp_send_500(req);
        }
    }
    char q[16], val[4];
    httpd_resp_set_type(req, "image/jpeg");
    httpd_resp_set_hdr(req, "Cache-Control", "no-store");
    if (httpd_req_get_url_query_str(req, q, sizeof(q)) == ESP_OK &&
        httpd_query_key_value(q, "dl", val, sizeof(val)) == ESP_OK && val[0] == '1') {
        httpd_resp_set_hdr(req, "Content-Disposition", "attachment; filename=\"p4cam.jpg\"");
    }
    esp_err_t err = httpd_resp_send(req, (const char *)f.data, f.len);
    camera_frame_put(&f);
    return err;
}

/* ---------- API ---------- */

static esp_err_t status_handler(httpd_req_t *req)
{
    cam_stats_t st;
    camera_get_stats(&st);
    net_status_t ns;
    net_get_status(&ns);
    const esp_app_desc_t *app = esp_app_get_description();
    esp_chip_info_t chip;
    esp_chip_info(&chip);

    cJSON *root = cJSON_CreateObject();
    cJSON_AddStringToObject(root, "hostname", NET_HOSTNAME);
    cJSON_AddNumberToObject(root, "uptime_s", esp_timer_get_time() / 1000000);
    cJSON *fw = cJSON_AddObjectToObject(root, "fw");
    cJSON_AddStringToObject(fw, "version", app->version);
    cJSON_AddStringToObject(fw, "idf", app->idf_ver);
    char built[40];
    snprintf(built, sizeof(built), "%s %s", app->date, app->time);
    cJSON_AddStringToObject(fw, "built", built);
    char rev[8];
    snprintf(rev, sizeof(rev), "v%d.%d", chip.revision / 100, chip.revision % 100);
    cJSON_AddStringToObject(root, "chip_rev", rev);

    cJSON *sensor = cJSON_AddObjectToObject(root, "sensor");
    cJSON_AddStringToObject(sensor, "name", st.sensor_pid == 0x5647 ? "OV5647" : "unknown");
    char pid[8];
    snprintf(pid, sizeof(pid), "0x%04x", st.sensor_pid);
    cJSON_AddStringToObject(sensor, "pid", pid);

    cJSON *s = cJSON_AddObjectToObject(root, "stream");
    cJSON_AddNumberToObject(s, "width", st.width);
    cJSON_AddNumberToObject(s, "height", st.height);
    cJSON_AddNumberToObject(s, "fps_nominal", st.fps);
    cJSON_AddNumberToObject(s, "capture_fps", (int)(st.capture_fps * 10) / 10.0);
    cJSON_AddNumberToObject(s, "encode_fps", (int)(st.encode_fps * 10) / 10.0);
    cJSON_AddNumberToObject(s, "encode_ms", (int)(st.encode_ms * 10) / 10.0);
    cJSON_AddNumberToObject(s, "jpeg_bytes", st.jpeg_bytes);
    cJSON_AddNumberToObject(s, "frames", st.frames);
    cJSON_AddNumberToObject(s, "errors", st.errors);
    cJSON_AddNumberToObject(s, "dropped", st.dropped);
    cJSON_AddNumberToObject(s, "clients", atomic_load(&s_stream_clients));

    cJSON *net = cJSON_AddObjectToObject(root, "net");
    cJSON *eth = cJSON_AddObjectToObject(net, "eth");
    cJSON_AddBoolToObject(eth, "link", ns.eth_link);
    cJSON_AddNumberToObject(eth, "speed_mbps", ns.eth_link ? ns.eth_speed_mbps : 0);
    cJSON_AddStringToObject(eth, "ip", ns.eth_ip);
    cJSON *wifi = cJSON_AddObjectToObject(net, "wifi");
    cJSON_AddBoolToObject(wifi, "configured", ns.wifi_configured);
    cJSON_AddBoolToObject(wifi, "connected", ns.wifi_connected);
    cJSON_AddStringToObject(wifi, "ssid", ns.wifi_ssid);
    cJSON_AddNumberToObject(wifi, "rssi", ns.wifi_rssi);
    cJSON_AddStringToObject(wifi, "ip", ns.wifi_ip);

    cJSON *mem = cJSON_AddObjectToObject(root, "mem");
    cJSON_AddNumberToObject(mem, "internal_free", heap_caps_get_free_size(MALLOC_CAP_INTERNAL));
    cJSON_AddNumberToObject(mem, "internal_min_free", heap_caps_get_minimum_free_size(MALLOC_CAP_INTERNAL));
    cJSON_AddNumberToObject(mem, "psram_free", heap_caps_get_free_size(MALLOC_CAP_SPIRAM));
    return send_json(req, root);
}

static esp_err_t settings_get_handler(httpd_req_t *req)
{
    return send_json(req, settings_json());
}

static esp_err_t bad_request(httpd_req_t *req, const char *msg)
{
    httpd_resp_set_status(req, "400 Bad Request");
    httpd_resp_set_type(req, "application/json");
    char buf[128];
    snprintf(buf, sizeof(buf), "{\"error\":\"%s\"}", msg);
    return httpd_resp_sendstr(req, buf);
}

static esp_err_t apply_and_reply(httpd_req_t *req, const cam_settings_t *s)
{
    esp_err_t err = camera_apply(s);
    if (err == ESP_ERR_INVALID_ARG) {
        return bad_request(req, "value out of range or unknown mode");
    }
    if (err != ESP_OK) {
        httpd_resp_set_status(req, "500 Internal Server Error");
        return httpd_resp_sendstr(req, "{\"error\":\"camera did not accept the settings\"}");
    }
    cam_settings_t applied;
    camera_get_settings(&applied);
    settings_save(&applied);
    return send_json(req, settings_json());
}

static esp_err_t settings_post_handler(httpd_req_t *req)
{
    cJSON *j = recv_json(req);
    if (!j) {
        return bad_request(req, "invalid JSON");
    }
    cam_settings_t s;
    camera_get_settings(&s);

    cJSON *mode = cJSON_GetObjectItem(j, "mode");
    if (cJSON_IsObject(mode)) {
        cJSON *w = cJSON_GetObjectItem(mode, "width"), *h = cJSON_GetObjectItem(mode, "height");
        cJSON *fps = cJSON_GetObjectItem(mode, "fps");
        if (!cJSON_IsNumber(w) || !cJSON_IsNumber(h)) {
            cJSON_Delete(j);
            return bad_request(req, "mode needs width and height");
        }
        s.width = w->valueint;
        s.height = h->valueint;
        s.fps = cJSON_IsNumber(fps) ? fps->valueint : 0;
    }
    cJSON *it;
    if (cJSON_IsNumber(it = cJSON_GetObjectItem(j, "quality"))) {
        s.quality = it->valueint;
    }
    if (cJSON_IsBool(it = cJSON_GetObjectItem(j, "vflip"))) {
        s.vflip = cJSON_IsTrue(it);
    }
    if (cJSON_IsBool(it = cJSON_GetObjectItem(j, "hmirror"))) {
        s.hmirror = cJSON_IsTrue(it);
    }
    cJSON *ctrls = cJSON_GetObjectItem(j, "controls");
    for (int i = 0; i < CAM_CTRL_COUNT; i++) {
        const cam_ctrl_info_t *ci = camera_ctrl_info(i);
        /* и {"controls":{"contrast":40}}, и {"contrast":40}; null — вернуть по умолчанию */
        cJSON *v = cJSON_IsObject(ctrls) ? cJSON_GetObjectItem(ctrls, ci->key) : NULL;
        if (!v) {
            v = cJSON_GetObjectItem(j, ci->key);
        }
        if (cJSON_IsNumber(v)) {
            *ctrl_field(&s, i) = v->valueint;
        } else if (cJSON_IsNull(v)) {
            *ctrl_field(&s, i) = CAM_CTRL_UNSET;
        }
    }
    cJSON_Delete(j);
    return apply_and_reply(req, &s);
}

static esp_err_t defaults_handler(httpd_req_t *req)
{
    cam_settings_t s;
    settings_defaults(&s);
    return apply_and_reply(req, &s);
}

static void restart_cb(void *arg)
{
    esp_restart();
}

static esp_err_t restart_handler(httpd_req_t *req)
{
    httpd_resp_set_type(req, "application/json");
    httpd_resp_sendstr(req, "{\"restarting\":true}");
    static esp_timer_handle_t t;
    esp_timer_create_args_t a = {.callback = restart_cb, .name = "restart"};
    if (!t) {
        esp_timer_create(&a, &t);
    }
    esp_timer_start_once(t, 500 * 1000);
    return ESP_OK;
}

esp_err_t web_start(void)
{
    httpd_config_t cfg = HTTPD_DEFAULT_CONFIG();
    cfg.max_uri_handlers = 12;
    cfg.max_open_sockets = 10;
    cfg.lru_purge_enable = true;
    cfg.stack_size = 8192;
    cfg.core_id = 0;

    httpd_handle_t srv;
    esp_err_t err = httpd_start(&srv, &cfg);
    if (err != ESP_OK) {
        return err;
    }
    const httpd_uri_t uris[] = {
        {.uri = "/", .method = HTTP_GET, .handler = index_handler},
        {.uri = "/favicon.ico", .method = HTTP_GET, .handler = favicon_handler},
        {.uri = "/stream", .method = HTTP_GET, .handler = stream_handler},
        {.uri = "/capture", .method = HTTP_GET, .handler = capture_handler},
        {.uri = "/api/status", .method = HTTP_GET, .handler = status_handler},
        {.uri = "/api/settings", .method = HTTP_GET, .handler = settings_get_handler},
        {.uri = "/api/settings", .method = HTTP_POST, .handler = settings_post_handler},
        {.uri = "/api/defaults", .method = HTTP_POST, .handler = defaults_handler},
        {.uri = "/api/restart", .method = HTTP_POST, .handler = restart_handler},
    };
    for (size_t i = 0; i < sizeof(uris) / sizeof(uris[0]); i++) {
        httpd_register_uri_handler(srv, &uris[i]);
    }
    ESP_LOGI(TAG, "http server on :%d", cfg.server_port);
    return ESP_OK;
}
