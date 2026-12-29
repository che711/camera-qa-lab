#pragma once

#include <stdbool.h>
#include <stdint.h>

#include "esp_err.h"
#include "esp_http_server.h"

/* ML models in flash, apart from the firmware: two slots, the partitions model_0 and model_1, one .espdl file in each.
 * One slot is active. The other one keeps the previous model, to go back to it, or takes the next one. */
#define MODEL_SLOTS    2
#define MODEL_NAME_LEN 64

typedef struct {
    bool used;                  /* false: the slot is empty, the other fields mean nothing */
    bool ok;                    /* the file in flash matches its checksum */
    uint32_t bytes;
    char name[MODEL_NAME_LEN];
    char sha256[65];
} model_slot_t;

/* Finds the slots and checks the files in them. Call it once at startup, after nvs_flash_init. */
void model_slots_init(void);

/* How many bytes a model may have. 0: the partition table on the board is old and has no slots. */
uint32_t model_slot_size(void);

/* The active slot or -1. A slot with a damaged file is never active. */
int model_active(void);
void model_slot_get(int slot, model_slot_t *out);

/* Reads the request body and writes it to a slot, not to the active one. sha256 is the checksum of the whole file, 64
 * hex digits: an .espdl file has none inside. On error msg holds the reason, written for a person. If the upload
 * breaks off, the slot is empty. */
esp_err_t model_receive(httpd_req_t *req, int slot, const char *name, const char *sha256, const char **msg);

/* Makes the slot active, also after a restart. */
esp_err_t model_activate(int slot, const char **msg);
