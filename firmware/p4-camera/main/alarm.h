#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#include "motion.h"

/* The rule of the alarm: something moves inside the box of a person, a vehicle or an animal.
 *
 * Neither half is enough alone. The model sometimes takes a jacket on a hook for a person, and a curtain next to it
 * may sway: the motion must be in the same place of the same frame.
 *
 * Only arithmetic, like motion.c: no camera, no sound, no card, no ESP-IDF. So the same code is built and tested on a
 * computer. What to do about the alarm is decided in guard.c. */

#define ALARM_SCORE    0.5f     /* the model must be so certain */
#define ALARM_INSIDE   4        /* and so many cells must move in the box */
#define ALARM_QUIET_US 30000000 /* the alarm is over after so long without it */
#define ALARM_BOXES    10       /* boxes of one frame that are looked at, and places that are remembered */
#define ALARM_MARK     32       /* bytes, "person-vehicle-animal" fits */

typedef enum {
    ALARM_PERSON,
    ALARM_VEHICLE,
    ALARM_ANIMAL,
    ALARM_KINDS,
} alarm_kind_t;
#define ALARM_ALL ((1u << ALARM_KINDS) - 1) /* sets of kinds: bit k is the kind k */

typedef struct {
    const char *name; /* the class as the model calls it: "person", "car", "dog", ... */
    float score;
    int box[4];       /* left, top, right, bottom in pixels of the frame */
} alarm_box_t;

/* Where somebody moved. */
typedef struct {
    alarm_kind_t kind;
    int box[4];
    int64_t time_us;
} alarm_place_t;

typedef struct {
    bool on;
    int64_t start_us, seen_us; /* of this alarm, or of the last one: its start; the last time somebody moved */
    int frames[ALARM_KINDS];   /* in so many frames each kind moved */
    float best[ALARM_KINDS];   /* how certain the model was of it at most */
    bool siren_asked;          /* turned on by hand */
    bool siren_silenced;       /* turned off by hand, until this alarm is over */
    alarm_place_t places[ALARM_BOXES]; /* a moment ago, the newest ones */
    int place_count;
} alarm_t;

void alarm_start(alarm_t *a);

/* "person", "vehicle", "animal". */
const char *alarm_kind_name(alarm_kind_t kind);
/* The kind of a class of the model, ALARM_KINDS: no alarm for it. */
alarm_kind_t alarm_kind(const char *class_name);

/* A frame that both motion.c and the model have looked at: m is the answer of motion_frame for this very frame.
 * Returns who moved in it. An alarm starts if there is anybody. */
unsigned alarm_frame(alarm_t *a, const motion_t *m, const alarm_box_t *boxes, int count, int64_t time_us);

/* Call it all the time, also when there is nothing to see. Returns true once, when the alarm is over. */
bool alarm_over(alarm_t *a, int64_t time_us);
/* Ends the alarm at once: the guard is turned off. Returns false if there was none. */
bool alarm_cancel(alarm_t *a);

/* Everybody who has moved since the alarm started. */
unsigned alarm_seen(const alarm_t *a);
/* Who the event is about. One wrong name from the model must not get into it, so two frames are needed. If nobody has
 * two, it is the one of whom the model was most certain. */
unsigned alarm_who(const alarm_t *a);
/* "person-animal", empty for an empty set. The text takes up to ALARM_MARK bytes. */
void alarm_mark(unsigned kinds, char *text);

/* Must the siren sound now? loud: for whom it does. */
bool alarm_siren(const alarm_t *a, unsigned loud);
/* The button. Off during an alarm: silence until the next one. On: it sounds until it is turned off. */
void alarm_siren_set(alarm_t *a, bool on);
