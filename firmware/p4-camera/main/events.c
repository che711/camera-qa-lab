#include "events.h"

#include <errno.h>
#include <inttypes.h>
#include <stdio.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

#include "esp_log.h"
#include "ff.h"
#include "sdcard.h"

#define FOLDER SDCARD_MOUNT "/" EVENTS_DIR

static const char *TAG = "events";

static void path_of(const char *name, char *path, size_t size)
{
    snprintf(path, size, FOLDER "/%s", name);
}

/* Five digits or more, a dash, the mark in small letters and ".avi". */
bool events_is_name(const char *name)
{
    size_t digits = strspn(name, "0123456789");
    size_t letters = name[digits] == '-' ? strspn(name + digits + 1, "abcdefghijklmnopqrstuvwxyz-") : 0;
    return digits >= 5 && digits <= 9 && letters && strlen(name) < EVENTS_NAME &&
           !strcmp(name + digits + 1 + letters, ".avi");
}

static uint32_t number_of(const char *name)
{
    unsigned long n = 0;
    sscanf(name, "%lu", &n);
    return n;
}

bool events_list(bool (*see)(const event_file_t *e, void *arg), void *arg)
{
    int drive;
    if (!sdcard_hold(&drive)) {
        return false;
    }
    /* FatFs itself: readdir does not say the size, and stat looks for every file from the start of the folder. */
    FF_DIR dir;
    FILINFO info;
    char path[16];
    snprintf(path, sizeof(path), "%d:/" EVENTS_DIR, drive);
    FRESULT r = f_opendir(&dir, path);
    if (r == FR_OK) {
        while ((r = f_readdir(&dir, &info)) == FR_OK && info.fname[0]) {
            if ((info.fattrib & AM_DIR) || !events_is_name(info.fname)) {
                continue;
            }
            event_file_t e = {.n = number_of(info.fname), .bytes = info.fsize};
            strlcpy(e.name, info.fname, sizeof(e.name));
            if (!see(&e, arg)) {
                break;
            }
        }
        f_closedir(&dir);
    }
    sdcard_release();
    return r == FR_OK || r == FR_NO_PATH; /* no folder: there were no events yet */
}

static bool see_last(const event_file_t *e, void *arg)
{
    uint32_t *last = arg;
    *last = e->n > *last ? e->n : *last;
    return true;
}

esp_err_t events_new_name(const char *mark, char *name)
{
    esp_err_t err = sdcard_mount();
    uint32_t last = 0;
    if (err != ESP_OK || (mkdir(FOLDER, 0775) != 0 && errno != EEXIST)) {
        /* after a failure the card does not answer until it is connected again */
        if (sdcard_remount() != ESP_OK || (mkdir(FOLDER, 0775) != 0 && errno != EEXIST)) {
            return ESP_ERR_NOT_FOUND;
        }
    }
    if (!events_list(see_last, &last)) {
        return ESP_ERR_NOT_FOUND; /* otherwise an old event could be overwritten */
    }
    snprintf(name, EVENTS_NAME, "%05" PRIu32 "-%s.avi", last + 1, mark);
    return ESP_OK;
}

esp_err_t events_set_mark(char *name, const char *mark)
{
    char next[EVENTS_NAME], from[80], to[80];
    snprintf(next, sizeof(next), "%05" PRIu32 "-%s.avi", number_of(name), mark);
    if (!strcmp(next, name)) {
        return ESP_OK;
    }
    path_of(name, from, sizeof(from));
    path_of(next, to, sizeof(to));
    if (rename(from, to) != 0) {
        ESP_LOGW(TAG, "%s did not become %s, errno %d", name, next, errno);
        return ESP_FAIL;
    }
    strcpy(name, next);
    return ESP_OK;
}

esp_err_t events_delete(const char *name)
{
    char path[80];
    path_of(name, path, sizeof(path));
    if (!events_is_name(name) || unlink(path) != 0) {
        return ESP_ERR_NOT_FOUND;
    }
    ESP_LOGI(TAG, "deleted %s", name);
    return ESP_OK;
}

typedef struct {
    const char *keep;
    event_file_t first; /* n = 0: there is none */
} oldest_t;

static bool see_oldest(const event_file_t *e, void *arg)
{
    oldest_t *o = arg;
    if ((!o->first.n || e->n < o->first.n) && (!o->keep || strcmp(o->keep, e->name))) {
        o->first = *e;
    }
    return true;
}

void events_make_room(const char *keep)
{
    for (;;) {
        sdcard_info_t info;
        sdcard_get_info(&info);
        if (!info.mounted || info.free_bytes >= EVENTS_MIN_FREE) {
            return;
        }
        oldest_t o = {.keep = keep};
        if (!events_list(see_oldest, &o) || !o.first.n || events_delete(o.first.name) != ESP_OK) {
            return;
        }
        ESP_LOGW(TAG, "the card is almost full: the oldest event is gone");
    }
}
