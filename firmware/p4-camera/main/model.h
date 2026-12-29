#pragma once

#include <stdbool.h>

#ifdef __cplusplus
extern "C" {
#endif

/* Runs a tiny model that has the right answer inside and compares. Call it once at startup, it takes a moment.
 * false: ESP-DL counts wrong on this chip, no answer of a model can be trusted. The camera itself still works. */
bool model_self_test(void);

/* What the self-test has found. */
bool model_self_test_ok(void);

#ifdef __cplusplus
}
#endif
