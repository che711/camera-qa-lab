#pragma once

#include <stdbool.h>
#include <stdint.h>

#include "esp_err.h"

/* Camera settings that are changed from the web page and survive a restart (NVS). */
typedef struct {
    uint16_t width;      /* sensor mode: width, height, frames per second */
    uint16_t height;
    uint8_t fps;
    uint8_t quality;     /* JPEG quality, 1..100 */
    bool vflip;
    bool hmirror;
    int16_t brightness;  /* CAM_CTRL_UNSET: leave it alone, keep the ISP default */
    int16_t contrast;
    int16_t saturation;
    int16_t hue;
    bool fixed_color;    /* measuring mode: fixed exposure and colors (camera.c) */
} cam_settings_t;

#define CAM_CTRL_UNSET INT16_MIN  /* "not set": keep the ISP value */

void settings_defaults(cam_settings_t *s);
esp_err_t settings_load(cam_settings_t *s);
esp_err_t settings_save(const cam_settings_t *s);
esp_err_t settings_erase(void);
