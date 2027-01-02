/*
 * HTTP API of the camera.
 *
 *   GET  /              the viewing page
 *   GET  /stream        MJPEG (multipart/x-mixed-replace), up to STREAM_MAX_CLIENTS viewers
 *   GET  /capture       one JPEG frame; ?dl=1 downloads it as a file
 *   GET  /api/status    state: stream, network, memory, core load, chip temperature
 *   GET  /api/settings  the settings and what can be changed (modes, ranges)
 *   POST /api/settings  JSON with any fields from GET; applied right away and saved in NVS;
 *                       {"fixed_color":false} turns off the measuring mode (fixed exposure and colors, see camera.c).
 *                       On guard the exposure is always automatic, "exposure" tells what it is right now
 *   POST /api/defaults  default settings
 *   POST /api/restart   restart
 *   POST /api/ota       firmware update: the body is p4-camera.bin, the header X-OTA-Password. Refused with 409 while the
 *                       camera records; if it is an event of the guard, ?confirm=1 ends its video and updates
 *
 * ML models (model_slots.c), they are apart from the firmware:
 *   GET  /api/model                  both slots, which one is active and whether it runs, the self-test of ESP-DL
 *   POST /api/model?slot=1&name=X&sha256=Y&answer=Z   writes the model to a slot: the body is the .espdl file, the
 *                                    header X-OTA-Password. The active slot is refused. answer: what the model must
 *                                    answer to the test picture (model.h), it may be left out
 *   POST /api/model/activate?slot=1  runs the model and makes the slot active: a switch to a new model or back to the
 *                                    previous one. If the model does not work, the previous one stays
 *   POST /api/detect/image?w=480&h=320   finds objects in the picture from the body, RGB888: the boxes and the time of
 *                                    every step. &cores=2: count on both cores. &raw=1: the same JSON, a line break and
 *                                    the numbers of the model, int8, in the order of "tensors"
 *   POST /api/detect/capture         takes a frame and finds objects in it. The frame is exposed after the request.
 *                                    ?x=10&y=20&w=700&h=460: only in this part of the frame; the boxes are still in
 *                                    pixels of the whole frame. &cores and &raw as above
 *   GET  /api/detect/frame?id=N      the same frame, not compressed: width * height * 2 bytes, RGB565, the low byte
 *                                    first. Only the last frame is kept, until the next request to the model
 *
 * The camera looks for people by itself (search.c). It is off after a restart, and while it is on all the other requests
 * to the model are refused with 409:
 *   POST /api/detect          {"on":true} starts, {"on":false} stops and waits for the last frame
 *   GET  /api/detect          whether it is on, the rule, how many frames, whether there is a person now
 *   GET  /api/detect/events?after=N   the events after number N (0: all that are kept), then every new one at once. The
 *                                    answer has no end, every line is a JSON. The first line has "session", "first" and
 *                                    "last"; if there is nothing to say for EVENTS_QUIET_MS, a line without "n" comes.
 *                                    After a break ask again with the number of the last event. Another "session": the
 *                                    camera has restarted and counts from 1 again, ask with after=0. &wait=0: only what
 *                                    is in the journal, and the answer ends
 *
 * The guard (guard.c). It is on after every restart. While it is on the model is taken: the other requests to it and
 * /api/detect are refused with 409:
 *   GET  /api/guard           the state: motion, the alarm, the siren, what does not work, how long a frame takes
 *   POST /api/guard           {"on":false} turns it off until the next restart, {"on":true} back on.
 *                             {"siren_for":["person","vehicle","animal"]}: for whom the siren sounds, {"siren_volume":80};
 *                             these two are saved
 *   GET  /api/guard/journal?after=N   all motion and all alarms after line N, 256 are kept. "going": not over yet.
 *                             Another "session": the camera has restarted and counts from 1 again
 *   POST /api/siren           {"on":true} or {"on":false}. Off during an alarm: silence until the next one
 *   GET  /api/events          videos of the events, the newest first
 *   DELETE /api/events?name=X delete one of them
 *   GET  /sd/events/<name>, /play/events/<name>   download and play, as with the other files below
 *
 * Testing the peripherals in the case:
 *   POST /api/test/tone   {"freq":1000,"ms":1000,"volume":60} or a sweep {"freq":200,"freq_to":8000,"ms":4000}
 *   POST /api/test/mic    {"ms":3000,"playback":true,"volume":60}: microphone level, then the recording on the speaker
 *   POST /api/test/stop   stop the sound or the microphone test that is running
 *   POST /api/test/sd     {"mb":8}: write, read and compare a file on the microSD card
 *   GET  /api/test/wifi   RSSI of our access point (20 readings in 2 s) and a scan of the air
 *
 * Recording to the microSD card:
 *   GET  /api/record          whether it is recording, file, frames, size
 *   POST /api/record          {"on":true} starts, {"on":false} stops
 *   GET  /api/files           files on the card and free space
 *   DELETE /api/files?name=X  delete a file
 *   GET  /sd/<name>           download a file
 *   GET  /play/<name>         play an AVI from the card as MJPEG (for <img>), at the recorded speed
 */
#include "web.h"

#include <inttypes.h>
#include <math.h>
#include <stdatomic.h>
#include <string.h>
#include <dirent.h>
#include <fcntl.h>
#include <sys/param.h>
#include <sys/stat.h>
#include <unistd.h>

#include "audio.h"
#include "board.h"
#include "camera.h"
#include "cJSON.h"
#include "esp_app_desc.h"
#include "esp_chip_info.h"
#include "esp_heap_caps.h"
#include "esp_http_server.h"
#include "esp_log.h"
#include "esp_system.h"
#include "esp_timer.h"
#include "events.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "guard.h"
#include "lwip/sockets.h"
#include "model.h"
#include "model_slots.h"
#include "net.h"
#include "ota.h"
#include "recorder.h"
#include "sdcard.h"
#include "search.h"
#include "settings.h"

#define STREAM_MAX_CLIENTS 3
#define STALE_FRAME_US     (200 * 1000) /* an older frame is left over from the previous viewing */
#define BOUNDARY           "p4camframe"
#define EVENTS_QUIET_MS    5000 /* so both sides notice that the connection is dead */

static const char *TAG = "web";

extern const char index_html_start[] asm("_binary_index_html_start");
extern const char index_html_end[] asm("_binary_index_html_end");

static atomic_int s_stream_clients;
static atomic_int s_replays; /* how many recordings are being played via /play right now */

/* ---------- helpers ---------- */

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
    cJSON_AddBoolToObject(root, "fixed_color", s.fixed_color);
    cam_stats_t st;
    camera_get_stats(&st);
    cJSON_AddStringToObject(root, "exposure", st.fixed_color ? "fixed" : "auto");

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

/* ---------- page ---------- */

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

/* ---------- video ---------- */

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
        /* Without viewers the camera does not encode, and the last frame of the previous viewing comes first: wait for a new one. */
        if (seq == 0 && esp_timer_get_time() - f.ts_us > STALE_FRAME_US) {
            seq = f.seq;
            camera_frame_put(&f);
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
            break;  /* the viewer has left */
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
    /* The first frame after a quiet time may be old: take the one after it. */
    if (esp_timer_get_time() - f.ts_us > STALE_FRAME_US) {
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

static cJSON *record_json(void)
{
    recorder_state_t r;
    recorder_get_state(&r);
    cJSON *o = cJSON_CreateObject();
    cJSON_AddBoolToObject(o, "recording", r.recording);
    cJSON_AddBoolToObject(o, "event", r.event);
    cJSON_AddStringToObject(o, "file", r.file);
    cJSON_AddNumberToObject(o, "frames", r.frames);
    cJSON_AddNumberToObject(o, "bytes", (double)r.bytes);
    cJSON_AddNumberToObject(o, "seconds", (int)(r.seconds * 10) / 10.0);
    cJSON_AddNumberToObject(o, "fps", (int)(r.fps * 10) / 10.0);
    cJSON_AddStringToObject(o, "error", r.error);
    cJSON_AddNumberToObject(o, "recoveries", r.recoveries);
    return o;
}

/* ["person","animal"] */
static cJSON *types_json(unsigned kinds)
{
    cJSON *list = cJSON_CreateArray();
    for (int k = 0; k < ALARM_KINDS; k++) {
        if (kinds >> k & 1) {
            cJSON_AddItemToArray(list, cJSON_CreateString(alarm_kind_name(k)));
        }
    }
    return list;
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
    cJSON_AddStringToObject(fw, "built", board_built());
    cJSON_AddStringToObject(fw, "slot", ota_slot());
    cJSON_AddBoolToObject(fw, "trial", ota_on_trial());
    cJSON_AddBoolToObject(fw, "ota", ota_enabled());
    char rev[8];
    snprintf(rev, sizeof(rev), "v%d.%d", chip.revision / 100, chip.revision % 100);
    cJSON_AddStringToObject(root, "chip_rev", rev);
    cJSON_AddStringToObject(root, "reset", board_reset_reason());
    cJSON *cpu = cJSON_AddArrayToObject(root, "cpu");
    for (int core = 0; core < BOARD_CORES; core++) {
        int load = board_cpu_load(core);
        cJSON_AddItemToArray(cpu, load < 0 ? cJSON_CreateNull() : cJSON_CreateNumber(load));
    }
    float temp;
    if (board_temp(&temp)) {
        cJSON_AddNumberToObject(root, "chip_temp_c", lroundf(temp * 10) / 10.0);
    } else {
        cJSON_AddNullToObject(root, "chip_temp_c");
    }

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
    cJSON_AddNumberToObject(s, "replays", atomic_load(&s_replays));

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
    cJSON_AddNumberToObject(wifi, "channel", ns.wifi_channel);
    cJSON_AddNumberToObject(wifi, "drops", ns.wifi_drops);
    cJSON_AddStringToObject(wifi, "ip", ns.wifi_ip);

    cJSON *per = cJSON_AddObjectToObject(root, "periph");
    cJSON_AddBoolToObject(per, "audio", audio_ready());
    sdcard_info_t sd;
    sdcard_get_info(&sd);
    cJSON *sdj = cJSON_AddObjectToObject(per, "sd");
    cJSON_AddBoolToObject(sdj, "mounted", sd.mounted);
    if (sd.mounted) {
        cJSON_AddStringToObject(sdj, "name", sd.name);
        cJSON_AddStringToObject(sdj, "type", sd.type);
        cJSON_AddNumberToObject(sdj, "size_mb", (double)(sd.size_bytes >> 20));
        cJSON_AddNumberToObject(sdj, "free_mb", (double)(sd.free_bytes >> 20));
        cJSON_AddNumberToObject(sdj, "freq_khz", sd.freq_khz);
        cJSON_AddNumberToObject(sdj, "bus_width", sd.bus_width);
    }

    cJSON *model = cJSON_AddObjectToObject(root, "model");
    cJSON_AddBoolToObject(model, "self_test", model_self_test_ok());
    model_state_t mst;
    model_get_state(&mst);
    cJSON_AddBoolToObject(model, "running", mst.running);
    cJSON_AddBoolToObject(model, "searching", search_on());

    cJSON_AddItemToObject(root, "record", record_json());

    guard_state_t g;
    guard_get_state(&g);
    cJSON *guard = cJSON_AddObjectToObject(root, "guard");
    cJSON_AddBoolToObject(guard, "on", g.on);
    cJSON_AddStringToObject(guard, "state", g.state);
    cJSON_AddStringToObject(guard, "problem", g.problem);
    cJSON_AddBoolToObject(guard, "motion", g.motion);
    cJSON_AddBoolToObject(guard, "alarm", g.alarm);
    cJSON_AddItemToObject(guard, "types", types_json(g.who));
    cJSON_AddStringToObject(guard, "event", g.file);
    cJSON_AddBoolToObject(guard, "siren", g.siren);
    cJSON_AddNumberToObject(guard, "last", g.last);

    cJSON *mem = cJSON_AddObjectToObject(root, "mem");
    cJSON_AddNumberToObject(mem, "internal_total", heap_caps_get_total_size(MALLOC_CAP_INTERNAL));
    cJSON_AddNumberToObject(mem, "internal_free", heap_caps_get_free_size(MALLOC_CAP_INTERNAL));
    cJSON_AddNumberToObject(mem, "internal_min_free", heap_caps_get_minimum_free_size(MALLOC_CAP_INTERNAL));
    cJSON_AddNumberToObject(mem, "psram_total", heap_caps_get_total_size(MALLOC_CAP_SPIRAM));
    cJSON_AddNumberToObject(mem, "psram_free", heap_caps_get_free_size(MALLOC_CAP_SPIRAM));
    cJSON_AddNumberToObject(mem, "psram_min_free", heap_caps_get_minimum_free_size(MALLOC_CAP_SPIRAM));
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

/* A number that does not fit the field would be cut and turn into a valid one: quality 296 into 40. It becomes max
 * instead, which is not a valid value of any setting, and camera_apply refuses it. */
static int fit(const cJSON *number, int min, int max)
{
    int v = number->valueint;
    return v < min || v > max ? max : v;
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
        s.width = fit(w, 0, UINT16_MAX);
        s.height = fit(h, 0, UINT16_MAX);
        s.fps = cJSON_IsNumber(fps) ? fit(fps, 0, UINT8_MAX) : 0;
    }
    cJSON *it;
    if (cJSON_IsNumber(it = cJSON_GetObjectItem(j, "quality"))) {
        s.quality = fit(it, 0, UINT8_MAX);
    }
    if (cJSON_IsBool(it = cJSON_GetObjectItem(j, "vflip"))) {
        s.vflip = cJSON_IsTrue(it);
    }
    if (cJSON_IsBool(it = cJSON_GetObjectItem(j, "hmirror"))) {
        s.hmirror = cJSON_IsTrue(it);
    }
    if (cJSON_IsBool(it = cJSON_GetObjectItem(j, "fixed_color"))) {
        s.fixed_color = cJSON_IsTrue(it);
    }
    cJSON *ctrls = cJSON_GetObjectItem(j, "controls");
    for (int i = 0; i < CAM_CTRL_COUNT; i++) {
        const cam_ctrl_info_t *ci = camera_ctrl_info(i);
        /* both {"controls":{"contrast":40}} and {"contrast":40}; null goes back to the default */
        cJSON *v = cJSON_IsObject(ctrls) ? cJSON_GetObjectItem(ctrls, ci->key) : NULL;
        if (!v) {
            v = cJSON_GetObjectItem(j, ci->key);
        }
        if (cJSON_IsNumber(v)) {
            *ctrl_field(&s, i) = fit(v, CAM_CTRL_UNSET + 1, INT16_MAX);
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

/* In half a second: the answer has time to go out. */
static void restart_soon(void)
{
    static esp_timer_handle_t t;
    esp_timer_create_args_t a = {.callback = restart_cb, .name = "restart"};
    if (!t) {
        esp_timer_create(&a, &t);
    }
    esp_timer_start_once(t, 500 * 1000);
}

static esp_err_t restart_handler(httpd_req_t *req)
{
    httpd_resp_set_type(req, "application/json");
    httpd_resp_sendstr(req, "{\"restarting\":true}");
    restart_soon();
    return ESP_OK;
}

/* ---------- testing the peripherals ---------- */

static int json_int(cJSON *j, const char *key, int def)
{
    cJSON *it = j ? cJSON_GetObjectItem(j, key) : NULL;
    return cJSON_IsNumber(it) ? it->valueint : def;
}

static esp_err_t send_err(httpd_req_t *req, esp_err_t err, const char *what)
{
    const char *status = err == ESP_ERR_INVALID_ARG     ? "400 Bad Request"
                         : err == ESP_ERR_INVALID_STATE ? "409 Conflict"
                         : err == ESP_ERR_NOT_FOUND     ? "404 Not Found"
                                                        : "500 Internal Server Error";
    httpd_resp_set_status(req, status);
    httpd_resp_set_type(req, "application/json");
    char buf[160];
    snprintf(buf, sizeof(buf), "{\"error\":\"%s: %s\"}", what, esp_err_to_name(err));
    return httpd_resp_sendstr(req, buf);
}

static esp_err_t send_audio_err(httpd_req_t *req, esp_err_t err, const char *what)
{
    if (err != ESP_ERR_INVALID_STATE) {
        return send_err(req, err, what);
    }
    httpd_resp_set_status(req, "409 Conflict");
    httpd_resp_set_type(req, "application/json");
    return httpd_resp_sendstr(req, "{\"error\":\"another sound is still playing\"}");
}

static esp_err_t tone_handler(httpd_req_t *req)
{
    cJSON *j = req->content_len > 0 ? recv_json(req) : NULL;
    int freq = json_int(j, "freq", 1000), freq_to = json_int(j, "freq_to", 0);
    int ms = json_int(j, "ms", 1000), vol = json_int(j, "volume", 60);
    cJSON_Delete(j);
    esp_err_t err = audio_play_tone(freq, freq_to, ms, vol);
    if (err != ESP_OK) {
        return send_audio_err(req, err, "tone");
    }
    cJSON *root = cJSON_CreateObject();
    cJSON_AddBoolToObject(root, "playing", true);
    cJSON_AddNumberToObject(root, "ms", ms);
    return send_json(req, root);
}

static esp_err_t stop_handler(httpd_req_t *req)
{
    cJSON *root = cJSON_CreateObject();
    cJSON_AddBoolToObject(root, "stopped", audio_stop());
    return send_json(req, root);
}

/* Long tests (seconds) run in their own task, like /stream: the server answers /api/status meanwhile.
 * The request body is read before it is handed over to the task. */
typedef esp_err_t (*slow_fn_t)(httpd_req_t *req, cJSON *body);

typedef struct {
    httpd_req_t *req;
    cJSON *body;
    slow_fn_t fn;
} slow_job_t;

static void slow_task(void *arg)
{
    slow_job_t *job = arg;
    job->fn(job->req, job->body);
    cJSON_Delete(job->body);
    httpd_req_async_handler_complete(job->req);
    free(job);
    vTaskDelete(NULL);
}

static esp_err_t run_slow(httpd_req_t *req, slow_fn_t fn)
{
    cJSON *body = req->content_len > 0 ? recv_json(req) : NULL;
    slow_job_t *job = calloc(1, sizeof(*job));
    if (!job || httpd_req_async_handler_begin(req, &job->req) != ESP_OK) {
        free(job);
        cJSON_Delete(body);
        return httpd_resp_send_500(req);
    }
    job->body = body;
    job->fn = fn;
    if (xTaskCreatePinnedToCore(slow_task, "test", 6144, job, 4, NULL, 0) != pdPASS) {
        httpd_req_async_handler_complete(job->req);
        cJSON_Delete(body);
        free(job);
        return ESP_FAIL;
    }
    return ESP_OK;
}

static esp_err_t mic_job(httpd_req_t *req, cJSON *body)
{
    audio_level_t lv;
    int ms = json_int(body, "ms", 3000), vol = json_int(body, "volume", 60);
    cJSON *pb = body ? cJSON_GetObjectItem(body, "playback") : NULL;
    esp_err_t err = audio_record(ms, pb ? cJSON_IsTrue(pb) : true, vol, &lv);
    if (err != ESP_OK) {
        return send_audio_err(req, err, "mic");
    }
    cJSON *root = cJSON_CreateObject();
    cJSON_AddNumberToObject(root, "ms", lv.ms);
    if (lv.ms) {
        cJSON_AddNumberToObject(root, "rms_dbfs", (int)(lv.rms_dbfs * 10) / 10.0);
        cJSON_AddNumberToObject(root, "peak_dbfs", (int)(lv.peak_dbfs * 10) / 10.0);
    }
    cJSON_AddBoolToObject(root, "stopped", lv.stopped);
    return send_json(req, root);
}

static esp_err_t sd_job(httpd_req_t *req, cJSON *body)
{
    sdcard_bench_t b;
    if (recorder_active()) {
        return send_err(req, ESP_ERR_INVALID_STATE, "sd (recording)");
    }
    esp_err_t err = sdcard_bench(json_int(body, "mb", 8) * 1024 * 1024, &b);
    if (err != ESP_OK) {
        return send_err(req, err, err == ESP_ERR_INVALID_ARG ? "sd" : "sd (no card, not FAT or it does not answer)");
    }
    sdcard_info_t info;
    sdcard_get_info(&info);
    cJSON *root = cJSON_CreateObject();
    cJSON_AddStringToObject(root, "name", info.name);
    cJSON_AddStringToObject(root, "type", info.type);
    cJSON_AddNumberToObject(root, "size_mb", (double)(info.size_bytes >> 20));
    cJSON_AddNumberToObject(root, "free_mb", (double)(info.free_bytes >> 20));
    cJSON_AddNumberToObject(root, "freq_khz", info.freq_khz);
    cJSON_AddNumberToObject(root, "bus_width", info.bus_width);
    cJSON_AddNumberToObject(root, "test_bytes", b.bytes);
    cJSON_AddNumberToObject(root, "write_mbs", (int)(b.write_mbs * 100) / 100.0);
    cJSON_AddNumberToObject(root, "read_mbs", (int)(b.read_mbs * 100) / 100.0);
    cJSON_AddBoolToObject(root, "verify_ok", b.verify_ok);
    return send_json(req, root);
}

static void add_bssid(cJSON *o, const uint8_t *b)
{
    char s[18];
    snprintf(s, sizeof(s), "%02x:%02x:%02x:%02x:%02x:%02x", b[0], b[1], b[2], b[3], b[4], b[5]);
    cJSON_AddStringToObject(o, "bssid", s);
}

static esp_err_t wifi_job(httpd_req_t *req, cJSON *body)
{
    enum { MAX_AP = 20 };
    cJSON *root = cJSON_CreateObject();
    net_rssi_t r;
    if (net_wifi_rssi(20, 100, &r) == ESP_OK) {
        cJSON *c = cJSON_AddObjectToObject(root, "connected");
        net_status_t ns;
        net_get_status(&ns);
        cJSON_AddStringToObject(c, "ssid", ns.wifi_ssid);
        add_bssid(c, r.bssid);
        cJSON_AddNumberToObject(c, "channel", r.channel);
        cJSON_AddNumberToObject(c, "samples", r.samples);
        cJSON_AddNumberToObject(c, "rssi_avg", (int)(r.rssi_avg * 10) / 10.0);
        cJSON_AddNumberToObject(c, "rssi_min", r.rssi_min);
        cJSON_AddNumberToObject(c, "rssi_max", r.rssi_max);
    }
    net_ap_t *aps = calloc(MAX_AP, sizeof(net_ap_t));
    int n = 0;
    esp_err_t err = aps ? net_wifi_scan(aps, MAX_AP, &n) : ESP_ERR_NO_MEM;
    if (err != ESP_OK) {
        cJSON_AddStringToObject(root, "scan_error", esp_err_to_name(err));
    }
    cJSON *arr = cJSON_AddArrayToObject(root, "aps");
    for (int i = 0; i < n; i++) {
        cJSON *a = cJSON_CreateObject();
        cJSON_AddStringToObject(a, "ssid", aps[i].ssid);
        add_bssid(a, aps[i].bssid);
        cJSON_AddNumberToObject(a, "channel", aps[i].channel);
        cJSON_AddNumberToObject(a, "rssi", aps[i].rssi);
        cJSON_AddItemToArray(arr, a);
    }
    free(aps);
    return send_json(req, root);
}

static esp_err_t mic_handler(httpd_req_t *req)
{
    return run_slow(req, mic_job);
}

static esp_err_t sd_handler(httpd_req_t *req)
{
    return run_slow(req, sd_job);
}

static esp_err_t wifi_test_handler(httpd_req_t *req)
{
    return run_slow(req, wifi_job);
}

/* ---------- recording and files on the card ---------- */

static esp_err_t record_get_handler(httpd_req_t *req)
{
    return send_json(req, record_json());
}

static esp_err_t record_post_handler(httpd_req_t *req)
{
    cJSON *j = recv_json(req);
    cJSON *on = j ? cJSON_GetObjectItem(j, "on") : NULL;
    if (!cJSON_IsBool(on)) {
        cJSON_Delete(j);
        return bad_request(req, "need {\"on\": true|false}");
    }
    bool start = cJSON_IsTrue(on);
    cJSON_Delete(j);
    recorder_state_t r;
    recorder_get_state(&r);
    if (r.recording && r.event) {
        httpd_resp_set_status(req, "409 Conflict");
        httpd_resp_set_type(req, "application/json");
        return httpd_resp_sendstr(req, "{\"error\":\"an event of the guard is being recorded\"}");
    }
    esp_err_t err = start ? recorder_start() : recorder_stop();
    if (err == ESP_ERR_NOT_FOUND) {
        return send_err(req, err, "record (no card, not FAT32 or it cannot be read)");
    }
    if (err == ESP_ERR_NO_MEM && start) {
        return send_err(req, ESP_ERR_INVALID_STATE, "record (less than 64 MB free on the card)");
    }
    if (err != ESP_OK && err != ESP_ERR_INVALID_STATE) {
        return send_err(req, err, "record");
    }
    return send_json(req, record_json());
}

/* The name of a file in the root of the card: no paths and no hidden files. */
static bool valid_name(const char *n)
{
    size_t len = strlen(n);
    if (len == 0 || len > 64 || n[0] == '.') {
        return false;
    }
    for (size_t i = 0; i < len; i++) {
        char c = n[i];
        if (!((c >= 'A' && c <= 'Z') || (c >= 'a' && c <= 'z') || (c >= '0' && c <= '9') || c == '.' || c == '_' ||
              c == '-')) {
            return false;
        }
    }
    return true;
}

/* What follows /sd/ or /play/: a file in the root of the card or events/<an event>. */
static bool card_path(const char *uri, char *path, size_t size)
{
    char name[sizeof(EVENTS_DIR) + EVENTS_NAME + 16];
    size_t n = strcspn(uri, "?");
    if (n >= sizeof(name)) {
        return false;
    }
    memcpy(name, uri, n);
    name[n] = 0;
    const size_t folder = strlen(EVENTS_DIR "/");
    bool event = !strncmp(name, EVENTS_DIR "/", folder) && events_is_name(name + folder);
    if (!event && !valid_name(name)) {
        return false;
    }
    snprintf(path, size, SDCARD_MOUNT "/%s", name);
    return true;
}

static esp_err_t files_get_handler(httpd_req_t *req)
{
    sdcard_info_t info;
    sdcard_get_info(&info);
    cJSON *root = cJSON_CreateObject();
    cJSON_AddBoolToObject(root, "mounted", info.mounted);
    cJSON_AddNumberToObject(root, "free_mb", (double)(info.free_bytes >> 20));
    cJSON_AddNumberToObject(root, "size_mb", (double)(info.size_bytes >> 20));
    cJSON *arr = cJSON_AddArrayToObject(root, "files");
    DIR *d = info.mounted ? opendir(SDCARD_MOUNT) : NULL;
    if (info.mounted && !d && !recorder_active() && sdcard_remount() == ESP_OK) {
        d = opendir(SDCARD_MOUNT); /* the card stopped answering after a failure: it has been reconnected */
    }
    if (d) {
        struct dirent *e;
        char path[300];
        while ((e = readdir(d))) {
            if (e->d_type == DT_DIR || !valid_name(e->d_name)) {
                continue;
            }
            snprintf(path, sizeof(path), SDCARD_MOUNT "/%s", e->d_name);
            struct stat st;
            if (stat(path, &st) != 0) {
                continue;
            }
            cJSON *f = cJSON_CreateObject();
            cJSON_AddStringToObject(f, "name", e->d_name);
            cJSON_AddNumberToObject(f, "bytes", (double)st.st_size);
            cJSON_AddItemToArray(arr, f);
        }
        closedir(d);
    }
    return send_json(req, root);
}

static esp_err_t files_delete_handler(httpd_req_t *req)
{
    char q[96], name[72];
    if (httpd_req_get_url_query_str(req, q, sizeof(q)) != ESP_OK ||
        httpd_query_key_value(q, "name", name, sizeof(name)) != ESP_OK || !valid_name(name)) {
        return bad_request(req, "need ?name=FILE");
    }
    recorder_state_t r;
    recorder_get_state(&r);
    if (r.recording && strcasecmp(r.file, name) == 0) {
        return send_err(req, ESP_ERR_INVALID_STATE, "delete (the file is being written)");
    }
    char path[96];
    snprintf(path, sizeof(path), SDCARD_MOUNT "/%s", name);
    if (unlink(path) != 0) {
        return send_err(req, ESP_ERR_NOT_FOUND, "delete");
    }
    ESP_LOGI(TAG, "deleted %s", path);
    return files_get_handler(req);
}

/* A download runs in its own task: a big file takes minutes over Wi-Fi. */
static esp_err_t download_job(httpd_req_t *req, cJSON *body)
{
    char path[96];
    if (!card_path(req->uri + strlen("/sd/"), path, sizeof(path))) {
        return bad_request(req, "bad name");
    }
    const char *clean = strrchr(path, '/') + 1;
    int fd = open(path, O_RDONLY);
    if (fd < 0) {
        httpd_resp_set_status(req, "404 Not Found");
        return httpd_resp_sendstr(req, "no such file");
    }
    size_t len = strlen(clean);
    bool avi = len > 4 && strcasecmp(clean + len - 4, ".avi") == 0;
    httpd_resp_set_type(req, avi ? "video/x-msvideo" : "application/octet-stream");
    char disp[112];
    snprintf(disp, sizeof(disp), "attachment; filename=\"%s\"", clean);
    httpd_resp_set_hdr(req, "Content-Disposition", disp);
    enum { CHUNK = 32 * 1024 };
    char *buf = heap_caps_malloc(CHUNK, MALLOC_CAP_DMA | MALLOC_CAP_INTERNAL);
    esp_err_t err = buf ? ESP_OK : ESP_ERR_NO_MEM;
    ssize_t r;
    while (err == ESP_OK && (r = read(fd, buf, CHUNK)) > 0) {
        err = httpd_resp_send_chunk(req, buf, r);
    }
    close(fd);
    free(buf);
    if (err == ESP_OK) {
        err = httpd_resp_send_chunk(req, NULL, 0);
    }
    return err;
}

static esp_err_t download_handler(httpd_req_t *req)
{
    return run_slow(req, download_job);
}

/* Playing an AVI from the card: the '00dc' frames in order, without the index (so recordings that broke off
 * play too), with pauses between frames from dwMicroSecPerFrame in the header. If the network cannot keep up
 * (over Wi-Fi via the C6 it is 1–2 MB/s, while a recording is 3–5 MB/s), frames are skipped: the recording
 * keeps its length, just with fewer frames. */
static esp_err_t play_job(httpd_req_t *req, cJSON *body)
{
    char path[96];
    if (!card_path(req->uri + strlen("/play/"), path, sizeof(path))) {
        return bad_request(req, "bad name");
    }
    const char *clean = strrchr(path, '/') + 1;
    int fd = open(path, O_RDONLY);
    if (fd < 0) {
        httpd_resp_set_status(req, "404 Not Found");
        return httpd_resp_sendstr(req, "no such file");
    }
    uint8_t h[224];
    if (read(fd, h, sizeof(h)) != sizeof(h) || memcmp(h, "RIFF", 4) || memcmp(h + 8, "AVI ", 4) ||
        memcmp(h + 220, "movi", 4)) {
        close(fd);
        return bad_request(req, "not an AVI from this camera");
    }
    uint32_t us_per_frame = h[32] | h[33] << 8 | h[34] << 16 | (uint32_t)h[35] << 24;
    if (us_per_frame == 0 || us_per_frame > 1000000) {
        us_per_frame = 100000; /* the recording broke off and the header was not finished: 10 fps */
    }

    httpd_resp_set_type(req, "multipart/x-mixed-replace;boundary=" BOUNDARY);
    httpd_resp_set_hdr(req, "Cache-Control", "no-store");
    size_t cap = 512 * 1024;
    uint8_t *buf = heap_caps_malloc(cap, MALLOC_CAP_SPIRAM);
    esp_err_t err = buf ? ESP_OK : ESP_ERR_NO_MEM;
    int64_t next = esp_timer_get_time();
    uint32_t frames = 0, skipped = 0;
    s_replays++;
    while (err == ESP_OK) {
        uint8_t ck[8];
        if (read(fd, ck, 8) != 8) {
            break;
        }
        uint32_t len = ck[4] | ck[5] << 8 | ck[6] << 16 | (uint32_t)ck[7] << 24;
        if (memcmp(ck, "00dc", 4) != 0) {
            break; /* idx1 or garbage at the end of a file that broke off */
        }
        if (frames > 0 && esp_timer_get_time() > next + us_per_frame) {
            lseek(fd, len + (len & 1), SEEK_CUR); /* more than a frame behind */
            next += us_per_frame;
            skipped++;
            continue;
        }
        if (len > cap) {
            uint8_t *nb = heap_caps_realloc(buf, len, MALLOC_CAP_SPIRAM);
            if (!nb) {
                break;
            }
            buf = nb;
            cap = len;
        }
        if (read(fd, buf, len) != (ssize_t)len) {
            break;
        }
        if (len & 1) {
            lseek(fd, 1, SEEK_CUR);
        }
        int64_t wait = next - esp_timer_get_time();
        if (wait > 0) {
            vTaskDelay(pdMS_TO_TICKS(wait / 1000));
        }
        next += us_per_frame;
        char hdr[128];
        int hl = snprintf(hdr, sizeof(hdr), "\r\n--" BOUNDARY "\r\nContent-Type: image/jpeg\r\nContent-Length: %u\r\n\r\n",
                          (unsigned)len);
        err = httpd_resp_send_chunk(req, hdr, hl);
        if (err == ESP_OK) {
            err = httpd_resp_send_chunk(req, (const char *)buf, len);
        }
        frames++;
    }
    s_replays--;
    close(fd);
    free(buf);
    ESP_LOGI(TAG, "play %s: %u frames shown, %u skipped", clean, (unsigned)frames, (unsigned)skipped);
    if (err == ESP_OK) {
        httpd_resp_send_chunk(req, NULL, 0);
    }
    return ESP_OK;
}

static esp_err_t play_handler(httpd_req_t *req)
{
    return run_slow(req, play_job);
}

/* ---------- firmware update and ML models ---------- */

/* Only one of these at a time: a firmware update, a model upload, a switch to another model. */
static atomic_bool s_updating;

/* First read the file to the end: otherwise the connection breaks, and the client never gets the reason for the refusal. */
static esp_err_t upload_refuse(httpd_req_t *req, const char *status, const char *msg)
{
    char skip[512];
    while (httpd_req_recv(req, skip, sizeof(skip)) > 0) {
    }
    char buf[192];
    snprintf(buf, sizeof(buf), "{\"error\":\"%s\"}", msg);
    httpd_resp_set_status(req, status);
    httpd_resp_set_type(req, "application/json");
    return httpd_resp_sendstr(req, buf);
}

static const char *error_status(esp_err_t err)
{
    return err == ESP_ERR_INVALID_ARG     ? "400 Bad Request"
           : err == ESP_ERR_INVALID_STATE ? "409 Conflict"
                                          : "500 Internal Server Error";
}

/* After upload_begin, if the camera does not restart. */
static void upload_end(void)
{
    guard_hold_recording(false);
    atomic_store(&s_updating, false);
}

/* May this client write to flash now? true: s_updating is taken and no event will be recorded, call upload_end at the
 * end. false: already refused. */
static bool upload_begin(httpd_req_t *req)
{
    if (!ota_enabled()) {
        upload_refuse(req, "403 Forbidden", "network update is off: no OTA_PASSWORD in secrets.h");
        return false;
    }
    if (atomic_exchange(&s_updating, true)) {
        upload_refuse(req, "409 Conflict", "an update is already running");
        return false;
    }
    char password[65] = "";
    httpd_req_get_hdr_value_str(req, "X-OTA-Password", password, sizeof(password));
    if (!ota_password_ok(password)) {
        vTaskDelay(pdMS_TO_TICKS(1000));  /* at most one attempt per second: s_updating is still taken */
        upload_refuse(req, "403 Forbidden", "wrong password");
    } else {
        recorder_state_t r;
        recorder_get_state(&r);
        char query[64], confirm[4] = "";
        if (httpd_req_get_url_query_str(req, query, sizeof(query)) == ESP_OK) {
            httpd_query_key_value(query, "confirm", confirm, sizeof(confirm));
        }
        if (r.recording && !r.event) {
            upload_refuse(req, "409 Conflict", "recording to the card, stop it first");
        } else if (r.recording && strcmp(confirm, "1")) {
            upload_refuse(req, "409 Conflict", "an event is being recorded, the update ends its video: confirm it with ?confirm=1");
        } else {
            guard_hold_recording(true);
            return true;
        }
    }
    atomic_store(&s_updating, false);
    return false;
}

static esp_err_t ota_job(httpd_req_t *req, cJSON *body)
{
    if (!upload_begin(req)) {
        return ESP_FAIL;
    }
    char version[33] = "";
    const char *msg = NULL;
    esp_err_t err = ota_receive(req, version, sizeof(version), &msg);
    if (err != ESP_OK) {
        upload_refuse(req, error_status(err), msg);
        upload_end();
        return err;
    }
    cJSON *root = cJSON_CreateObject();
    cJSON_AddStringToObject(root, "version", version);
    cJSON_AddBoolToObject(root, "restarting", true);
    err = send_json(req, root);
    restart_soon();
    return err;
}

static esp_err_t ota_handler(httpd_req_t *req)
{
    return run_slow(req, ota_job);
}

static void add_text(cJSON *to, const char *key, const char *text)
{
    cJSON_AddItemToObject(to, key, text && text[0] ? cJSON_CreateString(text) : cJSON_CreateNull());
}

/* null instead of "yes" where nothing was compared. */
static void add_checked(cJSON *to, const model_state_t *st)
{
    cJSON_AddItemToObject(to, "self_test", st->checked ? cJSON_CreateTrue() : cJSON_CreateNull());
}

static cJSON *models_json(void)
{
    cJSON *root = cJSON_CreateObject();
    int active = model_active();
    cJSON_AddItemToObject(root, "active", active < 0 ? cJSON_CreateNull() : cJSON_CreateNumber(active));
    model_state_t st;
    model_get_state(&st);
    if (st.running) {
        cJSON *run = cJSON_AddObjectToObject(root, "running");
        cJSON_AddBoolToObject(run, "detector", st.detector);
        add_checked(run, &st);
        add_text(run, "answer", st.answer);
        cJSON_AddNumberToObject(run, "load_ms", lroundf(st.load_ms));
    } else {
        cJSON_AddNullToObject(root, "running");
    }
    add_text(root, "problem", model_problem());
    cJSON_AddBoolToObject(root, "self_test", model_self_test_ok());
    cJSON_AddNumberToObject(root, "max_bytes", model_slot_size());
    cJSON *slots = cJSON_AddArrayToObject(root, "slots");
    for (int i = 0; i < MODEL_SLOTS && model_slot_size(); i++) {
        model_slot_t m;
        model_slot_get(i, &m);
        if (!m.used) {
            cJSON_AddItemToArray(slots, cJSON_CreateNull());
            continue;
        }
        cJSON *o = cJSON_CreateObject();
        cJSON_AddStringToObject(o, "name", m.name);
        cJSON_AddNumberToObject(o, "bytes", m.bytes);
        cJSON_AddStringToObject(o, "sha256", m.sha256);
        add_text(o, "answer", m.answer);
        cJSON_AddBoolToObject(o, "ok", m.ok);
        cJSON_AddBoolToObject(o, "crashed", m.crashed);
        cJSON_AddItemToArray(slots, o);
    }
    return root;
}

static esp_err_t model_get_handler(httpd_req_t *req)
{
    return send_json(req, models_json());
}

/* A field of the query string; an empty string if there is none or it is too long. */
static const char *query_field(httpd_req_t *req, const char *key, char *out, size_t len)
{
    char query[320];
    out[0] = 0;
    if (httpd_req_get_url_query_str(req, query, sizeof(query)) != ESP_OK ||
        httpd_query_key_value(query, key, out, len) != ESP_OK) {
        out[0] = 0;
    }
    return out;
}

/* -1 if it is not a single digit. */
static int query_slot(httpd_req_t *req)
{
    char slot[8];
    query_field(req, "slot", slot, sizeof(slot));
    return slot[0] >= '0' && slot[0] <= '9' && !slot[1] ? slot[0] - '0' : -1;
}

static esp_err_t model_job(httpd_req_t *req, cJSON *body)
{
    if (!upload_begin(req)) {
        return ESP_FAIL;
    }
    char name[MODEL_NAME_LEN], sha256[65], answer[66];
    const char *msg = NULL;
    query_field(req, "name", name, sizeof(name));
    query_field(req, "sha256", sha256, sizeof(sha256));
    query_field(req, "answer", answer, sizeof(answer));
    esp_err_t err = model_receive(req, query_slot(req), name, sha256, answer, &msg);
    if (err == ESP_OK) {
        send_json(req, models_json());
    } else {
        upload_refuse(req, error_status(err), msg);
    }
    upload_end();
    return err;
}

static esp_err_t model_post_handler(httpd_req_t *req)
{
    return run_slow(req, model_job);
}

#define MODEL_BUSY "the model is busy: another picture is being processed or sent, or the model is being changed"

static const char *model_busy(void)
{
    return guard_on() ? "the camera is on guard, turn the guard off first: on = false to /api/guard"
           : search_on() ? "the camera is looking for people by itself, stop it first: on = false to /api/detect" : MODEL_BUSY;
}

/* The frame of the last /api/detect/capture, data is NULL if there is none. Belongs to the one who took the model. */
static cam_raw_t s_frame;

static void forget_frame(void)
{
    free(s_frame.data);
    s_frame = (cam_raw_t) {0};
}

/* Loading and the first run take about two seconds. */
static esp_err_t activate_job(httpd_req_t *req, cJSON *body)
{
    if (atomic_exchange(&s_updating, true)) {
        return upload_refuse(req, "409 Conflict", "an update is already running");
    }
    if (!model_take()) {
        atomic_store(&s_updating, false);
        return upload_refuse(req, "409 Conflict", model_busy());
    }
    forget_frame(); /* loading needs its memory */
    const char *msg = NULL;
    esp_err_t err = model_activate(query_slot(req), &msg);
    model_give();
    atomic_store(&s_updating, false);
    return err == ESP_OK ? send_json(req, models_json()) : upload_refuse(req, error_status(err), msg);
}

/* No password, as with the settings: it only chooses between models that were uploaded with the password. */
static esp_err_t model_activate_handler(httpd_req_t *req)
{
    return run_slow(req, activate_job);
}

/* ---------- finding objects ---------- */

/* -1 if there is no such field or it is not a whole number. */
static int query_number(httpd_req_t *req, const char *key)
{
    char text[8], *end;
    query_field(req, key, text, sizeof(text));
    long v = strtol(text, &end, 10);
    return text[0] && !*end ? v : -1;
}

static double tenths(float v)
{
    return lroundf(v * 10) / 10.0;
}

/* part: what the model got of s_frame; NULL if the picture came over the network. */
static cJSON *answer_json(const model_answer_t *a, const model_picture_t *part)
{
    cJSON *root = cJSON_CreateObject();
    if (part) {
        cJSON_AddNumberToObject(root, "frame_id", s_frame.id);
        cJSON_AddNumberToObject(root, "camera_us", (double)s_frame.ts_us);
        cJSON_AddNumberToObject(root, "width", s_frame.width);
        cJSON_AddNumberToObject(root, "height", s_frame.height);
        cJSON_AddItemToObject(root, "part", cJSON_CreateIntArray((const int[]) {part->x, part->y, part->w, part->h}, 4));
    }
    model_slot_t m;
    model_slot_get(model_active(), &m);
    cJSON_AddStringToObject(root, "model_sha256", m.sha256);
    cJSON *ms = cJSON_AddObjectToObject(root, "ms");
    cJSON_AddNumberToObject(ms, "pre", tenths(a->pre_ms));
    cJSON_AddNumberToObject(ms, "infer", tenths(a->infer_ms));
    cJSON_AddNumberToObject(ms, "post", tenths(a->post_ms));
    cJSON *found = cJSON_AddArrayToObject(root, "detections");
    for (int i = 0; i < a->count; i++) {
        cJSON *o = cJSON_CreateObject();
        cJSON_AddStringToObject(o, "class", a->boxes[i].name);
        cJSON_AddNumberToObject(o, "score", lround(a->boxes[i].score * 1e6) / 1e6);
        cJSON_AddItemToObject(o, "box", cJSON_CreateIntArray(a->boxes[i].box, 4));
        cJSON_AddItemToArray(found, o);
    }
    if (a->raw) {
        cJSON *tensors = cJSON_AddArrayToObject(root, "tensors");
        for (int i = 0; i < MODEL_TENSORS; i++) {
            cJSON *o = cJSON_CreateObject();
            cJSON_AddStringToObject(o, "name", a->tensors[i].name);
            cJSON_AddItemToObject(o, "shape", cJSON_CreateIntArray(a->tensors[i].shape, 4));
            cJSON_AddNumberToObject(o, "exponent", a->tensors[i].exponent);
            cJSON_AddItemToArray(tensors, o);
        }
    }
    return root;
}

static esp_err_t send_raw(httpd_req_t *req, const model_answer_t *a, const model_picture_t *part)
{
    cJSON *root = answer_json(a, part);
    char *txt = cJSON_PrintUnformatted(root);
    cJSON_Delete(root);
    if (!txt) {
        return httpd_resp_send_500(req);
    }
    httpd_resp_set_type(req, "application/octet-stream");
    esp_err_t err = httpd_resp_send_chunk(req, txt, strlen(txt));
    free(txt);
    if (err == ESP_OK && (err = httpd_resp_send_chunk(req, "\n", 1)) == ESP_OK &&
        (err = httpd_resp_send_chunk(req, (const char *)a->raw, a->raw_bytes)) == ESP_OK) {
        err = httpd_resp_send_chunk(req, NULL, 0);
    }
    return err;
}

/* Runs the model and sends its answer. */
static esp_err_t detect_and_reply(httpd_req_t *req, const model_picture_t *picture, bool is_frame)
{
    model_answer_t answer;
    const char *msg = NULL;
    int cores = query_number(req, "cores") == 2 ? 2 : 1;
    esp_err_t err = model_detect(picture, cores, query_number(req, "raw") == 1, &answer, &msg);
    if (err != ESP_OK) {
        return upload_refuse(req, error_status(err), msg);
    }
    const model_picture_t *part = is_frame ? picture : NULL;
    err = answer.raw ? send_raw(req, &answer, part) : send_json(req, answer_json(&answer, part));
    free(answer.raw);
    return err;
}

static esp_err_t detect_picture(httpd_req_t *req)
{
    int w = query_number(req, "w"), h = query_number(req, "h");
    if (w < MODEL_SIDE_MIN || w > MODEL_SIDE_MAX || h < MODEL_SIDE_MIN || h > MODEL_SIDE_MAX) {
        return upload_refuse(req, "400 Bad Request", "w and h: the size of the picture, from 32 to 1920");
    }
    if (w * h > MODEL_PIXELS_MAX) {
        return upload_refuse(req, "400 Bad Request", "the picture is bigger than 1920x1080");
    }
    size_t bytes = w * h * 3;
    if (req->content_len != bytes) {
        return upload_refuse(req, "400 Bad Request", "the body must be w * h * 3 bytes: RGB888, without a header");
    }
    uint8_t *rgb = heap_caps_malloc(bytes, MALLOC_CAP_SPIRAM);
    if (!rgb) {
        return upload_refuse(req, "500 Internal Server Error", "out of memory");
    }
    if (ota_recv_exact(req, rgb, bytes) != ESP_OK) {
        free(rgb);
        return ESP_FAIL; /* there is nobody to answer to */
    }
    model_picture_t picture = {.data = rgb, .width = w, .height = h};
    esp_err_t err = detect_and_reply(req, &picture, false);
    free(rgb);
    return err;
}

static esp_err_t detect_job(httpd_req_t *req, cJSON *body)
{
    if (!model_take()) {
        return upload_refuse(req, "409 Conflict", model_busy());
    }
    forget_frame(); /* a big picture needs its memory */
    esp_err_t err = detect_picture(req);
    model_give();
    return err;
}

static esp_err_t detect_image_handler(httpd_req_t *req)
{
    return run_slow(req, detect_job);
}

/* Reads which part of s_frame the model must get. false: such a part does not exist. */
static bool query_part(httpd_req_t *req, model_picture_t *p)
{
    static const char *const names[] = {"x", "y", "w", "h"};
    int v[4], given = 0;
    char text[8];
    for (int i = 0; i < 4; i++) {
        given += query_field(req, names[i], text, sizeof(text))[0] != 0;
        v[i] = query_number(req, names[i]);
    }
    if (!given) {
        v[0] = v[1] = 0;
        v[2] = p->width;
        v[3] = p->height;
    }
    p->x = v[0];
    p->y = v[1];
    p->w = v[2];
    p->h = v[3];
    return p->x >= 0 && p->y >= 0 && p->w >= MODEL_SIDE_MIN && p->h >= MODEL_SIDE_MIN && p->x + p->w <= p->width &&
           p->y + p->h <= p->height;
}

static esp_err_t detect_frame(httpd_req_t *req)
{
    forget_frame();
    esp_err_t err = camera_raw_get(pdMS_TO_TICKS(3000), &s_frame);
    if (err != ESP_OK) {
        return upload_refuse(req, "503 Service Unavailable", err == ESP_ERR_NO_MEM ? "out of memory" : "no frame");
    }
    model_picture_t picture = {.data = s_frame.data, .width = s_frame.width, .height = s_frame.height, .rgb565 = true};
    if (!query_part(req, &picture)) {
        char msg[128];
        snprintf(msg, sizeof(msg), "x, y, w and h: a part of the frame, %dx%d, with sides from %d", picture.width,
                 picture.height, MODEL_SIDE_MIN);
        return upload_refuse(req, "400 Bad Request", msg);
    }
    return detect_and_reply(req, &picture, true);
}

static esp_err_t detect_capture_job(httpd_req_t *req, cJSON *body)
{
    if (!model_take()) {
        return upload_refuse(req, "409 Conflict", model_busy());
    }
    esp_err_t err = detect_frame(req);
    model_give();
    return err;
}

static esp_err_t detect_capture_handler(httpd_req_t *req)
{
    return run_slow(req, detect_capture_job);
}

/* A frame takes a second or more over Wi-Fi. */
static esp_err_t frame_job(httpd_req_t *req, cJSON *body)
{
    if (!model_take()) {
        return upload_refuse(req, "409 Conflict", model_busy());
    }
    char id[16];
    unsigned long wanted = strtoul(query_field(req, "id", id, sizeof(id)), NULL, 10);
    esp_err_t err;
    if (!s_frame.data || !id[0] || wanted != s_frame.id) {
        err = upload_refuse(req, "404 Not Found", "no such frame: only the last one is kept");
    } else {
        httpd_resp_set_type(req, "application/octet-stream");
        httpd_resp_set_hdr(req, "Cache-Control", "no-store");
        err = httpd_resp_send(req, (const char *)s_frame.data, s_frame.len);
    }
    model_give();
    return err;
}

static esp_err_t frame_handler(httpd_req_t *req)
{
    return run_slow(req, frame_job);
}

/* ---------- the camera looks for people by itself ---------- */

static cJSON *search_json(void)
{
    search_state_t st;
    search_get_state(&st);
    cJSON *root = cJSON_CreateObject();
    cJSON_AddBoolToObject(root, "on", st.on);
    cJSON *rule = cJSON_AddObjectToObject(root, "rule");
    cJSON_AddStringToObject(rule, "class", SEARCH_CLASS);
    cJSON_AddNumberToObject(rule, "score", SEARCH_LIMIT);
    cJSON_AddNumberToObject(rule, "gone_after", SEARCH_GONE_AFTER);
    cJSON_AddBoolToObject(root, "person", st.person);
    cJSON_AddNumberToObject(root, "frames", st.frames);
    cJSON_AddNumberToObject(root, "errors", st.errors);
    cJSON_AddNumberToObject(root, "period_ms", tenths(st.period_ms));
    cJSON_AddNumberToObject(root, "session", st.session);
    cJSON_AddNumberToObject(root, "first", st.first);
    cJSON_AddNumberToObject(root, "last", st.last);
    return root;
}

static esp_err_t search_get_handler(httpd_req_t *req)
{
    return send_json(req, search_json());
}

/* The search keeps the model from its start to its stop. */
static esp_err_t search_job(httpd_req_t *req, cJSON *body)
{
    cJSON *on = cJSON_GetObjectItem(body, "on");
    if (!cJSON_IsBool(on)) {
        return bad_request(req, "on: true or false");
    }
    if (cJSON_IsFalse(on)) {
        if (search_stop()) {
            model_give();
        }
        return send_json(req, search_json());
    }
    if (search_on()) {
        return send_json(req, search_json());
    }
    if (!model_take()) {
        return upload_refuse(req, "409 Conflict", model_busy());
    }
    model_state_t st;
    model_get_state(&st);
    esp_err_t err = st.running && st.detector ? ESP_OK : ESP_ERR_INVALID_STATE;
    if (err == ESP_OK) {
        forget_frame();
        err = search_start();
    }
    if (err != ESP_OK) {
        model_give();
        return upload_refuse(req, error_status(err), err == ESP_ERR_INVALID_STATE
                             ? "no model that finds objects is running, see /api/model" : "out of memory");
    }
    return send_json(req, search_json());
}

static esp_err_t search_post_handler(httpd_req_t *req)
{
    return run_slow(req, search_job);
}

/* One line of the answer as one piece: httpd_resp_send_chunk makes three of it, and each may get lost apart. */
static bool send_line(httpd_req_t *req, const char *line)
{
    char piece[256];
    int len = snprintf(piece, sizeof(piece), "%x\r\n%s\n\r\n", (unsigned)strlen(line) + 1, line);
    return len < (int)sizeof(piece) && httpd_send(req, piece, len) == len;
}

static bool send_event(httpd_req_t *req, const search_event_t *e)
{
    char line[224];
    snprintf(line, sizeof(line),
             "{\"n\":%" PRIu32 ",\"event\":\"%s\",\"class\":\"" SEARCH_CLASS "\",\"score\":%.3f,\"frame_id\":%" PRIu32
             ",\"frame_us\":%" PRId64 ",\"event_us\":%" PRId64 "}",
             e->n, e->appeared ? "appeared" : "gone", e->score, e->frame_id, e->frame_us, e->event_us);
    return send_line(req, line);
}

/* The first line and the one that comes when there are no events. */
static bool send_journal(httpd_req_t *req)
{
    search_state_t st;
    search_get_state(&st);
    char line[224];
    snprintf(line, sizeof(line),
             "{\"session\":%" PRIu32 ",\"first\":%" PRIu32 ",\"last\":%" PRIu32 ",\"on\":%s,\"camera_us\":%" PRId64 "}",
             st.session, st.first, st.last, st.on ? "true" : "false", esp_timer_get_time());
    return send_line(req, line);
}

static esp_err_t events_job(httpd_req_t *req, cJSON *body)
{
    static const char head[] = "HTTP/1.1 200 OK\r\nContent-Type: application/x-ndjson\r\nCache-Control: no-store\r\n"
                               "Transfer-Encoding: chunked\r\n\r\n";
    char text[16];
    int after = query_number(req, "after");
    if (after < 0 && query_field(req, "after", text, sizeof(text))[0]) {
        return bad_request(req, "after: the number of an event");
    }
    bool wait = query_number(req, "wait") != 0;
    /* Otherwise an event waits until the computer confirms the one before it. */
    int now = 1;
    setsockopt(httpd_req_to_sockfd(req), IPPROTO_TCP, TCP_NODELAY, &now, sizeof(now));

    if (wait) {
        search_listen(); /* before the journal is read: an event in between is not lost */
    }
    uint32_t sent = MAX(after, 0);
    bool ok = httpd_send(req, head, sizeof(head) - 1) == sizeof(head) - 1 && send_journal(req);
    TickType_t spoke = xTaskGetTickCount();
    while (ok) {
        search_event_t e;
        if (search_next_event(sent, &e)) {
            ok = send_event(req, &e);
            sent = e.n;
        } else if (!wait || !search_listening()) {
            break;
        } else {
            TickType_t quiet = xTaskGetTickCount() - spoke;
            if (quiet < pdMS_TO_TICKS(EVENTS_QUIET_MS)) {
                ulTaskNotifyTake(pdTRUE, pdMS_TO_TICKS(EVENTS_QUIET_MS) - quiet);
                continue;
            }
            ok = send_journal(req);
        }
        spoke = xTaskGetTickCount();
    }
    if (wait) {
        search_unlisten();
    }
    if (ok) {
        httpd_send(req, "0\r\n\r\n", 5);
    }
    return ok ? ESP_OK : ESP_FAIL;
}

static esp_err_t events_handler(httpd_req_t *req)
{
    return run_slow(req, events_job);
}

/* ---------- the guard ---------- */

static cJSON *guard_json(void)
{
    guard_state_t g;
    guard_get_state(&g);
    const int64_t now = esp_timer_get_time();
    cJSON *root = cJSON_CreateObject();
    cJSON_AddBoolToObject(root, "on", g.on);
    cJSON_AddStringToObject(root, "state", g.state);
    cJSON_AddStringToObject(root, "problem", g.problem);
    cJSON_AddBoolToObject(root, "motion", g.motion);
    cJSON *alarm = cJSON_AddObjectToObject(root, "alarm");
    cJSON_AddBoolToObject(alarm, "on", g.alarm);
    cJSON_AddItemToObject(alarm, "types", types_json(g.who));
    cJSON_AddNumberToObject(alarm, "seconds", g.alarm ? tenths((now - g.alarm_us) / 1e6f) : 0);
    cJSON_AddNumberToObject(alarm, "quiet_s", g.alarm ? tenths((now - g.quiet_us) / 1e6f) : 0);
    cJSON_AddStringToObject(alarm, "event", g.file);
    cJSON_AddBoolToObject(root, "siren", g.siren);
    cJSON_AddItemToObject(root, "siren_for", types_json(g.settings.loud));
    cJSON_AddNumberToObject(root, "siren_volume", g.settings.volume);
    cJSON *rule = cJSON_AddObjectToObject(root, "rule");
    cJSON_AddNumberToObject(rule, "score", ALARM_SCORE);
    cJSON_AddNumberToObject(rule, "cells", ALARM_INSIDE);
    cJSON_AddNumberToObject(rule, "quiet_s", ALARM_QUIET_US / 1000000);
    cJSON_AddNumberToObject(root, "frames", g.frames);
    cJSON_AddNumberToObject(root, "looks", g.looks);
    cJSON_AddNumberToObject(root, "errors", g.errors);
    cJSON_AddNumberToObject(root, "motion_ms", tenths(g.motion_ms));
    cJSON_AddNumberToObject(root, "look_ms", tenths(g.look_ms));
    cJSON_AddNumberToObject(root, "period_ms", tenths(g.period_ms));
    cJSON_AddNumberToObject(root, "session", g.session);
    cJSON_AddNumberToObject(root, "last", g.last);
    return root;
}

static esp_err_t guard_get_handler(httpd_req_t *req)
{
    return send_json(req, guard_json());
}

/* A set of kinds from ["person","dog"]: false, there is no such kind. */
static bool read_types(const cJSON *list, unsigned *kinds)
{
    *kinds = 0;
    const cJSON *it;
    cJSON_ArrayForEach(it, list) {
        int k = 0;
        while (k < ALARM_KINDS && !(cJSON_IsString(it) && !strcmp(it->valuestring, alarm_kind_name(k)))) {
            k++;
        }
        if (k == ALARM_KINDS) {
            return false;
        }
        *kinds |= 1u << k;
    }
    return true;
}

static esp_err_t guard_job(httpd_req_t *req, cJSON *body)
{
    const cJSON *on = cJSON_GetObjectItem(body, "on"), *types = cJSON_GetObjectItem(body, "siren_for");
    const cJSON *volume = cJSON_GetObjectItem(body, "siren_volume");
    guard_settings_t s;
    guard_get_settings(&s);
    /* Everything is checked before anything changes. */
    if ((on && !cJSON_IsBool(on)) || (!on && !types && !volume)) {
        return bad_request(req, "need on: true or false, siren_for or siren_volume");
    }
    if (types && (!cJSON_IsArray(types) || !read_types(types, &s.loud))) {
        return bad_request(req, "siren_for: a list of person, vehicle, animal");
    }
    if (volume && (!cJSON_IsNumber(volume) || volume->valuedouble < 0 || volume->valuedouble > 100)) {
        return bad_request(req, "siren_volume: from 0 to 100");
    }
    if (volume) {
        s.volume = volume->valueint;
    }
    if ((types || volume) && guard_set_settings(&s) != ESP_OK) {
        return upload_refuse(req, error_status(ESP_FAIL), "the settings could not be saved");
    }
    if (cJSON_IsFalse(on)) {
        guard_stop();
    } else if (cJSON_IsTrue(on) && !guard_on()) {
        if (!model_take()) {
            return upload_refuse(req, "409 Conflict", model_busy());
        }
        forget_frame(); /* the guard needs its memory */
        model_give();
        if (guard_start() != ESP_OK) {
            return upload_refuse(req, error_status(ESP_ERR_NO_MEM), "out of memory");
        }
    }
    return send_json(req, guard_json());
}

static esp_err_t guard_post_handler(httpd_req_t *req)
{
    return run_slow(req, guard_job);
}

/* Piece by piece: all the lines together would take too much of the internal memory. */
static esp_err_t journal_job(httpd_req_t *req, cJSON *body)
{
    int after = query_number(req, "after");
    guard_state_t g;
    guard_get_state(&g);
    char text[320];
    snprintf(text, sizeof(text), "{\"session\":%" PRIu32 ",\"last\":%" PRIu32 ",\"uptime_s\":%.1f,\"entries\":[", g.session,
             g.last, esp_timer_get_time() / 1e6);
    httpd_resp_set_type(req, "application/json");
    esp_err_t err = httpd_resp_sendstr_chunk(req, text);
    guard_entry_t e;
    const char *comma = "";
    for (uint32_t n = MAX(after, 0); err == ESP_OK && n < g.last && guard_next_entry(n, &e); n = e.n) {
        int len = snprintf(text, sizeof(text), "%s\n{\"n\":%" PRIu32 ",\"what\":\"%s\",\"start_s\":%.1f,\"seconds\":%.1f,\"going\":%s",
                           comma, e.n, e.what == GUARD_ALARM ? "alarm" : "motion", e.start_us / 1e6,
                           (e.end_us - e.start_us) / 1e6, e.going ? "true" : "false");
        if (e.what == GUARD_ALARM) {
            cJSON *types = types_json(e.who);
            char *list = cJSON_PrintUnformatted(types);
            snprintf(text + len, sizeof(text) - len, ",\"types\":%s,\"event\":\"%s\"}", list ? list : "[]", e.file);
            cJSON_free(list);
            cJSON_Delete(types);
        } else {
            snprintf(text + len, sizeof(text) - len, ",\"box\":[%d,%d,%d,%d],\"frame\":[%u,%u]}", e.box[0], e.box[1],
                     e.box[2], e.box[3], e.width, e.height);
        }
        comma = ",";
        err = httpd_resp_sendstr_chunk(req, text);
    }
    if (err == ESP_OK) {
        err = httpd_resp_sendstr_chunk(req, "]}");
    }
    return err == ESP_OK ? httpd_resp_sendstr_chunk(req, NULL) : err;
}

static esp_err_t journal_handler(httpd_req_t *req)
{
    return run_slow(req, journal_job);
}

static esp_err_t siren_handler(httpd_req_t *req)
{
    cJSON *j = recv_json(req);
    cJSON *on = j ? cJSON_GetObjectItem(j, "on") : NULL;
    bool known = cJSON_IsBool(on), start = cJSON_IsTrue(on);
    cJSON_Delete(j);
    if (!known) {
        return bad_request(req, "on: true or false");
    }
    guard_siren(start);
    return send_json(req, guard_json());
}

typedef struct {
    event_file_t *list; /* in the external memory: there may be a thousand of them */
    size_t count, room;
} found_events_t;

static bool add_event_file(const event_file_t *e, void *arg)
{
    found_events_t *f = arg;
    if (f->count == f->room) {
        size_t room = f->room ? 2 * f->room : 64;
        event_file_t *more = heap_caps_realloc(f->list, room * sizeof(*more), MALLOC_CAP_SPIRAM);
        if (!more) {
            return false;
        }
        f->list = more;
        f->room = room;
    }
    f->list[f->count++] = *e;
    return true;
}

static int newest_first(const void *a, const void *b)
{
    uint32_t x = ((const event_file_t *)a)->n, y = ((const event_file_t *)b)->n;
    return x < y ? 1 : x > y ? -1 : 0;
}

static esp_err_t events_list_job(httpd_req_t *req, cJSON *body)
{
    sdcard_info_t info;
    sdcard_get_info(&info);
    guard_state_t g;
    guard_get_state(&g);
    found_events_t f = {0};
    events_list(add_event_file, &f);
    if (f.count) {
        qsort(f.list, f.count, sizeof(*f.list), newest_first);
    }
    char text[256];
    snprintf(text, sizeof(text), "{\"mounted\":%s,\"free_mb\":%llu,\"size_mb\":%llu,\"min_free_mb\":%llu,\"events\":[",
             info.mounted ? "true" : "false", info.free_bytes >> 20, info.size_bytes >> 20, EVENTS_MIN_FREE >> 20);
    httpd_resp_set_type(req, "application/json");
    esp_err_t err = httpd_resp_sendstr_chunk(req, text);
    for (size_t i = 0; i < f.count && err == ESP_OK; i++) {
        const event_file_t *e = &f.list[i];
        unsigned kinds = 0;
        for (int k = 0; k < ALARM_KINDS; k++) {
            kinds |= (unsigned)(strstr(e->name, alarm_kind_name(k)) != NULL) << k;
        }
        cJSON *types = types_json(kinds);
        char *list = cJSON_PrintUnformatted(types);
        snprintf(text, sizeof(text), "%s\n{\"n\":%" PRIu32 ",\"name\":\"%s\",\"types\":%s,\"bytes\":%llu,\"recording\":%s}",
                 i ? "," : "", e->n, e->name, list ? list : "[]", e->bytes, strcmp(e->name, g.file) ? "false" : "true");
        cJSON_free(list);
        cJSON_Delete(types);
        err = httpd_resp_sendstr_chunk(req, text);
    }
    free(f.list);
    if (err == ESP_OK) {
        err = httpd_resp_sendstr_chunk(req, "]}");
    }
    return err == ESP_OK ? httpd_resp_sendstr_chunk(req, NULL) : err;
}

static esp_err_t events_get_handler(httpd_req_t *req)
{
    return run_slow(req, events_list_job);
}

static esp_err_t events_delete_handler(httpd_req_t *req)
{
    char name[EVENTS_NAME];
    query_field(req, "name", name, sizeof(name));
    if (!events_is_name(name)) {
        return bad_request(req, "need ?name=EVENT");
    }
    guard_state_t g;
    guard_get_state(&g);
    if (!strcmp(g.file, name)) {
        return upload_refuse(req, "409 Conflict", "this event is being recorded");
    }
    if (events_delete(name) != ESP_OK) {
        return upload_refuse(req, "404 Not Found", "no such event");
    }
    return events_get_handler(req);
}

esp_err_t web_start(void)
{
    httpd_config_t cfg = HTTPD_DEFAULT_CONFIG();
    cfg.max_uri_handlers = 40;
    cfg.uri_match_fn = httpd_uri_match_wildcard; /* for downloads from the card: /sd/<name> */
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
        {.uri = "/api/ota", .method = HTTP_POST, .handler = ota_handler},
        {.uri = "/api/model", .method = HTTP_GET, .handler = model_get_handler},
        {.uri = "/api/model", .method = HTTP_POST, .handler = model_post_handler},
        {.uri = "/api/model/activate", .method = HTTP_POST, .handler = model_activate_handler},
        {.uri = "/api/detect/image", .method = HTTP_POST, .handler = detect_image_handler},
        {.uri = "/api/detect/capture", .method = HTTP_POST, .handler = detect_capture_handler},
        {.uri = "/api/detect/frame", .method = HTTP_GET, .handler = frame_handler},
        {.uri = "/api/detect", .method = HTTP_GET, .handler = search_get_handler},
        {.uri = "/api/detect", .method = HTTP_POST, .handler = search_post_handler},
        {.uri = "/api/detect/events", .method = HTTP_GET, .handler = events_handler},
        {.uri = "/api/guard", .method = HTTP_GET, .handler = guard_get_handler},
        {.uri = "/api/guard", .method = HTTP_POST, .handler = guard_post_handler},
        {.uri = "/api/guard/journal", .method = HTTP_GET, .handler = journal_handler},
        {.uri = "/api/siren", .method = HTTP_POST, .handler = siren_handler},
        {.uri = "/api/events", .method = HTTP_GET, .handler = events_get_handler},
        {.uri = "/api/events", .method = HTTP_DELETE, .handler = events_delete_handler},
        {.uri = "/api/test/tone", .method = HTTP_POST, .handler = tone_handler},
        {.uri = "/api/test/mic", .method = HTTP_POST, .handler = mic_handler},
        {.uri = "/api/test/stop", .method = HTTP_POST, .handler = stop_handler},
        {.uri = "/api/test/sd", .method = HTTP_POST, .handler = sd_handler},
        {.uri = "/api/test/wifi", .method = HTTP_GET, .handler = wifi_test_handler},
        {.uri = "/api/record", .method = HTTP_GET, .handler = record_get_handler},
        {.uri = "/api/record", .method = HTTP_POST, .handler = record_post_handler},
        {.uri = "/api/files", .method = HTTP_GET, .handler = files_get_handler},
        {.uri = "/api/files", .method = HTTP_DELETE, .handler = files_delete_handler},
        {.uri = "/sd/*", .method = HTTP_GET, .handler = download_handler},
        {.uri = "/play/*", .method = HTTP_GET, .handler = play_handler},
    };
    for (size_t i = 0; i < sizeof(uris) / sizeof(uris[0]); i++) {
        httpd_register_uri_handler(srv, &uris[i]);
    }
    ESP_LOGI(TAG, "http server on :%d", cfg.server_port);
    return ESP_OK;
}
