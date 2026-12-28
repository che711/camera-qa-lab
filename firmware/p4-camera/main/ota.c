#include "ota.h"

#include <inttypes.h>
#include <stdlib.h>
#include <string.h>

#include "esp_app_desc.h"
#include "esp_image_format.h"
#include "esp_log.h"
#include "esp_ota_ops.h"
#include "esp_timer.h"

#if __has_include("secrets.h")
#include "secrets.h"
#endif
#ifndef OTA_PASSWORD
#define OTA_PASSWORD ""
#endif

#define CHUNK        4096
#define RECV_RETRIES 6   /* 5 s each (recv_wait_timeout): this is how long to wait for a lost network */
/* The app description is right after the headers of the image and of the first segment. */
#define DESC_OFFSET  (sizeof(esp_image_header_t) + sizeof(esp_image_segment_header_t))
#define HEAD_BYTES   (DESC_OFFSET + sizeof(esp_app_desc_t))

static const char *TAG = "ota";

bool ota_enabled(void)
{
    return sizeof(OTA_PASSWORD) > 1;
}

bool ota_password_ok(const char *password)
{
    static const char want[] = OTA_PASSWORD;
    size_t len = strlen(password), want_len = strlen(want);
    /* Compare without an early exit: the password cannot be guessed from the response time. */
    unsigned diff = len ^ want_len;
    for (size_t i = 0; i < want_len; i++) {
        diff |= (unsigned char)want[i] ^ (unsigned char)(i < len ? password[i] : 0);
    }
    return ota_enabled() && diff == 0;
}

/* Exactly len bytes or an error. Retry on any error code, not only HTTPD_SOCK_ERR_TIMEOUT: the server first
 * writes the error to the log, the USB console without a cable sets errno = EIO, and a timeout gets here as
 * HTTPD_SOCK_ERR_FAIL. If the connection is broken, recv answers right away, and the attempts end instantly. */
static esp_err_t recv_exact(httpd_req_t *req, uint8_t *buf, size_t len)
{
    int retries = 0;
    for (size_t got = 0; got < len;) {
        int r = httpd_req_recv(req, (char *)buf + got, len - got);
        if (r < 0 && ++retries < RECV_RETRIES) {
            continue;
        }
        if (r <= 0) {
            return ESP_ERR_TIMEOUT;
        }
        retries = 0;
        got += r;
    }
    return ESP_OK;
}

/* A wrong file is rejected before writing: the TestCard has a firmware .bin too. */
static const char *check_head(const uint8_t *head, char *version, size_t version_len)
{
    esp_image_header_t img;
    esp_app_desc_t desc;
    memcpy(&img, head, sizeof(img));
    memcpy(&desc, head + DESC_OFFSET, sizeof(desc));
    if (img.magic != ESP_IMAGE_HEADER_MAGIC || desc.magic_word != ESP_APP_DESC_MAGIC_WORD) {
        return "not an ESP-IDF firmware, build/p4-camera.bin is needed";
    }
    if (img.chip_id != CONFIG_IDF_FIRMWARE_CHIP_ID) {
        return "firmware for another chip";
    }
    if (strncmp(desc.project_name, esp_app_get_description()->project_name, sizeof(desc.project_name)) != 0) {
        return "firmware of another project";
    }
    strlcpy(version, desc.version, version_len);
    return NULL;
}

esp_err_t ota_receive(httpd_req_t *req, char *version, size_t version_len, const char **msg)
{
    const esp_partition_t *part = esp_ota_get_next_update_partition(NULL);
    size_t total = req->content_len;
    if (!part || total < HEAD_BYTES || total > part->size) {
        *msg = "the file size does not fit";
        return ESP_ERR_INVALID_ARG;
    }
    uint8_t *buf = malloc(CHUNK);
    if (!buf) {
        *msg = "out of memory";
        return ESP_ERR_NO_MEM;
    }

    esp_ota_handle_t h = 0;
    int64_t t0 = esp_timer_get_time();
    esp_err_t err = ESP_OK;
    for (size_t done = 0; done < total && err == ESP_OK;) {
        size_t n = total - done < CHUNK ? total - done : CHUNK;
        err = recv_exact(req, buf, n);
        if (err != ESP_OK) {
            *msg = "the file did not arrive in full";
            break;
        }
        if (done == 0) {
            *msg = check_head(buf, version, version_len);
            if (*msg) {
                err = ESP_ERR_INVALID_ARG;
                break;
            }
            ESP_LOGI(TAG, "%s: %u bytes -> %s", version, (unsigned)total, part->label);
            err = esp_ota_begin(part, OTA_WITH_SEQUENTIAL_WRITES, &h);
            if (err != ESP_OK) {
                *msg = err == ESP_ERR_OTA_ROLLBACK_INVALID_STATE ? "the current firmware is still on trial, try again in a minute"
                                                                : "could not open the slot for writing";
                break;
            }
        }
        err = esp_ota_write(h, buf, n);
        if (err != ESP_OK) {
            *msg = "error writing to flash";
        }
        done += n;
    }
    free(buf);

    if (err != ESP_OK) {
        if (h) {
            esp_ota_abort(h);
        }
        ESP_LOGE(TAG, "failed: %s (%s)", *msg, esp_err_to_name(err));
        return err;
    }
    err = esp_ota_end(h);  /* checks the checksum and SHA-256 of the image */
    if (err != ESP_OK) {
        *msg = "the file is damaged";
        return err;
    }
    err = esp_ota_set_boot_partition(part);
    if (err != ESP_OK) {
        *msg = "could not select the new slot";
        return err;
    }
    ESP_LOGI(TAG, "%s written in %.1f s", version, (esp_timer_get_time() - t0) / 1e6);
    return ESP_OK;
}

bool ota_on_trial(void)
{
    esp_ota_img_states_t st;
    return esp_ota_get_state_partition(esp_ota_get_running_partition(), &st) == ESP_OK &&
           st == ESP_OTA_IMG_PENDING_VERIFY;
}

const char *ota_slot(void)
{
    return esp_ota_get_running_partition()->label;
}

void ota_check_trial(bool online)
{
    static bool done;
    if (done) {
        return;
    }
    if (!ota_on_trial()) {
        done = true;
    } else if (online) {
        done = esp_ota_mark_app_valid_cancel_rollback() == ESP_OK;
        ESP_LOGI(TAG, "new firmware confirmed: %s", done ? "OK" : "FAIL");
    } else if (esp_timer_get_time() > OTA_TRIAL_S * 1000000LL) {
        ESP_LOGE(TAG, "no network for %d s, rolling back", OTA_TRIAL_S);
        esp_ota_mark_app_invalid_rollback_and_reboot();
        done = true;  /* we get here only if there is nothing to roll back to */
    }
}
