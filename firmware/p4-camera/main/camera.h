#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#include "driver/i2c_master.h"
#include "esp_err.h"
#include "freertos/FreeRTOS.h"
#include "settings.h"

#define CAM_MAX_MODES 8

typedef struct {
    char name[40];
    uint16_t width;
    uint16_t height;
    uint8_t fps;
} cam_mode_t;

/* Регулировки изображения в ISP. supported = false, если ISP их не даёт. */
typedef enum {
    CAM_CTRL_BRIGHTNESS,
    CAM_CTRL_CONTRAST,
    CAM_CTRL_SATURATION,
    CAM_CTRL_HUE,
    CAM_CTRL_COUNT,
} cam_ctrl_id_t;

typedef struct {
    const char *key;  /* имя в JSON */
    bool supported;
    int32_t min, max, step, def;
} cam_ctrl_info_t;

/* Один кадр JPEG. Пока кадр взят (camera_frame_get), буфер не перезаписывается. */
typedef struct {
    const uint8_t *data;
    size_t len;
    uint32_t seq;
    int64_t ts_us;     /* esp_timer_get_time() в момент, когда кадр пришёл из CSI */
    uint16_t width;
    uint16_t height;
    int slot;
} cam_frame_t;

typedef struct {
    float capture_fps;  /* кадров в секунду с сенсора */
    float encode_fps;   /* кадров JPEG в секунду (кодируются, только пока их кто-то смотрит) */
    float encode_ms;    /* среднее время кодирования */
    uint32_t jpeg_bytes;
    uint32_t frames;
    uint32_t errors;    /* кадры с ошибкой CSI */
    uint32_t dropped;   /* не закодированы: все буферы заняты зрителями */
    uint16_t width;
    uint16_t height;
    uint8_t fps;
    uint16_t sensor_pid;
} cam_stats_t;

/* Шина I2C камеры уже создана, OV5647 на ней ответил. */
esp_err_t camera_start(i2c_master_bus_handle_t bus, uint16_t sensor_pid, const cam_settings_t *initial);

int camera_modes(const cam_mode_t **modes);
const cam_ctrl_info_t *camera_ctrl_info(cam_ctrl_id_t id);
void camera_get_settings(cam_settings_t *out);

/* Применяет настройки в задаче захвата и ждёт результата. Режим сенсора меняется с перезапуском потока. */
esp_err_t camera_apply(const cam_settings_t *s);

/* Ждёт кадр новее after_seq (0 — любой готовый). true, если кадр взят; вернуть через camera_frame_put. */
bool camera_frame_get(uint32_t after_seq, TickType_t wait, cam_frame_t *f);
void camera_frame_put(cam_frame_t *f);

void camera_get_stats(cam_stats_t *st);
