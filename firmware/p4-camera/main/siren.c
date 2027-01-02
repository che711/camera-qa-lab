#include "siren.h"

#include <stdatomic.h>

#include "audio.h"
#include "esp_log.h"
#include "freertos/FreeRTOS.h"
#include "freertos/semphr.h"
#include "freertos/task.h"

#define AGAIN_MS 1000 /* the speaker did not start: try once more */

static const char *TAG = "siren";

static atomic_bool s_on, s_failed;
static atomic_int s_volume;
static SemaphoreHandle_t s_wake;
static int s_playing; /* the volume it sounds with now, for siren_task only */

static bool go_on(void)
{
    return s_on && s_volume == s_playing;
}

static void siren_task(void *arg)
{
    for (;;) {
        while (s_on) {
            s_playing = s_volume;
            if (!s_playing) {
                vTaskDelay(pdMS_TO_TICKS(50));
                continue;
            }
            esp_err_t err = audio_siren(s_playing, go_on);
            s_failed = err != ESP_OK;
            if (err != ESP_OK) {
                ESP_LOGE(TAG, "%s", esp_err_to_name(err));
                vTaskDelay(pdMS_TO_TICKS(AGAIN_MS));
            }
        }
        xSemaphoreTake(s_wake, portMAX_DELAY);
    }
}

void siren_set(bool on, int volume)
{
    static TaskHandle_t task;
    s_volume = volume;
    if (on == s_on) {
        return;
    }
    s_on = on;
    ESP_LOGI(TAG, "%s, volume %d", on ? "on" : "off", volume);
    if (!s_wake) {
        s_wake = xSemaphoreCreateBinary();
    }
    if (on && !task && xTaskCreate(siren_task, "siren", 4096, NULL, 5, &task) != pdPASS) {
        task = NULL;
        s_on = false; /* siren_set is called again and again, it will have another try */
        s_failed = true;
    }
    xSemaphoreGive(s_wake);
}

const char *siren_problem(void)
{
    return !audio_ready() || s_failed ? "the speaker does not work, the siren is silent" : NULL;
}
