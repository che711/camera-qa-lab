#pragma once

#include <stdbool.h>

/* The siren: sounds until it is turned off. When it must sound is decided in alarm.c. */
#define SIREN_VOLUME 80 /* until another one is set, 0 to 100 */

/* Turns it on or off, or changes its volume. Does not wait. Volume 0: it is on, and the speaker is not touched at all.
 * Call it from one task only. */
void siren_set(bool on, int volume);

/* The reason why it cannot be heard, NULL: there is none. */
const char *siren_problem(void);
