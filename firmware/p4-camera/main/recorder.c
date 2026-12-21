/*
 * Запись MJPEG в AVI на microSD.
 *
 * Устройство файла (AVI 1.0, один видеопоток):
 *   RIFF 'AVI '
 *     LIST 'hdrl'  avih, LIST 'strl' (strh, strf)       — 212 байт, размеры дописываются в конце
 *     LIST 'movi'  '00dc' <JPEG> ...                      — кадры по мере записи
 *     idx1         по 16 байт на кадр                      — индекс, пишется при остановке
 * Если запись оборвалась (питание, карта вынута), индекса нет; VLC такой файл всё равно
 * откроет и предложит восстановить индекс.
 *
 * Раз в секунду файл сохраняется на карте (fsync): без этого FATFS не обновляет размер файла,
 * и при сбое пропадает всё записанное (так получился REC00005.AVI в 0 байт). Если запись на
 * карту не удалась, карта переподключается, файл обрезается до последнего сохранённого места,
 * и запись продолжается: теряется не больше секунды. Сбои бывают, потому что карта и Wi-Fi
 * (ESP32-C6) делят один контроллер SDMMC, а у драйвера ESP-IDF общая очередь событий.
 */
#include "recorder.h"

#include <dirent.h>
#include <fcntl.h>
#include <stdio.h>
#include <string.h>
#include <unistd.h>

#include "camera.h"
#include "esp_heap_caps.h"
#include "esp_log.h"
#include "esp_timer.h"
#include "freertos/FreeRTOS.h"
#include "freertos/semphr.h"
#include "freertos/task.h"
#include "sdcard.h"

#define WBUF_BYTES   (64 * 1024)                  /* запись на карту блоками по 64 КБ */
#define MAX_FILE     (2000ULL * 1024 * 1024)
#define HDR_BYTES    224                          /* всё до первого кадра */
#define MOVI_FOURCC  220                          /* смещение 'movi': от него считается idx1 */
#define SYNC_US      (1000 * 1000)                /* fsync раз в секунду */
#define MAX_RECOVER  5                            /* столько раз подряд переподключать карту */

static const char *TAG = "recorder";

static SemaphoreHandle_t s_lock;    /* s_st */
static recorder_state_t s_st;
static volatile bool s_stop;
static TaskHandle_t s_task;

typedef struct {
    uint32_t off, len;
} idx_t;

/* ---------- буфер записи ---------- */

typedef struct {
    int fd;
    uint8_t *buf;
    size_t used;
    uint64_t total;
    bool failed;
} wbuf_t;

static void wb_flush(wbuf_t *w)
{
    if (w->used && !w->failed) {
        if (write(w->fd, w->buf, w->used) != (ssize_t)w->used) {
            w->failed = true;
        }
    }
    w->used = 0;
}

static void wb_put(wbuf_t *w, const void *data, size_t len)
{
    const uint8_t *p = data;
    w->total += len;
    while (len) {
        size_t n = WBUF_BYTES - w->used;
        n = n < len ? n : len;
        memcpy(w->buf + w->used, p, n);
        w->used += n;
        p += n;
        len -= n;
        if (w->used == WBUF_BYTES) {
            wb_flush(w);
        }
    }
}

static void put32(uint8_t *p, uint32_t v)
{
    p[0] = v;
    p[1] = v >> 8;
    p[2] = v >> 16;
    p[3] = v >> 24;
}

static void put16(uint8_t *p, uint16_t v)
{
    p[0] = v;
    p[1] = v >> 8;
}

/* Заголовок с нулями там, где размеры станут известны в конце. */
static void avi_header(uint8_t *h, uint16_t w, uint16_t hgt)
{
    memset(h, 0, HDR_BYTES);
    memcpy(h + 0, "RIFF", 4);
    memcpy(h + 8, "AVI ", 4);
    memcpy(h + 12, "LIST", 4);
    put32(h + 16, 200 - 8);
    memcpy(h + 20, "hdrl", 4);

    memcpy(h + 24, "avih", 4);
    put32(h + 28, 56);
    uint8_t *a = h + 32;
    put32(a + 12, 0x10);                 /* AVIF_HASINDEX */
    put32(a + 24, 1);                    /* потоков */
    put32(a + 32, w);
    put32(a + 36, hgt);

    memcpy(h + 88, "LIST", 4);
    put32(h + 92, 4 + 64 + 48);
    memcpy(h + 96, "strl", 4);
    memcpy(h + 100, "strh", 4);
    put32(h + 104, 56);
    uint8_t *s = h + 108;
    memcpy(s + 0, "vids", 4);
    memcpy(s + 4, "MJPG", 4);
    put32(s + 40, 0xffffffff);           /* dwQuality: по умолчанию */
    put16(s + 52, w);
    put16(s + 54, hgt);

    memcpy(h + 164, "strf", 4);
    put32(h + 168, 40);
    uint8_t *b = h + 172;
    put32(b + 0, 40);
    put32(b + 4, w);
    put32(b + 8, hgt);
    put16(b + 12, 1);
    put16(b + 14, 24);
    memcpy(b + 16, "MJPG", 4);
    put32(b + 20, (uint32_t)w * hgt * 3);

    memcpy(h + 212, "LIST", 4);
    memcpy(h + 220, "movi", 4);
}

/* Дописать размеры и частоту в заголовок. */
static void avi_finish(int fd, uint32_t frames, uint32_t max_frame, uint64_t movi_bytes, uint64_t file_bytes,
                       float fps)
{
    uint8_t v[4];
    uint32_t us_per_frame = fps > 0 ? (uint32_t)(1e6f / fps) : 0;
    uint32_t rate = (uint32_t)(fps * 1000 + 0.5f);
    struct {
        uint32_t off, val;
    } p[] = {
        {4, (uint32_t)(file_bytes - 8)},
        {32 + 0, us_per_frame},
        {32 + 4, (uint32_t)(fps * max_frame)},  /* dwMaxBytesPerSec, оценка */
        {32 + 16, frames},
        {32 + 28, max_frame},
        {108 + 20, 1000},                       /* dwScale */
        {108 + 24, rate},                       /* dwRate: fps = rate / scale */
        {108 + 32, frames},                     /* dwLength */
        {108 + 36, max_frame},
        {216, (uint32_t)(movi_bytes + 4)},      /* LIST movi: 'movi' и кадры */
    };
    for (size_t i = 0; i < sizeof(p) / sizeof(p[0]); i++) {
        put32(v, p[i].val);
        lseek(fd, p[i].off, SEEK_SET);
        write(fd, v, 4);
    }
}

/* Следующий свободный номер REC#####.AVI; -1 — каталог не читается (иначе можно затереть
 * REC00001.AVI). */
static int next_number(void)
{
    int max = 0;
    DIR *d = opendir(SDCARD_MOUNT);
    if (!d && sdcard_remount() == ESP_OK) {
        d = opendir(SDCARD_MOUNT);
    }
    if (!d) {
        return -1;
    }
    struct dirent *e;
    while ((e = readdir(d))) {
        int n;
        if (sscanf(e->d_name, "REC%5d.AVI", &n) == 1 || sscanf(e->d_name, "rec%5d.avi", &n) == 1) {
            max = n > max ? n : max;
        }
    }
    closedir(d);
    return max + 1;
}

static void set_error(const char *msg)
{
    xSemaphoreTake(s_lock, portMAX_DELAY);
    strlcpy(s_st.error, msg, sizeof(s_st.error));
    xSemaphoreGive(s_lock);
}

static void rec_task(void *arg)
{
    char path[48];
    xSemaphoreTake(s_lock, portMAX_DELAY);
    snprintf(path, sizeof(path), SDCARD_MOUNT "/%s", s_st.file);
    xSemaphoreGive(s_lock);

    wbuf_t w = {.fd = -1};
    bool header_done = false;
    /* последнее место, сохранённое на карте: к нему откатываемся при сбое */
    struct {
        uint64_t total, movi;
        size_t frames;
        uint32_t max_frame;
    } synced = {0};
    w.buf = heap_caps_malloc(WBUF_BYTES, MALLOC_CAP_DMA | MALLOC_CAP_INTERNAL);
    size_t idx_cap = 4096, frames = 0;
    idx_t *idx = heap_caps_malloc(idx_cap * sizeof(idx_t), MALLOC_CAP_SPIRAM);
    size_t fbuf_cap = 512 * 1024;
    uint8_t *fbuf = heap_caps_malloc(fbuf_cap, MALLOC_CAP_SPIRAM);
    if (!w.buf || !idx || !fbuf) {
        set_error("нет памяти");
        goto out;
    }
    w.fd = open(path, O_WRONLY | O_CREAT | O_TRUNC, 0644);
    if (w.fd < 0 && sdcard_remount() == ESP_OK) {
        w.fd = open(path, O_WRONLY | O_CREAT | O_TRUNC, 0644);
    }
    if (w.fd < 0) {
        set_error("не открылся файл на карте");
        goto out;
    }

    cam_frame_t f;
    uint32_t seq = 0, max_frame = 0;
    uint64_t movi = 0;
    int64_t t_first = 0, t_last = 0;
    int64_t last_sync = esp_timer_get_time();
    int recover_run = 0;

    while (!s_stop) {
        if (!camera_frame_get(seq, pdMS_TO_TICKS(1000), &f)) {
            continue;
        }
        seq = f.seq;
        if (!header_done) {
            uint8_t hdr[HDR_BYTES];
            avi_header(hdr, f.width, f.height);
            wb_put(&w, hdr, sizeof(hdr));
            header_done = true;
            t_first = f.ts_us;
        }
        /* копия кадра, чтобы не держать буфер камеры, пока идёт запись на карту */
        if (f.len > fbuf_cap) {
            uint8_t *nb = heap_caps_realloc(fbuf, f.len, MALLOC_CAP_SPIRAM);
            if (!nb) {
                camera_frame_put(&f);
                set_error("нет памяти под кадр");
                break;
            }
            fbuf = nb;
            fbuf_cap = f.len;
        }
        uint32_t len = f.len;
        memcpy(fbuf, f.data, len);
        t_last = f.ts_us;
        camera_frame_put(&f);

        if (frames == idx_cap) {
            idx_t *ni = heap_caps_realloc(idx, idx_cap * 2 * sizeof(idx_t), MALLOC_CAP_SPIRAM);
            if (!ni) {
                set_error("нет памяти под индекс");
                break;
            }
            idx = ni;
            idx_cap *= 2;
        }
        uint8_t ck[8];
        memcpy(ck, "00dc", 4);
        put32(ck + 4, len);
        idx[frames++] = (idx_t){.off = (uint32_t)(4 + movi), .len = len};
        wb_put(&w, ck, 8);
        wb_put(&w, fbuf, len);
        if (len & 1) {
            wb_put(&w, "", 1);
        }
        movi += 8 + len + (len & 1);
        max_frame = len > max_frame ? len : max_frame;

        float secs = (t_last - t_first) / 1e6f;
        xSemaphoreTake(s_lock, portMAX_DELAY);
        s_st.frames = frames;
        s_st.bytes = w.total;
        s_st.seconds = secs;
        s_st.fps = secs > 0 ? (frames - 1) / secs : 0;
        xSemaphoreGive(s_lock);

        if (!w.failed && esp_timer_get_time() - last_sync > SYNC_US) {
            wb_flush(&w);
            if (!w.failed && fsync(w.fd) != 0) {
                w.failed = true;
            }
            if (!w.failed) {
                synced.total = w.total;
                synced.movi = movi;
                synced.frames = frames;
                synced.max_frame = max_frame;
                recover_run = 0;
            }
            last_sync = esp_timer_get_time();
        }
        if (w.failed) {
            /* переподключить карту и продолжить с последнего сохранённого места */
            if (++recover_run > MAX_RECOVER) {
                sdcard_info_t si;
                sdcard_get_info(&si);
                set_error(si.mounted && si.free_bytes < 64ULL * 1024 * 1024 ? "карта заполнена" : "карта не отвечает");
                break;
            }
            ESP_LOGW(TAG, "сбой записи на карту, переподключаю (%d), откат к %u кадрам", recover_run,
                     (unsigned)synced.frames);
            close(w.fd);
            w.fd = -1;
            vTaskDelay(pdMS_TO_TICKS(200));
            if (sdcard_remount() != ESP_OK) {
                set_error("карта не отвечает или вынута");
                break;
            }
            w.fd = open(path, O_RDWR);
            if (w.fd < 0 || ftruncate(w.fd, synced.total) != 0 || lseek(w.fd, 0, SEEK_END) < 0) {
                set_error("после сбоя файл не открылся");
                break;
            }
            w.used = 0;
            w.failed = false;
            w.total = synced.total;
            movi = synced.movi;
            frames = synced.frames;
            max_frame = synced.max_frame;
            header_done = synced.total > 0;
            if (!header_done) {
                seq = 0; /* заголовок не успел сохраниться: начать файл заново */
            }
            last_sync = esp_timer_get_time();
            xSemaphoreTake(s_lock, portMAX_DELAY);
            s_st.recoveries++;
            xSemaphoreGive(s_lock);
            continue;
        }
        if (w.total + frames * 16 + fbuf_cap > MAX_FILE) {
            set_error("файл дошёл до 2 ГБ");
            break;
        }
    }

    if (header_done && !w.failed) {
        /* индекс */
        uint8_t h[8];
        memcpy(h, "idx1", 4);
        put32(h + 4, frames * 16);
        wb_put(&w, h, 8);
        for (size_t i = 0; i < frames; i++) {
            uint8_t e[16];
            memcpy(e, "00dc", 4);
            put32(e + 4, 0x10); /* AVIIF_KEYFRAME: в MJPEG каждый кадр ключевой */
            put32(e + 8, idx[i].off);
            put32(e + 12, idx[i].len);
            wb_put(&w, e, 16);
        }
        wb_flush(&w);
        float secs = (t_last - t_first) / 1e6f;
        float fps = frames > 1 && secs > 0 ? (frames - 1) / secs : 1;
        avi_finish(w.fd, frames, max_frame, movi, w.total, fps);
        ESP_LOGI(TAG, "%s: %u кадров, %.1f с, %.1f к/с, %.1f МБ", path, (unsigned)frames, secs, fps,
                 w.total / 1048576.0);
    }

out:
    if (w.fd >= 0) {
        fsync(w.fd);
        close(w.fd);
    }
    if (w.fd >= 0 && header_done && w.failed) {
        /* выходим после сбоя: хотя бы сохранённое до него осталось читаемым */
        ftruncate(w.fd, synced.total);
    }
    if (w.fd >= 0 && frames == 0) {
        unlink(path); /* пустой файл не оставляем */
    }
    free(w.buf);
    free(idx);
    free(fbuf);
    xSemaphoreTake(s_lock, portMAX_DELAY);
    s_st.recording = false;
    s_task = NULL;
    xSemaphoreGive(s_lock);
    vTaskDelete(NULL);
}

esp_err_t recorder_start(void)
{
    if (!s_lock) {
        s_lock = xSemaphoreCreateMutex();
    }
    if (recorder_active()) {
        return ESP_ERR_INVALID_STATE;
    }
    esp_err_t err = sdcard_mount();
    if (err != ESP_OK) {
        return ESP_ERR_NOT_FOUND;
    }
    int num = next_number();
    if (num < 0) {
        return ESP_ERR_NOT_FOUND;
    }
    sdcard_info_t si;
    sdcard_get_info(&si);
    if (si.free_bytes < 64ULL * 1024 * 1024) {
        return ESP_ERR_NO_MEM;
    }
    xSemaphoreTake(s_lock, portMAX_DELAY);
    memset(&s_st, 0, sizeof(s_st));
    snprintf(s_st.file, sizeof(s_st.file), "REC%05d.AVI", num);
    s_st.recording = true;
    s_stop = false;
    xSemaphoreGive(s_lock);
    if (xTaskCreatePinnedToCore(rec_task, "recorder", 6144, NULL, 4, &s_task, 0) != pdPASS) {
        xSemaphoreTake(s_lock, portMAX_DELAY);
        s_st.recording = false;
        xSemaphoreGive(s_lock);
        return ESP_ERR_NO_MEM;
    }
    ESP_LOGI(TAG, "запись в %s", s_st.file);
    return ESP_OK;
}

esp_err_t recorder_stop(void)
{
    if (!recorder_active()) {
        return ESP_ERR_INVALID_STATE;
    }
    s_stop = true;
    /* дождаться, пока файл закроется: после ответа его уже можно скачать */
    for (int i = 0; i < 100 && recorder_active(); i++) {
        vTaskDelay(pdMS_TO_TICKS(50));
    }
    return ESP_OK;
}

bool recorder_active(void)
{
    if (!s_lock) {
        return false;
    }
    xSemaphoreTake(s_lock, portMAX_DELAY);
    bool r = s_st.recording;
    xSemaphoreGive(s_lock);
    return r;
}

void recorder_get_state(recorder_state_t *st)
{
    if (!s_lock) {
        memset(st, 0, sizeof(*st));
        return;
    }
    xSemaphoreTake(s_lock, portMAX_DELAY);
    *st = s_st;
    xSemaphoreGive(s_lock);
}
