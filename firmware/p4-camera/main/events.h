#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#include "esp_err.h"

/* Videos of the events of the guard: a folder of their own on the card, /sdcard/events/00012-person.avi. The camera has
 * no clock, so an event has a number instead of a date; after it goes the mark, who was there. */
#define EVENTS_DIR      "events"
#define EVENTS_NAME     48 /* bytes, a name with its mark */
#define EVENTS_MIN_FREE (500ULL * 1024 * 1024) /* with less free space the oldest events are deleted */

typedef struct {
    uint32_t n;
    uint64_t bytes;
    char name[EVENTS_NAME];
} event_file_t;

/* A name for a new event. Makes the folder if there is none. ESP_ERR_NOT_FOUND: no card. */
esp_err_t events_new_name(const char *mark, char *name);
/* Another mark for an event that has ended. name: the old name and then the new one. */
esp_err_t events_set_mark(char *name, const char *mark);

/* The name of an event, and nothing else: no paths. */
bool events_is_name(const char *name);
/* Calls see for every event, in no order, until it returns false. Returns false if the folder cannot be read. */
bool events_list(bool (*see)(const event_file_t *e, void *arg), void *arg);
esp_err_t events_delete(const char *name);

/* Deletes the oldest events while there is less than EVENTS_MIN_FREE on the card. Other files are never touched.
 * keep: this one stays, it is being recorded; NULL: there is none. */
void events_make_room(const char *keep);
