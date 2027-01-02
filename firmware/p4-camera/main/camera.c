/*
 * Camera: OV5647 over MIPI CSI -> ISP -> RGB565 -> hardware JPEG.
 *
 * A single capture task owns /dev/video0: it takes the frames, encodes them to JPEG and puts them into
 * a ring of JPEG_SLOTS buffers. Viewers (the HTTP stream, a snapshot) take the latest frame by reference
 * count, so a frame is encoded once for all of them. Encoding runs only while somebody is watching.
 * The model takes a frame before the encoding, camera_raw_get: a copy is made for it. The guard looks at many frames a
 * second and borrows them, camera_raw_borrow.
 */
#include "camera.h"

#include <errno.h>
#include <fcntl.h>
#include <inttypes.h>
#include <math.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <unistd.h>

#include "driver/jpeg_encode.h"
#include "esp_check.h"
#include "esp_heap_caps.h"
#include "esp_log.h"
#include "esp_timer.h"
#include "esp_video_device.h"
#include "esp_video_init.h"
#include "esp_video_ioctl.h"
#include "esp_video_isp_ioctl.h"
#include "esp_video_isp_pipeline.h"
#include "freertos/event_groups.h"
#include "freertos/queue.h"
#include "freertos/semphr.h"
#include "freertos/task.h"
#include "linux/videodev2.h"
#include "ov5647_types.h"

#define CAM_I2C_FREQ      100000
#define CAP_BUFFERS       3
#define CACHE_LINE        128                 /* the biggest one of the chip, a frame must start at its edge */
#define JPEG_SLOTS        4
#define JPEG_SLOT_BYTES   (1920 * 1088)       /* with room to spare for 1080p */
#define DEMAND_TIMEOUT_US (2 * 1000 * 1000)   /* keep encoding for 2 s after the last request for a frame */
#define EV_NEW_FRAME      BIT0
/* The OV5647 driver in esp_cam_sensor gives a mirrored picture with HFLIP = 0 (text reads backwards).
 * The bit is inverted so that "Mirror" = off gives a normal picture. */
#define SENSOR_HFLIP_INVERTED 1

static const char *TAG = "camera";

typedef struct {
    uint8_t *data;
    size_t len;
    uint32_t seq;
    int64_t ts_us;
    uint16_t w, h;
    int refs;          /* -1: the encoder is writing it */
} slot_t;

typedef struct {
    cam_settings_t s;
    bool auto_exposure;
    esp_err_t result;
} apply_req_t;

typedef struct {
    cam_raw_t frame;
    int skip;          /* frames to let go before the copy */
    esp_err_t result;
} raw_req_t;

static int s_fd = -1;
static int s_isp_fd = -1;
/* Taken once for the biggest mode and never given back. A model that is loaded later could break the free memory into
 * pieces, and there would be no place for a Full HD frame. */
static uint8_t *s_cap_buf[CAP_BUFFERS];
static size_t s_cap_size;

static cam_mode_t s_modes[CAM_MAX_MODES];
static int s_mode_count;
static esp_cam_sensor_format_t s_sensor_fmts[CAM_MAX_MODES];
static esp_cam_sensor_format_t s_fixed_fmts[CAM_MAX_MODES];   /* the same for the measuring mode; regs = NULL if there is none */
#define FLIP_REGS 2
static ov5647_reginfo_t *s_flips[2][CAM_MAX_MODES];            /* flip and mirror in our tables: normal, measuring */

static cam_ctrl_info_t s_ctrls[CAM_CTRL_COUNT] = {
    [CAM_CTRL_BRIGHTNESS] = {.key = "brightness"},
    [CAM_CTRL_CONTRAST] = {.key = "contrast"},
    [CAM_CTRL_SATURATION] = {.key = "saturation"},
    [CAM_CTRL_HUE] = {.key = "hue"},
};
static const uint32_t s_ctrl_cid[CAM_CTRL_COUNT] = {
    V4L2_CID_BRIGHTNESS, V4L2_CID_CONTRAST, V4L2_CID_SATURATION, V4L2_CID_HUE,
};

static cam_settings_t s_cur;          /* settings in effect */
static bool s_auto_exposure;          /* camera_auto_exposure: fixed_color has no effect */
static bool s_fixed;                  /* the stream is in the measuring mode */
static SemaphoreHandle_t s_lock;      /* slots, s_cur, statistics */
static EventGroupHandle_t s_ev;
static QueueHandle_t s_apply_q;
static SemaphoreHandle_t s_apply_done;
static SemaphoreHandle_t s_apply_turn; /* one request at a time; NULL: there is nobody to answer it */
static raw_req_t *s_raw_req;          /* who waits for a raw frame; protected by s_lock */
static SemaphoreHandle_t s_raw_done;
static SemaphoreHandle_t s_raw_turn;  /* one raw frame at a time */

/* The loan of a frame, camera_raw_borrow. Only the capture task gives a buffer out and puts it back into the queue. */
typedef enum { LOAN_NONE, LOAN_ASKED, LOAN_OUT, LOAN_BACK } loan_t;
static loan_t s_loan;                 /* this and the next two are protected by s_lock */
static int s_loan_buf;
static cam_raw_t s_loan_frame;
static SemaphoreHandle_t s_loan_ready;

static slot_t s_slots[JPEG_SLOTS];
static int s_latest = -1;
static uint32_t s_seq;
static volatile int64_t s_demand_us;
static int s_skip_frames;           /* after a mode change: frames until the exposure settles */
#define SKIP_AFTER_MODE_CHANGE 15
/* The first frame after a request may have come before it. The second one may have begun before it: the lines are read
 * during the whole period, and each was exposed for up to a period before that. The third one is all new. */
#define SKIP_BEFORE_RAW 2

static jpeg_encoder_handle_t s_jpeg;
static cam_stats_t s_stats;

/* ---------- V4L2 ---------- */

static int set_user_ctrl(int fd, uint32_t id, int32_t value)
{
    struct v4l2_ext_control c = {.id = id, .value = value};
    struct v4l2_ext_controls cs = {.ctrl_class = V4L2_CTRL_CLASS_USER, .count = 1, .controls = &c};
    return ioctl(fd, VIDIOC_S_EXT_CTRLS, &cs);
}

/* ---------- OV5647 sensor window and color order ---------- */

#define OV5647_PID          0x5647
#define OV5647_REGS_END     0xffff
#define OV5647_WINDOW       0x3800   /* X/Y start, X/Y end, frame size: two bytes each */
#define OV5647_WINDOW_SHIFT 0x3810   /* X/Y offset of the frame in the window */
#define WINDOW_REGS         16
#define OV5647_ROW_SHIFT    0x3822   /* bit 0 moves the colors by a row. It is set in the table of 800x1280, and green turns magenta */

/* In the driver's tables the windows of these modes are wider than the frame, with all the slack on one side. With a
 * mirrored readout the frame is cut from the other end of the line, and the picture shifts sideways by 1/3 of the
 * frame. Here the slack is the same on all sides: 8 columns and 4 rows of the frame.
 * The windows start at even numbers to keep the color order. Center of the sensor: x 1311.5, y 977.5. */
typedef struct {
    uint16_t w, h;
    uint16_t x0, y0, x1, y1;
    uint16_t x_off, y_off;
} window_t;

static const window_t s_windows[] = {
    {.w = 800, .h = 800, .x0 = 496, .y0 = 172, .x1 = 2127, .y1 = 1787, .x_off = 8, .y_off = 4},
    {.w = 800, .h = 640, .x0 = 496, .y0 = 332, .x1 = 2127, .y1 = 1627, .x_off = 8, .y_off = 4},
    {.w = 800, .h = 1280, .x0 = 904, .y0 = 334, .x1 = 1719, .y1 = 1621, .x_off = 8, .y_off = 4},
};

static const window_t *own_window(uint16_t w, uint16_t h)
{
    for (size_t k = 0; k < sizeof(s_windows) / sizeof(s_windows[0]); k++) {
        if (s_windows[k].w == w && s_windows[k].h == h) {
            return &s_windows[k];
        }
    }
    return NULL;
}

/* Writes WINDOW_REGS registers. */
static void window_regs(ov5647_reginfo_t *regs, const window_t *n)
{
    const uint16_t values[WINDOW_REGS / 2] = {n->x0, n->y0, n->x1, n->y1, n->w, n->h, n->x_off, n->y_off};
    for (int i = 0; i < WINDOW_REGS / 2; i++) {
        const uint16_t reg = i < 6 ? OV5647_WINDOW + 2 * i : OV5647_WINDOW_SHIFT + 2 * (i - 6);
        *regs++ = (ov5647_reginfo_t) {.reg = reg, .val = values[i] >> 8};
        *regs++ = (ov5647_reginfo_t) {.reg = reg + 1, .val = values[i] & 0xff};
    }
    ESP_LOGI(TAG, "%ux%u: window %u..%u x %u..%u", n->w, n->h, n->x0, n->x1, n->y0, n->y1);
}

/* ---------- measuring mode: fixed exposure and colors ----------
 *
 * In the normal mode the sensor picks the exposure and the white balance itself, so the same object comes out
 * different in different pictures. In the measuring mode the sensor picks nothing: the exposure, the channel gains,
 * the color matrix and the brightness curve are fixed. The numbers were tuned on the TestCard screen at 100 %
 * brightness in the dark, they are wrong in room light. */

#define OV5647_EXPOSURE  0x3500   /* three bytes, the unit is 1/16 of a line */
#define OV5647_AEC_AGC   0x3503   /* bits 0 and 1: exposure and gain are set by hand */
#define OV5647_GAIN      0x350a   /* two bytes, 16 is a gain of 1 */
#define OV5647_BLACK     0x4009   /* the signal the sensor gives for black */
#define OV5647_ISP_CTRL  0x5000   /* bit 7: lens correction inside the sensor */
#define OV5647_AWB       0x5001   /* bit 0: channel gains inside the sensor, automatic or from the given numbers */
#define OV5647_AWB_CTRL  0x5180   /* bit 3: channel gains are set by hand */
#define OV5647_RED_GAIN  0x5186   /* two bytes, 1024 is a gain of 1; green and blue follow in the same way */
#define OV5647_VFLIP     0x3820   /* bit 1: rows are read bottom to top, bit 2: the color processing in the sensor knows about it */
#define OV5647_HFLIP     0x3821   /* the same for columns */
#define OV5647_FLIP_BITS 0x06
#define OV5647_BAYER     ESP_CAM_SENSOR_BAYER_BGGR   /* the color order when both bits are the same, for any flip */

#define FIXED_GAIN  55
#define FIXED_BLACK 5
/* The sensor catches three times less red than green, and the ISP takes only 8 bits of the signal: in dark areas
 * red would come in coarse steps. So most of the red gain is in the sensor, before the rounding. */
#define FIXED_RED   2.5f

/* The same exposure in sensor lines: a line takes a different time in every mode.
 * bin is how many sensor pixels make one frame pixel, in width and in height. */
typedef struct {
    uint16_t w, h, lines;
    uint8_t bin;
} fixed_mode_t;
static const fixed_mode_t s_fixed_modes[] = {
    /* 20 ms; a line takes 29.6, 29.6, 21.2, 29.0 and 37.4 us */
    {800, 800, 675, 2},
    {800, 640, 675, 2},
    {1280, 960, 944, 2},
    {1920, 1080, 690, 1},
    {800, 1280, 535, 1},
};

/* Gains of the R, G, B channels: at the center of the sensor and toward the edges, g = a + b·ρ + c·ρ², where ρ is
 * the squared distance to the center in units of 800 sensor pixels. This is both white balance and edge correction. */
static const float s_fixed_gain[3][3] = {
    {2.500f / FIXED_RED, -0.491f / FIXED_RED, 0.202f / FIXED_RED},
    {0.999f, 0.097f, 0.008f},
    {0.850f, 0.076f, 0.011f},
};
#define GRID_NODES(size) (((size) - 1) / 64 + 2)   /* nodes of the gain grid for this many frame pixels */
#define FIXED_RHO_MAX 2.0f   /* the TestCard screen did not reach further, keep the gain constant there */

/* From sensor colors to screen colors: rows are R, G, B of the frame, columns are R, G, B of the sensor. */
static const esp_ipa_acc_ccm_unit_t s_fixed_ccm = {
    .ccm.matrix = {
        {2.626f, -1.238f, -0.054f},
        {-0.397f, 2.085f, -0.523f},
        {-0.007f, -0.417f, 1.674f},
    },
};

/* The brightness curve: a power of 1/2.2 with a small per-channel correction from shots of gray fields. The very
 * start is pressed down so that the faint glow of black at the screen edges gives no color.
 * The distance between x points is a power of two, the ISP requires it. Points are denser in the shadows, where
 * the curve is steeper. */
static const uint8_t s_fixed_curve_x[ISP_GAMMA_CURVE_POINTS_NUM] = {
    1, 2, 4, 8, 16, 32, 48, 64, 96, 128, 160, 192, 208, 224, 240, 255,
};
static const uint8_t s_fixed_curve[3][ISP_GAMMA_CURVE_POINTS_NUM] = {
    {12, 24, 38, 55, 78, 107, 125, 141, 167, 188, 207, 224, 232, 239, 247, 255},
    {2, 7, 21, 46, 74, 106, 126, 143, 170, 191, 210, 228, 236, 242, 249, 255},
    {3, 8, 19, 45, 72, 101, 119, 136, 164, 186, 206, 223, 232, 239, 247, 255},
};

static const esp_ipa_config_t *s_ipa_normal;   /* the ISP configuration from the driver, never changed */
static esp_ipa_config_t s_ipa_fixed;
static const esp_ipa_config_t *s_ipa_now;

/* The ISP configuration for measuring: a copy of the normal one with a different color matrix, brightness curve and contrast. */
static void init_fixed_ipa(void)
{
    static esp_ipa_acc_config_t acc;
    static esp_ipa_acc_ccm_config_t ccm;
    static esp_ipa_aen_config_t aen;
    static esp_ipa_aen_gamma_config_t gamma;
    static esp_ipa_aen_gamma_unit_t curve;
    static const esp_ipa_aen_con_t contrast = {.gain = 1000, .contrast = 128};   /* 128 means no change */

    const esp_ipa_config_t *n = esp_video_isp_pipeline_enum_ipa_configs("OV5647", 0);
    if (!n || !n->acc || !n->acc->ccm || !n->aen || !n->aen->gamma) {
        ESP_LOGW(TAG, "no ISP config, fixed colors disabled");
        return;
    }
    for (int i = 0; i < ISP_GAMMA_CURVE_POINTS_NUM; i++) {
        curve.gamma.red.x[i] = curve.gamma.green.x[i] = curve.gamma.blue.x[i] = s_fixed_curve_x[i];
        curve.gamma.red.y[i] = s_fixed_curve[0][i];
        curve.gamma.green.y[i] = s_fixed_curve[1][i];
        curve.gamma.blue.y[i] = s_fixed_curve[2][i];
    }
    curve.gamma.flags = IPA_GAMMA_FLAGS_RED | IPA_GAMMA_FLAGS_GREEN | IPA_GAMMA_FLAGS_BLUE;
    gamma = *n->aen->gamma;
    gamma.gamma_table = &curve;
    gamma.gamma_table_size = 1;
    aen = *n->aen;
    aen.gamma = &gamma;
    aen.con_table = &contrast;
    aen.con_table_size = 1;

    ccm = *n->acc->ccm;
    ccm.ccm_table = &s_fixed_ccm;
    ccm.ccm_table_size = 1;
    ccm.luma_low_threshold = 0;           /* in a dark frame the normal configuration takes another matrix */
    ccm.luma_low_ccm = s_fixed_ccm.ccm;
    acc = *n->acc;
    acc.ccm = &ccm;

    s_ipa_fixed = *n;
    s_ipa_fixed.acc = &acc;
    s_ipa_fixed.aen = &aen;
    s_ipa_normal = s_ipa_now = n;
}

/* Turns on the gain map in the ISP. The ISP keeps the pointer, so the table is static; a grid node every 64 pixels. */
static void set_fixed_gain(const fixed_mode_t *m)
{
    static isp_lsc_gain_t grid[3][GRID_NODES(1920) * GRID_NODES(1080)];
    esp_video_isp_lsc_t lsc = {.enable = m != NULL};
    if (m) {
        const int nx = GRID_NODES(m->w), ny = GRID_NODES(m->h);
        for (int i = 0; i < nx * ny; i++) {
            float x = (i % nx * 64 - m->w / 2) * m->bin / 800.0f, y = (i / nx * 64 - m->h / 2) * m->bin / 800.0f;
            float rho = fminf(x * x + y * y, FIXED_RHO_MAX);
            for (int c = 0; c < 3; c++) {
                float g = s_fixed_gain[c][0] + rho * (s_fixed_gain[c][1] + rho * s_fixed_gain[c][2]);
                grid[c][i].val = lroundf(g * 256);
            }
        }
        lsc.gain_r = grid[0];
        lsc.gain_gr = lsc.gain_gb = grid[1];
        lsc.gain_b = grid[2];
        lsc.lsc_gain_size = nx * ny;
    }
    struct v4l2_ext_control c = {.id = V4L2_CID_USER_ESP_ISP_LSC, .p_u8 = (uint8_t *)&lsc};
    struct v4l2_ext_controls cs = {.ctrl_class = V4L2_CTRL_CLASS_USER, .count = 1, .controls = &c};
    if (ioctl(s_isp_fd, VIDIOC_S_EXT_CTRLS, &cs) != 0) {
        ESP_LOGW(TAG, "fixed gain not applied");
    }
}

static const fixed_mode_t *fixed_mode(uint16_t w, uint16_t h)
{
    for (size_t k = 0; k < sizeof(s_fixed_modes) / sizeof(s_fixed_modes[0]); k++) {
        if (s_fixed_modes[k].w == w && s_fixed_modes[k].h == h) {
            return &s_fixed_modes[k];
        }
    }
    return NULL;
}

/* The sensor table for measuring: our table of the normal mode, which ends with flip and mirror, and more registers
 * after it. The driver resets the sensor before every table, so nothing is left of these registers in the normal mode. */
static void own_fixed_format(int i)
{
    const esp_cam_sensor_format_t *f = &s_sensor_fmts[i];
    const ov5647_reginfo_t *from = f->regs;
    const fixed_mode_t *m = fixed_mode(f->width, f->height);
    if (!s_ipa_normal || !m) {
        return;
    }
    const uint32_t exposure = m->lines * 16, red = lroundf(FIXED_RED * 1024);
    ov5647_reginfo_t extra[] = {
        {OV5647_BLACK, FIXED_BLACK},
        {OV5647_AWB, 0x01},
        {OV5647_AWB_CTRL, 0x08},
        {OV5647_RED_GAIN, red >> 8},
        {OV5647_RED_GAIN + 1, red & 0xff},
        {OV5647_RED_GAIN + 2, 0x04},
        {OV5647_RED_GAIN + 3, 0x00},
        {OV5647_RED_GAIN + 4, 0x04},
        {OV5647_RED_GAIN + 5, 0x00},
        {OV5647_ISP_CTRL, 0x7f},   /* the correction overdoes the edges by about a third */
        {OV5647_AEC_AGC, 0x03},
        {OV5647_EXPOSURE, exposure >> 16},
        {OV5647_EXPOSURE + 1, (exposure >> 8) & 0xff},
        {OV5647_EXPOSURE + 2, exposure & 0xff},
        {OV5647_GAIN, FIXED_GAIN >> 8},
        {OV5647_GAIN + 1, FIXED_GAIN & 0xff},
        {OV5647_REGS_END, 0x00},
    };
    const int n = s_flips[0][i] + FLIP_REGS - from;
    ov5647_reginfo_t *regs = malloc(n * sizeof(*regs) + sizeof(extra));
    if (!regs) {
        ESP_LOGW(TAG, "%s: no memory for fixed colors", s_modes[i].name);
        return;
    }
    memcpy(regs, from, n * sizeof(*regs));
    memcpy(regs + n, extra, sizeof(extra));
    s_flips[1][i] = &regs[n - FLIP_REGS];
    s_fixed_fmts[i] = *f;
    s_fixed_fmts[i].regs = regs;
    s_fixed_fmts[i].regs_size = n + sizeof(extra) / sizeof(extra[0]);
}

/* The table for the sensor. The driver flips only the readout of rows and columns, while the color processing in the
 * sensor does not know about it. Then its white balance takes green pixels for red and blue, and the whole picture
 * turns blue. Here it is told, in both modes, and the color order is the same for any flip. set_flips() then sets
 * the same bit 1. */
static const esp_cam_sensor_format_t *sensor_format(int mode, const cam_settings_t *s, bool fixed)
{
    ov5647_reginfo_t *flips = s_flips[fixed][mode];
    if (flips) {
        const bool on[FLIP_REGS] = {s->vflip, s->hmirror != SENSOR_HFLIP_INVERTED};
        for (int k = 0; k < FLIP_REGS; k++) {
            flips[k].val = (flips[k].val & ~OV5647_FLIP_BITS) | (on[k] ? OV5647_FLIP_BITS : 0);
        }
    }
    return fixed ? &s_fixed_fmts[mode] : &s_sensor_fmts[mode];
}

/* Switches the ISP. Called while the stream is stopped: the ISP takes everything at once when the stream starts. */
static esp_err_t set_isp(int mode, bool fixed)
{
    const esp_ipa_config_t *want = fixed ? &s_ipa_fixed : s_ipa_normal;
    if (want != s_ipa_now) {
        ESP_RETURN_ON_ERROR(esp_video_isp_pipeline_set_ipa_config(want), TAG, "ISP config");
        if (!fixed) {
            set_fixed_gain(NULL);
        }
        s_ipa_now = want;
    }
    if (fixed) {
        set_fixed_gain(fixed_mode(s_modes[mode].width, s_modes[mode].height));   /* every frame size has its own grid */
    }
    return ESP_OK;
}

/* Replaces the table of a mode with our copy. Every mode needs the copy: by the pointer to its own table
 * esp_video finds the driver's format and takes the color order from there, not from our isp_info. */
static void own_format(int i)
{
    esp_cam_sensor_format_t *f = &s_sensor_fmts[i];
    if (!f->isp_info || !f->regs || f->regs_size <= 0) {
        return;
    }
    ov5647_reginfo_t *regs = malloc((f->regs_size + WINDOW_REGS + FLIP_REGS + 1) * sizeof(*regs));
    esp_cam_sensor_isp_info_t *isp = malloc(sizeof(*isp));
    if (!regs || !isp) {
        free(regs);
        free(isp);
        ESP_LOGW(TAG, "%s: no memory, driver window kept", s_modes[i].name);
        return;
    }
    const ov5647_reginfo_t *from = f->regs;
    ov5647_reginfo_t flips[FLIP_REGS] = {{.reg = OV5647_VFLIP}, {.reg = OV5647_HFLIP}};
    int n = 0;
    while (n < f->regs_size && from[n].reg != OV5647_REGS_END) {
        if (from[n].reg == OV5647_VFLIP || from[n].reg == OV5647_HFLIP) {
            flips[from[n].reg - OV5647_VFLIP].val = from[n].val;
        }
        regs[n] = from[n];
        if (from[n].reg == OV5647_ROW_SHIFT) {
            regs[n].val &= ~0x01;
        }
        n++;
    }
    const window_t *window = own_window(f->width, f->height);
    if (window) {
        window_regs(&regs[n], window);
        n += WINDOW_REGS;
    }
    memcpy(&regs[n], flips, sizeof(flips));
    s_flips[0][i] = &regs[n];
    regs[n + FLIP_REGS] = (ov5647_reginfo_t) {.reg = OV5647_REGS_END};
    memcpy(isp, f->isp_info, sizeof(*isp));
    isp->isp_v1_info.bayer_type = OV5647_BAYER;
    f->regs = regs;
    f->regs_size = n + FLIP_REGS + 1;
    f->isp_info = isp;
    own_fixed_format(i);
}

static void enum_modes(uint16_t sensor_pid)
{
    s_mode_count = 0;
    for (uint32_t i = 0; s_mode_count < CAM_MAX_MODES; i++) {
        struct v4l2_sensor_format_enum e = {.index = i};
        if (ioctl(s_fd, VIDIOC_ENUM_SENSOR_FMT, &e) != 0) {
            break;
        }
        cam_mode_t *m = &s_modes[s_mode_count];
        m->width = e.format.width;
        m->height = e.format.height;
        m->fps = e.format.fps;
        snprintf(m->name, sizeof(m->name), "%ux%u @%u", m->width, m->height, m->fps);
        s_sensor_fmts[s_mode_count] = e.format;
        if (sensor_pid == OV5647_PID) {
            own_format(s_mode_count);
        }
        ESP_LOGI(TAG, "mode %d: %s (%s)", s_mode_count, m->name, e.format.name ? e.format.name : "");
        s_mode_count++;
    }
}

static int find_mode(uint16_t w, uint16_t h, uint8_t fps)
{
    for (int i = 0; i < s_mode_count; i++) {
        if (s_modes[i].width == w && s_modes[i].height == h && (fps == 0 || s_modes[i].fps == fps)) {
            return i;
        }
    }
    return -1;
}

static void query_isp_ctrls(void)
{
    s_isp_fd = open(ESP_VIDEO_ISP1_DEVICE_NAME, O_RDWR);
    if (s_isp_fd < 0) {
        ESP_LOGW(TAG, "no ISP device, image controls disabled");
        return;
    }
    for (int i = 0; i < CAM_CTRL_COUNT; i++) {
        /* the esp_video ISP answers only QUERY_EXT_CTRL, not QUERYCTRL */
        struct v4l2_query_ext_ctrl q = {.id = s_ctrl_cid[i]};
        if (ioctl(s_isp_fd, VIDIOC_QUERY_EXT_CTRL, &q) == 0) {
            s_ctrls[i] = (cam_ctrl_info_t) {
                .key = s_ctrls[i].key, .supported = true,
                .min = (int32_t)q.minimum, .max = (int32_t)q.maximum,
                .step = q.step ? (int32_t)q.step : 1, .def = (int32_t)q.default_value,
            };
            ESP_LOGI(TAG, "ISP %s: %" PRId32 "..%" PRId32 ", default %" PRId32,
                     s_ctrls[i].key, s_ctrls[i].min, s_ctrls[i].max, s_ctrls[i].def);
        }
    }
}

static int16_t *ctrl_field(cam_settings_t *s, int i)
{
    switch (i) {
    case CAM_CTRL_BRIGHTNESS: return &s->brightness;
    case CAM_CTRL_CONTRAST: return &s->contrast;
    case CAM_CTRL_SATURATION: return &s->saturation;
    default: return &s->hue;
    }
}

static esp_err_t stream_stop(void)
{
    int type = V4L2_BUF_TYPE_VIDEO_CAPTURE;
    ioctl(s_fd, VIDIOC_STREAMOFF, &type);
    struct v4l2_requestbuffers req = {.count = 0, .type = type, .memory = V4L2_MEMORY_USERPTR};
    ioctl(s_fd, VIDIOC_REQBUFS, &req);
    return ESP_OK;
}

static esp_err_t init_cap_buffers(void)
{
    for (int i = 0; i < s_mode_count; i++) {
        size_t bytes = s_modes[i].width * s_modes[i].height * 2; /* RGB565 */
        s_cap_size = bytes > s_cap_size ? bytes : s_cap_size;
    }
    s_cap_size = (s_cap_size + CACHE_LINE - 1) / CACHE_LINE * CACHE_LINE;
    for (int i = 0; i < CAP_BUFFERS; i++) {
        s_cap_buf[i] = heap_caps_aligned_alloc(CACHE_LINE, s_cap_size, MALLOC_CAP_SPIRAM);
        ESP_RETURN_ON_FALSE(s_cap_buf[i], ESP_ERR_NO_MEM, TAG, "capture buffer");
    }
    return ESP_OK;
}

/* Gives a buffer to the driver for the next frame. */
static esp_err_t queue_buffer(int index)
{
    struct v4l2_buffer b = {
        .type = V4L2_BUF_TYPE_VIDEO_CAPTURE,
        .memory = V4L2_MEMORY_USERPTR,
        .index = index,
        .m.userptr = (unsigned long)s_cap_buf[index],
        .length = s_cap_size,
    };
    return ioctl(s_fd, VIDIOC_QBUF, &b) == 0 ? ESP_OK : ESP_FAIL;
}

/* Sets the sensor mode and the RGB565 format and starts the stream. */
static esp_err_t stream_start(int mode, const cam_settings_t *s)
{
    int type = V4L2_BUF_TYPE_VIDEO_CAPTURE;
    const bool fixed = s->fixed_color && !s_auto_exposure;

    if (set_isp(mode, fixed) != ESP_OK) {
        return ESP_FAIL;
    }
    if (ioctl(s_fd, VIDIOC_S_SENSOR_FMT, sensor_format(mode, s, fixed)) != 0) {
        ESP_LOGE(TAG, "S_SENSOR_FMT %s failed, errno %d", s_modes[mode].name, errno);
        return ESP_FAIL;
    }
    struct v4l2_format fmt = {
        .type = type,
        .fmt.pix.width = s_modes[mode].width,
        .fmt.pix.height = s_modes[mode].height,
        .fmt.pix.pixelformat = V4L2_PIX_FMT_RGB565,
    };
    if (ioctl(s_fd, VIDIOC_S_FMT, &fmt) != 0) {
        ESP_LOGE(TAG, "S_FMT RGB565 %s failed", s_modes[mode].name);
        return ESP_FAIL;
    }

    struct v4l2_requestbuffers req = {.count = CAP_BUFFERS, .type = type, .memory = V4L2_MEMORY_USERPTR};
    if (ioctl(s_fd, VIDIOC_REQBUFS, &req) != 0) {
        return ESP_FAIL;
    }
    for (int i = 0; i < CAP_BUFFERS; i++) {
        if (queue_buffer(i) != ESP_OK) {
            ESP_LOGE(TAG, "QBUF %s failed", s_modes[mode].name);
            return ESP_FAIL;
        }
    }
    struct timeval tv = {.tv_sec = 1};
    ioctl(s_fd, VIDIOC_S_DQBUF_TIMEOUT, &tv);
    if (ioctl(s_fd, VIDIOC_STREAMON, &type) != 0) {
        ESP_LOGE(TAG, "STREAMON failed");
        return ESP_FAIL;
    }
    s_fixed = fixed;
    ESP_LOGI(TAG, "stream %s, RGB565%s", s_modes[mode].name, fixed ? ", fixed colors" : "");
    return ESP_OK;
}

/* The sensor does the flipping itself. The mode table resets it, so set it after every stream start. */
static void set_flips(bool vflip, bool hmirror)
{
    if (set_user_ctrl(s_fd, V4L2_CID_VFLIP, vflip) != 0) {
        ESP_LOGW(TAG, "vflip not applied");
    }
    if (set_user_ctrl(s_fd, V4L2_CID_HFLIP, hmirror != SENSOR_HFLIP_INVERTED) != 0) {
        ESP_LOGW(TAG, "hmirror not applied");
    }
}

/* Applies the settings. Called only from the capture task. */
static esp_err_t apply_settings(const cam_settings_t *want, bool force_restart)
{
    cam_settings_t s = *want;
    int mode = find_mode(s.width, s.height, s.fps);
    if (mode < 0) {
        ESP_LOGW(TAG, "no mode %ux%u@%u", s.width, s.height, s.fps);
        return ESP_ERR_INVALID_ARG;
    }
    s.fps = s_modes[mode].fps;
    if (s.quality < 1 || s.quality > 100) {
        return ESP_ERR_INVALID_ARG;
    }
    /* Everything is checked before the stream restarts: a refused request must not change the picture. */
    for (int i = 0; i < CAM_CTRL_COUNT; i++) {
        int16_t v = *ctrl_field(&s, i);
        if (s_ctrls[i].supported && v != CAM_CTRL_UNSET && (v < s_ctrls[i].min || v > s_ctrls[i].max)) {
            return ESP_ERR_INVALID_ARG;
        }
    }
    if (!s_fixed_fmts[mode].regs) {
        s.fixed_color = false;   /* no measuring mode for this sensor mode, the normal one stays */
    }

    /* Flip and mirror need a restart too: they are in the sensor table, see sensor_format().
     * The measuring mode is a different sensor table. */
    bool restart = force_restart || s.width != s_cur.width || s.height != s_cur.height || s.fps != s_cur.fps ||
                   s.vflip != s_cur.vflip || s.hmirror != s_cur.hmirror || (s.fixed_color && !s_auto_exposure) != s_fixed;
    if (restart) {
        stream_stop();
        if (stream_start(mode, &s) != ESP_OK) {
            /* go back to the previous mode, so the camera is not left without a stream */
            int old = find_mode(s_cur.width, s_cur.height, s_cur.fps);
            stream_stop();
            if (old >= 0 && stream_start(old, &s_cur) == ESP_OK) {
                set_flips(s_cur.vflip, s_cur.hmirror);
            }
            return ESP_FAIL;
        }
    }

    if (restart) {
        set_flips(s.vflip, s.hmirror);
    }

    for (int i = 0; i < CAM_CTRL_COUNT; i++) {
        int16_t *v = ctrl_field(&s, i);
        int16_t old = *ctrl_field(&s_cur, i);
        if (!s_ctrls[i].supported) {
            *v = CAM_CTRL_UNSET;
            continue;
        }
        if (s_fixed) {
            /* the controls would spoil the tuned colors: they have no effect here, the camera only remembers them */
            if (restart) {
                set_user_ctrl(s_isp_fd, s_ctrl_cid[i], s_ctrls[i].def);
            }
            continue;
        }
        if (*v == old && !restart) {
            continue;
        }
        if (*v == CAM_CTRL_UNSET) {
            if (old != CAM_CTRL_UNSET) {
                set_user_ctrl(s_isp_fd, s_ctrl_cid[i], s_ctrls[i].def);
            }
            continue;
        }
        if (set_user_ctrl(s_isp_fd, s_ctrl_cid[i], *v) != 0) {
            ESP_LOGW(TAG, "%s=%d not applied", s_ctrls[i].key, *v);
        }
    }

    xSemaphoreTake(s_lock, portMAX_DELAY);
    s_cur = s;
    s_stats.width = s.width;
    s_stats.height = s.height;
    s_stats.fps = s.fps;
    s_stats.fixed_color = s_fixed;
    if (restart) {
        s_latest = -1;  /* old frames, of another size or from before the flip, are not served any more */
        s_skip_frames = SKIP_AFTER_MODE_CHANGE;
    }
    xSemaphoreGive(s_lock);
    return ESP_OK;
}

/* ---------- JPEG ---------- */

static int pick_slot(void)
{
    int pick = -1;
    xSemaphoreTake(s_lock, portMAX_DELAY);
    for (int i = 0; i < JPEG_SLOTS; i++) {
        if (i != s_latest && s_slots[i].refs == 0) {
            pick = i;
            s_slots[i].refs = -1;
            break;
        }
    }
    xSemaphoreGive(s_lock);
    return pick;
}

static void encode_frame(const uint8_t *src, uint32_t src_len, int64_t ts)
{
    int slot = pick_slot();
    if (slot < 0) {
        s_stats.dropped++;
        return;
    }
    jpeg_encode_cfg_t cfg = {
        .width = s_cur.width,
        .height = s_cur.height,
        .src_type = JPEG_ENCODE_IN_FORMAT_RGB565,
        .sub_sample = JPEG_DOWN_SAMPLING_YUV422,
        .image_quality = s_cur.quality,
    };
    uint32_t out = 0;
    int64_t t0 = esp_timer_get_time();
    esp_err_t err = jpeg_encoder_process(s_jpeg, &cfg, src, s_cur.width * s_cur.height * 2,
                                         s_slots[slot].data, JPEG_SLOT_BYTES, &out);
    int64_t dt = esp_timer_get_time() - t0;

    xSemaphoreTake(s_lock, portMAX_DELAY);
    s_slots[slot].refs = 0;
    if (err == ESP_OK && out > 0) {
        s_slots[slot].len = out;
        s_slots[slot].seq = ++s_seq;
        s_slots[slot].ts_us = ts;
        s_slots[slot].w = s_cur.width;
        s_slots[slot].h = s_cur.height;
        s_latest = slot;
        s_stats.jpeg_bytes = out;
        s_stats.encode_ms = s_stats.encode_ms * 0.9f + (dt / 1000.0f) * 0.1f;
    }
    xSemaphoreGive(s_lock);

    if (err == ESP_OK) {
        xEventGroupSetBits(s_ev, EV_NEW_FRAME);
        xEventGroupClearBits(s_ev, EV_NEW_FRAME);
    } else {
        ESP_LOGW(TAG, "jpeg encode: %s", esp_err_to_name(err));
    }
}

/* ---------- a raw frame ---------- */

/* Gives a copy of the frame to the one who waits for it in camera_raw_get. */
static void copy_raw(const uint8_t *src, int64_t ts)
{
    xSemaphoreTake(s_lock, portMAX_DELAY);
    raw_req_t *req = s_raw_req;
    if (req && req->skip-- > 0) {
        req = NULL;
    } else {
        s_raw_req = NULL;
    }
    xSemaphoreGive(s_lock);
    if (!req) {
        return;
    }
    cam_raw_t *f = &req->frame;
    f->width = s_cur.width;
    f->height = s_cur.height;
    f->len = f->width * f->height * 2;
    f->id = s_stats.frames;
    f->ts_us = ts;
    f->data = heap_caps_malloc(f->len, MALLOC_CAP_SPIRAM);
    if (f->data) {
        memcpy(f->data, src, f->len);
    }
    req->result = f->data ? ESP_OK : ESP_ERR_NO_MEM;
    xSemaphoreGive(s_raw_done);
}

/* ---------- a loan of a frame ---------- */

/* true: the buffer is given out, it must not go back into the queue yet. */
static bool lend(int buf, int64_t ts)
{
    xSemaphoreTake(s_lock, portMAX_DELAY);
    bool asked = s_loan == LOAN_ASKED;
    if (asked) {
        s_loan = LOAN_OUT;
        s_loan_buf = buf;
        s_loan_frame = (cam_raw_t) {
            .data = s_cap_buf[buf],
            .len = s_cur.width * s_cur.height * 2,
            .id = s_stats.frames,
            .ts_us = ts,
            .width = s_cur.width,
            .height = s_cur.height,
        };
    }
    xSemaphoreGive(s_lock);
    if (asked) {
        xSemaphoreGive(s_loan_ready);
    }
    return asked;
}

static bool loan_is(loan_t state)
{
    xSemaphoreTake(s_lock, portMAX_DELAY);
    bool is = s_loan == state;
    xSemaphoreGive(s_lock);
    return is;
}

static void take_back(void)
{
    if (loan_is(LOAN_BACK)) {
        queue_buffer(s_loan_buf);
        xSemaphoreTake(s_lock, portMAX_DELAY);
        s_loan = LOAN_NONE;
        xSemaphoreGive(s_lock);
    }
}

/* ---------- capture task ---------- */

static void capture_task(void *arg)
{
    const int type = V4L2_BUF_TYPE_VIDEO_CAPTURE;
    uint32_t win_frames = 0, win_enc = 0;
    int64_t win_t0 = esp_timer_get_time();

    for (;;) {
        apply_req_t *req;
        take_back();
        if (xQueueReceive(s_apply_q, &req, 0) == pdTRUE) {
            while (loan_is(LOAN_OUT)) {
                vTaskDelay(1); /* the stream starts anew with all the buffers, nobody may be reading one */
            }
            take_back();
            s_auto_exposure = req->auto_exposure;
            req->result = apply_settings(&req->s, false);
            xSemaphoreGive(s_apply_done);
        }

        struct v4l2_buffer b = {.type = type, .memory = V4L2_MEMORY_USERPTR};
        if (ioctl(s_fd, VIDIOC_DQBUF, &b) != 0) {
            continue;  /* 1 s timeout: a chance to check the settings queue */
        }
        int64_t now = esp_timer_get_time();
        bool lent = false;
        if (b.flags & V4L2_BUF_FLAG_ERROR) {
            s_stats.errors++;
        } else {
            s_stats.frames++;
            win_frames++;
            if (s_skip_frames > 0) {
                s_skip_frames--;
            } else {
                copy_raw(s_cap_buf[b.index], now);
                if (now - s_demand_us < DEMAND_TIMEOUT_US) {
                    encode_frame(s_cap_buf[b.index], b.bytesused, now);
                    win_enc++;
                }
                lent = lend(b.index, now);
            }
        }
        if (!lent) {
            queue_buffer(b.index);
        }

        if (now - win_t0 >= 1000000) {
            float sec = (now - win_t0) / 1e6f;
            s_stats.capture_fps = win_frames / sec;
            s_stats.encode_fps = win_enc / sec;
            win_frames = win_enc = 0;
            win_t0 = now;
        }
    }
}

/* ---------- API ---------- */

esp_err_t camera_start(i2c_master_bus_handle_t bus, uint16_t sensor_pid, const cam_settings_t *initial)
{
    static esp_video_init_csi_config_t csi_cfg;
    csi_cfg = (esp_video_init_csi_config_t) {
        .sccb_config = {.init_sccb = false, .i2c_handle = bus, .freq = CAM_I2C_FREQ},
        .reset_pin = -1,       /* none on the board: the camera enable is pulled up to 3V3 */
        .pwdn_pin = -1,
        .dont_init_ldo = false, /* the MIPI PHY is powered from LDO3, the driver turns it on */
    };
    esp_video_init_config_t video_cfg = {.csi = &csi_cfg};
    esp_err_t err = esp_video_init(&video_cfg);
    if (err != ESP_OK) {
        ESP_LOGE(TAG, "esp_video_init: %s", esp_err_to_name(err));
        return err;
    }

    s_fd = open(ESP_VIDEO_MIPI_CSI_DEVICE_NAME, O_RDWR);
    if (s_fd < 0) {
        return ESP_FAIL;
    }
    if (sensor_pid == OV5647_PID) {
        init_fixed_ipa();
    }
    enum_modes(sensor_pid);
    if (s_mode_count == 0) {
        return ESP_FAIL;
    }
    query_isp_ctrls();
    ESP_RETURN_ON_ERROR(init_cap_buffers(), TAG, "no memory for the frames");

    jpeg_encode_engine_cfg_t eng = {.timeout_ms = 200};
    ESP_RETURN_ON_FALSE(jpeg_new_encoder_engine(&eng, &s_jpeg) == ESP_OK, ESP_FAIL, TAG, "jpeg engine");
    jpeg_encode_memory_alloc_cfg_t mem = {.buffer_direction = JPEG_ENC_ALLOC_OUTPUT_BUFFER};
    for (int i = 0; i < JPEG_SLOTS; i++) {
        size_t got = 0;
        s_slots[i].data = jpeg_alloc_encoder_mem(JPEG_SLOT_BYTES, &mem, &got);
        ESP_RETURN_ON_FALSE(s_slots[i].data, ESP_ERR_NO_MEM, TAG, "jpeg slot");
    }

    s_lock = xSemaphoreCreateMutex();
    s_ev = xEventGroupCreate();
    s_apply_q = xQueueCreate(1, sizeof(apply_req_t *));
    s_apply_done = xSemaphoreCreateBinary();
    s_raw_done = xSemaphoreCreateBinary();
    s_raw_turn = xSemaphoreCreateMutex();
    s_loan_ready = xSemaphoreCreateBinary();
    s_stats.sensor_pid = sensor_pid;

    /* First start: settings from NVS; if the mode does not fit, the default mode. */
    cam_settings_t want = *initial;
    memset(&s_cur, 0, sizeof(s_cur));
    for (int i = 0; i < CAM_CTRL_COUNT; i++) {
        *ctrl_field(&s_cur, i) = CAM_CTRL_UNSET;
    }
    if (apply_settings(&want, true) != ESP_OK) {
        settings_defaults(&want);
        if (apply_settings(&want, true) != ESP_OK) {
            want.width = s_modes[0].width;
            want.height = s_modes[0].height;
            want.fps = s_modes[0].fps;
            ESP_RETURN_ON_FALSE(apply_settings(&want, true) == ESP_OK, ESP_FAIL, TAG, "no working mode");
        }
    }

    s_apply_turn = xSemaphoreCreateMutex();
    xTaskCreatePinnedToCore(capture_task, "capture", 6144, NULL, 6, NULL, 1);
    return ESP_OK;
}

int camera_modes(const cam_mode_t **modes)
{
    if (!s_lock) {
        *modes = s_modes;
        return 0;
    }
    *modes = s_modes;
    return s_mode_count;
}

const cam_ctrl_info_t *camera_ctrl_info(cam_ctrl_id_t id)
{
    return &s_ctrls[id];
}

void camera_get_settings(cam_settings_t *out)
{
    if (!s_lock) {
        settings_defaults(out);
        return;
    }
    xSemaphoreTake(s_lock, portMAX_DELAY);
    *out = s_cur;
    xSemaphoreGive(s_lock);
}

/* s_apply_turn is taken. */
static esp_err_t apply_and_wait(const cam_settings_t *s, bool auto_exposure)
{
    apply_req_t req = {.s = *s, .auto_exposure = auto_exposure, .result = ESP_ERR_TIMEOUT};
    apply_req_t *p = &req;
    xQueueSend(s_apply_q, &p, portMAX_DELAY);
    if (xSemaphoreTake(s_apply_done, pdMS_TO_TICKS(5000)) != pdTRUE) {
        ESP_LOGE(TAG, "apply timeout");
        /* the capture task will handle the request anyway; wait so that req does not leave the stack before that */
        xSemaphoreTake(s_apply_done, portMAX_DELAY);
    }
    return req.result;
}

esp_err_t camera_apply(const cam_settings_t *s)
{
    if (!s_apply_turn) {
        return ESP_ERR_INVALID_STATE;
    }
    xSemaphoreTake(s_apply_turn, portMAX_DELAY);
    esp_err_t err = apply_and_wait(s, s_auto_exposure);
    xSemaphoreGive(s_apply_turn);
    return err;
}

esp_err_t camera_auto_exposure(bool on)
{
    if (!s_apply_turn) {
        s_auto_exposure = on; /* for camera_start */
        return ESP_OK;
    }
    xSemaphoreTake(s_apply_turn, portMAX_DELAY);
    cam_settings_t now;
    camera_get_settings(&now);
    esp_err_t err = on == s_auto_exposure ? ESP_OK : apply_and_wait(&now, on);
    xSemaphoreGive(s_apply_turn);
    return err;
}

bool camera_frame_get(uint32_t after_seq, TickType_t wait, cam_frame_t *f)
{
    if (!s_lock) {
        vTaskDelay(wait);
        return false;
    }
    TickType_t start = xTaskGetTickCount();
    for (;;) {
        s_demand_us = esp_timer_get_time();
        xSemaphoreTake(s_lock, portMAX_DELAY);
        if (s_latest >= 0 && s_slots[s_latest].seq > after_seq) {
            slot_t *sl = &s_slots[s_latest];
            sl->refs++;
            *f = (cam_frame_t) {
                .data = sl->data, .len = sl->len, .seq = sl->seq, .ts_us = sl->ts_us,
                .width = sl->w, .height = sl->h, .slot = s_latest,
            };
            xSemaphoreGive(s_lock);
            return true;
        }
        xSemaphoreGive(s_lock);
        TickType_t spent = xTaskGetTickCount() - start;
        if (spent >= wait) {
            return false;
        }
        TickType_t left = wait - spent;
        xEventGroupWaitBits(s_ev, EV_NEW_FRAME, pdFALSE, pdFALSE, left < pdMS_TO_TICKS(100) ? left : pdMS_TO_TICKS(100));
    }
}

void camera_frame_put(cam_frame_t *f)
{
    if (!f || f->slot < 0) {
        return;
    }
    xSemaphoreTake(s_lock, portMAX_DELAY);
    if (s_slots[f->slot].refs > 0) {
        s_slots[f->slot].refs--;
    }
    xSemaphoreGive(s_lock);
    f->slot = -1;
}

esp_err_t camera_raw_get(TickType_t wait, cam_raw_t *f)
{
    if (!s_lock) {
        return ESP_ERR_INVALID_STATE;
    }
    raw_req_t req = {.skip = SKIP_BEFORE_RAW, .result = ESP_ERR_TIMEOUT};
    xSemaphoreTake(s_raw_turn, portMAX_DELAY);
    xSemaphoreTake(s_lock, portMAX_DELAY);
    s_raw_req = &req;
    xSemaphoreGive(s_lock);
    if (xSemaphoreTake(s_raw_done, wait) != pdTRUE) {
        xSemaphoreTake(s_lock, portMAX_DELAY);
        bool copying = s_raw_req == NULL;
        s_raw_req = NULL;
        xSemaphoreGive(s_lock);
        if (copying) {
            xSemaphoreTake(s_raw_done, portMAX_DELAY); /* right now it is being written into req */
        }
    }
    xSemaphoreGive(s_raw_turn);
    *f = req.frame;
    return req.result;
}

esp_err_t camera_raw_borrow(TickType_t wait, cam_raw_t *f)
{
    if (!s_lock) {
        return ESP_ERR_INVALID_STATE;
    }
    /* The buffer of the last loan may still be on its way back: the capture task takes it before the next frame. */
    TickType_t start = xTaskGetTickCount();
    while (!loan_is(LOAN_NONE)) {
        if (xTaskGetTickCount() - start >= wait) {
            return ESP_ERR_TIMEOUT;
        }
        vTaskDelay(1);
    }
    xSemaphoreTake(s_lock, portMAX_DELAY);
    s_loan = LOAN_ASKED;
    xSemaphoreGive(s_lock);
    if (xSemaphoreTake(s_loan_ready, wait) != pdTRUE) {
        xSemaphoreTake(s_lock, portMAX_DELAY);
        bool asked = s_loan == LOAN_ASKED;
        if (asked) {
            s_loan = LOAN_NONE;
        }
        xSemaphoreGive(s_lock);
        if (asked) {
            return ESP_ERR_TIMEOUT;
        }
        xSemaphoreTake(s_loan_ready, portMAX_DELAY); /* it has come at the last moment */
    }
    *f = s_loan_frame;
    return ESP_OK;
}

void camera_raw_return(void)
{
    xSemaphoreTake(s_lock, portMAX_DELAY);
    if (s_loan == LOAN_OUT) {
        s_loan = LOAN_BACK;
    }
    xSemaphoreGive(s_lock);
}

void camera_get_stats(cam_stats_t *st)
{
    if (!s_lock) {
        *st = s_stats;
        return;
    }
    xSemaphoreTake(s_lock, portMAX_DELAY);
    *st = s_stats;
    xSemaphoreGive(s_lock);
}
