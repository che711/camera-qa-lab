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

/* Picture controls in the ISP. supported = false if the ISP does not have them. */
typedef enum {
    CAM_CTRL_BRIGHTNESS,
    CAM_CTRL_CONTRAST,
    CAM_CTRL_SATURATION,
    CAM_CTRL_HUE,
    CAM_CTRL_COUNT,
} cam_ctrl_id_t;

typedef struct {
    const char *key;  /* name in JSON */
    bool supported;
    int32_t min, max, step, def;
} cam_ctrl_info_t;

/* One JPEG frame. While a frame is held (camera_frame_get), its buffer is not overwritten. */
typedef struct {
    const uint8_t *data;
    size_t len;
    uint32_t seq;
    int64_t ts_us;     /* esp_timer_get_time() at the moment the frame arrived over CSI */
    uint16_t width;
    uint16_t height;
    int slot;
} cam_frame_t;

typedef struct {
    float capture_fps;  /* frames per second from the sensor */
    float encode_fps;   /* JPEG frames per second (encoded only while somebody is watching) */
    float encode_ms;    /* average encoding time */
    uint32_t jpeg_bytes;
    uint32_t frames;
    uint32_t errors;    /* frames with a CSI error */
    uint32_t dropped;   /* not encoded: viewers hold all the buffers */
    uint16_t width;
    uint16_t height;
    uint8_t fps;
    uint16_t sensor_pid;
} cam_stats_t;

/* The camera's I2C bus is already created, and the OV5647 has answered on it. */
esp_err_t camera_start(i2c_master_bus_handle_t bus, uint16_t sensor_pid, const cam_settings_t *initial);

int camera_modes(const cam_mode_t **modes);
const cam_ctrl_info_t *camera_ctrl_info(cam_ctrl_id_t id);
void camera_get_settings(cam_settings_t *out);

/* Applies the settings in the capture task and waits for the result. A sensor mode change restarts the stream. */
esp_err_t camera_apply(const cam_settings_t *s);

/* Waits for a frame newer than after_seq (0: any ready one). true if a frame was taken; return it with camera_frame_put. */
bool camera_frame_get(uint32_t after_seq, TickType_t wait, cam_frame_t *f);
void camera_frame_put(cam_frame_t *f);

void camera_get_stats(cam_stats_t *st);
