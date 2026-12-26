/*
 * Камера: OV5647 по MIPI CSI -> ISP -> RGB565 -> аппаратный JPEG.
 *
 * Одна задача захвата владеет /dev/video0: берёт кадры, кодирует их в JPEG и кладёт в кольцо
 * из JPEG_SLOTS буферов. Зрители (HTTP-поток, снимок) берут последний кадр по счётчику ссылок,
 * поэтому кадр кодируется один раз на всех. Кодирование идёт, только пока кто-то смотрит.
 */
#include "camera.h"

#include <errno.h>
#include <fcntl.h>
#include <inttypes.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/mman.h>
#include <unistd.h>

#include "driver/jpeg_encode.h"
#include "esp_check.h"
#include "esp_heap_caps.h"
#include "esp_log.h"
#include "esp_timer.h"
#include "esp_video_device.h"
#include "esp_video_init.h"
#include "esp_video_ioctl.h"
#include "freertos/event_groups.h"
#include "freertos/queue.h"
#include "freertos/semphr.h"
#include "freertos/task.h"
#include "linux/videodev2.h"
#include "ov5647_types.h"

#define CAM_I2C_FREQ      100000
#define CAP_BUFFERS       3
#define JPEG_SLOTS        4
#define JPEG_SLOT_BYTES   (1920 * 1088)       /* с запасом для 1080p */
#define DEMAND_TIMEOUT_US (2 * 1000 * 1000)   /* кодировать ещё 2 с после последнего запроса кадра */
#define EV_NEW_FRAME      BIT0
/* Драйвер OV5647 в esp_cam_sensor с HFLIP = 0 отдаёт зеркальную картинку (надписи читаются
 * задом наперёд). Чтобы «Отразить» = выкл. давало нормальное изображение, бит инвертируем. */
#define SENSOR_HFLIP_INVERTED 1

static const char *TAG = "camera";

typedef struct {
    uint8_t *data;
    size_t len;
    uint32_t seq;
    int64_t ts_us;
    uint16_t w, h;
    int refs;          /* -1: пишется кодером */
} slot_t;

typedef struct {
    cam_settings_t s;
    esp_err_t result;
} apply_req_t;

static int s_fd = -1;
static int s_isp_fd = -1;
static uint8_t *s_cap_buf[CAP_BUFFERS];
static uint32_t s_cap_len[CAP_BUFFERS];

static cam_mode_t s_modes[CAM_MAX_MODES];
static int s_mode_count;
static esp_cam_sensor_format_t s_sensor_fmts[CAM_MAX_MODES];
static esp_cam_sensor_isp_info_t *s_isp_info[CAM_MAX_MODES];  /* свои копии: порядок цветов зависит от переворота */

static cam_ctrl_info_t s_ctrls[CAM_CTRL_COUNT] = {
    [CAM_CTRL_BRIGHTNESS] = {.key = "brightness"},
    [CAM_CTRL_CONTRAST] = {.key = "contrast"},
    [CAM_CTRL_SATURATION] = {.key = "saturation"},
    [CAM_CTRL_HUE] = {.key = "hue"},
};
static const uint32_t s_ctrl_cid[CAM_CTRL_COUNT] = {
    V4L2_CID_BRIGHTNESS, V4L2_CID_CONTRAST, V4L2_CID_SATURATION, V4L2_CID_HUE,
};

static cam_settings_t s_cur;          /* применённые настройки */
static SemaphoreHandle_t s_lock;      /* слоты, s_cur, статистика */
static EventGroupHandle_t s_ev;
static QueueHandle_t s_apply_q;
static SemaphoreHandle_t s_apply_done;

static slot_t s_slots[JPEG_SLOTS];
static int s_latest = -1;
static uint32_t s_seq;
static volatile int64_t s_demand_us;
static int s_skip_frames;           /* после смены режима: кадры, пока не сошлась экспозиция */
#define SKIP_AFTER_MODE_CHANGE 15

static jpeg_encoder_handle_t s_jpeg;
static cam_stats_t s_stats;

/* ---------- V4L2 ---------- */

static int set_user_ctrl(int fd, uint32_t id, int32_t value)
{
    struct v4l2_ext_control c = {.id = id, .value = value};
    struct v4l2_ext_controls cs = {.ctrl_class = V4L2_CTRL_CLASS_USER, .count = 1, .controls = &c};
    return ioctl(fd, VIDIOC_S_EXT_CTRLS, &cs);
}

/* ---------- окно матрицы и порядок цветов OV5647 ---------- */

#define OV5647_PID          0x5647
#define OV5647_REGS_END     0xffff
#define OV5647_WINDOW_FIRST 0x3800   /* X/Y start, X/Y end, размер кадра, X/Y offset: по два байта */
#define OV5647_WINDOW_LAST  0x3813
#define OV5647_AWB          0x5001   /* бит 0: автоматический баланс белого внутри матрицы */

/* В таблицах драйвера окна 800x800 и 800x640 шире кадра, и весь запас с одной стороны. При зеркальном
 * чтении кадр вырезается с другого конца строки, и картинка уезжает вбок на 1/3 кадра. Здесь запас
 * одинаковый со всех сторон: 8 столбцов и 4 строки после биннинга 2x2. Начала окон кратны 4, чтобы
 * не сбить порядок цветов. Середина матрицы: x 1311.5, y 977.5. */
typedef struct {
    uint16_t w, h;
    uint16_t x0, y0, x1, y1;
    uint16_t x_off, y_off;
} window_t;

static const window_t s_windows[] = {
    {.w = 800, .h = 800, .x0 = 496, .y0 = 172, .x1 = 2127, .y1 = 1787, .x_off = 8, .y_off = 4},
    {.w = 800, .h = 640, .x0 = 496, .y0 = 332, .x1 = 2127, .y1 = 1627, .x_off = 8, .y_off = 4},
};

static void center_window(ov5647_reginfo_t *regs, int count, uint16_t w, uint16_t h)
{
    for (size_t k = 0; k < sizeof(s_windows) / sizeof(s_windows[0]); k++) {
        const window_t *n = &s_windows[k];
        if (n->w != w || n->h != h) {
            continue;
        }
        const uint16_t want[] = {n->x0, n->y0, n->x1, n->y1, n->w, n->h};
        for (int i = 0; i < count; i++) {
            uint16_t reg = regs[i].reg;
            uint16_t v;
            if (reg >= OV5647_WINDOW_FIRST && reg < OV5647_WINDOW_FIRST + 2 * 6) {
                v = want[(reg - OV5647_WINDOW_FIRST) / 2];
            } else if (reg >= 0x3810 && reg <= OV5647_WINDOW_LAST) {
                v = reg < 0x3812 ? n->x_off : n->y_off;
            } else {
                continue;
            }
            regs[i].val = (reg & 1) ? (v & 0xff) : (v >> 8);
        }
        ESP_LOGI(TAG, "%ux%u: window %u..%u x %u..%u", w, h, n->x0, n->x1, n->y0, n->y1);
    }
}

/* Заменяет таблицу режима своей копией. Копия нужна всем режимам: по указателю на свою таблицу
 * esp_video находит формат драйвера и берёт порядок цветов оттуда, а не из s_isp_info.
 *
 * В конец таблицы добавлено выключение баланса белого внутри матрицы. После сброса он включён, но
 * путает цвета: зелёные точки считает красными и синими, и усиливает красный с синим вместе, до
 * трёх раз, смотря что в кадре. Выключать надо здесь, до старта потока: на ходу усиление застывает
 * на последнем значении. Баланс белого делает ISP, коэффициенты — в ov5647_ipa.json. */
static void own_format(int i)
{
    esp_cam_sensor_format_t *f = &s_sensor_fmts[i];
    if (!f->isp_info || !f->regs || f->regs_size <= 0) {
        return;
    }
    ov5647_reginfo_t *regs = malloc((f->regs_size + 2) * sizeof(*regs));
    esp_cam_sensor_isp_info_t *isp = malloc(sizeof(*isp));
    if (!regs || !isp) {
        free(regs);
        free(isp);
        ESP_LOGW(TAG, "%s: no memory, driver table kept", s_modes[i].name);
        return;
    }
    memcpy(regs, f->regs, f->regs_size * sizeof(*regs));
    center_window(regs, f->regs_size, f->width, f->height);
    int n = f->regs_size;
    if (regs[n - 1].reg == OV5647_REGS_END) {
        n--;   /* таблица драйвера уже закрыта: дописываем перед концом */
    }
    regs[n++] = (ov5647_reginfo_t) {.reg = OV5647_AWB, .val = 0x00};
    regs[n++] = (ov5647_reginfo_t) {.reg = OV5647_REGS_END};
    memcpy(isp, f->isp_info, sizeof(*isp));
    s_isp_info[i] = isp;
    f->regs = regs;
    f->regs_size = n;
    f->isp_info = isp;
}

/* Драйвер всегда сообщает GBRG. Это верно, пока обе галочки выключены. Отражение меняет местами
 * столбцы, переворот — строки, и цвета начинаются с другой точки. */
static esp_cam_sensor_bayer_pattern_t bayer_order(bool vflip, bool hmirror)
{
    if (vflip) {
        return hmirror ? ESP_CAM_SENSOR_BAYER_GRBG : ESP_CAM_SENSOR_BAYER_RGGB;
    }
    return hmirror ? ESP_CAM_SENSOR_BAYER_BGGR : ESP_CAM_SENSOR_BAYER_GBRG;
}

static void enum_modes(uint16_t sensor_pid)
{
    s_mode_count = 0;
    for (uint32_t i = 0; s_mode_count < CAM_MAX_MODES; i++) {
        struct v4l2_sensor_format_enum e = {.index = i};
        if (ioctl(s_fd, VIDIOC_ENUM_SENSOR_FMT, &e) != 0) {
            break;
        }
        cam_mode_t *m = &s_modes[s_mode_count];
        m->width = e.format.width;
        m->height = e.format.height;
        m->fps = e.format.fps;
        snprintf(m->name, sizeof(m->name), "%ux%u @%u", m->width, m->height, m->fps);
        s_sensor_fmts[s_mode_count] = e.format;
        if (sensor_pid == OV5647_PID) {
            own_format(s_mode_count);
        }
        ESP_LOGI(TAG, "mode %d: %s (%s)", s_mode_count, m->name, e.format.name ? e.format.name : "");
        s_mode_count++;
    }
}

static int find_mode(uint16_t w, uint16_t h, uint8_t fps)
{
    for (int i = 0; i < s_mode_count; i++) {
        if (s_modes[i].width == w && s_modes[i].height == h && (fps == 0 || s_modes[i].fps == fps)) {
            return i;
        }
    }
    return -1;
}

static void query_isp_ctrls(void)
{
    s_isp_fd = open(ESP_VIDEO_ISP1_DEVICE_NAME, O_RDWR);
    if (s_isp_fd < 0) {
        ESP_LOGW(TAG, "no ISP device, image controls disabled");
        return;
    }
    for (int i = 0; i < CAM_CTRL_COUNT; i++) {
        /* ISP esp_video отвечает только на QUERY_EXT_CTRL, не на QUERYCTRL */
        struct v4l2_query_ext_ctrl q = {.id = s_ctrl_cid[i]};
        if (ioctl(s_isp_fd, VIDIOC_QUERY_EXT_CTRL, &q) == 0) {
            s_ctrls[i] = (cam_ctrl_info_t) {
                .key = s_ctrls[i].key, .supported = true,
                .min = (int32_t)q.minimum, .max = (int32_t)q.maximum,
                .step = q.step ? (int32_t)q.step : 1, .def = (int32_t)q.default_value,
            };
            ESP_LOGI(TAG, "ISP %s: %" PRId32 "..%" PRId32 ", default %" PRId32,
                     s_ctrls[i].key, s_ctrls[i].min, s_ctrls[i].max, s_ctrls[i].def);
        }
    }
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

static esp_err_t stream_stop(void)
{
    int type = V4L2_BUF_TYPE_VIDEO_CAPTURE;
    ioctl(s_fd, VIDIOC_STREAMOFF, &type);
    struct v4l2_requestbuffers req = {.count = 0, .type = type, .memory = V4L2_MEMORY_MMAP};
    ioctl(s_fd, VIDIOC_REQBUFS, &req);
    return ESP_OK;
}

/* Ставит режим сенсора, формат RGB565 и запускает поток. */
static esp_err_t stream_start(int mode, bool vflip, bool hmirror)
{
    int type = V4L2_BUF_TYPE_VIDEO_CAPTURE;

    if (s_isp_info[mode]) {
        s_isp_info[mode]->isp_v1_info.bayer_type = bayer_order(vflip, hmirror);
    }
    if (ioctl(s_fd, VIDIOC_S_SENSOR_FMT, &s_sensor_fmts[mode]) != 0) {
        ESP_LOGE(TAG, "S_SENSOR_FMT %s failed, errno %d", s_modes[mode].name, errno);
        return ESP_FAIL;
    }
    struct v4l2_format fmt = {
        .type = type,
        .fmt.pix.width = s_modes[mode].width,
        .fmt.pix.height = s_modes[mode].height,
        .fmt.pix.pixelformat = V4L2_PIX_FMT_RGB565,
    };
    if (ioctl(s_fd, VIDIOC_S_FMT, &fmt) != 0) {
        ESP_LOGE(TAG, "S_FMT RGB565 %s failed", s_modes[mode].name);
        return ESP_FAIL;
    }

    struct v4l2_requestbuffers req = {.count = CAP_BUFFERS, .type = type, .memory = V4L2_MEMORY_MMAP};
    if (ioctl(s_fd, VIDIOC_REQBUFS, &req) != 0) {
        return ESP_FAIL;
    }
    for (int i = 0; i < CAP_BUFFERS; i++) {
        struct v4l2_buffer b = {.type = type, .memory = V4L2_MEMORY_MMAP, .index = i};
        if (ioctl(s_fd, VIDIOC_QUERYBUF, &b) != 0) {
            return ESP_FAIL;
        }
        s_cap_buf[i] = mmap(NULL, b.length, PROT_READ | PROT_WRITE, MAP_SHARED, s_fd, b.m.offset);
        s_cap_len[i] = b.length;
        if (ioctl(s_fd, VIDIOC_QBUF, &b) != 0) {
            return ESP_FAIL;
        }
    }
    struct timeval tv = {.tv_sec = 1};
    ioctl(s_fd, VIDIOC_S_DQBUF_TIMEOUT, &tv);
    if (ioctl(s_fd, VIDIOC_STREAMON, &type) != 0) {
        ESP_LOGE(TAG, "STREAMON failed");
        return ESP_FAIL;
    }
    ESP_LOGI(TAG, "stream %s, RGB565", s_modes[mode].name);
    return ESP_OK;
}

/* Переворот делает сам сенсор. Таблица режима его сбрасывает, поэтому ставим после каждого старта потока. */
static void set_flips(bool vflip, bool hmirror)
{
    if (set_user_ctrl(s_fd, V4L2_CID_VFLIP, vflip) != 0) {
        ESP_LOGW(TAG, "vflip not applied");
    }
    if (set_user_ctrl(s_fd, V4L2_CID_HFLIP, hmirror != SENSOR_HFLIP_INVERTED) != 0) {
        ESP_LOGW(TAG, "hmirror not applied");
    }
}

/* Применяет настройки. Вызывается только из задачи захвата. */
static esp_err_t apply_settings(const cam_settings_t *want, bool force_restart)
{
    cam_settings_t s = *want;
    int mode = find_mode(s.width, s.height, s.fps);
    if (mode < 0) {
        ESP_LOGW(TAG, "no mode %ux%u@%u", s.width, s.height, s.fps);
        return ESP_ERR_INVALID_ARG;
    }
    s.fps = s_modes[mode].fps;
    if (s.quality < 1 || s.quality > 100) {
        return ESP_ERR_INVALID_ARG;
    }

    /* Переворот и отражение тоже требуют перезапуска: порядок цветов ISP берёт только на старте потока. */
    bool restart = force_restart || s.width != s_cur.width || s.height != s_cur.height || s.fps != s_cur.fps ||
                   s.vflip != s_cur.vflip || s.hmirror != s_cur.hmirror;
    if (restart) {
        stream_stop();
        if (stream_start(mode, s.vflip, s.hmirror) != ESP_OK) {
            /* вернуть прежний режим, чтобы камера не осталась без потока */
            int old = find_mode(s_cur.width, s_cur.height, s_cur.fps);
            stream_stop();
            if (old >= 0 && stream_start(old, s_cur.vflip, s_cur.hmirror) == ESP_OK) {
                set_flips(s_cur.vflip, s_cur.hmirror);
            }
            return ESP_FAIL;
        }
    }

    if (restart) {
        set_flips(s.vflip, s.hmirror);
    }

    for (int i = 0; i < CAM_CTRL_COUNT; i++) {
        int16_t *v = ctrl_field(&s, i);
        int16_t old = *ctrl_field(&s_cur, i);
        if (!s_ctrls[i].supported) {
            *v = CAM_CTRL_UNSET;
            continue;
        }
        if (*v == old && !restart) {
            continue;
        }
        if (*v == CAM_CTRL_UNSET) {
            if (old != CAM_CTRL_UNSET) {
                set_user_ctrl(s_isp_fd, s_ctrl_cid[i], s_ctrls[i].def);
            }
            continue;
        }
        if (*v < s_ctrls[i].min || *v > s_ctrls[i].max) {
            return ESP_ERR_INVALID_ARG;
        }
        if (set_user_ctrl(s_isp_fd, s_ctrl_cid[i], *v) != 0) {
            ESP_LOGW(TAG, "%s=%d not applied", s_ctrls[i].key, *v);
        }
    }

    xSemaphoreTake(s_lock, portMAX_DELAY);
    s_cur = s;
    s_stats.width = s.width;
    s_stats.height = s.height;
    s_stats.fps = s.fps;
    if (restart) {
        s_latest = -1;  /* старые кадры, другого размера или до переворота, больше не отдаём */
        s_skip_frames = SKIP_AFTER_MODE_CHANGE;
    }
    xSemaphoreGive(s_lock);
    return ESP_OK;
}

/* ---------- JPEG ---------- */

static int pick_slot(void)
{
    int pick = -1;
    xSemaphoreTake(s_lock, portMAX_DELAY);
    for (int i = 0; i < JPEG_SLOTS; i++) {
        if (i != s_latest && s_slots[i].refs == 0) {
            pick = i;
            s_slots[i].refs = -1;
            break;
        }
    }
    xSemaphoreGive(s_lock);
    return pick;
}

static void encode_frame(const uint8_t *src, uint32_t src_len, int64_t ts)
{
    int slot = pick_slot();
    if (slot < 0) {
        s_stats.dropped++;
        return;
    }
    jpeg_encode_cfg_t cfg = {
        .width = s_cur.width,
        .height = s_cur.height,
        .src_type = JPEG_ENCODE_IN_FORMAT_RGB565,
        .sub_sample = JPEG_DOWN_SAMPLING_YUV422,
        .image_quality = s_cur.quality,
    };
    uint32_t out = 0;
    int64_t t0 = esp_timer_get_time();
    esp_err_t err = jpeg_encoder_process(s_jpeg, &cfg, src, s_cur.width * s_cur.height * 2,
                                         s_slots[slot].data, JPEG_SLOT_BYTES, &out);
    int64_t dt = esp_timer_get_time() - t0;

    xSemaphoreTake(s_lock, portMAX_DELAY);
    s_slots[slot].refs = 0;
    if (err == ESP_OK && out > 0) {
        s_slots[slot].len = out;
        s_slots[slot].seq = ++s_seq;
        s_slots[slot].ts_us = ts;
        s_slots[slot].w = s_cur.width;
        s_slots[slot].h = s_cur.height;
        s_latest = slot;
        s_stats.jpeg_bytes = out;
        s_stats.encode_ms = s_stats.encode_ms * 0.9f + (dt / 1000.0f) * 0.1f;
    }
    xSemaphoreGive(s_lock);

    if (err == ESP_OK) {
        xEventGroupSetBits(s_ev, EV_NEW_FRAME);
        xEventGroupClearBits(s_ev, EV_NEW_FRAME);
    } else {
        ESP_LOGW(TAG, "jpeg encode: %s", esp_err_to_name(err));
    }
}

/* ---------- задача захвата ---------- */

static void capture_task(void *arg)
{
    const int type = V4L2_BUF_TYPE_VIDEO_CAPTURE;
    uint32_t win_frames = 0, win_enc = 0;
    int64_t win_t0 = esp_timer_get_time();

    for (;;) {
        apply_req_t *req;
        if (xQueueReceive(s_apply_q, &req, 0) == pdTRUE) {
            req->result = apply_settings(&req->s, false);
            xSemaphoreGive(s_apply_done);
        }

        struct v4l2_buffer b = {.type = type, .memory = V4L2_MEMORY_MMAP};
        if (ioctl(s_fd, VIDIOC_DQBUF, &b) != 0) {
            continue;  /* таймаут 1 с: заодно проверим очередь настроек */
        }
        int64_t now = esp_timer_get_time();
        if (b.flags & V4L2_BUF_FLAG_ERROR) {
            s_stats.errors++;
        } else {
            s_stats.frames++;
            win_frames++;
            if (s_skip_frames > 0) {
                s_skip_frames--;
            } else if (now - s_demand_us < DEMAND_TIMEOUT_US) {
                encode_frame(s_cap_buf[b.index], b.bytesused, now);
                win_enc++;
            }
        }
        ioctl(s_fd, VIDIOC_QBUF, &b);

        if (now - win_t0 >= 1000000) {
            float sec = (now - win_t0) / 1e6f;
            s_stats.capture_fps = win_frames / sec;
            s_stats.encode_fps = win_enc / sec;
            win_frames = win_enc = 0;
            win_t0 = now;
        }
    }
}

/* ---------- API ---------- */

esp_err_t camera_start(i2c_master_bus_handle_t bus, uint16_t sensor_pid, const cam_settings_t *initial)
{
    static esp_video_init_csi_config_t csi_cfg;
    csi_cfg = (esp_video_init_csi_config_t) {
        .sccb_config = {.init_sccb = false, .i2c_handle = bus, .freq = CAM_I2C_FREQ},
        .reset_pin = -1,       /* на плате нет: включение камеры подтянуто к 3V3 */
        .pwdn_pin = -1,
        .dont_init_ldo = false, /* MIPI PHY питается от LDO3, его включает драйвер */
    };
    esp_video_init_config_t video_cfg = {.csi = &csi_cfg};
    esp_err_t err = esp_video_init(&video_cfg);
    if (err != ESP_OK) {
        ESP_LOGE(TAG, "esp_video_init: %s", esp_err_to_name(err));
        return err;
    }

    s_fd = open(ESP_VIDEO_MIPI_CSI_DEVICE_NAME, O_RDWR);
    if (s_fd < 0) {
        return ESP_FAIL;
    }
    enum_modes(sensor_pid);
    if (s_mode_count == 0) {
        return ESP_FAIL;
    }
    query_isp_ctrls();

    jpeg_encode_engine_cfg_t eng = {.timeout_ms = 200};
    ESP_RETURN_ON_FALSE(jpeg_new_encoder_engine(&eng, &s_jpeg) == ESP_OK, ESP_FAIL, TAG, "jpeg engine");
    jpeg_encode_memory_alloc_cfg_t mem = {.buffer_direction = JPEG_ENC_ALLOC_OUTPUT_BUFFER};
    for (int i = 0; i < JPEG_SLOTS; i++) {
        size_t got = 0;
        s_slots[i].data = jpeg_alloc_encoder_mem(JPEG_SLOT_BYTES, &mem, &got);
        ESP_RETURN_ON_FALSE(s_slots[i].data, ESP_ERR_NO_MEM, TAG, "jpeg slot");
    }

    s_lock = xSemaphoreCreateMutex();
    s_ev = xEventGroupCreate();
    s_apply_q = xQueueCreate(1, sizeof(apply_req_t *));
    s_apply_done = xSemaphoreCreateBinary();
    s_stats.sensor_pid = sensor_pid;

    /* Первый запуск: настройки из NVS; если режим не подходит — режим по умолчанию. */
    cam_settings_t want = *initial;
    memset(&s_cur, 0, sizeof(s_cur));
    for (int i = 0; i < CAM_CTRL_COUNT; i++) {
        *ctrl_field(&s_cur, i) = CAM_CTRL_UNSET;
    }
    if (apply_settings(&want, true) != ESP_OK) {
        settings_defaults(&want);
        if (apply_settings(&want, true) != ESP_OK) {
            want.width = s_modes[0].width;
            want.height = s_modes[0].height;
            want.fps = s_modes[0].fps;
            ESP_RETURN_ON_FALSE(apply_settings(&want, true) == ESP_OK, ESP_FAIL, TAG, "no working mode");
        }
    }

    xTaskCreatePinnedToCore(capture_task, "capture", 6144, NULL, 6, NULL, 1);
    return ESP_OK;
}

int camera_modes(const cam_mode_t **modes)
{
    if (!s_lock) {
        *modes = s_modes;
        return 0;
    }
    *modes = s_modes;
    return s_mode_count;
}

const cam_ctrl_info_t *camera_ctrl_info(cam_ctrl_id_t id)
{
    return &s_ctrls[id];
}

void camera_get_settings(cam_settings_t *out)
{
    if (!s_lock) {
        settings_defaults(out);
        return;
    }
    xSemaphoreTake(s_lock, portMAX_DELAY);
    *out = s_cur;
    xSemaphoreGive(s_lock);
}

esp_err_t camera_apply(const cam_settings_t *s)
{
    if (!s_lock) {
        return ESP_ERR_INVALID_STATE;
    }
    static SemaphoreHandle_t one_at_a_time;
    if (!one_at_a_time) {
        one_at_a_time = xSemaphoreCreateMutex();
    }
    xSemaphoreTake(one_at_a_time, portMAX_DELAY);
    apply_req_t req = {.s = *s, .result = ESP_ERR_TIMEOUT};
    apply_req_t *p = &req;
    xQueueSend(s_apply_q, &p, portMAX_DELAY);
    if (xSemaphoreTake(s_apply_done, pdMS_TO_TICKS(5000)) != pdTRUE) {
        ESP_LOGE(TAG, "apply timeout");
        /* задача захвата всё равно обработает запрос; ждём, чтобы req не ушёл со стека раньше */
        xSemaphoreTake(s_apply_done, portMAX_DELAY);
    }
    xSemaphoreGive(one_at_a_time);
    return req.result;
}

bool camera_frame_get(uint32_t after_seq, TickType_t wait, cam_frame_t *f)
{
    if (!s_lock) {
        vTaskDelay(wait);
        return false;
    }
    TickType_t start = xTaskGetTickCount();
    for (;;) {
        s_demand_us = esp_timer_get_time();
        xSemaphoreTake(s_lock, portMAX_DELAY);
        if (s_latest >= 0 && s_slots[s_latest].seq > after_seq) {
            slot_t *sl = &s_slots[s_latest];
            sl->refs++;
            *f = (cam_frame_t) {
                .data = sl->data, .len = sl->len, .seq = sl->seq, .ts_us = sl->ts_us,
                .width = sl->w, .height = sl->h, .slot = s_latest,
            };
            xSemaphoreGive(s_lock);
            return true;
        }
        xSemaphoreGive(s_lock);
        TickType_t spent = xTaskGetTickCount() - start;
        if (spent >= wait) {
            return false;
        }
        TickType_t left = wait - spent;
        xEventGroupWaitBits(s_ev, EV_NEW_FRAME, pdFALSE, pdFALSE, left < pdMS_TO_TICKS(100) ? left : pdMS_TO_TICKS(100));
    }
}

void camera_frame_put(cam_frame_t *f)
{
    if (!f || f->slot < 0) {
        return;
    }
    xSemaphoreTake(s_lock, portMAX_DELAY);
    if (s_slots[f->slot].refs > 0) {
        s_slots[f->slot].refs--;
    }
    xSemaphoreGive(s_lock);
    f->slot = -1;
}

void camera_get_stats(cam_stats_t *st)
{
    if (!s_lock) {
        *st = s_stats;
        return;
    }
    xSemaphoreTake(s_lock, portMAX_DELAY);
    *st = s_stats;
    xSemaphoreGive(s_lock);
}
