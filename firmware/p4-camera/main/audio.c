/*
 * Audio: ES8311 + NS4150B. Pins from the Waveshare ESP32-P4-WIFI6-DEV-KIT schematic:
 *   I2S MCLK GPIO13, SCLK GPIO12, LRCK GPIO10, DSDIN GPIO9 (P4 -> codec), ASDOUT GPIO11 (codec -> P4)
 *   PA_CTRL GPIO53: the NS4150B amplifier, active high. While headphones are plugged into the 3.5 mm
 *   jack, the circuit on the board keeps the amplifier off, and the speaker is silent.
 * GPIO53 is on the pin header too: do not connect anything to it.
 */
#include "audio.h"

#include <math.h>
#include <stdatomic.h>
#include <stdlib.h>
#include <string.h>

#include "driver/i2s_std.h"
#include "esp_codec_dev.h"
#include "esp_codec_dev_defaults.h"
#include "esp_check.h"
#include "esp_heap_caps.h"
#include "esp_log.h"
#include "freertos/FreeRTOS.h"
#include "freertos/semphr.h"
#include "freertos/task.h"

#define AUD_MCLK  13
#define AUD_SCLK  12
#define AUD_LRCK  10
#define AUD_DOUT  9   /* DSDIN of the codec */
#define AUD_DIN   11  /* ASDOUT of the codec */
#define AUD_PA    53

#define AUD_RATE  16000
#define AUD_MIC_GAIN_DB 30.0f

static const char *TAG = "audio";

static esp_codec_dev_handle_t s_dev;
/* One sound or recording at a time. A binary semaphore, not a mutex: a tone takes it in the HTTP handler and
 * tone_task releases it, a FreeRTOS mutex cannot do that (assert in xTaskPriorityDisinherit). */
static SemaphoreHandle_t s_lock;
static atomic_bool s_stop;   /* audio_stop() asks whoever holds s_lock to finish */
static atomic_bool s_siren;  /* the siren holds s_lock */

typedef struct {
    int freq, freq_to, ms, volume;
} tone_job_t;

bool audio_ready(void)
{
    return s_dev != NULL;
}

esp_err_t audio_init(i2c_master_bus_handle_t bus)
{
    i2s_chan_handle_t tx = NULL, rx = NULL;
    i2s_chan_config_t chan_cfg = I2S_CHANNEL_DEFAULT_CONFIG(I2S_NUM_0, I2S_ROLE_MASTER);
    chan_cfg.auto_clear = true; /* silence in the pauses instead of repeating the last buffer */
    ESP_RETURN_ON_ERROR(i2s_new_channel(&chan_cfg, &tx, &rx), TAG, "i2s channel");

    i2s_std_config_t std_cfg = {
        .clk_cfg = I2S_STD_CLK_DEFAULT_CONFIG(AUD_RATE),
        .slot_cfg = I2S_STD_PHILIPS_SLOT_DEFAULT_CONFIG(I2S_DATA_BIT_WIDTH_16BIT, I2S_SLOT_MODE_STEREO),
        .gpio_cfg = {
            .mclk = AUD_MCLK,
            .bclk = AUD_SCLK,
            .ws = AUD_LRCK,
            .dout = AUD_DOUT,
            .din = AUD_DIN,
        },
    };
    std_cfg.clk_cfg.mclk_multiple = I2S_MCLK_MULTIPLE_256;
    ESP_RETURN_ON_ERROR(i2s_channel_init_std_mode(tx, &std_cfg), TAG, "i2s tx");
    ESP_RETURN_ON_ERROR(i2s_channel_init_std_mode(rx, &std_cfg), TAG, "i2s rx");

    audio_codec_i2s_cfg_t i2s_cfg = {.port = I2S_NUM_0, .tx_handle = tx, .rx_handle = rx};
    const audio_codec_data_if_t *data_if = audio_codec_new_i2s_data(&i2s_cfg);
    audio_codec_i2c_cfg_t i2c_cfg = {.port = 0, .addr = ES8311_CODEC_DEFAULT_ADDR, .bus_handle = bus};
    const audio_codec_ctrl_if_t *ctrl_if = audio_codec_new_i2c_ctrl(&i2c_cfg);
    const audio_codec_gpio_if_t *gpio_if = audio_codec_new_gpio();
    if (!data_if || !ctrl_if || !gpio_if) {
        return ESP_ERR_NO_MEM;
    }
    es8311_codec_cfg_t es_cfg = {
        .ctrl_if = ctrl_if,
        .gpio_if = gpio_if,
        .codec_mode = ESP_CODEC_DEV_WORK_MODE_BOTH,
        .pa_pin = AUD_PA,
        .use_mclk = true,
        .hw_gain = {.pa_voltage = 5.0, .codec_dac_voltage = 3.3},
    };
    const audio_codec_if_t *codec_if = es8311_codec_new(&es_cfg);
    if (!codec_if) {
        ESP_LOGE(TAG, "CHECK AUDIO: FAIL, ES8311 does not answer (I2C 0x18)");
        return ESP_ERR_NOT_FOUND;
    }
    esp_codec_dev_cfg_t dev_cfg = {
        .dev_type = ESP_CODEC_DEV_TYPE_IN_OUT,
        .codec_if = codec_if,
        .data_if = data_if,
    };
    s_dev = esp_codec_dev_new(&dev_cfg);
    if (!s_dev) {
        return ESP_FAIL;
    }
    s_lock = xSemaphoreCreateBinary();
    xSemaphoreGive(s_lock);
    ESP_LOGI(TAG, "CHECK AUDIO: OK, ES8311 + NS4150B, I2S %d Hz", AUD_RATE);
    return ESP_OK;
}

static esp_err_t open_dev(int volume)
{
    esp_codec_dev_sample_info_t fs = {.sample_rate = AUD_RATE, .channel = 1, .bits_per_sample = 16};
    if (esp_codec_dev_open(s_dev, &fs) != ESP_CODEC_DEV_OK) {
        return ESP_FAIL;
    }
    esp_codec_dev_set_out_vol(s_dev, volume);
    esp_codec_dev_set_in_gain(s_dev, AUD_MIC_GAIN_DB);
    return ESP_OK;
}

static void tone_task(void *arg)
{
    tone_job_t job = *(tone_job_t *)arg;
    free(arg);

    enum { CHUNK = AUD_RATE / 50 }; /* 20 ms */
    int16_t *buf = heap_caps_malloc(CHUNK * sizeof(int16_t), MALLOC_CAP_INTERNAL | MALLOC_CAP_DMA);
    if (buf && open_dev(job.volume) == ESP_OK) {
        const int total = job.ms * AUD_RATE / 1000;
        int end = total;
        const int fade = AUD_RATE / 100; /* 10 ms of fade in and fade out: no clicks */
        double phase = 0;
        int f_to = job.freq_to > 0 ? job.freq_to : job.freq;
        for (int n = 0; n < end; n += CHUNK) {
            if (s_stop && end > n + fade) {
                end = n + fade;
            }
            for (int i = 0; i < CHUNK; i++) {
                int k = n + i;
                double t = (double)k / total;
                double f = job.freq * pow((double)f_to / job.freq, t);
                phase += 2 * M_PI * f / AUD_RATE;
                if (phase > 2 * M_PI) {
                    phase -= 2 * M_PI;
                }
                double env = 1.0;
                if (k < fade) {
                    env = (double)k / fade;
                } else if (end - k < fade) {
                    env = (double)(end - k) / fade;
                }
                buf[i] = k < end ? (int16_t)(sin(phase) * env * 0.7 * 32767) : 0;
            }
            esp_codec_dev_write(s_dev, buf, CHUNK * sizeof(int16_t));
        }
        /* add silence, so the tail leaves the DMA before the amplifier is turned off */
        memset(buf, 0, CHUNK * sizeof(int16_t));
        for (int i = 0; i < 5; i++) {
            esp_codec_dev_write(s_dev, buf, CHUNK * sizeof(int16_t));
        }
        esp_codec_dev_close(s_dev);
    } else {
        ESP_LOGE(TAG, "tone: could not open the codec");
    }
    free(buf);
    xSemaphoreGive(s_lock);
    vTaskDelete(NULL);
}

esp_err_t audio_play_tone(int freq, int freq_to, int ms, int volume)
{
    if (!s_dev) {
        return ESP_ERR_NOT_FOUND;
    }
    if (freq < 50 || freq > 8000 || (freq_to && (freq_to < 50 || freq_to > 8000)) || ms < 50 || ms > 10000 ||
        volume < 0 || volume > 100) {
        return ESP_ERR_INVALID_ARG;
    }
    if (xSemaphoreTake(s_lock, 0) != pdTRUE) {
        return ESP_ERR_INVALID_STATE;
    }
    s_stop = false;
    tone_job_t *job = malloc(sizeof(*job));
    if (!job) {
        xSemaphoreGive(s_lock);
        return ESP_ERR_NO_MEM;
    }
    *job = (tone_job_t){freq, freq_to, ms, volume};
    if (xTaskCreate(tone_task, "tone", 4096, job, 4, NULL) != pdPASS) {
        free(job);
        xSemaphoreGive(s_lock);
        return ESP_ERR_NO_MEM;
    }
    ESP_LOGI(TAG, "tone %d%s%.0d Hz, %d ms, volume %d", freq, freq_to ? "->" : "", freq_to, ms, volume);
    return ESP_OK;
}

bool audio_stop(void)
{
    if (!s_dev || s_siren || uxSemaphoreGetCount(s_lock)) {
        return false;
    }
    s_stop = true;
    return true;
}

#define SIREN_LOW    700 /* Hz */
#define SIREN_HIGH   1500
#define SIREN_PERIOD 1.0f /* seconds, up and down */

esp_err_t audio_siren(int volume, bool (*go_on)(void))
{
    enum { CHUNK = AUD_RATE / 50 }; /* 20 ms */
    if (!s_dev) {
        return ESP_ERR_NOT_FOUND;
    }
    while (xSemaphoreTake(s_lock, pdMS_TO_TICKS(50)) != pdTRUE) {
        if (!go_on()) {
            return ESP_OK;
        }
        audio_stop();
    }
    s_siren = true;
    int16_t *buf = heap_caps_malloc(CHUNK * sizeof(int16_t), MALLOC_CAP_INTERNAL | MALLOC_CAP_DMA);
    esp_err_t err = buf ? open_dev(volume) : ESP_ERR_NO_MEM;
    if (err == ESP_OK) {
        float phase = 0, time = 0, loud = 0; /* loud: 0 to 1 in 20 ms and back, no clicks */
        for (bool on = true; on;) {
            on = go_on();
            for (int i = 0; i < CHUNK; i++) {
                float place = time / SIREN_PERIOD;
                float freq = SIREN_LOW + (SIREN_HIGH - SIREN_LOW) * (1 - fabsf(2 * place - 1));
                phase += 2 * (float)M_PI * freq / AUD_RATE;
                phase -= phase > 2 * (float)M_PI ? 2 * (float)M_PI : 0;
                time += 1.0f / AUD_RATE;
                time -= time > SIREN_PERIOD ? SIREN_PERIOD : 0;
                loud = fminf(fmaxf(loud + (on ? 1.0f : -1.0f) / CHUNK, 0), 1);
                buf[i] = sinf(phase) * loud * 0.9f * 32767;
            }
            if (esp_codec_dev_write(s_dev, buf, CHUNK * sizeof(int16_t)) != ESP_CODEC_DEV_OK) {
                err = ESP_FAIL;
                break;
            }
        }
        /* add silence, so the tail leaves the DMA before the amplifier is turned off */
        memset(buf, 0, CHUNK * sizeof(int16_t));
        for (int i = 0; i < 5; i++) {
            esp_codec_dev_write(s_dev, buf, CHUNK * sizeof(int16_t));
        }
        esp_codec_dev_close(s_dev);
    }
    free(buf);
    s_siren = false;
    xSemaphoreGive(s_lock);
    return err;
}

esp_err_t audio_record(int ms, bool playback, int volume, audio_level_t *out)
{
    if (!s_dev) {
        return ESP_ERR_NOT_FOUND;
    }
    if (ms < 100 || ms > 5000 || volume < 0 || volume > 100) {
        return ESP_ERR_INVALID_ARG;
    }
    if (xSemaphoreTake(s_lock, 0) != pdTRUE) {
        return ESP_ERR_INVALID_STATE;
    }
    s_stop = false;
    *out = (audio_level_t){0};
    const int n = ms * AUD_RATE / 1000;
    int16_t *rec = heap_caps_malloc(n * sizeof(int16_t), MALLOC_CAP_SPIRAM);
    esp_err_t err = rec ? open_dev(volume) : ESP_ERR_NO_MEM;
    if (err == ESP_OK) {
        enum { CHUNK = AUD_RATE / 50 };
        /* the first 100 ms after the ADC is turned on are a transient, they do not count */
        int16_t skip[CHUNK];
        for (int i = 0; i < 5; i++) {
            esp_codec_dev_read(s_dev, skip, sizeof(skip));
        }
        for (int i = 0; i < n && !s_stop; i += CHUNK) {
            int len = (n - i < CHUNK ? n - i : CHUNK) * sizeof(int16_t);
            if (esp_codec_dev_read(s_dev, rec + i, len) != ESP_CODEC_DEV_OK) {
                err = ESP_FAIL;
                break;
            }
        }
    }
    if (err == ESP_OK && !s_stop) {
        double mean = 0, sum2 = 0;
        int peak = 0;
        for (int i = 0; i < n; i++) {
            mean += rec[i];
        }
        mean /= n;
        for (int i = 0; i < n; i++) {
            double v = rec[i] - mean; /* without the DC component */
            sum2 += v * v;
            int a = abs(rec[i]);
            peak = a > peak ? a : peak;
        }
        out->ms = ms;
        out->rms_dbfs = 20 * log10f(fmaxf(sqrt(sum2 / n), 1) / 32768.0f);
        out->peak_dbfs = 20 * log10f(fmaxf(peak, 1) / 32768.0f);
        ESP_LOGI(TAG, "mic %d ms: rms %.1f dBFS, peak %.1f dBFS", ms, out->rms_dbfs, out->peak_dbfs);
        if (playback) {
            for (int i = 0; i < n && !s_stop; i += AUD_RATE / 50) {
                int len = (n - i < AUD_RATE / 50 ? n - i : AUD_RATE / 50) * sizeof(int16_t);
                esp_codec_dev_write(s_dev, rec + i, len);
            }
        }
    }
    if (rec && err != ESP_ERR_NO_MEM) {
        esp_codec_dev_close(s_dev);
    }
    free(rec);
    out->stopped = s_stop;
    xSemaphoreGive(s_lock);
    return err;
}
