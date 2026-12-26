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
#define RECV_RETRIES 6   /* по 5 с (recv_wait_timeout): столько ждём пропавшую сеть */
/* Описание приложения лежит сразу за заголовками образа и первого сегмента. */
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
    size_t len = strlen(password);
    /* Сравнение без раннего выхода: по времени ответа пароль не подобрать. */
    unsigned diff = len ^ (sizeof(want) - 1);
    for (size_t i = 0; i < sizeof(want) - 1; i++) {
        diff |= (unsigned char)want[i] ^ (unsigned char)(i < len ? password[i] : 0);
    }
    return ota_enabled() && diff == 0;
}

/* Ровно len байт или ошибка. Повторяем при любом коде ошибки, не только HTTPD_SOCK_ERR_TIMEOUT: сервер
 * сначала пишет об ошибке в лог, консоль USB без кабеля ставит errno = EIO, и таймаут приходит сюда
 * как HTTPD_SOCK_ERR_FAIL. Если соединение оборвалось, recv отвечает сразу, и попытки кончаются мгновенно. */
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

/* Чужой файл отсекается до записи: у TestCard тоже есть прошивка .bin. */
static const char *check_head(const uint8_t *head, char *version, size_t version_len)
{
    esp_image_header_t img;
    esp_app_desc_t desc;
    memcpy(&img, head, sizeof(img));
    memcpy(&desc, head + DESC_OFFSET, sizeof(desc));
    if (img.magic != ESP_IMAGE_HEADER_MAGIC || desc.magic_word != ESP_APP_DESC_MAGIC_WORD) {
        return "это не прошивка ESP-IDF, нужен build/p4-camera.bin";
    }
    if (img.chip_id != CONFIG_IDF_FIRMWARE_CHIP_ID) {
        return "прошивка для другого чипа";
    }
    if (strncmp(desc.project_name, esp_app_get_description()->project_name, sizeof(desc.project_name)) != 0) {
        return "прошивка от другого проекта";
    }
    strlcpy(version, desc.version, version_len);
    return NULL;
}

esp_err_t ota_receive(httpd_req_t *req, char *version, size_t version_len, const char **msg)
{
    const esp_partition_t *part = esp_ota_get_next_update_partition(NULL);
    size_t total = req->content_len;
    if (!part || total < HEAD_BYTES || total > part->size) {
        *msg = "размер файла не подходит";
        return ESP_ERR_INVALID_ARG;
    }
    uint8_t *buf = malloc(CHUNK);
    if (!buf) {
        *msg = "не хватило памяти";
        return ESP_ERR_NO_MEM;
    }

    esp_ota_handle_t h = 0;
    int64_t t0 = esp_timer_get_time();
    esp_err_t err = ESP_OK;
    for (size_t done = 0; done < total && err == ESP_OK;) {
        size_t n = total - done < CHUNK ? total - done : CHUNK;
        err = recv_exact(req, buf, n);
        if (err != ESP_OK) {
            *msg = "файл не дошёл целиком";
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
                *msg = err == ESP_ERR_OTA_ROLLBACK_INVALID_STATE ? "текущая прошивка ещё на испытании, повторите через минуту"
                                                                : "не открылся слот для записи";
                break;
            }
        }
        err = esp_ota_write(h, buf, n);
        if (err != ESP_OK) {
            *msg = "ошибка записи во flash";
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
    err = esp_ota_end(h);  /* сверяет контрольную сумму и SHA-256 образа */
    if (err != ESP_OK) {
        *msg = "файл повреждён";
        return err;
    }
    err = esp_ota_set_boot_partition(part);
    if (err != ESP_OK) {
        *msg = "не удалось выбрать новый слот";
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
        done = true;  /* сюда попадаем, только если откатываться некуда */
    }
}
