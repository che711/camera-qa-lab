#pragma once

#include <stdbool.h>
#include <stdint.h>

#include "esp_err.h"

/* Настройки камеры, которые меняются из веб-интерфейса и переживают перезагрузку (NVS). */
typedef struct {
    uint16_t width;      /* режим сенсора: ширина, высота, кадры в секунду */
    uint16_t height;
    uint8_t fps;
    uint8_t quality;     /* качество JPEG, 1..100 */
    bool vflip;
    bool hmirror;
    int16_t brightness;  /* CAM_CTRL_UNSET — не трогать, оставить значение ISP по умолчанию */
    int16_t contrast;
    int16_t saturation;
    int16_t hue;
    bool fixed_color;    /* режим замеров: постоянные выдержка и цвета (camera.c) */
} cam_settings_t;

#define CAM_CTRL_UNSET INT16_MIN  /* «не задано»: оставить значение ISP */

void settings_defaults(cam_settings_t *s);
esp_err_t settings_load(cam_settings_t *s);
esp_err_t settings_save(const cam_settings_t *s);
esp_err_t settings_erase(void);
