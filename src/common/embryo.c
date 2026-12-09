/*
 * EmbryoRT - synthetic specimen generator and baseline scorer.
 *
 * There is no camera in the demo. Everything below is deterministic:
 * frame N is byte-identical on every machine, which is what makes the
 * timing measurements and the codelab self-checks reproducible.
 */
#include "embryo.h"

#include <math.h>
#include <string.h>
#include <time.h>

/* ---------------------------------------------------------------- rng -- */

const uint32_t hist_bounds_us[HIST_BUCKETS] = {
    50, 100, 250, 500, 1000, 2500, 5000, 20000, 100000
};

static uint64_t rng_next(uint64_t *s)
{
    uint64_t x = *s;
    x ^= x >> 12;
    x ^= x << 25;
    x ^= x >> 27;
    *s = x;
    return x * 0x2545F4914F6CDD1DULL;
}

static double rng_unit(uint64_t *s)
{
    return (double)(rng_next(s) >> 11) / 9007199254740992.0;
}

static double rng_range(uint64_t *s, double lo, double hi)
{
    return lo + (hi - lo) * rng_unit(s);
}

/* ------------------------------------------------------------ specimen -- */

/*
 * Stage model: a cleavage sequence. Each stage lasts 16 frames in the
 * demo. The geometry is stable for a given (stage, cell index), so the
 * video shows cells sitting still and then dividing, not random blinking.
 */
static uint32_t stage_for_seq(uint64_t seq)
{
    uint64_t s = seq / 16;
    return s > 4 ? 4 : (uint32_t)s;
}

static uint32_t cells_for_stage(uint32_t stage)
{
    static const uint32_t n[5] = { 1, 2, 4, 8, 16 };
    return n[stage];
}

static void draw_cell(uint8_t *px, double cx, double cy, double r,
                      double amp, uint64_t *noise)
{
    int x0 = (int)(cx - 3.0 * r), x1 = (int)(cx + 3.0 * r);
    int y0 = (int)(cy - 3.0 * r), y1 = (int)(cy + 3.0 * r);
    double inv2s2 = 1.0 / (2.0 * r * r);

    if (x0 < 0) x0 = 0;
    if (y0 < 0) y0 = 0;
    if (x1 >= FRAME_W) x1 = FRAME_W - 1;
    if (y1 >= FRAME_H) y1 = FRAME_H - 1;

    for (int y = y0; y <= y1; y++) {
        for (int x = x0; x <= x1; x++) {
            double dx = x - cx, dy = y - cy;
            double g = exp(-(dx * dx + dy * dy) * inv2s2);
            /* Slight granularity inside the cell body: real embryos are
             * not smooth blobs, and the scorer should not rely on it. */
            double n = 0.85 + 0.30 * rng_unit(noise);
            int v = px[y * FRAME_W + x] + (int)(amp * g * n);
            px[y * FRAME_W + x] = (uint8_t)(v > 255 ? 255 : v);
        }
    }
}

void embryo_generate(frame_t *f, uint64_t seq, uint32_t period_ms)
{
    uint64_t rng = 0x9E3779B97F4A7C15ULL ^ (seq * 0xBF58476D1CE4E5B9ULL);
    uint32_t stage = stage_for_seq(seq);
    uint32_t ncells = cells_for_stage(stage);
    double t = (double)(seq % 16) / 16.0;   /* progress inside the stage */

    (void)period_ms;

    memset(f->pixels, 0, FRAME_BYTES);
    f->seq = seq;
    f->stage = stage;

    /* Background: dark field with sensor noise. */
    for (int i = 0; i < FRAME_BYTES; i++)
        f->pixels[i] = (uint8_t)(18 + (rng_next(&rng) % 14));

    /* A faint halo around the specimen, as in bright-field imaging. */
    for (int y = 0; y < FRAME_H; y++) {
        for (int x = 0; x < FRAME_W; x++) {
            double dx = x - FRAME_W / 2.0, dy = y - FRAME_H / 2.0;
            double d = sqrt(dx * dx + dy * dy);
            if (d < 38.0) {
                double g = 0.35 * (1.0 - d / 38.0);
                f->pixels[y * FRAME_W + x] =
                    (uint8_t)(f->pixels[y * FRAME_W + x] + 40 * g);
            }
        }
    }

    if (stage < 4) {
        /* Cleavage: cells sit on a small ring and separate slightly as
         * the stage progresses. */
        double base_r = 7.5 - 0.6 * stage;
        for (uint32_t c = 0; c < ncells; c++) {
            double a = 2.0 * 3.14159265358979 * (double)c / (double)ncells;
            double ring = 9.0 + 3.0 * t + 2.0 * stage;
            double cx = FRAME_W / 2.0 + ring * cos(a);
            double cy = FRAME_H / 2.0 + ring * sin(a);
            draw_cell(f->pixels, cx, cy, base_r, 150.0 + 6.0 * c, &rng);
        }
    } else {
        /* Blastocyst: a large trophectoderm ring with a darker cavity. */
        double r_out = 34.0 + 2.0 * t;
        for (int y = 0; y < FRAME_H; y++) {
            for (int x = 0; x < FRAME_W; x++) {
                double dx = x - FRAME_W / 2.0, dy = y - FRAME_H / 2.0;
                double d = sqrt(dx * dx + dy * dy);
                if (d < r_out && d > r_out - 7.0) {
                    double g = 1.0 - fabs(d - (r_out - 3.5)) / 3.5;
                    int v = f->pixels[y * FRAME_W + x] + (int)(170 * g);
                    f->pixels[y * FRAME_W + x] =
                        (uint8_t)(v > 255 ? 255 : v);
                } else if (d <= r_out - 7.0) {
                    int v = f->pixels[y * FRAME_W + x] + 22;
                    f->pixels[y * FRAME_W + x] =
                        (uint8_t)(v > 255 ? 255 : v);
                }
            }
        }
        /* Inner cell mass: a compact bright clump. */
        draw_cell(f->pixels, FRAME_W / 2.0 - 4.0, FRAME_H / 2.0 + 3.0,
                  6.0, 120.0, &rng);
    }

    f->score = 0;
    f->flags = 0;
}

/* --------------------------------------------------------------- scorer -- */

#define FG_THRESHOLD 70

typedef struct {
    int label;
    int x0, y0, x1, y1;
    int area;
} component_t;

/*
 * Connected components on the foreground mask, 8-connectivity, explicit
 * stack. Returns the number of components and fills the top-8 by area.
 * The image is 96x96, so a fixed stack of FRAME_BYTES ints is enough.
 */
static int components(const uint8_t *fg, component_t *out, int max_out)
{
    static int stack[FRAME_BYTES];
    static uint8_t seen[FRAME_BYTES];
    int ncomp = 0;

    memset(seen, 0, sizeof seen);
    memset(out, 0, (size_t)max_out * sizeof *out);

    for (int i = 0; i < FRAME_BYTES; i++) {
        if (!fg[i] || seen[i])
            continue;

        int sp = 0;
        stack[sp++] = i;
        seen[i] = 1;

        component_t c = { .label = ncomp, .x0 = FRAME_W, .y0 = FRAME_H,
                          .x1 = -1, .y1 = -1, .area = 0 };

        while (sp > 0) {
            int p = stack[--sp];
            int x = p % FRAME_W, y = p / FRAME_W;

            c.area++;
            if (x < c.x0) c.x0 = x;
            if (y < c.y0) c.y0 = y;
            if (x > c.x1) c.x1 = x;
            if (y > c.y1) c.y1 = y;

            for (int dy = -1; dy <= 1; dy++) {
                for (int dx = -1; dx <= 1; dx++) {
                    int nx = x + dx, ny = y + dy;
                    if (nx < 0 || ny < 0 || nx >= FRAME_W || ny >= FRAME_H)
                        continue;
                    int q = ny * FRAME_W + nx;
                    if (fg[q] && !seen[q]) {
                        seen[q] = 1;
                        stack[sp++] = q;
                    }
                }
            }
        }

        if (ncomp < max_out)
            out[ncomp] = c;
        ncomp++;
    }

    /* insertion sort by area, descending: only the first max_out are kept */
    for (int i = 0; i < ncomp && i < max_out; i++) {
        for (int j = i + 1; j < ncomp && j < max_out; j++) {
            if (out[j].area > out[i].area) {
                component_t tmp = out[i];
                out[i] = out[j];
                out[j] = tmp;
            }
        }
    }
    return ncomp;
}

uint32_t embryo_score(const frame_t *f, uint32_t *stage_out)
{
    static uint8_t fg[FRAME_BYTES];
    component_t comp[64];
    int ncomp;
    int mass = 0;
    int sym_num = 0;

    for (int i = 0; i < FRAME_BYTES; i++) {
        fg[i] = f->pixels[i] > FG_THRESHOLD ? 1 : 0;
        mass += fg[i];
    }

    if (mass < 20) {
        if (stage_out) *stage_out = 0;
        return 0;
    }

    /* Symmetry: compare the foreground mask with its mirror image. */
    for (int y = 0; y < FRAME_H; y++) {
        for (int x = 0; x < FRAME_W / 2; x++) {
            int a = fg[y * FRAME_W + x];
            int b = fg[y * FRAME_W + (FRAME_W - 1 - x)];
            sym_num += (a == b);
        }
    }
    double symmetry = (double)sym_num / (FRAME_W / 2 * FRAME_H);

    ncomp = components(fg, comp, 64);

    /* Compactness of the dominant component: area over bounding box. */
    double compact = 0.0;
    if (ncomp > 0 && comp[0].area > 0) {
        int w = comp[0].x1 - comp[0].x0 + 1;
        int h = comp[0].y1 - comp[0].y0 + 1;
        compact = (double)comp[0].area / (double)(w * h);
    }

    /* Fragmentation: share of foreground mass outside the largest blob. */
    double frag = 0.0;
    if (ncomp > 1 && comp[0].area > 0) {
        int rest = mass - comp[0].area;
        frag = (double)rest / (double)mass;
        if (frag > 1.0) frag = 1.0;
    }

    /* Stage estimate from the dominant blob geometry, not from the
     * generator's own label: the scorer must not cheat. */
    uint32_t stage = 0;
    double fill = (double)mass / (double)FRAME_BYTES;
    if (fill > 0.20)
        stage = 4;
    else if (ncomp >= 8)
        stage = 3;
    else if (ncomp >= 4)
        stage = 2;
    else if (ncomp >= 2)
        stage = 1;

    if (stage_out) *stage_out = stage;

    double s = 100.0 * (0.40 * symmetry + 0.35 * compact +
                        0.25 * (1.0 - frag));
    if (s < 0) s = 0;
    if (s > 100) s = 100;
    return (uint32_t)(s + 0.5);
}

/* -------------------------------------------------------------- helpers -- */

int64_t now_ns(void)
{
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (int64_t)ts.tv_sec * 1000000000LL + ts.tv_nsec;
}

const char *stage_name(uint32_t stage)
{
    static const char *names[] = { "1-cell", "2-cell", "4-cell",
                                   "8-cell", "blastocyst" };
    return stage < 5 ? names[stage] : "unknown";
}
