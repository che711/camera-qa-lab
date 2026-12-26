/* Плата: дата сборки, загрузка ядер, температура, причина перезагрузки. */
#include "board.h"

#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "driver/gptimer.h"
#include "driver/temperature_sensor.h"
#include "esp_attr.h"
#include "esp_log.h"
#include "esp_system.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"

static const char *TAG = "board";

/* ---------- загрузка ядер ---------- */

/* Таймер около 1000 раз в секунду смотрит, что выполняет каждое ядро. Занято — всё, кроме задачи
 * простоя. 997 мкс, а не 1 мс: иначе выборка шла бы в ногу с системным тиком, по которому
 * просыпаются задачи, и короткая работа сразу после тика в неё не попадала бы. */
#define SAMPLE_US 997
#define SAMPLES   1000 /* окно — около секунды */

static TaskHandle_t s_idle[BOARD_CORES];
static atomic_int s_load[BOARD_CORES] = {-1, -1};

static bool IRAM_ATTR sample_cpu(gptimer_handle_t timer, const gptimer_alarm_event_data_t *event, void *arg)
{
    static int samples, busy[BOARD_CORES];
    for (int core = 0; core < BOARD_CORES; core++) {
        busy[core] += xTaskGetCurrentTaskHandleForCore(core) != s_idle[core];
    }
    if (++samples == SAMPLES) {
        for (int core = 0; core < BOARD_CORES; core++) {
            atomic_store(&s_load[core], (busy[core] * 100 + SAMPLES / 2) / SAMPLES);
            busy[core] = 0;
        }
        samples = 0;
    }
    return false; /* задач не будили */
}

static esp_err_t load_start(void)
{
    for (int core = 0; core < BOARD_CORES; core++) {
        s_idle[core] = xTaskGetIdleTaskHandleForCore(core);
    }
    gptimer_config_t cfg = {
        .clk_src = GPTIMER_CLK_SRC_DEFAULT,
        .direction = GPTIMER_COUNT_UP,
        .resolution_hz = 1000 * 1000,
    };
    gptimer_alarm_config_t alarm = {.alarm_count = SAMPLE_US, .flags.auto_reload_on_alarm = true};
    gptimer_event_callbacks_t cbs = {.on_alarm = sample_cpu};
    gptimer_handle_t timer;
    esp_err_t err = gptimer_new_timer(&cfg, &timer);
    if (err != ESP_OK) {
        return err;
    }
    if ((err = gptimer_set_alarm_action(timer, &alarm)) == ESP_OK &&
        (err = gptimer_register_event_callbacks(timer, &cbs, NULL)) == ESP_OK &&
        (err = gptimer_enable(timer)) == ESP_OK) {
        err = gptimer_start(timer);
    }
    return err;
}

int board_cpu_load(int core)
{
    return atomic_load(&s_load[core]);
}

/* ---------- температура ---------- */

static temperature_sensor_handle_t s_temp; /* NULL — датчик не запустился */

static esp_err_t temp_start(void)
{
    /* Диапазон с самой малой погрешностью; выйдя за 80 °C, драйвер переключит его сам. */
    temperature_sensor_config_t cfg = TEMPERATURE_SENSOR_CONFIG_DEFAULT(-10, 80);
    temperature_sensor_handle_t t = NULL;
    esp_err_t err = temperature_sensor_install(&cfg, &t);
    if (err != ESP_OK) {
        return err;
    }
    err = temperature_sensor_enable(t);
    if (err != ESP_OK) {
        temperature_sensor_uninstall(t);
        return err;
    }
    s_temp = t;
    return ESP_OK;
}

bool board_temp(float *celsius)
{
    return s_temp && temperature_sensor_get_celsius(s_temp, celsius) == ESP_OK;
}

/* ---------- остальное ---------- */

const char *board_reset_reason(void)
{
    switch (esp_reset_reason()) {
    case ESP_RST_POWERON: return "power_on"; /* и кнопка RST: чип их не различает */
    case ESP_RST_SW: return "restart";
    case ESP_RST_PANIC:
    case ESP_RST_CPU_LOCKUP: return "crash";
    case ESP_RST_INT_WDT:
    case ESP_RST_TASK_WDT:
    case ESP_RST_WDT: return "watchdog";
    case ESP_RST_BROWNOUT:
    case ESP_RST_PWR_GLITCH: return "brownout";
    case ESP_RST_USB:
    case ESP_RST_JTAG: return "usb";
    default: return "unknown";
    }
}

const char *board_built(void)
{
    static char text[40];
    if (!text[0]) {
        /* __DATE__ — "Dec 26 2026", день меньше 10 — с пробелом впереди. */
        static const char months[] = "JanFebMarAprMayJunJulAugSepOctNovDec";
        const char *date = __DATE__;
        char name[4] = {date[0], date[1], date[2], 0};
        int month = (strstr(months, name) - months) / 3 + 1;
        snprintf(text, sizeof(text), "%02d.%02d.%.4s %.5s", atoi(date + 4), month, date + 7, __TIME__);
    }
    return text;
}

void board_start(void)
{
    esp_err_t err = temp_start();
    if (err != ESP_OK) {
        ESP_LOGW(TAG, "датчик температуры чипа: %s", esp_err_to_name(err));
    }
    err = load_start();
    if (err != ESP_OK) {
        ESP_LOGW(TAG, "загрузка ядер: %s", esp_err_to_name(err));
    }
}
