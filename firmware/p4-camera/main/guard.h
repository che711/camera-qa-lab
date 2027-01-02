#pragma once

#include <stdbool.h>
#include <stdint.h>

#include "alarm.h"
#include "esp_err.h"
#include "events.h"

/* The camera on guard. It looks for motion in the whole frame (motion.c), asks the model who moves, and decides about the
 * alarm (alarm.c). On an alarm the siren sounds and a video goes to the card (events.c).
 *
 * It is on after every start of the camera: a power cut must not open the door. Turned off by hand it stays off only
 * until the next restart, this is not saved. */

typedef struct {
    unsigned loud; /* for whom the siren sounds, a set of alarm_kind_t */
    int volume;    /* of the siren, 0 to 100 */
} guard_settings_t;

typedef enum { GUARD_MOTION, GUARD_ALARM } guard_what_t;

/* A line of the journal. It is in memory only, a restart makes it empty. */
typedef struct {
    uint32_t n;         /* 1, 2, 3... since the start of the camera */
    guard_what_t what;
    bool going;         /* not over yet */
    int64_t start_us, end_us; /* since the start of the camera; the end: the last moment so far */
    int box[4];         /* motion: everything that moved, pixels of the frame */
    uint16_t width, height; /* motion: of the frame */
    unsigned who;       /* alarm: a set of alarm_kind_t */
    char file[EVENTS_NAME]; /* alarm: its video, the last one if there are many; "": none */
} guard_entry_t;

typedef struct {
    bool on;
    const char *state;  /* "off", "learning", "watching", "dark", "problem" */
    char problem[96];   /* what does not work, "": everything does */
    bool motion;        /* something moves right now */
    bool alarm;
    unsigned who;       /* of this alarm */
    int64_t alarm_us;   /* when it started */
    int64_t quiet_us;   /* when somebody moved for the last time */
    char file[EVENTS_NAME]; /* the event that is being recorded, "": none */
    bool siren;
    guard_settings_t settings;
    uint32_t frames, looks; /* since the guard was turned on: frames searched for motion; frames that the model has seen */
    uint32_t errors;
    float motion_ms;    /* motion.c for one frame, on average */
    float look_ms;      /* the model for one frame */
    float period_ms;    /* from one frame to the next one */
    uint32_t session;   /* another number after every restart: the journal is empty again */
    uint32_t last;      /* the newest line of the journal, 0: there are none */
} guard_state_t;

void guard_init(void); /* once, after the network */

/* ESP_OK also if it is already on. ESP_ERR_NO_MEM: not enough memory. */
esp_err_t guard_start(void);
/* Also ends the alarm. Waits until the video is closed and the model is free. */
void guard_stop(void);
bool guard_on(void);

void guard_get_state(guard_state_t *out);
void guard_get_settings(guard_settings_t *out);
/* Saved, they stay after a restart. */
esp_err_t guard_set_settings(const guard_settings_t *s);

/* The button of the siren, alarm.h. Works without the guard too. */
void guard_siren(bool on);

/* true: closes the video of the event and records no others until false comes. For a firmware update. */
void guard_hold_recording(bool hold);

/* The first line after number n. false: there is none. */
bool guard_next_entry(uint32_t n, guard_entry_t *out);
