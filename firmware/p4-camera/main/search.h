#pragma once

#include <stdbool.h>
#include <stdint.h>

#include "esp_err.h"

/* The camera looks for people by itself, frame after frame, and keeps a journal of events: a person has appeared, a
 * person has gone. An event is a few dozen bytes, so it gets through a network that is too bad for the video.
 *
 * The rule was chosen on 725 frames on 31 December 2026: a frame comes every 0.6 s, so a second frame to be sure
 * would lose most of those who came for a second. */
#define SEARCH_CLASS      "person"
#define SEARCH_LIMIT      0.5f /* this certainty in one frame: a person has appeared */
#define SEARCH_GONE_AFTER 2    /* so many frames in a row without it: gone */

#define SEARCH_LISTENERS 3 /* they wait for events at the same time */

typedef struct {
    uint32_t n;        /* 1, 2, 3... since the start of the camera */
    bool appeared;     /* false: gone */
    float score;       /* of the most certain person in the frame that decided, 0: nobody in it */
    uint32_t frame_id;
    int64_t frame_us;  /* when this frame came from the sensor, as in cam_raw_t */
    int64_t event_us;  /* when the event was written down: later by the time of the model */
} search_event_t;

typedef struct {
    bool on;
    bool person;       /* there is a person now, by the rule above */
    uint32_t frames;   /* searched since the last start of the search */
    uint32_t errors;   /* frames that could not be taken or searched */
    float period_ms;   /* from one frame to the next one, on average */
    uint32_t session;  /* another number after every restart of the camera: the journal is empty again */
    uint32_t first;    /* the oldest event in the journal, the older ones are forgotten; 0: there are none yet */
    uint32_t last;
} search_state_t;

void search_init(void); /* once, after the network: before it the random numbers are not random */

/* The model must be free, and nobody else may use it until search_stop. */
esp_err_t search_start(void);
/* Waits until the last frame is done. false: the search was already off. */
bool search_stop(void);
bool search_on(void);
void search_get_state(search_state_t *out);

/* The first event after number n. false: there is none yet. */
bool search_next_event(uint32_t n, search_event_t *out);

/* After search_listen every new event wakes the calling task with a notification. If there are too many listeners, the
 * oldest one loses its place: most likely it is a connection that broke off, and the camera does not know it yet. */
void search_listen(void);
bool search_listening(void); /* false: the place was taken away */
void search_unlisten(void);
