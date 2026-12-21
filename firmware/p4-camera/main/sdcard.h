#pragma once

#include <stdbool.h>
#include <stdint.h>

#include "esp_err.h"

#define SDCARD_MOUNT "/sdcard"

typedef struct {
    bool mounted;
    char name[8];       /* имя из CID карты */
    char type[8];       /* SDSC, SDHC/SDXC */
    uint64_t size_bytes;
    uint64_t free_bytes;
    int freq_khz;
    int bus_width;
} sdcard_info_t;

typedef struct {
    uint32_t bytes;
    float write_mbs;
    float read_mbs;
    bool verify_ok;
} sdcard_bench_t;

/* Слот microSD: SDMMC slot 0, 4 бита. Детектора карты на плате нет: если карты не было при
 * старте, sdcard_bench пробует смонтировать её ещё раз. */
esp_err_t sdcard_mount(void);
void sdcard_get_info(sdcard_info_t *info);

/* Размонтировать и смонтировать заново: после сбоя карта перестаёт отвечать, пока её не
 * инициализировать снова. Открытые на карте файлы после этого недействительны. */
esp_err_t sdcard_remount(void);

/* Записать файл bytes, прочитать и сверить, удалить. Скорость в МБ/с. */
esp_err_t sdcard_bench(uint32_t bytes, sdcard_bench_t *out);
