#pragma once

#include <stdbool.h>
#include <stdint.h>

/* Finds motion: gets frames one after another and says where the picture has changed.
 *
 * Only arithmetic: no camera, no ESP-IDF, no tasks, no memory of its own. A frame, its size and its time come as
 * parameters. So tests/guard builds this file on the computer and checks the same code on recorded frames.
 *
 * Nothing here is tuned to one room. How much the picture trembles when nothing moves is measured in every place of the
 * frame, and a thing that was moved becomes a part of the room after a while. The limits were chosen on 60 rooms and
 * checked on 100 others: stand/guard/motion.py. */

#define MOTION_SIDE  200 /* the frame is made smaller, to this many pixels at most on a side */
#define MOTION_CELL  5   /* a cell is a square of so many small pixels: 20 pixels of an 800x800 frame */
#define MOTION_CELLS (MOTION_SIDE / MOTION_CELL)
#define MOTION_NEVER INT64_MIN

typedef enum {
    MOTION_LEARNING, /* the first seconds: measures the room, no answer yet */
    MOTION_WATCHING,
    MOTION_LIGHT,    /* the same, and the light of the whole room has just changed */
    MOTION_DARK,     /* too dark to see anything */
} motion_state_t;

typedef struct {
    float left;  /* what is left after the old picture was made like the new one, levels */
    float shift; /* how much brighter the new one is, levels */
    float share; /* left as a part of the whole pattern there when the light has changed, otherwise 1; -1: unknown */
} motion_change_t;

/* About 350 KB, for the external memory. The fields above the line are the answer, the others are for motion.c. */
typedef struct {
    motion_state_t state;
    int cells;                     /* how many cells move, 0: there is no motion */
    int left, top, right, bottom;  /* the biggest moving patch, pixels of the frame; right and bottom are not in it */
    float light;                   /* how bright the brightest tenth of the frame is, 0 to 255 */
    /* ---------------------------------------------------------------- */
    int width, height;             /* of the frames, 0: there were none */
    int zoom, w, h;                /* a small pixel is zoom x zoom pixels of the frame; the size of the small picture */
    int across, down;              /* cells in a row and in a column */
    int frames;                    /* since the start of the measuring */
    bool measured;
    int64_t start_us, now_us, before_us;
    int64_t smeared_us, knocked_us; /* the last frame that was not sharp, and the first one of that knock */
    uint16_t room[MOTION_SIDE * MOTION_SIDE];   /* the picture without motion, 1/32 of a level */
    uint16_t before[MOTION_SIDE * MOTION_SIDE]; /* the frame of a moment ago */
    uint16_t now[MOTION_SIDE * MOTION_SIDE];
    uint16_t pushed[MOTION_SIDE * MOTION_SIDE]; /* the room as it would be if the camera had moved a bit */
    float tremble[MOTION_CELLS * MOTION_CELLS]; /* usual difference from the room, squared */
    int64_t fresh_us[MOTION_CELLS * MOTION_CELLS]; /* when the cell last changed, MOTION_NEVER: it is like the room */
    motion_change_t change[MOTION_CELLS * MOTION_CELLS];
    uint8_t moving[MOTION_CELLS * MOTION_CELLS];
} motion_t;

/* Forgets everything, the room too. */
void motion_start(motion_t *m);

/* frame: RGB565 as it is in the memory of the camera, width * height. time_us: any clock that only goes forward.
 * The frames may come at any rate. Returns true if there is motion, the details are in m. */
bool motion_frame(motion_t *m, const uint16_t *frame, int width, int height, int64_t time_us);

/* How many moving cells are inside this box of the last frame, in its pixels: of a person whom the model has found. */
int motion_inside(const motion_t *m, int left, int top, int right, int bottom);
