/*
 * Two slots for ML models in flash.
 *
 * ESP-DL reads a model from the start of its partition. The last sector of the partition is the label: the name, the
 * size and the checksum. It is erased first and written last, so a slot with a label has a whole file.
 *
 * A whole file may still be a model that ESP-DL cannot run: then it may crash the chip or hang, and loading it at
 * startup would do so again and again. See try_model.
 */
#include "model_slots.h"

#include <ctype.h>
#include <inttypes.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "bootloader_common.h"
#include "esp_app_desc.h"
#include "esp_log.h"
#include "esp_partition.h"
#include "esp_system.h"
#include "esp_timer.h"
#include "freertos/FreeRTOS.h"
#include "model.h"
#include "nvs.h"
#include "ota.h"

#define SECTOR      4096
#define LABEL_MAGIC 0x314c444d /* "MDL1" */
#define NVS_NS      "p4cam"
#define NVS_KEY     "model"
#define NVS_TRYING  "model_try"
#define TRY_S       20 /* YOLO11n needs 2 */

typedef struct {
    uint32_t magic;
    uint32_t bytes;
    char name[MODEL_NAME_LEN];
    char sha256[65];
    char answer[65]; /* firmware 1.4.0 did not write it, the flash there is empty: 0xff */
} label_t;

/* What was being tried when the chip went down. */
typedef struct {
    uint8_t slot;
    char fw[17]; /* which firmware tried it: another one may have no trouble with the same model */
    char model[65]; /* its SHA-256: the slot may hold another model by now */
} trying_t;

static const char *TAG = "slots";
static const esp_partition_t *s_part[MODEL_SLOTS];
static uint32_t s_size;
static model_slot_t s_slot[MODEL_SLOTS];
static int s_active = -1;
static const char *s_problem;
static portMUX_TYPE s_lock = portMUX_INITIALIZER_UNLOCKED;

static void set_slot(int slot, const model_slot_t *m)
{
    taskENTER_CRITICAL(&s_lock);
    s_slot[slot] = *m;
    taskEXIT_CRITICAL(&s_lock);
}

/* The checksum of what is really in flash, not of what came over the network. */
static bool flash_matches(int slot, uint32_t bytes, const char *sha256)
{
    uint8_t sum[32];
    char hex[65];
    const esp_partition_t *p = s_part[slot];
    if (bootloader_common_get_sha256_of_partition(p->address, bytes, p->type, sum) != ESP_OK) {
        return false;
    }
    for (int i = 0; i < 32; i++) {
        snprintf(hex + 2 * i, 3, "%02x", sum[i]);
    }
    return strcmp(hex, sha256) == 0;
}

static bool sha256_ok(const char *sha256)
{
    return strnlen(sha256, 65) == 64 && strspn(sha256, "0123456789abcdef") == 64;
}

static void check_slot(int slot)
{
    label_t l;
    model_slot_t m = {0};
    int64_t t0 = esp_timer_get_time();
    if (esp_partition_read(s_part[slot], s_size, &l, sizeof(l)) == ESP_OK && l.magic == LABEL_MAGIC && l.bytes > 0 &&
        l.bytes <= s_size) {
        m.used = true;
        m.bytes = l.bytes;
        strlcpy(m.name, l.name, sizeof(m.name));
        strlcpy(m.sha256, l.sha256, sizeof(m.sha256));
        strlcpy(m.answer, sha256_ok(l.answer) ? l.answer : "", sizeof(m.answer));
        m.ok = flash_matches(slot, m.bytes, m.sha256);
        ESP_LOG_LEVEL(m.ok ? ESP_LOG_INFO : ESP_LOG_ERROR, TAG, "CHECK model_%d: %s, %s, %.0f ms", slot,
                      m.ok ? "OK" : "FAIL, the file is damaged", m.name, (esp_timer_get_time() - t0) / 1e3);
    }
    set_slot(slot, &m);
}

/* ---------- the first run of a model ---------- */

static esp_err_t nvs_put(const char *key, const void *value, size_t len)
{
    nvs_handle_t h;
    esp_err_t err = nvs_open(NVS_NS, NVS_READWRITE, &h);
    if (err != ESP_OK) {
        return err;
    }
    if (!value) {
        err = nvs_erase_key(h, key);
    } else if (len == 1) {
        err = nvs_set_u8(h, key, *(const uint8_t *)value);
    } else {
        err = nvs_set_blob(h, key, value, len);
    }
    if (err == ESP_OK) {
        err = nvs_commit(h);
    }
    nvs_close(h);
    return err;
}

static void hung(void *arg)
{
    ESP_LOGE(TAG, "the model did not answer in %d s, restarting", TRY_S);
    esp_restart();
}

/* Loads and runs the model with a note in NVS. If the chip crashes or hangs, the note stays, and after the restart
 * find_crash reads it: this model is not touched again. */
static esp_err_t try_model(int slot, const char **msg)
{
    trying_t t = {.slot = slot};
    esp_app_get_elf_sha256(t.fw, sizeof(t.fw));
    model_slot_t m;
    model_slot_get(slot, &m);
    strlcpy(t.model, m.sha256, sizeof(t.model));
    if (nvs_put(NVS_TRYING, &t, sizeof(t)) != ESP_OK) {
        *msg = "could not save the note about the first run";
        return ESP_FAIL;
    }
    esp_timer_handle_t timer = NULL;
    const esp_timer_create_args_t args = {.callback = hung, .name = "model_try"};
    if (esp_timer_create(&args, &timer) == ESP_OK) {
        esp_timer_start_once(timer, TRY_S * 1000000LL);
    }
    esp_err_t err = model_load(s_part[slot]->label, m.answer, msg);
    if (timer) {
        esp_timer_stop(timer);
        esp_timer_delete(timer);
    }
    nvs_put(NVS_TRYING, NULL, 0);
    m.crashed = false;
    set_slot(slot, &m);
    return err;
}

/* Which slot has taken the chip down, or -1. After a power failure the note means nothing: the model may have had no
 * time to finish. So turning the power off and on also gives a model one more try. */
static int find_crash(void)
{
    trying_t t;
    size_t len = sizeof(t);
    nvs_handle_t h;
    if (nvs_open(NVS_NS, NVS_READONLY, &h) != ESP_OK) {
        return -1;
    }
    esp_err_t err = nvs_get_blob(h, NVS_TRYING, &t, &len);
    nvs_close(h);
    if (err != ESP_OK || len != sizeof(t) || t.slot >= MODEL_SLOTS) {
        return -1;
    }
    char fw[sizeof(t.fw)] = "";
    esp_app_get_elf_sha256(fw, sizeof(fw));
    if (strncmp(fw, t.fw, sizeof(fw)) != 0 || strncmp(s_slot[t.slot].sha256, t.model, sizeof(t.model)) != 0) {
        return -1;
    }
    switch (esp_reset_reason()) {
    case ESP_RST_SW:
    case ESP_RST_PANIC:
    case ESP_RST_CPU_LOCKUP:
    case ESP_RST_INT_WDT:
    case ESP_RST_TASK_WDT:
    case ESP_RST_WDT: return t.slot;
    default: return -1;
    }
}

/* ---------- slots ---------- */

/* The web server is not running yet: until the end of the first run nobody can ask for anything. */
static void start_active(void)
{
    int crashed = find_crash();
    if (crashed >= 0) {
        s_slot[crashed].crashed = s_slot[crashed].used;
        ESP_LOGE(TAG, "the camera went down on model_%d last time", crashed);
    }
    if (s_active < 0) {
        return;
    }
    if (crashed == s_active) {
        s_problem = "the camera crashed or hung on this model, it is not started again; activate a model";
    } else {
        try_model(s_active, &s_problem);
    }
}

void model_slots_init(void)
{
    for (int i = 0; i < MODEL_SLOTS; i++) {
        char label[16];
        snprintf(label, sizeof(label), "model_%d", i);
        s_part[i] = esp_partition_find_first(ESP_PARTITION_TYPE_DATA, ESP_PARTITION_SUBTYPE_ANY, label);
        if (!s_part[i]) {
            ESP_LOGW(TAG, "no partition %s: flash the partition table over USB", label);
            return;
        }
    }
    s_size = s_part[0]->size - SECTOR;
    for (int i = 0; i < MODEL_SLOTS; i++) {
        check_slot(i);
    }
    nvs_handle_t h;
    uint8_t slot;
    if (nvs_open(NVS_NS, NVS_READONLY, &h) == ESP_OK) {
        if (nvs_get_u8(h, NVS_KEY, &slot) == ESP_OK && slot < MODEL_SLOTS && s_slot[slot].ok) {
            s_active = slot;
        }
        nvs_close(h);
    }
    ESP_LOGI(TAG, "active model: %s", s_active < 0 ? "none" : s_slot[s_active].name);
    start_active();
}

uint32_t model_slot_size(void)
{
    return s_size;
}

int model_active(void)
{
    return s_active;
}

const char *model_problem(void)
{
    return s_problem;
}

void model_slot_get(int slot, model_slot_t *out)
{
    taskENTER_CRITICAL(&s_lock);
    *out = s_slot[slot];
    taskEXIT_CRITICAL(&s_lock);
}

static const char *check_slot_number(int slot)
{
    if (!s_size) {
        return "no place for models: flash the partition table over USB";
    }
    return slot < 0 || slot >= MODEL_SLOTS ? "slot must be 0 or 1" : NULL;
}

/* The name gets into the logs and the reports, so only simple characters. */
static bool name_ok(const char *name)
{
    size_t len = strlen(name);
    for (size_t i = 0; i < len; i++) {
        if (!isalnum((unsigned char)name[i]) && !strchr("._-", name[i])) {
            return false;
        }
    }
    return len > 0 && len < MODEL_NAME_LEN;
}

/* EDL2: one model. PDL2 and PDL3: several in one file, ESP-DL takes the first. */
static bool is_espdl(const uint8_t *head)
{
    return memcmp(head, "EDL2", 4) == 0 || memcmp(head, "PDL2", 4) == 0 || memcmp(head, "PDL3", 4) == 0;
}

static esp_err_t write_file(httpd_req_t *req, int slot, uint8_t *buf, const char **msg)
{
    const esp_partition_t *p = s_part[slot];
    size_t total = req->content_len;
    for (size_t done = 0; done < total;) {
        size_t n = total - done < SECTOR ? total - done : SECTOR;
        if (ota_recv_exact(req, buf, n) != ESP_OK) {
            *msg = "the file did not arrive in full";
            return ESP_ERR_TIMEOUT;
        }
        if (done == 0) {
            if (!is_espdl(buf)) {
                *msg = "not an ESP-DL model, an .espdl file is needed";
                return ESP_ERR_INVALID_ARG;
            }
            /* From here on the old model is gone. */
            const model_slot_t empty = {0};
            set_slot(slot, &empty);
            if (esp_partition_erase_range(p, s_size, SECTOR) != ESP_OK) {
                *msg = "error writing to flash";
                return ESP_FAIL;
            }
        }
        /* One sector at a time, as OTA does: while flash is being erased, the code in it cannot run. */
        if (esp_partition_erase_range(p, done, SECTOR) != ESP_OK || esp_partition_write(p, done, buf, n) != ESP_OK) {
            *msg = "error writing to flash";
            return ESP_FAIL;
        }
        done += n;
    }
    return ESP_OK;
}

esp_err_t model_receive(httpd_req_t *req, int slot, const char *name, const char *sha256, const char *answer,
                        const char **msg)
{
    size_t total = req->content_len;
    if ((*msg = check_slot_number(slot))) {
        return s_size ? ESP_ERR_INVALID_ARG : ESP_ERR_INVALID_STATE;
    }
    if (slot == s_active) {
        *msg = "this slot is active, write to the other one";
        return ESP_ERR_INVALID_STATE;
    }
    *msg = !name_ok(name)                    ? "name: 1 to 63 letters, digits, dots, dashes or underscores"
           : !sha256_ok(sha256)              ? "sha256: 64 digits from 0 to f"
           : answer[0] && !sha256_ok(answer) ? "answer: 64 digits from 0 to f"
           : total < 16 || total > s_size    ? "the file size does not fit"
                                             : NULL;
    if (*msg) {
        return ESP_ERR_INVALID_ARG;
    }
    uint8_t *buf = malloc(SECTOR);
    if (!buf) {
        *msg = "out of memory";
        return ESP_ERR_NO_MEM;
    }
    int64_t t0 = esp_timer_get_time();
    esp_err_t err = write_file(req, slot, buf, msg);
    free(buf);
    if (err == ESP_OK && !flash_matches(slot, total, sha256)) {
        *msg = "the checksum does not match, the file is damaged";
        err = ESP_ERR_INVALID_ARG;
    }
    if (err == ESP_OK) {
        label_t l = {.magic = LABEL_MAGIC, .bytes = total};
        strlcpy(l.name, name, sizeof(l.name));
        strlcpy(l.sha256, sha256, sizeof(l.sha256));
        strlcpy(l.answer, answer, sizeof(l.answer));
        err = esp_partition_write(s_part[slot], s_size, &l, sizeof(l));
        *msg = "error writing to flash";
    }
    if (err != ESP_OK) {
        ESP_LOGE(TAG, "model_%d failed: %s (%s)", slot, *msg, esp_err_to_name(err));
        return err;
    }
    ESP_LOGI(TAG, "%s: %u bytes -> model_%d in %.1f s", name, (unsigned)total, slot, (esp_timer_get_time() - t0) / 1e6);
    check_slot(slot);
    return ESP_OK;
}

esp_err_t model_activate(int slot, const char **msg)
{
    if ((*msg = check_slot_number(slot))) {
        return s_size ? ESP_ERR_INVALID_ARG : ESP_ERR_INVALID_STATE;
    }
    model_slot_t m;
    model_slot_get(slot, &m);
    if (!m.ok) {
        *msg = m.used ? "the model in this slot is damaged" : "this slot is empty";
        return ESP_ERR_INVALID_STATE;
    }
    esp_err_t err = try_model(slot, msg);
    if (err != ESP_OK) {
        return err;
    }
    s_active = slot;
    s_problem = NULL;
    ESP_LOGI(TAG, "active model: %s", m.name);
    uint8_t number = slot;
    err = nvs_put(NVS_KEY, &number, sizeof(number));
    if (err != ESP_OK) {
        *msg = "the model runs, but the choice is not saved: after a restart the previous one comes back";
    }
    return err;
}
