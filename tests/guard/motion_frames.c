/* Runs firmware/p4-camera/main/motion.c on the computer. In: how many frames; for each one its width, height, time in
 * ms and the pixels, RGB565. Out, a line for every frame: the state, how many cells move, the biggest patch, the
 * brightness and how many cells move in the left half of the frame. */
#include "motion.h"

#include <stdio.h>
#include <stdlib.h>

static int number(void)
{
    int n = 0;
    return fread(&n, 4, 1, stdin) == 1 ? n : 0;
}

int main(void)
{
    motion_t *m = malloc(sizeof(*m)); /* not cleared: motion_start must be enough */
    motion_start(m);
    for (int left = number(); left > 0; left--) {
        const int width = number(), height = number(), ms = number();
        const size_t size = (size_t)width * height;
        uint16_t *frame = malloc(size * sizeof(*frame)); /* exactly as big as a frame: a step beyond it is an error */
        if (fread(frame, sizeof(*frame), size, stdin) != size) {
            return 1;
        }
        const bool moves = motion_frame(m, frame, width, height, ms * 1000LL);
        free(frame);
        if (moves != (m->cells > 0)) {
            return 2;
        }
        printf("%d %d %d %d %d %d %.1f %d\n", m->state, m->cells, m->left, m->top, m->right, m->bottom, m->light,
               motion_inside(m, 0, 0, width / 2, height));
    }
    free(m);
    return 0;
}
