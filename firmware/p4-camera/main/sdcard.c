/*
 * microSD, from the Waveshare ESP32-P4-WIFI6-DEV-KIT schematic:
 *   SDMMC slot 0 (IOMUX): CLK GPIO43, CMD GPIO44, D0 GPIO39, D1 GPIO40, D2 GPIO41, D3 GPIO42,
 *   51K pull-ups on the board.
 *   Card power: the internal LDO_VO4 of the P4 -> the AO3401 switch -> SD1_VDD. A low level on GPIO45 opens
 *   the switch (the board has a 10K pull-down to GND). GPIO45 is on the pin header too: do not use it.
 *   The CD pin of the slot is pulled up to the card power and does not go to the P4: card insertion is not seen.
 * Slot 1 of the same SDMMC controller is taken by the ESP32-C6 (Wi-Fi, esp_hosted): in IDF 6.1 both slots
 * work with one controller, a second sdmmc_host_init() returns the same one.
 */
#include "sdcard.h"

#include <inttypes.h>
#include <stdio.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

#include "ff.h" /* before diskio_sdmmc.h, which does not work without it */
#include "diskio_sdmmc.h"
#include "driver/gpio.h"
#include "driver/sdmmc_host.h"
#include "esp_heap_caps.h"
#include "esp_log.h"
#include "esp_timer.h"
#include "esp_vfs_fat.h"
#include "freertos/FreeRTOS.h"
#include "freertos/semphr.h"
#include "sd_pwr_ctrl_by_on_chip_ldo.h"
#include "sd_protocol_defs.h"
#include "sdmmc_cmd.h"

#define SD_PWR_GPIO  45 /* low: the card is powered */
#define SD_LDO_CHAN  4  /* ESP_LDO_VO4 */
#define BENCH_BUF    (32 * 1024)

static const char *TAG = "sdcard";

static sdmmc_card_t *s_card;
static sd_pwr_ctrl_handle_t s_pwr;
static SemaphoreHandle_t s_lock;

static void unmount(void)
{
    if (s_card) {
        esp_vfs_fat_sdcard_unmount(SDCARD_MOUNT, s_card);
        s_card = NULL;
    }
}

static esp_err_t mount_locked(void)
{
    if (s_card) {
        return ESP_OK;
    }
    if (!s_pwr) {
        gpio_config_t io = {.pin_bit_mask = 1ULL << SD_PWR_GPIO, .mode = GPIO_MODE_OUTPUT};
        gpio_config(&io);
        gpio_set_level(SD_PWR_GPIO, 0);
        sd_pwr_ctrl_ldo_config_t ldo = {.ldo_chan_id = SD_LDO_CHAN};
        esp_err_t err = sd_pwr_ctrl_new_on_chip_ldo(&ldo, &s_pwr);
        if (err != ESP_OK) {
            ESP_LOGE(TAG, "LDO_VO4: %s", esp_err_to_name(err));
            return err;
        }
    }

    sdmmc_host_t host = SDMMC_HOST_DEFAULT();
    host.slot = SDMMC_HOST_SLOT_0;
    host.max_freq_khz = SDMMC_FREQ_HIGHSPEED; /* 40 MHz */
    host.pwr_ctrl_handle = s_pwr;

    sdmmc_slot_config_t slot = SDMMC_SLOT_CONFIG_DEFAULT();
    slot.width = 4;
    slot.clk = GPIO_NUM_43;
    slot.cmd = GPIO_NUM_44;
    slot.d0 = GPIO_NUM_39;
    slot.d1 = GPIO_NUM_40;
    slot.d2 = GPIO_NUM_41;
    slot.d3 = GPIO_NUM_42;
    slot.flags |= SDMMC_SLOT_FLAG_INTERNAL_PULLUP;

    esp_vfs_fat_sdmmc_mount_config_t mc = {
        .format_if_mount_failed = false, /* never format somebody's card */
        .max_files = 4,
        .allocation_unit_size = 16 * 1024,
    };
    esp_err_t err = esp_vfs_fat_sdmmc_mount(SDCARD_MOUNT, &host, &slot, &mc, &s_card);
    if (err != ESP_OK) {
        s_card = NULL;
        if (err == ESP_FAIL) {
            ESP_LOGE(TAG, "CHECK SD: FAIL, there is a card, but not FAT32 (exFAT is not supported): format it as FAT32");
        } else {
            ESP_LOGW(TAG, "CHECK SD: no card or it does not answer (%s)", esp_err_to_name(err));
        }
        return err;
    }
    sdcard_info_t info;
    sdcard_get_info(&info);
    ESP_LOGI(TAG, "CHECK SD: OK, %s %s, %.1f GB, %.1f GB free, %d kHz, %d bit", info.type, info.name,
             info.size_bytes / 1e9, info.free_bytes / 1e9, info.freq_khz, info.bus_width);
    return ESP_OK;
}

esp_err_t sdcard_mount(void)
{
    if (!s_lock) {
        s_lock = xSemaphoreCreateMutex();
    }
    xSemaphoreTake(s_lock, portMAX_DELAY);
    esp_err_t err = mount_locked();
    xSemaphoreGive(s_lock);
    return err;
}

esp_err_t sdcard_remount(void)
{
    if (!s_lock) {
        s_lock = xSemaphoreCreateMutex();
    }
    xSemaphoreTake(s_lock, portMAX_DELAY);
    ESP_LOGW(TAG, "reconnecting the card");
    unmount();
    esp_err_t err = mount_locked();
    xSemaphoreGive(s_lock);
    return err;
}

bool sdcard_hold(int *drive)
{
    if (!s_lock) {
        return false;
    }
    xSemaphoreTake(s_lock, portMAX_DELAY);
    if (!s_card) {
        xSemaphoreGive(s_lock);
        return false;
    }
    *drive = ff_diskio_get_pdrv_card(s_card);
    return true;
}

void sdcard_release(void)
{
    xSemaphoreGive(s_lock);
}

void sdcard_get_info(sdcard_info_t *info)
{
    memset(info, 0, sizeof(*info));
    sdmmc_card_t *c = s_card;
    if (!c) {
        return;
    }
    info->mounted = true;
    strlcpy(info->name, c->cid.name, sizeof(info->name));
    strlcpy(info->type, (c->ocr & SD_OCR_SDHC_CAP) ? "SDHC/XC" : "SDSC", sizeof(info->type));
    info->size_bytes = (uint64_t)c->csd.capacity * c->csd.sector_size;
    info->freq_khz = c->real_freq_khz;
    info->bus_width = 1 << c->log_bus_width;
    uint64_t total = 0, free_b = 0;
    if (esp_vfs_fat_info(SDCARD_MOUNT, &total, &free_b) == ESP_OK) {
        info->free_bytes = free_b;
    }
}

esp_err_t sdcard_bench(uint32_t bytes, sdcard_bench_t *out)
{
    if (bytes < BENCH_BUF || bytes > 64 * 1024 * 1024) {
        return ESP_ERR_INVALID_ARG;
    }
    if (!s_lock) {
        s_lock = xSemaphoreCreateMutex();
    }
    xSemaphoreTake(s_lock, portMAX_DELAY);
    esp_err_t err = mount_locked();
    if (err != ESP_OK) {
        xSemaphoreGive(s_lock);
        return err;
    }
    bytes -= bytes % BENCH_BUF;
    uint32_t *buf = heap_caps_malloc(BENCH_BUF, MALLOC_CAP_DMA | MALLOC_CAP_INTERNAL);
    const char *path = SDCARD_MOUNT "/p4test.bin";
    FILE *f = buf ? fopen(path, "wb") : NULL;
    memset(out, 0, sizeof(*out));
    out->bytes = bytes;
    if (!f) {
        err = buf ? ESP_FAIL : ESP_ERR_NO_MEM;
        goto done;
    }
    const int words = BENCH_BUF / 4;

    int64_t t0 = esp_timer_get_time();
    for (uint32_t off = 0; off < bytes; off += BENCH_BUF) {
        for (int i = 0; i < words; i++) {
            buf[i] = (off / 4 + i) * 2654435761u; /* every block has its own content */
        }
        if (fwrite(buf, 1, BENCH_BUF, f) != BENCH_BUF) {
            err = ESP_FAIL;
            break;
        }
    }
    fflush(f);
    fsync(fileno(f));
    fclose(f);
    int64_t t1 = esp_timer_get_time();
    if (err != ESP_OK) {
        goto done;
    }

    f = fopen(path, "rb");
    if (!f) {
        err = ESP_FAIL;
        goto done;
    }
    out->verify_ok = true;
    for (uint32_t off = 0; off < bytes; off += BENCH_BUF) {
        if (fread(buf, 1, BENCH_BUF, f) != BENCH_BUF) {
            err = ESP_FAIL;
            break;
        }
        for (int i = 0; i < words; i++) {
            if (buf[i] != (off / 4 + i) * 2654435761u) {
                out->verify_ok = false;
            }
        }
    }
    fclose(f);
    int64_t t2 = esp_timer_get_time();
    out->write_mbs = bytes / (float)(t1 - t0); /* bytes/us = MB/s */
    out->read_mbs = bytes / (float)(t2 - t1);
    ESP_LOGI(TAG, "bench %" PRIu32 " B: write %.2f MB/s, read %.2f MB/s, verify %s", bytes, out->write_mbs,
             out->read_mbs, out->verify_ok ? "OK" : "FAIL");

done:
    unlink(path);
    free(buf);
    if (err != ESP_OK && err != ESP_ERR_NO_MEM) {
        ESP_LOGW(TAG, "the card does not answer, unmounted");
        unmount(); /* the card was taken out: it gets mounted again next time */
    }
    xSemaphoreGive(s_lock);
    return err;
}
