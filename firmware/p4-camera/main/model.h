#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#include "esp_err.h"

#ifdef __cplusplus
extern "C" {
#endif

#define MODEL_BOXES   10 /* no more boxes for one picture, all 80 classes together */
#define MODEL_TENSORS 7  /* what the model gets and its six outputs */
#define MODEL_SIDE_MIN 32
#define MODEL_SIDE_MAX 1920
#define MODEL_PIXELS_MAX (1920 * 1080) /* a bigger picture does not fit into the memory next to the model */

typedef struct {
    const char *name; /* the class: "person", "car", ... */
    float score;
    int box[4];       /* left, top, right, bottom in pixels of the picture */
} model_box_t;

/* Raw numbers of the model, before boxes are made of them. The real value is number * 2^exponent. */
typedef struct {
    const char *name;
    int shape[4];
    int exponent;
    size_t bytes;
} model_tensor_t;

typedef struct {
    float pre_ms;   /* fit the picture into the input of the model */
    float infer_ms; /* the model itself */
    float post_ms;  /* make boxes of its numbers */
    int count;
    model_box_t boxes[MODEL_BOXES];
    model_tensor_t tensors[MODEL_TENSORS];
    int8_t *raw;    /* all the tensors one after another, free() it; NULL if it was not asked for */
    size_t raw_bytes;
} model_answer_t;

typedef struct {
    bool running;
    bool detector;   /* finds objects: model_detect works. false: some other model, it only passed its own test */
    bool checked;    /* its answer was compared with a reference. false: there is nothing to compare with */
    char answer[65]; /* SHA-256 of the answer to the test picture, a detector only */
    float load_ms;
} model_state_t;

/* Runs a tiny model that has the right answer inside and compares. Call it once at startup, it takes a moment.
 * false: ESP-DL counts wrong on this chip, no answer of a model can be trusted. The camera itself still works. */
bool model_self_test(void);

/* What the self-test has found. */
bool model_self_test_ok(void);

/* Loads a model from a flash partition, runs it once and only then puts it in place of the previous one. On an error
 * the previous model goes on working, msg holds the reason, written for a person.
 * reference: the right answer, as in model_state_t; empty if it is not known.
 * A file that ESP-DL cannot digest may crash the chip here: call it through model_slots.c, it is ready for that. */
esp_err_t model_load(const char *partition, const char *reference, const char **msg);

void model_get_state(model_state_t *out);

/* Finds objects in a picture, RGB888, sides from MODEL_SIDE_MIN to MODEL_SIDE_MAX,
 * not more than MODEL_PIXELS_MAX in all. cores: 1 or 2. */
esp_err_t model_detect(const uint8_t *rgb, int width, int height, int cores, bool raw, model_answer_t *out,
                       const char **msg);

#ifdef __cplusplus
}
#endif
