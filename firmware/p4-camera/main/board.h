#pragma once

#include <stdbool.h>

#define BOARD_CORES 2

/* Starts the temperature sensor and the core load counter. The camera can do without them: if they do not
 * start, there is an error in the log and null instead of the numbers in /api/status. */
void board_start(void);

/* Core load over the last second, %. -1: no data. */
int board_cpu_load(int core);

/* Die temperature, °C. false: the sensor did not answer. */
bool board_temp(float *celsius);

/* Why the board started: power_on, restart, crash, watchdog, brownout, usb, unknown. */
const char *board_reset_reason(void);

/* Build date and time: "26.12.2026 11:40", by the computer clock. The version number is PROJECT_VER in CMakeLists.txt. */
const char *board_built(void);
