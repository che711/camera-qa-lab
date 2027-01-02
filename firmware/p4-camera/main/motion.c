#include "motion.h"

#include <math.h>
#include <string.h>

/* How it works.
 *
 * The frame is made smaller and compared with the picture of the empty room, cell by cell. Brightness itself says
 * nothing: a cloud or a lamp changes it in the whole room. So in every cell the old picture is first made as bright and
 * as contrast as the new one, and only what is left counts: another pattern is there, somebody covers the wall.
 *
 * A cell moves if it differs from the room and has changed a moment ago too. Without the second condition a moved chair
 * would be motion until the camera gets used to it, and so would be the place where somebody stood at the start.
 *
 * Two things change the whole picture at once, and neither is motion. Another light, or automatic exposure when somebody
 * comes in: such a frame is compared less strictly, see drop_thin. And a push of the camera: push_room, is_smeared. */

/* ---------- the limits ---------- */

#define LEARN_US   2500000  /* the first look at the room */
#define LEARN_MIN  5        /* frames */
#define LEAST      8.0f     /* what is left in a cell must be at least this big, levels out of 255 */
#define TIMES      3.0f     /* and so many times bigger than it usually is there */
#define PUSH       5.0f     /* the camera was pushed: the whole picture has shifted by so many small pixels at most */
#define PUSHED     0.5f     /* and by so many at least, then the picture is blurred too: see drop_thin */
#define PUSH_STEPS 3        /* the shift is found in so many steps, each one is more exact */
#define SMEARED    0.94f    /* so much less sharp is half of the cells when the camera was knocked during a frame */
#define CALM_US    300000   /* the camera trembles for so long after it, the frames say nothing */
#define SMEAR_US   1000000  /* but not for longer than this: somebody may have covered the lens */
#define SHAKE      0.3f     /* with such a mistake, small pixels: what it leaves on the edges of things is not motion */
#define PATCH      4        /* so many cells side by side, a smaller patch is not motion */
#define MOMENT_US  400000   /* "a moment ago": the older frame to compare with is at least this old */
#define FRESH_US   1000000  /* a cell that changed is fresh for so long */
#define HABIT_US   10000000 /* a changed cell that is not fresh for so long becomes a part of the room */
#define FOLLOW_US  10000000 /* the room follows slow changes, daylight, in about this time */
#define SHIFT      4.0f     /* a cell is brighter or darker than it was, levels */
#define LIGHT_PART 0.5f     /* so big a part of the cells is: the light has changed, and not something in the room */
#define SHARE      0.5f     /* in such a frame so big a part of the pattern in a cell must be new */
#define THICK      8        /* and so many cells of the 9 around it, a light change leaves only thin lines */
#define GLARE      60.0f    /* a white spot is new if the light does not explain so many levels of it */
#define THICK_MIN  8        /* so many such cells in the frame, fewer are not motion */
#define DARK_IN    10.0f    /* the brightest tenth of the frame is darker than this: nobody can be recognised */
#define DARK_OUT   20.0f    /* brighter than this: it can be seen again */

/* ---------- the small picture ---------- */

#define ONE    32           /* a level in the small picture */
#define BRIGHT (246 * ONE)  /* the sensor gives no more than 252: what is brighter looks the same */
#define BLACK  (4 * ONE)
#define COARSE 4            /* a rough picture is so many times smaller than the small one */
#define WINDOW 2            /* a cell is compared together with so many small pixels around it */

/* Makes the small picture a bit softer: in a sharp one every edge changes when the camera moves by a part of a pixel. */
static void soften(uint16_t *picture, int w, int h)
{
    for (int y = 0; y < h; y++) {
        uint16_t *p = picture + y * w;
        uint32_t before = p[0];
        for (int x = 0; x < w; x++) {
            const uint32_t here = p[x], next = p[x + 1 < w ? x + 1 : x];
            p[x] = (before + 2 * here + next + 2) / 4;
            before = here;
        }
    }
    for (int x = 0; x < w; x++) {
        uint16_t *p = picture + x;
        uint32_t before = p[0];
        for (int y = 0; y < h; y++) {
            const uint32_t here = p[y * w], next = p[(y + 1 < h ? y + 1 : y) * w];
            p[y * w] = (before + 2 * here + next + 2) / 4;
            before = here;
        }
    }
}

/* Green only: the sensor has the most of it, and in RGB565 it has the finest steps. */
static void make_small(motion_t *m, const uint16_t *frame)
{
    const int area = m->zoom * m->zoom;
    int count[256] = {0};
    for (int y = 0; y < m->h; y++) {
        uint32_t sum[MOTION_SIDE] = {0};
        for (int row = y * m->zoom; row < (y + 1) * m->zoom; row++) {
            const uint16_t *p = frame + row * m->width;
            for (int x = 0; x < m->w; x++) {
                for (int i = 0; i < m->zoom; i++) {
                    sum[x] += *p++ >> 5 & 0x3f;
                }
            }
        }
        for (int x = 0; x < m->w; x++) {
            uint32_t v = sum[x] * 4 * ONE / area;
            m->now[y * m->w + x] = v;
            count[v / ONE]++;
        }
    }
    int level = 255; /* the mean says less: with automatic exposure a black picture is not darker than a dim one */
    for (int brighter = count[level]; level > 0 && brighter < m->w * m->h / 10; brighter += count[level]) {
        level--;
    }
    m->light = level;
    soften(m->now, m->w, m->h);
}

/* ---------- two pictures in one cell ---------- */

/* A pixel that is too bright or black in one of the pictures may be anything beyond that limit: it counts only as far as
 * it cannot be explained. Otherwise a white shirt in front of a gray wall would be invisible. */
static float unexplained(float old, float now, float expected, float top, float bottom)
{
    if (old >= BRIGHT) {
        return now < top ? now - top : 0;
    }
    if (old <= BLACK) {
        return now > bottom ? now - bottom : 0;
    }
    if (now >= BRIGHT) {
        return expected < BRIGHT ? BRIGHT - expected : 0;
    }
    if (now <= BLACK) {
        return expected > BLACK ? BLACK - expected : 0;
    }
    return now - expected;
}

static bool is_clear(float v)
{
    return v > BLACK && v < BRIGHT;
}

/* other_light: the light of the room has changed. Then the shadows that were black and the lamps that were too bright say
 * nothing: a new light shows there what was not seen before. Only the pixels that are clear in both pictures count. If
 * there are too few, the share is -1 and the shift is what the light of the whole frame does not explain. */
static motion_change_t compare(const motion_t *m, const uint16_t *old, int cx, int cy, float gain, bool other_light)
{
    const int x0 = cx * MOTION_CELL - WINDOW < 0 ? 0 : cx * MOTION_CELL - WINDOW;
    const int y0 = cy * MOTION_CELL - WINDOW < 0 ? 0 : cy * MOTION_CELL - WINDOW;
    const int x1 = (cx + 1) * MOTION_CELL + WINDOW > m->w ? m->w : (cx + 1) * MOTION_CELL + WINDOW;
    const int y1 = (cy + 1) * MOTION_CELL + WINDOW > m->h ? m->h : (cy + 1) * MOTION_CELL + WINDOW;
    const int all = (x1 - x0) * (y1 - y0);
    float n = 0, a = 0, b = 0, aa = 0, ab = 0, bb = 0, sum_old = 0, sum_now = 0;
    for (int y = y0; y < y1; y++) {
        for (int x = x0; x < x1; x++) {
            const float p = old[y * m->w + x], q = m->now[y * m->w + x];
            sum_old += p;
            sum_now += q;
            if (is_clear(p) && is_clear(q)) {
                n++;
                a += p;
                b += q;
                aa += p * p;
                ab += p * q;
                bb += q * q;
            }
        }
    }
    motion_change_t c = {.shift = (sum_now - sum_old) / all / ONE, .share = 1};
    float add = 0;
    if (n > 0.3f * all) { /* otherwise too few to judge by, the gain of the whole frame is used */
        const float spread = aa / n - a / n * (a / n), together = ab / n - a / n * (b / n);
        gain = fminf(fmaxf(together / (spread + ONE * ONE), 0.2f), 4);
        add = b / n - gain * a / n;
    } else if (other_light) {
        c.shift = (sum_now - fminf(gain * sum_old, 252.0f * ONE * all)) / all / ONE;
        c.share = -1;
        return c;
    }
    const float top = gain * BRIGHT + add, bottom = gain * BLACK + add;
    float rest = 0;
    for (int y = y0; y < y1; y++) {
        for (int x = x0; x < x1; x++) {
            const float p = old[y * m->w + x], q = m->now[y * m->w + x];
            if (!other_light || (is_clear(p) && is_clear(q))) {
                const float d = unexplained(p, q, gain * p + add, top, bottom);
                rest += d * d;
            }
        }
    }
    c.left = sqrtf(rest / (other_light ? n : all)) / ONE;
    if (other_light) {
        c.share = c.left * ONE / sqrtf(fmaxf(bb / n - b / n * (b / n), ONE * ONE));
    }
    return c;
}

/* How sharp the picture is in a cell, levels from one small pixel to the next. */
static float sharpness(const motion_t *m, const uint16_t *picture, int cx, int cy)
{
    float sum = 0;
    int n = 0;
    for (int y = cy * MOTION_CELL - WINDOW; y < (cy + 1) * MOTION_CELL + WINDOW; y++) {
        for (int x = cx * MOTION_CELL - WINDOW; x < (cx + 1) * MOTION_CELL + WINDOW; x++) {
            if (x > 0 && y > 0 && x < m->w - 1 && y < m->h - 1) {
                const uint16_t *p = picture + y * m->w + x;
                const float across = (p[1] - p[-1]) / 2.0f, down = (p[m->w] - p[-m->w]) / 2.0f;
                sum += across * across + down * down;
                n++;
            }
        }
    }
    return sqrtf(sum / n) / ONE;
}

/* So much is left that the cell shows something else than in the old picture. */
static bool is_other(const motion_t *m, const uint16_t *old, int i, motion_change_t c)
{
    return c.share > SHARE && c.left > LEAST && c.left > TIMES * sqrtf(m->tremble[i]) &&
           c.left > SHAKE * sharpness(m, old, i % m->across, i / m->across);
}

/* ---------- the room ---------- */

static void copy_cell(motion_t *m, int cx, int cy, float part)
{
    for (int y = cy * MOTION_CELL; y < (cy + 1) * MOTION_CELL; y++) {
        for (int x = cx * MOTION_CELL; x < (cx + 1) * MOTION_CELL; x++) {
            uint16_t *room = &m->room[y * m->w + x];
            *room = lroundf(*room + part * ((float)m->now[y * m->w + x] - *room));
        }
    }
}

/* Where the cells are the same, the new picture is the room. Somewhere else somebody may stand in front of the room, and
 * what is behind him is only made brighter or darker. */
static void see_room_in_other_light(motion_t *m)
{
    const int count = m->across * m->down;
    uint32_t old = 1, now = 1;
    for (int i = 0; i < count; i++) {
        if (m->fresh_us[i] == MOTION_NEVER) {
            const int middle = (i / m->across * m->w + i % m->across) * MOTION_CELL + (m->w + 1) * (MOTION_CELL / 2);
            old += m->room[middle];
            now += m->now[middle];
        }
    }
    const float gain = (float)now / old;
    for (int i = 0; i < count; i++) {
        const int x0 = i % m->across * MOTION_CELL, y0 = i / m->across * MOTION_CELL;
        for (int y = y0; y < y0 + MOTION_CELL; y++) {
            for (int x = x0; x < x0 + MOTION_CELL; x++) {
                const int k = y * m->w + x;
                m->room[k] = m->fresh_us[i] == MOTION_NEVER ? m->now[k] : fminf(gain * m->room[k], BRIGHT);
            }
        }
    }
}

static void see_room_anew(motion_t *m)
{
    memcpy(m->room, m->now, sizeof(m->room));
    memcpy(m->before, m->now, sizeof(m->before));
    for (int i = 0; i < MOTION_CELLS * MOTION_CELLS; i++) {
        m->fresh_us[i] = MOTION_NEVER;
    }
    m->before_us = m->now_us;
    m->smeared_us = m->knocked_us = m->now_us - SMEAR_US;
}

static void begin(motion_t *m, int width, int height)
{
    motion_start(m);
    m->width = width;
    m->height = height;
    const int longest = width > height ? width : height;
    m->zoom = (longest + MOTION_SIDE - 1) / MOTION_SIDE;
    m->w = width / m->zoom;
    m->h = height / m->zoom;
    m->across = m->w / MOTION_CELL;
    m->down = m->h / MOTION_CELL;
    m->start_us = m->now_us;
}

void motion_start(motion_t *m)
{
    const int64_t now = m->now_us;
    memset(m, 0, sizeof(*m));
    m->now_us = now;
    m->state = MOTION_LEARNING;
}

/* ---------- the camera was pushed ---------- */

static float clamp(float v, float limit)
{
    return fminf(fmaxf(v, -limit), limit);
}

typedef struct {
    const uint16_t *pixels;
    int w, h;
} picture_t;

/* The pixel that is at x, y after the picture has moved by dx, dy. */
static float shifted_pixel(picture_t a, int x, int y, float dx, float dy)
{
    const float fx = fminf(fmaxf(x - dx, 0), a.w - 1.001f), fy = fminf(fmaxf(y - dy, 0), a.h - 1.001f);
    const int x0 = fx, y0 = fy;
    const uint16_t *p = a.pixels + y0 * a.w + x0;
    const float right = fx - x0, down = fy - y0;
    return (p[0] * (1 - right) + p[1] * right) * (1 - down) + (p[a.w] * (1 - right) + p[a.w + 1] * right) * down;
}

/* Makes the shift more exact, one step of the Lucas-Kanade method. The squares where much is left say little about the
 * shift: somebody may stand there. */
static void step_to_shift(picture_t old, picture_t now, float *dx, float *dy)
{
    float xx = 0, xy = 0, yy = 0, xd = 0, yd = 0;
    for (int y0 = 1; y0 < old.h - 1; y0 += MOTION_CELL) {
        for (int x0 = 1; x0 < old.w - 1; x0 += MOTION_CELL) {
            float cxx = 0, cxy = 0, cyy = 0, cxd = 0, cyd = 0, dd = 0;
            for (int y = y0; y < y0 + MOTION_CELL && y < old.h - 1; y++) {
                for (int x = x0; x < x0 + MOTION_CELL && x < old.w - 1; x++) {
                    const uint16_t *p = old.pixels + y * old.w + x;
                    const float q = now.pixels[y * old.w + x];
                    if (!is_clear(*p) || !is_clear(q)) {
                        continue;
                    }
                    const float gx = (p[1] - p[-1]) / 2.0f, gy = (p[old.w] - p[-old.w]) / 2.0f;
                    const float d = q - shifted_pixel(old, x, y, *dx, *dy);
                    cxx += gx * gx;
                    cxy += gx * gy;
                    cyy += gy * gy;
                    cxd += gx * d;
                    cyd += gy * d;
                    dd += d * d;
                }
            }
            const float weight = 1 / (1 + dd / (MOTION_CELL * MOTION_CELL * 25.0f * ONE * ONE));
            xx += weight * cxx;
            xy += weight * cxy;
            yy += weight * cyy;
            xd += weight * cxd;
            yd += weight * cyd;
        }
    }
    const float whole = xx * yy - xy * xy;
    if (whole > 1e-6f * xx * yy) { /* otherwise there is nothing in the room to measure a shift by */
        *dx = clamp(*dx - (yy * xd - xy * yd) / whole, (float)PUSH / MOTION_SIDE * old.w);
        *dy = clamp(*dy - (xx * yd - xy * xd) / whole, (float)PUSH / MOTION_SIDE * old.w);
    }
}

static picture_t smaller(picture_t a, uint16_t *place)
{
    const picture_t b = {place, a.w / COARSE, a.h / COARSE};
    for (int i = 0; i < b.w * b.h; i++) {
        uint32_t sum = 0;
        for (int k = 0; k < COARSE * COARSE; k++) {
            sum += a.pixels[(i / b.w * COARSE + k / COARSE) * a.w + i % b.w * COARSE + k % COARSE];
        }
        place[i] = sum / (COARSE * COARSE);
    }
    return b;
}

/* A door slams, and the camera on the shelf moves: every edge in the room changes. Finds how far the whole picture has
 * shifted, first roughly, and puts the room with this shift into m->pushed. Returns the shift, small pixels. */
static float push_room(motion_t *m)
{
    const picture_t room = {m->room, m->w, m->h}, now = {m->now, m->w, m->h};
    const picture_t rough_room = smaller(room, m->pushed);
    const picture_t rough_now = smaller(now, m->pushed + rough_room.w * rough_room.h);
    float dx = 0, dy = 0;
    for (int step = 0; step < PUSH_STEPS; step++) {
        step_to_shift(rough_room, rough_now, &dx, &dy);
    }
    dx *= COARSE;
    dy *= COARSE;
    for (int step = 0; step < PUSH_STEPS; step++) {
        step_to_shift(room, now, &dx, &dy);
    }
    for (int y = 0; y < m->h; y++) {
        for (int x = 0; x < m->w; x++) {
            m->pushed[y * m->w + x] = lroundf(shifted_pixel(room, x, y, dx, dy));
        }
    }
    return sqrtf(dx * dx + dy * dy);
}

/* Somebody knocks on the table, and the frame is smeared. Then the whole picture is less sharp, and not only the place where
 * somebody comes in. */
static bool is_smeared(motion_t *m)
{
    int sharp = 0, worse = 0;
    for (int i = 0; i < m->across * m->down; i++) {
        const float was = sharpness(m, m->room, i % m->across, i / m->across);
        if (was > LEAST / 2) {
            sharp++;
            worse += sharpness(m, m->now, i % m->across, i / m->across) < SMEARED * was;
        }
    }
    if (worse * 2 > sharp) {
        if (m->now_us - m->smeared_us >= CALM_US) {
            m->knocked_us = m->now_us;
        }
        m->smeared_us = m->now_us;
    }
    return m->now_us - m->smeared_us < CALM_US && m->now_us - m->knocked_us < SMEAR_US;
}

/* ---------- patches ---------- */

/* Leaves only the patches that are big enough and finds the biggest one. In m->moving: 1 a changed cell, 2 a cell of the
 * patch that is being counted, 3 a cell that counts. */
static void find_patches(motion_t *m)
{
    static const int8_t near[8][2] = {{1, 0}, {-1, 0}, {0, 1}, {0, -1}, {1, 1}, {1, -1}, {-1, 1}, {-1, -1}};
    int biggest = 0;
    m->cells = m->left = m->top = m->right = m->bottom = 0;
    for (int first = 0; first < m->across * m->down; first++) {
        if (m->moving[first] != 1) {
            continue;
        }
        int x0 = m->across, y0 = m->down, x1 = 0, y1 = 0, size = 0;
        bool more = true;
        m->moving[first] = 2;
        while (more) { /* the patch grows by its neighbours until there are none */
            more = false;
            for (int i = first; i < m->across * m->down; i++) {
                if (m->moving[i] != 2) {
                    continue;
                }
                const int x = i % m->across, y = i / m->across;
                for (int k = 0; k < 8; k++) {
                    const int nx = x + near[k][0], ny = y + near[k][1];
                    if (nx >= 0 && nx < m->across && ny >= 0 && ny < m->down && m->moving[ny * m->across + nx] == 1) {
                        m->moving[ny * m->across + nx] = 2;
                        more = true;
                    }
                }
            }
        }
        for (int i = first; i < m->across * m->down; i++) {
            if (m->moving[i] == 2) {
                const int x = i % m->across, y = i / m->across;
                x0 = x < x0 ? x : x0;
                x1 = x > x1 ? x : x1;
                y0 = y < y0 ? y : y0;
                y1 = y > y1 ? y : y1;
                size++;
            }
        }
        for (int i = first; i < m->across * m->down; i++) {
            if (m->moving[i] == 2) {
                m->moving[i] = size >= PATCH ? 3 : 0;
            }
        }
        if (size < PATCH) {
            continue;
        }
        m->cells += size;
        if (size > biggest) {
            const int cell = MOTION_CELL * m->zoom;
            biggest = size;
            m->left = x0 * cell;
            m->top = y0 * cell;
            m->right = (x1 + 1) * cell;
            m->bottom = (y1 + 1) * cell;
        }
    }
}

int motion_inside(const motion_t *m, int left, int top, int right, int bottom)
{
    const int cell = MOTION_CELL * m->zoom;
    int count = 0;
    for (int i = 0; m->cells && i < m->across * m->down; i++) {
        const int x = i % m->across * cell + cell / 2, y = i / m->across * cell + cell / 2;
        count += m->moving[i] && x >= left && x < right && y >= top && y < bottom;
    }
    return count;
}

/* ---------- the cells ---------- */

/* In m->moving: like the room; too white or black to say; white, and not because of the light; not like the room; and not
 * like a moment ago. */
enum { SAME, UNKNOWN, GLARING, OTHER, CHANGED };

/* Another light changes the pattern a bit everywhere and more on the borders between two things that it does not reach
 * alike. A push of the camera blurs the edges of things. Those are thin lines, and a person is not: only the cells inside
 * a thick patch have changed. A white shirt can be too bright to compare, then its edge is thick together with it. */
static void drop_thin(motion_t *m)
{
    const int count = m->across * m->down;
    for (int i = 0; i < count; i++) {
        int changed = 0;
        for (int k = 0; k < 9; k++) {
            const int x = i % m->across + k % 3 - 1, y = i / m->across + k / 3 - 1;
            if (x >= 0 && x < m->across && y >= 0 && y < m->down) {
                const int kind = m->moving[y * m->across + x] & 7;
                changed += kind == CHANGED || kind == GLARING;
            }
        }
        m->moving[i] |= m->moving[i] == CHANGED && changed < THICK ? 8 : 0; /* the neighbours still need it */
    }
    int thick = 0;
    for (int i = 0; i < count; i++) {
        thick += m->moving[i] == CHANGED;
    }
    for (int i = 0; i < count; i++) {
        m->moving[i] = m->moving[i] & 8 || (m->moving[i] == CHANGED && thick < THICK_MIN) ? OTHER : m->moving[i];
    }
}

/* Returns false if the frame says nothing. */
static bool look_at_cells(motion_t *m, float gain, bool other_light)
{
    const int count = m->across * m->down;
    int other = 0;
    for (int i = 0; i < count; i++) {
        motion_change_t *c = &m->change[i];
        if (other_light) {
            *c = compare(m, m->room, i % m->across, i / m->across, gain, true);
        }
        if (is_other(m, m->room, i, *c)) {
            m->moving[i] = OTHER;
        } else if (c->share >= 0) {
            m->moving[i] = SAME;
        } else {
            m->moving[i] = c->shift > GLARE ? GLARING : UNKNOWN;
        }
        other += m->moving[i] == OTHER;
    }
    if (other < PATCH) {
        return true;
    }
    if (!other_light && is_smeared(m)) {
        return false;
    }
    const bool pushed = !other_light && push_room(m) > PUSHED;
    for (int i = 0; i < count; i++) {
        if (m->moving[i] != OTHER) {
            continue;
        }
        const int cx = i % m->across, cy = i / m->across;
        if (!other_light) {
            const motion_change_t c = compare(m, m->pushed, cx, cy, gain, false);
            if (!is_other(m, m->pushed, i, c)) {
                m->change[i] = c;
                m->moving[i] = SAME;
                continue;
            }
        }
        if (is_other(m, m->before, i, compare(m, m->before, cx, cy, other_light ? gain : 1, other_light))) {
            m->moving[i] = CHANGED;
        }
    }
    if (other_light || pushed) {
        drop_thin(m);
    }
    return true;
}

/* ---------- a frame ---------- */

static bool is_dark(const motion_t *m)
{
    return m->light < (m->state == MOTION_DARK ? DARK_OUT : DARK_IN);
}

/* How much brighter the whole frame has become, as a factor. */
static float whole_gain(const motion_t *m)
{
    uint32_t old = 0, now = 0;
    for (int i = 0; i < m->w * m->h; i++) {
        old += m->room[i];
        now += m->now[i];
    }
    return old ? fminf(fmaxf((float)now / old, 0.2f), 4) : 1;
}

bool motion_frame(motion_t *m, const uint16_t *frame, int width, int height, int64_t time_us)
{
    const int64_t passed = m->width ? time_us - m->now_us : 0;
    m->now_us = time_us;
    const bool first = m->width != width || m->height != height;
    if (first) {
        begin(m, width, height);
    }
    make_small(m, frame);
    const bool was_dark = m->state == MOTION_DARK;
    memset(m->moving, 0, sizeof(m->moving));
    m->cells = m->left = m->top = m->right = m->bottom = 0;
    if (is_dark(m)) {
        m->state = MOTION_DARK;
        return false;
    }
    if (first || was_dark) {
        see_room_anew(m);
        m->state = m->measured ? MOTION_WATCHING : MOTION_LEARNING;
        m->start_us = time_us;
        m->frames = 1;
        return false;
    }
    m->frames++;

    motion_change_t *const change = m->change;
    const int count = m->across * m->down;
    const float gain = whole_gain(m);
    int shifted = 0;
    for (int i = 0; i < count; i++) {
        change[i] = compare(m, m->room, i % m->across, i / m->across, gain, false);
        shifted += fabsf(change[i].shift) > SHIFT;
    }

    const bool other_light = shifted > LIGHT_PART * count;
    if (other_light && !m->measured) {
        see_room_anew(m); /* looks at the room from the beginning */
        m->frames = 1;
        return false;
    }
    if (!m->measured) {
        for (int i = 0; i < count; i++) {
            m->tremble[i] += (change[i].left * change[i].left - m->tremble[i]) / (m->frames - 1);
            copy_cell(m, i % m->across, i / m->across, 1.0f / m->frames);
        }
        m->measured = time_us - m->start_us >= LEARN_US && m->frames >= LEARN_MIN;
        m->state = m->measured ? MOTION_WATCHING : MOTION_LEARNING;
        return false;
    }

    m->state = other_light ? MOTION_LIGHT : MOTION_WATCHING;
    if (!look_at_cells(m, gain, other_light)) {
        memset(m->moving, 0, sizeof(m->moving));
        return false;
    }
    const bool quiet = other_light && !memchr(m->moving, CHANGED, count); /* nobody moved: this is how the room looks now */
    for (int i = 0; i < count; i++) {
        const bool fresh = m->fresh_us[i] != MOTION_NEVER && time_us - m->fresh_us[i] < FRESH_US;
        if (m->moving[i] == SAME || (quiet && !fresh)) {
            m->fresh_us[i] = MOTION_NEVER;
        } else if (m->moving[i] == CHANGED) {
            m->fresh_us[i] = time_us;
        } else if (m->fresh_us[i] == MOTION_NEVER) {
            m->fresh_us[i] = time_us - FRESH_US; /* not like the room, but it did not change just now */
        }
    }
    if (other_light) {
        see_room_in_other_light(m);
    }
    const float follow = fminf((float)passed / FOLLOW_US, 1);
    for (int i = 0; i < count; i++) {
        const int cx = i % m->across, cy = i / m->across;
        if (m->fresh_us[i] == MOTION_NEVER) {
            m->moving[i] = 0;
            if (!other_light) {
                m->tremble[i] += follow * (change[i].left * change[i].left - m->tremble[i]);
                copy_cell(m, cx, cy, follow);
            }
        } else {
            m->moving[i] = time_us - m->fresh_us[i] < FRESH_US;
            if (time_us - m->fresh_us[i] >= HABIT_US) {
                copy_cell(m, cx, cy, 1);
            }
        }
    }
    if (other_light || time_us - m->before_us >= MOMENT_US) {
        memcpy(m->before, m->now, sizeof(m->before));
        m->before_us = time_us;
    }
    find_patches(m);
    return m->cells > 0;
}
