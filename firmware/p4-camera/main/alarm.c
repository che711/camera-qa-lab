#include "alarm.h"

#include <string.h>

#define SAME_THING 0.5f /* two boxes share so big a part: it is one thing with two names */
#define OWN_PART   0.1f /* so big a part of what the others do not cover must move */
#define SURE       2    /* frames with a kind, after that its name is trusted */
#define TRAIL_US   1200000 /* a bit longer than a cell moves after a change in motion.c */

static const char *const KIND_NAMES[ALARM_KINDS] = {"person", "vehicle", "animal"};

static const struct {
    const char *name;
    alarm_kind_t kind;
} CLASSES[] = {
    {"person", ALARM_PERSON}, {"car", ALARM_VEHICLE}, {"truck", ALARM_VEHICLE},
    {"bus", ALARM_VEHICLE},   {"cat", ALARM_ANIMAL},  {"dog", ALARM_ANIMAL},
};

void alarm_start(alarm_t *a)
{
    memset(a, 0, sizeof(*a));
}

const char *alarm_kind_name(alarm_kind_t kind)
{
    return KIND_NAMES[kind];
}

alarm_kind_t alarm_kind(const char *class_name)
{
    for (size_t i = 0; i < sizeof(CLASSES) / sizeof(CLASSES[0]); i++) {
        if (!strcmp(CLASSES[i].name, class_name)) {
            return CLASSES[i].kind;
        }
    }
    return ALARM_KINDS;
}

/* ---------- who moves in a frame ---------- */

typedef struct {
    alarm_kind_t kind;
    float score;
    const int *box;
} found_t;

static float area(const int *b)
{
    return b[2] > b[0] && b[3] > b[1] ? (float)(b[2] - b[0]) * (b[3] - b[1]) : 0;
}

static bool same_thing(const int *a, const int *b)
{
    const int both[4] = {
        a[0] > b[0] ? a[0] : b[0],
        a[1] > b[1] ? a[1] : b[1],
        a[2] < b[2] ? a[2] : b[2],
        a[3] < b[3] ? a[3] : b[3],
    };
    const float shared = area(both);
    return shared > SAME_THING * (area(a) + area(b) - shared);
}

/* Does anything move in the box that no other kind explains? What moves makes the cells next to its box move too, so its
 * place is a cell wider on every side. */
static bool moves_itself(const motion_t *m, const found_t *f, const alarm_place_t *places, int count)
{
    const int cell = MOTION_CELL * m->zoom;
    int outside = 0, moving = 0;
    bool alone = true;
    for (int i = 0; i < m->across * m->down; i++) {
        const int x = i % m->across * cell + cell / 2, y = i / m->across * cell + cell / 2;
        if (x < f->box[0] || x >= f->box[2] || y < f->box[1] || y >= f->box[3]) {
            continue;
        }
        bool own = true;
        for (int k = 0; own && k < count; k++) {
            const int *b = places[k].box;
            own = places[k].kind == f->kind || x < b[0] - cell || x >= b[2] + cell || y < b[1] - cell || y >= b[3] + cell;
        }
        alone &= own;
        outside += own;
        moving += own && m->moving[i];
    }
    return alone || (moving >= ALARM_INSIDE && moving > OWN_PART * outside);
}

/* Leaves the boxes with motion inside and one name for every thing. */
static int find(const motion_t *m, const alarm_box_t *boxes, int count, found_t *found)
{
    int n = 0;
    for (int i = 0; i < count && i < ALARM_BOXES; i++) {
        const int *b = boxes[i].box;
        const alarm_kind_t kind = alarm_kind(boxes[i].name);
        if (kind != ALARM_KINDS && boxes[i].score >= ALARM_SCORE &&
            motion_inside(m, b[0], b[1], b[2], b[3]) >= ALARM_INSIDE) {
            found[n++] = (found_t) {.kind = kind, .score = boxes[i].score, .box = b};
        }
    }
    int left = 0;
    for (int i = 0; i < n; i++) {
        bool other_name = false;
        for (int k = 0; k < n; k++) {
            const bool surer = found[k].score > found[i].score || (found[k].score == found[i].score && k < i);
            other_name |= found[k].kind != found[i].kind && surer && same_thing(found[k].box, found[i].box);
        }
        if (!other_name) {
            found[left++] = found[i];
        }
    }
    return left;
}

/* A person walks past a sleeping dog or a parked car, and the boxes cover each other: the motion in the box of the dog
 * is not its own. So the boxes whose motion the others explain are dropped one by one, the biggest first: if a person is
 * all inside the box of a car and only that place moves, it is the person. A cell moves for a second after it has
 * changed, so the places of a moment ago explain too. */
static unsigned who_moves(alarm_t *a, const motion_t *m, const alarm_box_t *boxes, int count, int64_t time_us, float *best)
{
    found_t found[ALARM_BOXES];
    alarm_place_t places[2 * ALARM_BOXES];
    int left = find(m, boxes, count, found);
    int old = 0;
    for (int i = 0; i < a->place_count; i++) {
        if (time_us - a->places[i].time_us <= TRAIL_US) {
            places[old++] = a->places[i];
        }
    }
    for (int drop = 0; drop >= 0;) {
        for (int i = 0; i < left; i++) {
            const int *b = found[i].box;
            places[old + i] = (alarm_place_t) {found[i].kind, {b[0], b[1], b[2], b[3]}, time_us};
        }
        drop = -1;
        for (int i = 0; i < left; i++) {
            if ((drop < 0 || area(found[i].box) > area(found[drop].box)) && !moves_itself(m, &found[i], places, old + left)) {
                drop = i;
            }
        }
        if (drop >= 0) {
            found[drop] = found[--left];
        }
    }

    unsigned who = 0;
    for (int i = 0; i < left; i++) {
        who |= 1u << found[i].kind;
        best[found[i].kind] = found[i].score > best[found[i].kind] ? found[i].score : best[found[i].kind];
    }
    const int all = old + left, forget = all > ALARM_BOXES ? all - ALARM_BOXES : 0;
    a->place_count = all - forget;
    memcpy(a->places, places + forget, a->place_count * sizeof(places[0]));
    return who;
}

/* ---------- the alarm ---------- */

unsigned alarm_frame(alarm_t *a, const motion_t *m, const alarm_box_t *boxes, int count, int64_t time_us)
{
    float best[ALARM_KINDS] = {0};
    const unsigned who = who_moves(a, m, boxes, count, time_us, best);
    if (!who) {
        return 0;
    }
    if (!a->on) {
        a->on = true;
        a->start_us = time_us;
        memset(a->frames, 0, sizeof(a->frames));
        memset(a->best, 0, sizeof(a->best));
    }
    a->seen_us = time_us;
    for (int kind = 0; kind < ALARM_KINDS; kind++) {
        a->frames[kind] += who >> kind & 1;
        a->best[kind] = best[kind] > a->best[kind] ? best[kind] : a->best[kind];
    }
    return who;
}

bool alarm_over(alarm_t *a, int64_t time_us)
{
    return a->on && time_us - a->seen_us >= ALARM_QUIET_US && alarm_cancel(a);
}

bool alarm_cancel(alarm_t *a)
{
    const bool was = a->on;
    a->on = false;
    a->siren_silenced = false;
    return was;
}

unsigned alarm_seen(const alarm_t *a)
{
    unsigned kinds = 0;
    for (int kind = 0; kind < ALARM_KINDS; kind++) {
        kinds |= (unsigned)(a->frames[kind] > 0) << kind;
    }
    return kinds;
}

unsigned alarm_who(const alarm_t *a)
{
    unsigned sure = 0;
    int first = -1;
    for (int kind = 0; kind < ALARM_KINDS; kind++) {
        sure |= (unsigned)(a->frames[kind] >= SURE) << kind;
        if (a->frames[kind] && (first < 0 || a->best[kind] > a->best[first])) {
            first = kind;
        }
    }
    return sure ? sure : first < 0 ? 0 : 1u << first;
}

void alarm_mark(unsigned kinds, char *text)
{
    text[0] = 0;
    for (int kind = 0; kind < ALARM_KINDS; kind++) {
        if (kinds >> kind & 1) {
            strcat(text, text[0] ? "-" : "");
            strcat(text, KIND_NAMES[kind]);
        }
    }
}

/* ---------- the siren ---------- */

bool alarm_siren(const alarm_t *a, unsigned loud)
{
    return a->siren_asked || (a->on && !a->siren_silenced && (alarm_seen(a) & loud));
}

void alarm_siren_set(alarm_t *a, bool on)
{
    a->siren_asked = on;
    a->siren_silenced = !on && a->on;
}
