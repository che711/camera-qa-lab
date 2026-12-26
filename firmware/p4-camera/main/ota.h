#pragma once

#include <stdbool.h>
#include <stddef.h>

#include "esp_err.h"
#include "esp_http_server.h"

/* Обновление прошивки по сети. Файл p4-camera.bin пишется в свободный слот (ota_0 или ota_1), рабочая
 * прошивка при этом не трогается. Новая прошивка сначала на испытании: если за OTA_TRIAL_S она не вышла
 * в сеть или перезагрузилась раньше, загрузчик возвращает прежнюю. */
#define OTA_TRIAL_S 180

/* В secrets.h задан непустой OTA_PASSWORD. Без него обновление по сети выключено. */
bool ota_enabled(void);
bool ota_password_ok(const char *password);

/* Читает тело запроса и пишет его в свободный слот. При успехе новая прошивка запустится после
 * перезагрузки, в version — её версия. При ошибке в msg — причина для человека. */
esp_err_t ota_receive(httpd_req_t *req, char *version, size_t version_len, const char **msg);

/* Вызывать время от времени: подтверждает новую прошивку, когда есть сеть, или откатывает её. */
void ota_check_trial(bool online);

/* Слот, из которого работает прошивка, и подтверждена ли она. */
const char *ota_slot(void);
bool ota_on_trial(void);
