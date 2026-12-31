#include "search.h"

#include <inttypes.h>
#include <stdatomic.h>
#include <stdlib.h>
#include <string.h>
#include <sys/param.h>

#include "camera.h"
#include "esp_log.h"
#include "esp_random.h"
#include "esp_timer.h"
#include "freertos/FreeRTOS.h"
#include "freertos/semphr.h"
#include "freertos/task.h"
#include "model.h"

#define KEPT          256 /* events, 10 KB */
#define FRAME_WAIT_MS 3000
#define PAUSE_MS      200 /* after an error: a change of the camera mode takes a moment */

static const char *TAG = "search";

static atomic_bool s_on;
static SemaphoreHandle_t s_done;
static SemaphoreHandle_t s_lock; /* protects everything below */
static search_event_t s_events[KEPT]; /* event n is in s_events[n % KEPT] */
static search_state_t s_state;
static TaskHandle_t s_listeners[SEARCH_LISTENERS]; /* from the oldest one, NULL at the end */

void search_init(void)
{
    s_done = xSemaphoreCreateBinary();
    s_lock = xSemaphoreCreateMutex();
    s_state.session = esp_random();
}

/* ---------- the journal ---------- */

static uint32_t first_event(void)
{
    return s_state.last > KEPT ? s_state.last - KEPT + 1 : MIN(s_state.last, 1);
}

/* s_lock is taken. */
static void add_event(float score, const cam_raw_t *f)
{
    uint32_t n = ++s_state.last;
    s_events[n % KEPT] = (search_event_t) {
        .n = n,
        .appeared = s_state.person,
        .score = score,
        .frame_id = f->id,
        .frame_us = f->ts_us,
        .event_us = esp_timer_get_time(),
    };
    for (int i = 0; i < SEARCH_LISTENERS && s_listeners[i]; i++) {
        xTaskNotifyGive(s_listeners[i]);
    }
}

bool search_next_event(uint32_t n, search_event_t *out)
{
    xSemaphoreTake(s_lock, portMAX_DELAY);
    uint32_t next = MAX(n + 1, first_event());
    bool found = n < s_state.last;
    if (found) {
        *out = s_events[next % KEPT];
    }
    xSemaphoreGive(s_lock);
    return found;
}

/* ---------- who waits for events ---------- */

/* s_lock is taken. */
static void remove_listener(int i)
{
    for (; i < SEARCH_LISTENERS; i++) {
        s_listeners[i] = i + 1 < SEARCH_LISTENERS ? s_listeners[i + 1] : NULL;
    }
}

/* The place of the calling task in s_listeners, SEARCH_LISTENERS: it has none. s_lock is taken. */
static int own_place(void)
{
    int i = 0;
    while (i < SEARCH_LISTENERS && s_listeners[i] != xTaskGetCurrentTaskHandle()) {
        i++;
    }
    return i;
}

void search_listen(void)
{
    xSemaphoreTake(s_lock, portMAX_DELAY);
    if (s_listeners[SEARCH_LISTENERS - 1]) {
        xTaskNotifyGive(s_listeners[0]); /* it wakes up and sees that it has no place */
        remove_listener(0);
    }
    int i = 0;
    while (s_listeners[i]) {
        i++;
    }
    s_listeners[i] = xTaskGetCurrentTaskHandle();
    xSemaphoreGive(s_lock);
}

bool search_listening(void)
{
    xSemaphoreTake(s_lock, portMAX_DELAY);
    bool there = own_place() < SEARCH_LISTENERS;
    xSemaphoreGive(s_lock);
    return there;
}

void search_unlisten(void)
{
    xSemaphoreTake(s_lock, portMAX_DELAY);
    remove_listener(own_place());
    xSemaphoreGive(s_lock);
}

/* ---------- the search ---------- */

static float person_score(const model_answer_t *a)
{
    float best = 0;
    for (int i = 0; i < a->count; i++) {
        if (!strcmp(a->boxes[i].name, SEARCH_CLASS)) {
            best = MAX(best, a->boxes[i].score);
        }
    }
    return best;
}

/* One frame. Returns how certain the model is of a person in it, below zero: an error. */
static float search_frame(cam_raw_t *f)
{
    *f = (cam_raw_t) {0};
    esp_err_t err = camera_raw_get(pdMS_TO_TICKS(FRAME_WAIT_MS), f);
    const char *msg = "no frame";
    model_answer_t answer;
    if (err == ESP_OK) {
        /* The whole frame: a camera does not know where people will be. */
        model_picture_t picture = {.data = f->data, .width = f->width, .height = f->height, .rgb565 = true};
        err = model_detect(&picture, 1, false, &answer, &msg);
        free(f->data);
        f->data = NULL;
    }
    if (err != ESP_OK) {
        ESP_LOGW(TAG, "%s: %s", msg ? msg : "error", esp_err_to_name(err));
        return -1;
    }
    return person_score(&answer);
}

static void search_task(void *arg)
{
    int empty = 0;       /* frames without a person in a row */
    int64_t before = 0;  /* the previous frame */
    while (s_on) {
        cam_raw_t f;
        float score = search_frame(&f);
        if (score < 0) {
            xSemaphoreTake(s_lock, portMAX_DELAY);
            s_state.errors++;
            xSemaphoreGive(s_lock);
            before = 0; /* the time lost on an error is not the usual period */
            vTaskDelay(pdMS_TO_TICKS(PAUSE_MS));
            continue;
        }
        bool seen = score >= SEARCH_LIMIT;
        empty = seen ? 0 : empty + 1;

        xSemaphoreTake(s_lock, portMAX_DELAY);
        s_state.frames++;
        if (before) {
            float ms = (f.ts_us - before) / 1e3f;
            s_state.period_ms = s_state.period_ms ? s_state.period_ms * 0.9f + ms * 0.1f : ms;
        }
        if (seen != s_state.person && (seen || empty >= SEARCH_GONE_AFTER)) {
            s_state.person = seen;
            add_event(score, &f);
        }
        xSemaphoreGive(s_lock);
        before = f.ts_us;
    }
    ESP_LOGI(TAG, "off, %" PRIu32 " frames, stack left: %u", s_state.frames, (unsigned)uxTaskGetStackHighWaterMark(NULL));
    xSemaphoreGive(s_done);
    vTaskDelete(NULL);
}

esp_err_t search_start(void)
{
    xSemaphoreTake(s_lock, portMAX_DELAY);
    s_state.person = false;
    s_state.frames = s_state.errors = 0;
    s_state.period_ms = 0;
    xSemaphoreGive(s_lock);
    s_on = true;
    if (xTaskCreatePinnedToCore(search_task, "search", 6144, NULL, 4, NULL, 0) != pdPASS) {
        if (!atomic_exchange(&s_on, false)) {
            xSemaphoreGive(s_done); /* somebody has already come to stop it and waits */
        }
        return ESP_ERR_NO_MEM;
    }
    ESP_LOGI(TAG, "on");
    return ESP_OK;
}

bool search_stop(void)
{
    if (!atomic_exchange(&s_on, false)) {
        return false;
    }
    xSemaphoreTake(s_done, portMAX_DELAY);
    xSemaphoreTake(s_lock, portMAX_DELAY);
    s_state.person = false; /* nobody looks any more */
    xSemaphoreGive(s_lock);
    return true;
}

bool search_on(void)
{
    return s_on;
}

void search_get_state(search_state_t *out)
{
    xSemaphoreTake(s_lock, portMAX_DELAY);
    *out = s_state;
    out->first = first_event();
    xSemaphoreGive(s_lock);
    out->on = s_on;
}
