/*
 * Three tasks, so that none of them waits for another:
 *   watch    takes frames without a copy and looks for motion, many times a second;
 *   look     gives a frame with motion to the model, half a second each, and to the rule of the alarm;
 *   keeper   does what is slow: the card, the siren; it also notices that an alarm is over. It runs without the guard
 *            too, for the button of the siren.
 * The model gets a copy of the frame and of what motion.c has found in it: both are about the same moment.
 */
#include "guard.h"

#include <math.h>
#include <stdatomic.h>
#include <stdlib.h>
#include <string.h>
#include <sys/param.h>

#include "camera.h"
#include "esp_heap_caps.h"
#include "esp_log.h"
#include "esp_random.h"
#include "esp_timer.h"
#include "freertos/FreeRTOS.h"
#include "freertos/semphr.h"
#include "freertos/task.h"
#include "model.h"
#include "motion.h"
#include "nvs.h"
#include "recorder.h"
#include "sdcard.h"
#include "siren.h"

#define PERIOD_MS      100     /* between two frames that are searched for motion */
#define REST_MS        5       /* but at least so long for the other tasks of this core */
#define FRAME_WAIT_MS  1000
#define PAUSE_MS       200     /* after an error: a change of the camera mode takes a moment */
#define SAME_MOTION_US 1000000 /* motion that is back so soon is still the same one */
#define KEPT           256     /* lines of the journal */
#define KEEPER_MS      100
#define ROOM_MS        10000   /* how often to look at the free space during an event */
#define AGAIN_MS       10000   /* the card does not work: the next try */
#define PICTURE_BYTES  (MODEL_PIXELS_MAX * 2)

#define NVS_NS       "p4cam"
#define NVS_KEY      "guard"
#define SETTINGS_VER 1

static const char *TAG = "guard";

static SemaphoreHandle_t s_lock; /* protects everything down to the next empty line */
static alarm_t s_alarm;
static guard_settings_t s_settings = {.loud = ALARM_ALL, .volume = SIREN_VOLUME};
static guard_state_t s_state;    /* only the numbers and flags that are not in the other places */
static motion_state_t s_seen;    /* what motion.c said about the last frame */
static guard_entry_t *s_journal; /* line n is in s_journal[n % KEPT] */
static uint32_t s_motion_line, s_alarm_line; /* the lines that are going on, 0: none */
static const char *s_camera_problem, *s_model_problem, *s_card_problem;

static SemaphoreHandle_t s_turn;   /* one guard_start or guard_stop at a time */
static SemaphoreHandle_t s_done;   /* a task has ended */
/* There is a picture for the task look, or the guard is turned off. Not a notification of the task: the model waits for
 * one of its own in the same task, and would take ours for it. */
static SemaphoreHandle_t s_ready;
static atomic_bool s_on, s_hold, s_model_ours;
static motion_t *s_motion;
static struct {
    atomic_bool busy; /* the task look reads it, the task watch must not touch it */
    uint8_t *pixels;
    cam_raw_t frame;  /* without the data, they are in pixels */
    motion_t *motion;
} s_picture;

static void lock(void)
{
    xSemaphoreTake(s_lock, portMAX_DELAY);
}

static void unlock(void)
{
    xSemaphoreGive(s_lock);
}

static float average(float before, float now)
{
    return before ? before * 0.95f + now * 0.05f : now;
}

/* ---------- settings ---------- */

typedef struct {
    uint32_t version;
    guard_settings_t s;
} stored_t;

static void load_settings(void)
{
    nvs_handle_t h;
    stored_t st;
    size_t len = sizeof(st);
    if (nvs_open(NVS_NS, NVS_READONLY, &h) != ESP_OK) {
        return;
    }
    if (nvs_get_blob(h, NVS_KEY, &st, &len) == ESP_OK && len == sizeof(st) && st.version == SETTINGS_VER) {
        s_settings = st.s;
    }
    nvs_close(h);
}

esp_err_t guard_set_settings(const guard_settings_t *s)
{
    if (s->loud & ~ALARM_ALL || s->volume < 0 || s->volume > 100) {
        return ESP_ERR_INVALID_ARG;
    }
    lock();
    s_settings = *s;
    unlock();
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

void guard_get_settings(guard_settings_t *out)
{
    lock();
    *out = s_settings;
    unlock();
}

/* ---------- the journal; s_lock is taken in all of it ---------- */

static guard_entry_t *line(uint32_t n)
{
    guard_entry_t *e = &s_journal[n % KEPT];
    return n && e->n == n ? e : NULL; /* after 256 newer lines it is gone */
}

static guard_entry_t *new_line(guard_what_t what, int64_t now)
{
    uint32_t n = ++s_state.last;
    guard_entry_t *e = &s_journal[n % KEPT];
    *e = (guard_entry_t) {.n = n, .what = what, .going = true, .start_us = now, .end_us = now};
    return e;
}

static void end_line(uint32_t *n)
{
    guard_entry_t *e = line(*n);
    if (e) {
        e->going = false;
    }
    *n = 0;
}

static void note_motion(const motion_t *m, int64_t now)
{
    guard_entry_t *e = line(s_motion_line);
    if (!m->cells) {
        if (s_motion_line && (!e || now - e->end_us > SAME_MOTION_US)) {
            end_line(&s_motion_line);
        }
        return;
    }
    if (!e) {
        e = new_line(GUARD_MOTION, now);
        s_motion_line = e->n;
        e->width = m->width;
        e->height = m->height;
        e->box[0] = m->width;
        e->box[1] = m->height;
    }
    e->end_us = now;
    e->box[0] = MIN(e->box[0], m->left);
    e->box[1] = MIN(e->box[1], m->top);
    e->box[2] = MAX(e->box[2], m->right);
    e->box[3] = MAX(e->box[3], m->bottom);
}

bool guard_next_entry(uint32_t n, guard_entry_t *out)
{
    lock();
    uint32_t first = s_state.last > KEPT ? s_state.last - KEPT + 1 : 1;
    bool found = n < s_state.last;
    if (found) {
        *out = s_journal[MAX(n + 1, first) % KEPT];
    }
    unlock();
    return found;
}

/* ---------- motion ---------- */

/* Another picture of the same room: what is known about the room does not fit it any more. */
static bool same_view(const cam_settings_t *a, const cam_settings_t *b)
{
    return a->width == b->width && a->height == b->height && a->fps == b->fps && a->vflip == b->vflip &&
           a->hmirror == b->hmirror && a->brightness == b->brightness && a->contrast == b->contrast;
}

static void watch_task(void *arg)
{
    cam_settings_t view, now_view;
    camera_get_settings(&view);
    int64_t before = 0;
    while (s_on) {
        TickType_t start = xTaskGetTickCount();
        cam_raw_t f;
        esp_err_t err = camera_raw_borrow(pdMS_TO_TICKS(FRAME_WAIT_MS), &f);
        lock();
        s_camera_problem = err == ESP_OK ? NULL : "the camera gives no picture";
        s_state.errors += err != ESP_OK;
        unlock();
        if (err != ESP_OK) {
            before = 0; /* the time lost on an error is not the usual period */
            vTaskDelay(pdMS_TO_TICKS(PAUSE_MS));
            continue;
        }
        camera_get_settings(&now_view);
        if (!same_view(&view, &now_view)) {
            view = now_view;
            motion_start(s_motion);
            lock();
            end_line(&s_motion_line);
            unlock();
            ESP_LOGI(TAG, "another picture, %ux%u: learning the room again", f.width, f.height);
        }

        int64_t t0 = esp_timer_get_time();
        bool moves = motion_frame(s_motion, (const uint16_t *)f.data, f.width, f.height, f.ts_us);
        float ms = (esp_timer_get_time() - t0) / 1e3f;
        if (moves && s_model_ours && !s_picture.busy) {
            memcpy(s_picture.pixels, f.data, f.len);
            memcpy(s_picture.motion, s_motion, sizeof(*s_motion));
            s_picture.frame = f;
            s_picture.busy = true;
            xSemaphoreGive(s_ready);
        }
        camera_raw_return();

        lock();
        note_motion(s_motion, f.ts_us);
        s_seen = s_motion->state;
        s_state.motion = moves;
        s_state.frames++;
        s_state.motion_ms = average(s_state.motion_ms, ms);
        if (before) {
            s_state.period_ms = average(s_state.period_ms, (f.ts_us - before) / 1e3f);
        }
        unlock();
        before = f.ts_us;
        TickType_t spent = xTaskGetTickCount() - start;
        vTaskDelay(spent + pdMS_TO_TICKS(REST_MS) < pdMS_TO_TICKS(PERIOD_MS) ? pdMS_TO_TICKS(PERIOD_MS) - spent
                                                                              : pdMS_TO_TICKS(REST_MS));
    }
    xSemaphoreGive(s_ready); /* look waits for a picture, and there will be none */
    xSemaphoreGive(s_done);
    vTaskDelete(NULL);
}

/* ---------- who moves ---------- */

static void look(void)
{
    const cam_raw_t *f = &s_picture.frame;
    const model_picture_t picture = {.data = s_picture.pixels, .width = f->width, .height = f->height, .rgb565 = true};
    model_answer_t answer;
    const char *msg = NULL;
    int64_t t0 = esp_timer_get_time();
    esp_err_t err = model_detect(&picture, 1, false, &answer, &msg);
    float ms = (esp_timer_get_time() - t0) / 1e3f;

    alarm_box_t boxes[MODEL_BOXES];
    for (int i = 0; err == ESP_OK && i < answer.count; i++) {
        boxes[i].name = answer.boxes[i].name;
        boxes[i].score = answer.boxes[i].score;
        memcpy(boxes[i].box, answer.boxes[i].box, sizeof(boxes[i].box));
    }
    lock();
    if (err != ESP_OK) {
        ESP_LOGW(TAG, "%s: %s", msg ? msg : "error", esp_err_to_name(err));
        s_state.errors++;
    } else if (s_on) {
        s_state.looks++;
        s_state.look_ms = average(s_state.look_ms, ms);
        const bool was = s_alarm.on;
        alarm_frame(&s_alarm, s_picture.motion, boxes, answer.count, f->ts_us);
        if (s_alarm.on && !was) {
            s_alarm_line = new_line(GUARD_ALARM, f->ts_us)->n;
        }
        guard_entry_t *e = line(s_alarm_line);
        if (e) {
            e->end_us = s_alarm.seen_us;
            e->who = alarm_who(&s_alarm);
        }
    }
    unlock();
}

static void look_task(void *arg)
{
    while (s_on) {
        xSemaphoreTake(s_ready, portMAX_DELAY);
        if (s_picture.busy) {
            if (s_on) {
                look();
            }
            s_picture.busy = false;
        }
    }
    xSemaphoreGive(s_done);
    vTaskDelete(NULL);
}

/* ---------- the card and the siren ---------- */

/* The video of the event that is being recorded. For the keeper only, except for s_recording. */
static struct {
    char name[EVENTS_NAME]; /* "": none */
    int64_t alarm_us;       /* of this alarm */
    char mark[ALARM_MARK];  /* who was there so far */
    TickType_t room, again; /* when to look at the free space; when to try once more */
} s_video;
static atomic_bool s_recording;

static void card_problem(const char *text)
{
    lock();
    s_card_problem = text;
    unlock();
}

/* Closes the file and gives it its final name. */
static void close_video(void)
{
    recorder_stop();
    recorder_state_t r;
    recorder_get_state(&r);
    if (r.error[0]) {
        ESP_LOGE(TAG, "%s: %s", s_video.name, r.error);
    }
    if (r.frames) {
        events_set_mark(s_video.name, s_video.mark);
    }
    lock();
    for (uint32_t n = s_state.last; n && n + KEPT > s_state.last; n--) {
        guard_entry_t *e = line(n);
        if (e && e->what == GUARD_ALARM && e->start_us == s_video.alarm_us) {
            strcpy(e->file, r.frames ? s_video.name : "");
            break;
        }
    }
    s_state.file[0] = 0;
    unlock();
    s_video.name[0] = 0;
    s_recording = false;
}

static void open_video(void)
{
    char file[sizeof(EVENTS_DIR) + EVENTS_NAME];
    lock();
    alarm_mark(alarm_who(&s_alarm), s_video.mark);
    s_video.alarm_us = s_alarm.start_us;
    unlock();
    s_recording = true;
    if (recorder_active()) { /* started by hand: an event is more important */
        ESP_LOGW(TAG, "the recording started by hand is closed, an event begins");
        recorder_stop();
    }
    events_make_room(NULL);
    esp_err_t err = events_new_name(s_video.mark, s_video.name);
    if (err == ESP_OK) {
        snprintf(file, sizeof(file), EVENTS_DIR "/%s", s_video.name);
        err = recorder_start_event(file);
    }
    if (err != ESP_OK) {
        card_problem(err == ESP_ERR_NO_MEM ? "the card is full, events are not recorded"
                                           : "no card or it cannot be written, events are not recorded");
        s_video.name[0] = 0;
        s_video.again = xTaskGetTickCount() + pdMS_TO_TICKS(AGAIN_MS);
        s_recording = false;
        return;
    }
    card_problem(NULL);
    s_video.room = xTaskGetTickCount() + pdMS_TO_TICKS(ROOM_MS);
    lock();
    strcpy(s_state.file, s_video.name);
    guard_entry_t *e = line(s_alarm_line);
    if (e) {
        strcpy(e->file, s_video.name);
    }
    unlock();
}

static bool is_time(TickType_t t)
{
    return (int32_t)(xTaskGetTickCount() - t) >= 0;
}

static void keep_video(bool alarm)
{
    const bool wanted = alarm && !s_hold;
    if (s_video.name[0]) {
        if (wanted && recorder_active()) {
            if (is_time(s_video.room)) {
                events_make_room(s_video.name);
                s_video.room = xTaskGetTickCount() + pdMS_TO_TICKS(ROOM_MS);
            }
            return;
        }
        recorder_state_t r;
        recorder_get_state(&r);
        close_video();
        if (r.error[0]) { /* the alarm goes on, and the card does not work */
            card_problem("writing to the card failed, events are not recorded");
            s_video.again = xTaskGetTickCount() + pdMS_TO_TICKS(AGAIN_MS);
            return;
        }
    }
    if (wanted && is_time(s_video.again)) {
        open_video(); /* also the next part of a long event */
    }
}

/* The model may be taken by somebody else at first, or there may be none yet. */
static void take_model(void)
{
    model_state_t st;
    model_get_state(&st);
    const char *problem = NULL;
    if (!s_model_ours) {
        if (!st.running || !st.detector) {
            problem = "no model that finds objects is running: only motion, no alarm";
        } else if (model_take()) {
            s_model_ours = true;
        } else {
            problem = "the model is busy: only motion, no alarm";
        }
    }
    lock();
    s_model_problem = problem;
    unlock();
}

static void keeper_task(void *arg)
{
    for (;;) {
        int64_t now = esp_timer_get_time();
        lock();
        if (s_alarm.start_us == s_video.alarm_us && alarm_who(&s_alarm)) { /* the next alarm must not change this name */
            alarm_mark(alarm_who(&s_alarm), s_video.mark);
        }
        const bool alarm_ends = alarm_over(&s_alarm, now);
        if (alarm_ends) {
            end_line(&s_alarm_line);
        }
        const bool alarm = s_alarm.on, siren = alarm_siren(&s_alarm, s_settings.loud);
        const int volume = s_settings.volume;
        unlock();
        if (alarm_ends) {
            ESP_LOGI(TAG, "the alarm is over");
        }
        siren_set(siren, volume);
        keep_video(alarm);
        if (s_on) {
            take_model();
        }
        vTaskDelay(pdMS_TO_TICKS(KEEPER_MS));
    }
}

void guard_siren(bool on)
{
    lock();
    alarm_siren_set(&s_alarm, on);
    unlock();
}

void guard_hold_recording(bool hold)
{
    s_hold = hold;
    while (hold && s_recording) {
        vTaskDelay(pdMS_TO_TICKS(20));
    }
}

/* ---------- on and off ---------- */

void guard_init(void)
{
    s_lock = xSemaphoreCreateMutex();
    s_turn = xSemaphoreCreateMutex();
    s_done = xSemaphoreCreateCounting(2, 0);
    s_ready = xSemaphoreCreateBinary();
    s_journal = heap_caps_calloc(KEPT, sizeof(*s_journal), MALLOC_CAP_SPIRAM);
    ESP_ERROR_CHECK(s_journal ? ESP_OK : ESP_ERR_NO_MEM);
    s_state.session = esp_random();
    alarm_start(&s_alarm);
    load_settings();
    ESP_ERROR_CHECK(xTaskCreatePinnedToCore(keeper_task, "keeper", 6144, NULL, 4, NULL, 0) == pdPASS ? ESP_OK
                                                                                                    : ESP_ERR_NO_MEM);
}

static void free_memory(void)
{
    free(s_motion);
    free(s_picture.motion);
    free(s_picture.pixels);
    s_motion = s_picture.motion = NULL;
    s_picture.pixels = NULL;
}

static esp_err_t start(void)
{
    s_motion = heap_caps_malloc(sizeof(*s_motion), MALLOC_CAP_SPIRAM);
    s_picture.motion = heap_caps_malloc(sizeof(*s_motion), MALLOC_CAP_SPIRAM);
    s_picture.pixels = heap_caps_malloc(PICTURE_BYTES, MALLOC_CAP_SPIRAM);
    if (!s_motion || !s_picture.motion || !s_picture.pixels) {
        free_memory();
        return ESP_ERR_NO_MEM;
    }
    s_motion->now_us = 0;
    motion_start(s_motion);
    s_picture.busy = false;
    xSemaphoreTake(s_ready, 0); /* left over from the last time */
    lock();
    s_state.frames = s_state.looks = s_state.errors = 0;
    s_state.motion_ms = s_state.look_ms = s_state.period_ms = 0;
    s_camera_problem = s_model_problem = s_card_problem = NULL;
    s_seen = MOTION_LEARNING;
    unlock();
    s_on = true;
    if (xTaskCreatePinnedToCore(look_task, "look", 5120, NULL, 4, NULL, 0) != pdPASS) {
        s_on = false;
        free_memory();
        return ESP_ERR_NO_MEM;
    }
    if (xTaskCreatePinnedToCore(watch_task, "watch", 5120, NULL, 3, NULL, 0) != pdPASS) {
        s_on = false;
        xSemaphoreGive(s_ready);
        xSemaphoreTake(s_done, portMAX_DELAY);
        free_memory();
        return ESP_ERR_NO_MEM;
    }
    ESP_LOGI(TAG, "on");
    return ESP_OK;
}

/* A fixed exposure fits one light only. The guard must see in any room, by day and in the evening. */
static void auto_exposure(bool on)
{
    esp_err_t err = camera_auto_exposure(on);
    if (err != ESP_OK) {
        ESP_LOGE(TAG, "automatic exposure %s: %s", on ? "on" : "off", esp_err_to_name(err));
    }
}

esp_err_t guard_start(void)
{
    xSemaphoreTake(s_turn, portMAX_DELAY);
    esp_err_t err = ESP_OK;
    if (!s_on) {
        auto_exposure(true);
        err = start();
        if (err != ESP_OK) {
            auto_exposure(false);
        }
    }
    xSemaphoreGive(s_turn);
    return err;
}

void guard_stop(void)
{
    xSemaphoreTake(s_turn, portMAX_DELAY);
    if (atomic_exchange(&s_on, false)) {
        xSemaphoreTake(s_done, portMAX_DELAY);
        xSemaphoreTake(s_done, portMAX_DELAY);
        lock();
        alarm_cancel(&s_alarm);
        end_line(&s_motion_line);
        end_line(&s_alarm_line);
        s_state.motion = false;
        unlock();
        vTaskDelay(pdMS_TO_TICKS(2 * KEEPER_MS)); /* the keeper may be about to take the model or to open a video */
        while (s_recording) {
            vTaskDelay(pdMS_TO_TICKS(20));
        }
        if (atomic_exchange(&s_model_ours, false)) {
            model_give();
        }
        free_memory();
        auto_exposure(false);
        ESP_LOGI(TAG, "off");
    }
    xSemaphoreGive(s_turn);
}

bool guard_on(void)
{
    return s_on;
}

void guard_get_state(guard_state_t *out)
{
    sdcard_info_t card = {0};
    sdcard_get_info(&card);
    lock();
    *out = s_state;
    out->on = s_on;
    out->settings = s_settings;
    out->alarm = s_alarm.on;
    out->who = s_alarm.on ? alarm_who(&s_alarm) : 0;
    out->alarm_us = s_alarm.start_us;
    out->quiet_us = s_alarm.seen_us;
    out->siren = alarm_siren(&s_alarm, s_settings.loud);
    const motion_state_t seen = s_seen;
    const char *card_text = s_card_problem ? s_card_problem : card.mounted ? NULL : "no card, events are not recorded";
    const char *siren_text = s_settings.volume ? siren_problem() : NULL;
    const bool blind = s_camera_problem || s_model_problem;
    unlock();
    out->state = !out->on ? "off" : blind ? "problem" : seen == MOTION_LEARNING ? "learning" : seen == MOTION_DARK ? "dark" : "watching";
    const char *texts[] = {s_camera_problem, s_model_problem, card_text, siren_text};
    out->problem[0] = 0;
    for (size_t i = 0; out->on && !out->problem[0] && i < sizeof(texts) / sizeof(texts[0]); i++) {
        strlcpy(out->problem, texts[i] ? texts[i] : "", sizeof(out->problem));
    }
}
