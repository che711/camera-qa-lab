#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#include "esp_err.h"
#include "esp_http_server.h"

/* Firmware update over the network. The file p4-camera.bin is written to the free slot (ota_0 or ota_1), the
 * running firmware is not touched. The new firmware is on trial at first: if it has not come online within
 * OTA_TRIAL_S or restarts earlier, the bootloader brings back the previous one. */
#define OTA_TRIAL_S 180

/* secrets.h has a non-empty OTA_PASSWORD. Without it the network update is off. */
bool ota_enabled(void);
bool ota_password_ok(const char *password);

/* Reads the request body and writes it to the free slot. On success the new firmware starts after a restart,
 * version holds its version. On error msg holds the reason, written for a person. */
esp_err_t ota_receive(httpd_req_t *req, char *version, size_t version_len, const char **msg);

/* Reads exactly len bytes of the request body or returns an error. Waits up to 30 s for a lost network. */
esp_err_t ota_recv_exact(httpd_req_t *req, uint8_t *buf, size_t len);

/* Call it from time to time: confirms the new firmware once there is a network, or rolls it back. */
void ota_check_trial(bool online);

/* The slot the firmware runs from, and whether it is confirmed. */
const char *ota_slot(void);
bool ota_on_trial(void);
