/*
 * Two slots for ML models in flash.
 *
 * ESP-DL reads a model from the start of its partition. The last sector of the partition is the label: the name, the
 * size and the checksum. It is erased first and written last, so a slot with a label has a whole file.
 */
#include "model_slots.h"

#include <ctype.h>
#include <inttypes.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "bootloader_common.h"
#include "esp_log.h"
#include "esp_partition.h"
#include "esp_timer.h"
#include "freertos/FreeRTOS.h"
#include "nvs.h"
#include "ota.h"

#define SECTOR      4096
#define LABEL_MAGIC 0x314c444d /* "MDL1" */
#define NVS_NS      "p4cam"
#define NVS_KEY     "model"

typedef struct {
    uint32_t magic;
    uint32_t bytes;
    char name[MODEL_NAME_LEN];
    char sha256[65];
} label_t;

static const char *TAG = "slots";
static const esp_partition_t *s_part[MODEL_SLOTS];
static uint32_t s_size;
static model_slot_t s_slot[MODEL_SLOTS];
static int s_active = -1;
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
        m.ok = flash_matches(slot, m.bytes, m.sha256);
        ESP_LOG_LEVEL(m.ok ? ESP_LOG_INFO : ESP_LOG_ERROR, TAG, "CHECK model_%d: %s, %s, %.0f ms", slot,
                      m.ok ? "OK" : "FAIL, the file is damaged", m.name, (esp_timer_get_time() - t0) / 1e3);
    }
    set_slot(slot, &m);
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
}

uint32_t model_slot_size(void)
{
    return s_size;
}

int model_active(void)
{
    return s_active;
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

static bool sha256_ok(const char *sha256)
{
    return strlen(sha256) == 64 && strspn(sha256, "0123456789abcdef") == 64;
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

esp_err_t model_receive(httpd_req_t *req, int slot, const char *name, const char *sha256, const char **msg)
{
    size_t total = req->content_len;
    if ((*msg = check_slot_number(slot))) {
        return s_size ? ESP_ERR_INVALID_ARG : ESP_ERR_INVALID_STATE;
    }
    if (slot == s_active) {
        *msg = "this slot is active, write to the other one";
        return ESP_ERR_INVALID_STATE;
    }
    *msg = !name_ok(name)                 ? "name: 1 to 63 letters, digits, dots, dashes or underscores"
           : !sha256_ok(sha256)           ? "sha256: 64 digits from 0 to f"
           : total < 16 || total > s_size ? "the file size does not fit"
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
    nvs_handle_t h;
    esp_err_t err = nvs_open(NVS_NS, NVS_READWRITE, &h);
    if (err == ESP_OK) {
        err = nvs_set_u8(h, NVS_KEY, slot);
        if (err == ESP_OK) {
            err = nvs_commit(h);
        }
        nvs_close(h);
    }
    if (err != ESP_OK) {
        *msg = "could not save the choice";
        return err;
    }
    s_active = slot;
    ESP_LOGI(TAG, "active model: %s", m.name);
    return ESP_OK;
}
