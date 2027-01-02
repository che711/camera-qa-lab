/*
 * ML models on the chip, with the ESP-DL library: a model from flash, a picture in, boxes out.
 *
 * The numbers and the order of the steps are those of Espressif's own example, coco_detect.cpp in esp-dl, except for
 * SCORE_LIMIT, see library_limit.
 * stand/detection/detector.py does the same on the computer: change them only together.
 *
 * models/selftest.espdl is an example of Espressif (MIT): three small layers, with an input and the right output
 * inside. Source: esp-dl, examples/tutorial/how_to_load_test_profile_model.
 */
#include "model.h"

#include <algorithm>
#include <atomic>
#include <cmath>
#include <cstring>
#include <memory>
#include <string>

#include "dl_detect_yolo11_postprocessor.hpp"
#include "dl_image_preprocessor.hpp"
#include "dl_model_base.hpp"
#include "esp_heap_caps.h"
#include "esp_log.h"
#include "esp_timer.h"
#include "freertos/FreeRTOS.h"
#include "freertos/semphr.h"
#include "freertos/task.h"
#include "psa/crypto.h"

/* Video and the network have a higher priority: the model takes only the time that they leave. */
#define TASK_PRIORITY 3
#define TASK_CORE     1 /* the network is on core 0 */
#define TASK_STACK    12288

#define SCORE_LIMIT   0.25f /* a box must be more certain than this */
#define OVERLAP_LIMIT 0.7f
#define MARGIN        114 /* grey, fills what the picture does not cover */
#define BOX_NUMBERS   64  /* 4 sides, 16 numbers each */
#define CLASSES       80

#define TEST_WIDTH  400
#define TEST_HEIGHT 300

extern const uint8_t selftest_espdl[] asm("_binary_selftest_espdl_start");

static const char *TAG = "model";
static const char *OUTPUTS[] = {"box0", "score0", "box1", "score1", "box2", "score2"};
static const char *NAMES[CLASSES] = {
    "person", "bicycle", "car", "motorcycle", "airplane", "bus", "train", "truck", "boat", "traffic light",
    "fire hydrant", "stop sign", "parking meter", "bench", "bird", "cat", "dog", "horse", "sheep", "cow", "elephant",
    "bear", "zebra", "giraffe", "backpack", "umbrella", "handbag", "tie", "suitcase", "frisbee", "skis", "snowboard",
    "sports ball", "kite", "baseball bat", "baseball glove", "skateboard", "surfboard", "tennis racket", "bottle",
    "wine glass", "cup", "fork", "knife", "spoon", "bowl", "banana", "apple", "sandwich", "orange", "broccoli",
    "carrot", "hot dog", "pizza", "donut", "cake", "chair", "couch", "potted plant", "bed", "dining table", "toilet",
    "tv", "laptop", "mouse", "remote", "keyboard", "cell phone", "microwave", "oven", "toaster", "sink",
    "refrigerator", "book", "clock", "vase", "scissors", "teddy bear", "hair drier", "toothbrush"};

namespace {

/* The order matters: they are destroyed from the last one to the first. */
struct Loaded {
    std::unique_ptr<fbs::FbsLoader> loader;
    std::unique_ptr<fbs::FbsModel> file;
    std::unique_ptr<dl::Model> model;
    std::unique_ptr<dl::image::ImagePreprocessor> pre; /* empty if the model is not a detector */
    std::unique_ptr<dl::detect::yolo11PostProcessor> post;
};

struct Job {
    void (*run)(void *arg);
    void *arg;
};

} // namespace

static bool s_ok;
static std::unique_ptr<Loaded> s_loaded;
static SemaphoreHandle_t s_busy; /* protects s_loaded and s_job; created by model_self_test */
static Job s_job;
static SemaphoreHandle_t s_job_ready, s_job_done;
static model_state_t s_state;
static portMUX_TYPE s_state_lock = portMUX_INITIALIZER_UNLOCKED;

static float ms_since(int64_t t0)
{
    return (esp_timer_get_time() - t0) / 1e3f;
}

bool model_self_test(void)
{
    s_busy = xSemaphoreCreateMutex();
    s_job_ready = xSemaphoreCreateBinary();
    s_job_done = xSemaphoreCreateBinary();
    int64_t t0 = esp_timer_get_time();
    dl::Model model((const char *)selftest_espdl, fbs::MODEL_LOCATION_IN_FLASH_RODATA);
    s_ok = model.test() == ESP_OK;
    if (s_ok) {
        ESP_LOGI(TAG, "CHECK ESP-DL: OK, %.1f ms", ms_since(t0));
    } else {
        ESP_LOGE(TAG, "CHECK ESP-DL: FAIL, the answer of the test model is wrong");
    }
    return s_ok;
}

static std::atomic_bool s_taken;

bool model_take(void)
{
    return !s_taken.exchange(true);
}

void model_give(void)
{
    s_taken = false;
}

bool model_self_test_ok(void)
{
    return s_ok;
}

void model_get_state(model_state_t *out)
{
    taskENTER_CRITICAL(&s_state_lock);
    *out = s_state;
    taskEXIT_CRITICAL(&s_state_lock);
}

/* ---------- a task of its own ---------- */

static void job_task(void *arg)
{
    for (;;) {
        xSemaphoreTake(s_job_ready, portMAX_DELAY);
        s_job.run(s_job.arg);
        ESP_LOGD(TAG, "stack left: %u", (unsigned)uxTaskGetStackHighWaterMark(NULL));
        xSemaphoreGive(s_job_done);
    }
}

/* The task stays for good, and so does its stack. ESP-DL reads the stack by 128 bits at once. Not every internal memory
 * can do that: from the LP RAM such a read gives zeros, and the camera crashes. An ordinary task gets its stack there
 * when the rest of the internal memory runs out, with three viewers for example. MALLOC_CAP_SIMD: only where it works. */
static bool start_task(void)
{
    static TaskHandle_t task;
    return task || xTaskCreatePinnedToCoreWithCaps(job_task, "model", TASK_STACK, NULL, TASK_PRIORITY, &task, TASK_CORE,
                                                   MALLOC_CAP_INTERNAL | MALLOC_CAP_SIMD) == pdPASS;
}

/* Runs fn in a task with the right core, priority and stack, and waits for it. s_busy is taken. */
static bool run_in_task(void (*fn)(void *), void *arg)
{
    if (!start_task()) {
        return false;
    }
    s_job = {fn, arg};
    xSemaphoreGive(s_job_ready);
    xSemaphoreTake(s_job_done, portMAX_DELAY);
    return true;
}

/* ---------- a picture in, boxes out ---------- */

/* Takes the tensor into the answer: its description and, if raw numbers were asked for, a copy of them. */
static void keep(model_answer_t *out, int n, const char *name, dl::TensorBase *t)
{
    model_tensor_t &to = out->tensors[n];
    to.name = name;
    for (int i = 0; i < 4; i++) {
        to.shape[i] = t->shape[i];
    }
    to.exponent = t->exponent;
    to.bytes = t->get_bytes();
    if (out->raw) {
        memcpy(out->raw + out->raw_bytes, t->data, to.bytes);
    }
    out->raw_bytes += to.bytes;
}

static size_t raw_size(Loaded &l)
{
    size_t sum = l.pre->get_model_input()->get_bytes();
    for (const char *name : OUTPUTS) {
        sum += l.model->get_output(name)->get_bytes();
    }
    return sum;
}

static void detect(Loaded &l, const model_picture_t &p, int cores, model_answer_t *out)
{
    dl::image::img_t picture = {};
    picture.data = const_cast<uint8_t *>(p.data);
    picture.width = p.width;
    picture.height = p.height;
    /* 5 and 6 bits of a colour become 8, the new low bits are zeros. The computer does the same, camera.py. */
    picture.pix_type = p.rgb565 ? dl::image::DL_IMAGE_PIX_TYPE_RGB565LE : dl::image::DL_IMAGE_PIX_TYPE_RGB888;
    std::vector<int> part;
    if (p.w) {
        part = {p.x, p.y, p.x + p.w, p.y + p.h};
    }

    int64_t t0 = esp_timer_get_time();
    l.pre->preprocess(picture, part);
    out->pre_ms = ms_since(t0);

    out->raw_bytes = 0;
    keep(out, 0, "input", l.pre->get_model_input()); /* now: the model uses this memory for its own numbers later */

    t0 = esp_timer_get_time();
    l.model->run(cores == 2 ? dl::RUNTIME_MODE_AUTO : dl::RUNTIME_MODE_SINGLE_CORE);
    out->infer_ms = ms_since(t0);

    t0 = esp_timer_get_time();
    l.post->clear_result();
    l.post->postprocess();
    /* the library counts the boxes from the corner of the part */
    std::list<dl::detect::result_t> &found =
        p.w ? l.post->get_result(p.w, p.h) : l.post->get_result(p.width, p.height);
    out->post_ms = ms_since(t0);

    out->count = 0;
    for (const dl::detect::result_t &r : found) {
        if (out->count == MODEL_BOXES) {
            break;
        }
        if (r.score <= SCORE_LIMIT) { /* let through by library_limit */
            continue;
        }
        model_box_t &b = out->boxes[out->count++];
        b.name = NAMES[r.category];
        b.score = r.score;
        for (int i = 0; i < 4; i++) {
            b.box[i] = r.box[i] + (p.w ? (i % 2 ? p.y : p.x) : 0);
        }
    }
    for (int i = 0; i < 6; i++) {
        keep(out, i + 1, OUTPUTS[i], l.model->get_output(OUTPUTS[i]));
    }
}

esp_err_t model_detect(const model_picture_t *picture, int cores, bool raw, model_answer_t *out, const char **msg)
{
    struct Args {
        const model_picture_t *picture;
        int cores;
        bool raw;
        model_answer_t *out;
        esp_err_t err;
        const char *msg;
    } args = {picture, cores, raw, out, ESP_OK, NULL};
    *out = {};

    xSemaphoreTake(s_busy, portMAX_DELAY);
    bool started = run_in_task(
        [](void *p) {
            Args *a = static_cast<Args *>(p);
            if (!s_loaded || !s_loaded->pre) {
                a->err = ESP_ERR_INVALID_STATE;
                a->msg = s_loaded ? "the active model does not find objects" : "no model is running, see /api/model";
                return;
            }
            if (a->raw && !(a->out->raw = (int8_t *)heap_caps_malloc(raw_size(*s_loaded), MALLOC_CAP_SPIRAM))) {
                a->err = ESP_ERR_NO_MEM;
                a->msg = "out of memory";
                return;
            }
            detect(*s_loaded, *a->picture, a->cores, a->out);
        },
        &args);
    xSemaphoreGive(s_busy);
    if (!started) {
        args.err = ESP_ERR_NO_MEM;
        args.msg = "out of memory";
    }
    *msg = args.msg;
    return args.err;
}

/* ---------- loading and checking ---------- */

static bool is_like(dl::TensorBase *t, int height, int width, int depth)
{
    return t && t->dtype == dl::DATA_TYPE_INT8 && t->shape == std::vector<int>({1, height, width, depth});
}

/* The inputs and outputs of YOLO11 as Espressif exports it. Other sizes of the picture are fine too. */
static bool is_detector(dl::Model &model)
{
    std::map<std::string, dl::TensorBase *> &in = model.get_inputs(), &out = model.get_outputs();
    if (in.size() != 1 || !in.begin()->second || in.begin()->second->shape.size() != 4 || out.size() != 6) {
        return false;
    }
    int height = in.begin()->second->shape[1], width = in.begin()->second->shape[2];
    if (!is_like(in.begin()->second, height, width, 3)) {
        return false;
    }
    for (int i = 0; i < 6; i++) {
        auto found = out.find(OUTPUTS[i]);
        int stride = 8 << (i / 2);
        if (found == out.end() ||
            !is_like(found->second, height / stride, width / stride, i % 2 ? CLASSES : BOX_NUMBERS)) {
            return false;
        }
    }
    return true;
}

/* The limit to give to the library instead of SCORE_LIMIT. The library compares not the scores but the raw numbers that
 * they are made of, and these go in steps, 0.25 or 0.5 in YOLO11n. It rounds the limit to a step and takes only what is
 * higher: with 0.25 an object with a score of 0.27 is lost, and that is 3 % of all people and cars. Half a step lower
 * nothing is lost, and detect() drops what is not over SCORE_LIMIT. Such boxes do not disturb the others: they are the
 * last in the queue, both when repeats are removed and when only MODEL_BOXES are left. */
static float library_limit(dl::Model &model)
{
    float step = 0;
    for (int i = 1; i < 6; i += 2) {
        step = std::max(step, ldexpf(1, model.get_output(OUTPUTS[i])->exponent));
    }
    float raw = -logf(1 / SCORE_LIMIT - 1) - step / 2;
    return 1 / (1 + expf(-raw));
}

/* The test picture is made by a formula, so it is the same in every firmware: colored squares with noise on them.
 * It is not of the size of the input, to check the fitting too. A change here makes all the saved references wrong. */
static void draw_test_picture(uint8_t *rgb)
{
    uint32_t noise = 1;
    for (int y = 0; y < TEST_HEIGHT; y++) {
        for (int x = 0; x < TEST_WIDTH; x++) {
            uint32_t square = (y / 40 * 10 + x / 40 + 1) * 2654435761u;
            for (int c = 0; c < 3; c++) {
                noise ^= noise << 13;
                noise ^= noise >> 17;
                noise ^= noise << 5;
                *rgb++ = ((square >> (8 * c + 8)) & 0xff) * 3 / 4 + (noise & 0x3f);
            }
        }
    }
}

/* SHA-256 of all the numbers that the model gives for the test picture. The numbers are whole, so the chip must
 * repeat them exactly, bit for bit. */
static esp_err_t test_answer(Loaded &l, char *hex)
{
    std::unique_ptr<uint8_t, decltype(&free)> rgb(
        (uint8_t *)heap_caps_malloc(TEST_WIDTH * TEST_HEIGHT * 3, MALLOC_CAP_SPIRAM), free);
    std::unique_ptr<int8_t, decltype(&free)> raw((int8_t *)heap_caps_malloc(raw_size(l), MALLOC_CAP_SPIRAM), free);
    if (!rgb || !raw) {
        return ESP_ERR_NO_MEM;
    }
    draw_test_picture(rgb.get());
    model_answer_t answer = {};
    answer.raw = raw.get();
    model_picture_t picture = {};
    picture.data = rgb.get();
    picture.width = TEST_WIDTH;
    picture.height = TEST_HEIGHT;
    detect(l, picture, 1, &answer);

    uint8_t sum[32];
    size_t len = 0;
    if (psa_crypto_init() != PSA_SUCCESS ||
        psa_hash_compute(PSA_ALG_SHA_256, (const uint8_t *)answer.raw, answer.raw_bytes, sum, sizeof(sum), &len) !=
            PSA_SUCCESS) {
        return ESP_FAIL;
    }
    for (int i = 0; i < 32; i++) {
        snprintf(hex + 2 * i, 3, "%02x", sum[i]);
    }
    return ESP_OK;
}

/* Returns the reason why the model cannot be used, or NULL. */
static const char *load(Loaded &l, const char *partition, const char *reference, model_state_t *state)
{
    l.loader.reset(new fbs::FbsLoader(partition, fbs::MODEL_LOCATION_IN_FLASH_PARTITION));
    l.file.reset(l.loader->load());
    if (!l.file) {
        return "ESP-DL cannot read this file";
    }
    l.model.reset(new dl::Model(l.file.get()));
    if (!l.model->is_built()) {
        return "ESP-DL cannot run this model: an unknown operation or not enough memory";
    }
    l.file->load_map();
    if (!l.file->get_test_outputs_name().empty()) {
        if (l.model->test() != ESP_OK) {
            return "the model gives a wrong answer to the test inside its file";
        }
        state->checked = true;
    }
    state->detector = is_detector(*l.model);
    if (!state->detector) {
        return state->checked ? NULL : "not a YOLO11 detector, and there is no test inside the file";
    }
    l.model->minimize(); /* the names of the layers are not needed any more */
    l.pre.reset(new dl::image::ImagePreprocessor(l.model.get(), {0, 0, 0}, {255, 255, 255}));
    l.pre->enable_letterbox({MARGIN, MARGIN, MARGIN});
    l.post.reset(new dl::detect::yolo11PostProcessor(l.model.get(), l.pre.get(), library_limit(*l.model),
                                                     OVERLAP_LIMIT, MODEL_BOXES,
                                                     {{8, 8, 4, 4}, {16, 16, 8, 8}, {32, 32, 16, 16}}));
    if (test_answer(l, state->answer) != ESP_OK) {
        return "not enough memory for the test picture";
    }
    if (reference[0]) {
        if (strcmp(reference, state->answer) != 0) {
            ESP_LOGE(TAG, "the answer is %s, expected %s", state->answer, reference);
            return "the answer to the test picture differs from the reference";
        }
        state->checked = true;
    }
    return NULL;
}

esp_err_t model_load(const char *partition, const char *reference, const char **msg)
{
    struct Args {
        const char *partition, *reference, *msg;
    } args = {partition, reference, NULL};

    xSemaphoreTake(s_busy, portMAX_DELAY);
    bool started = run_in_task(
        [](void *p) {
            Args *a = static_cast<Args *>(p);
            int64_t t0 = esp_timer_get_time();
            model_state_t state = {};
            /* ESP-DL makes thousands of small objects here, 190 KB for a moment. In the internal memory they would
             * leave nothing for the network when somebody is watching the video. */
            heap_caps_malloc_extmem_enable(0);
            auto next = std::make_unique<Loaded>();
            a->msg = load(*next, a->partition, a->reference, &state);
            heap_caps_malloc_extmem_enable(CONFIG_SPIRAM_MALLOC_ALWAYSINTERNAL);
            if (a->msg) {
                return;
            }
            s_loaded = std::move(next);
            state.running = true;
            state.load_ms = ms_since(t0);
            taskENTER_CRITICAL(&s_state_lock);
            s_state = state;
            taskEXIT_CRITICAL(&s_state_lock);
        },
        &args);
    xSemaphoreGive(s_busy);
    *msg = started ? args.msg : "out of memory";
    if (*msg) {
        ESP_LOGE(TAG, "CHECK %s: FAIL, %s", partition, *msg);
        return ESP_ERR_INVALID_STATE;
    }
    model_state_t state;
    model_get_state(&state);
    ESP_LOGI(TAG, "CHECK %s: %s, loaded and checked in %.0f ms", partition,
             state.checked ? "OK, the answer matches the reference" : "runs, but there is no reference", state.load_ms);
    return ESP_OK;
}
