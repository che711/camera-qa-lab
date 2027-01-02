/* Runs motion.c and alarm.c of the camera on the computer. In: how many steps; for each one the width, the height, the
 * time in ms, how many boxes, who the siren is for, the button (0: nobody touches it, 1: on, 2: off); then the boxes,
 * 16 letters, the certainty and four sides each, and the pixels, RGB565. A width of 0: no frame, only the time goes.
 * Out, a line for every step: the state of motion.c, how many cells move, who moved in this frame, whether the alarm is
 * on and whether it has just ended, whether the siren sounds, and the mark of the event. */
#include "alarm.h"

#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static int number(void)
{
    int n = 0;
    return fread(&n, 4, 1, stdin) == 1 ? n : 0;
}

int main(void)
{
    motion_t *m = malloc(sizeof(*m)); /* not cleared: motion_start and alarm_start must be enough */
    alarm_t *a = malloc(sizeof(*a));
    motion_start(m);
    alarm_start(a);
    for (int left = number(); left > 0; left--) {
        const int width = number(), height = number();
        const int64_t now = number() * 1000LL;
        const int count = number(), loud = number(), button = number();
        char(*names)[16] = malloc(count * sizeof(*names) + 1);
        alarm_box_t *boxes = malloc(count * sizeof(*boxes) + 1);
        for (int i = 0; i < count; i++) {
            if (fread(names[i], 16, 1, stdin) != 1 || fread(&boxes[i].score, 4, 1, stdin) != 1 ||
                fread(boxes[i].box, 4, 4, stdin) != 4) {
                return 1;
            }
            boxes[i].name = names[i];
        }
        unsigned who = 0;
        if (width) {
            const size_t size = (size_t)width * height;
            uint16_t *frame = malloc(size * sizeof(*frame)); /* exactly as big as a frame: a step beyond it is an error */
            if (fread(frame, sizeof(*frame), size, stdin) != size) {
                return 1;
            }
            motion_frame(m, frame, width, height, now);
            free(frame);
            who = alarm_frame(a, m, boxes, count, now);
        }
        if (button) {
            alarm_siren_set(a, button == 1);
        }
        const bool over = alarm_over(a, now);
        char mark[ALARM_MARK];
        alarm_mark(alarm_who(a), mark);
        printf("%d %d %u %d %d %d %s\n", m->state, m->cells, who, a->on, over, alarm_siren(a, loud), mark[0] ? mark : "-");
        free(names);
        free(boxes);
    }
    free(m);
    free(a);
    return 0;
}
