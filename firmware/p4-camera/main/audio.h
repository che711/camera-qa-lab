#pragma once

#include <stdbool.h>
#include <stdint.h>

#include "driver/i2c_master.h"
#include "esp_err.h"

/* Аудио платы: кодек ES8311 (I2C 0x18 на общей шине с камерой), I2S, усилитель NS4150B
 * на разъём SPK. Усилитель включается только на время звука: PA_CTRL (GPIO53). */
esp_err_t audio_init(i2c_master_bus_handle_t bus);
bool audio_ready(void);

/* Тон или свип в фоне, ответ сразу. freq_to > 0: свип от freq до freq_to (логарифмический).
 * volume 0..100. ESP_ERR_INVALID_STATE — звук уже идёт. */
esp_err_t audio_play_tone(int freq, int freq_to, int ms, int volume);

typedef struct {
    float rms_dbfs;   /* средний уровень, дБ от полной шкалы */
    float peak_dbfs;
    int ms;
} audio_level_t;

/* Записать ms с микрофона, вернуть уровень; playback — потом проиграть запись в динамик.
 * Блокирует на время записи. */
esp_err_t audio_record(int ms, bool playback, int volume, audio_level_t *out);
