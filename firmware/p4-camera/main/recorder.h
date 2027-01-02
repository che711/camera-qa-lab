#pragma once

#include <stdbool.h>
#include <stdint.h>

#include "esp_err.h"

typedef struct {
    bool recording;
    bool event;           /* an event of the guard, not a recording started by hand */
    char file[64];        /* name of the last (or current) file, "": nothing recorded yet; of an event with its folder */
    uint32_t frames;
    uint64_t bytes;
    float seconds;
    float fps;            /* average frames per second in the file */
    char error[48];       /* why the recording stopped by itself, "": stopped with the button */
    uint32_t recoveries;  /* how many times the card was reconnected during the recording */
} recorder_state_t;

/* Recording video to the microSD card: the same JPEG frames that go to the browser, into an AVI file (MJPEG)
 * /sdcard/REC00001.AVI, REC00002.AVI... As many frames per second as the card can take: extra frames are
 * skipped, and the frame rate in the file is the real one, so the video plays at the right speed.
 * The file is closed at 2 GB: not every player reads AVI 1.0 beyond that. */
void recorder_init(void); /* once, before everything else here */
esp_err_t recorder_start(void);
esp_err_t recorder_stop(void);

/* An event of the guard, to the given file on the card. Not more than RECORDER_EVENT_FPS: it must fit on the card for
 * hours. The file ends by itself, without an error, after RECORDER_EVENT_S and when the size of the frame changes. */
#define RECORDER_EVENT_FPS 10
#define RECORDER_EVENT_S   300
#define RECORDER_MIN_FREE  (64ULL * 1024 * 1024) /* with less free space a recording does not start */
esp_err_t recorder_start_event(const char *file);
bool recorder_active(void);
void recorder_get_state(recorder_state_t *st);
