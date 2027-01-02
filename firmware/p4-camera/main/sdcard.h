#pragma once

#include <stdbool.h>
#include <stdint.h>

#include "esp_err.h"

#define SDCARD_MOUNT "/sdcard"

typedef struct {
    bool mounted;
    char name[8];       /* name from the card's CID */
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

/* The microSD slot: SDMMC slot 0, 4 bits. The board has no card detection: if there was no card at startup,
 * sdcard_bench tries to mount it once more. */
esp_err_t sdcard_mount(void);
void sdcard_get_info(sdcard_info_t *info);

/* Unmount and mount again: after a failure the card stops answering until it is initialized again.
 * Files that were open on the card are no longer valid after this. */
esp_err_t sdcard_remount(void);

/* Nobody can unmount the card between these two: for walking through a folder. false: there is no card, and there is
 * nothing to release. drive: its number for the functions of FatFs itself. Mounting in between waits forever. */
bool sdcard_hold(int *drive);
void sdcard_release(void);

/* Write a file of bytes, read it back and compare, delete it. Speed in MB/s. */
esp_err_t sdcard_bench(uint32_t bytes, sdcard_bench_t *out);
