#include "settings.h"

#include <stddef.h>
#include <string.h>

#include "esp_log.h"
#include "nvs.h"

#define NVS_NS       "p4cam"
#define NVS_KEY      "cam"
#define SETTINGS_VER 3

static const char *TAG = "settings";

typedef struct {
    uint32_t version;
    cam_settings_t s;
} stored_t;

/* Version 2 (firmware before 1.1.0) differs only in that it has no fixed_color at the end. */
#define V2_BYTES offsetof(stored_t, s.fixed_color)

void settings_defaults(cam_settings_t *s)
{
    *s = (cam_settings_t) {
        .width = 800,
        .height = 800,
        .fps = 50,
        .quality = 90,
        .vflip = true,         /* both: turned by 180°, in the Camera Lab enclosure the camera stands upside down */
        .hmirror = true,
        .brightness = CAM_CTRL_UNSET,
        .contrast = CAM_CTRL_UNSET,
        .saturation = CAM_CTRL_UNSET,
        .hue = CAM_CTRL_UNSET,
        .fixed_color = true,   /* the stand is in a closed case, in the dark */
    };
}

esp_err_t settings_load(cam_settings_t *s)
{
    settings_defaults(s);
    nvs_handle_t h;
    esp_err_t err = nvs_open(NVS_NS, NVS_READONLY, &h);
    if (err != ESP_OK) {
        return err;
    }
    stored_t st;
    settings_defaults(&st.s);   /* a version 2 record has no fixed_color: the default value stays */
    size_t len = sizeof(st);
    err = nvs_get_blob(h, NVS_KEY, &st, &len);
    nvs_close(h);
    if (err == ESP_OK && ((len == sizeof(st) && st.version == SETTINGS_VER) || (len == V2_BYTES && st.version == 2))) {
        *s = st.s;
        ESP_LOGI(TAG, "loaded: %ux%u@%u q%u", s->width, s->height, s->fps, s->quality);
        return ESP_OK;
    }
    return ESP_ERR_NOT_FOUND;
}

esp_err_t settings_save(const cam_settings_t *s)
{
    nvs_handle_t h;
    esp_err_t err = nvs_open(NVS_NS, NVS_READWRITE, &h);
    if (err != ESP_OK) {
        return err;
    }
    stored_t st = {.version = SETTINGS_VER, .s = *s};
    err = nvs_set_blob(h, NVS_KEY, &st, sizeof(st));
    if (err == ESP_OK) {
        err = nvs_commit(h);
    }
    nvs_close(h);
    return err;
}

esp_err_t settings_erase(void)
{
    nvs_handle_t h;
    esp_err_t err = nvs_open(NVS_NS, NVS_READWRITE, &h);
    if (err != ESP_OK) {
        return err;
    }
    nvs_erase_key(h, NVS_KEY);
    err = nvs_commit(h);
    nvs_close(h);
    return err;
}
