/*
 * EmbryoRT - deterministic time-lapse monitoring for IVF incubators.
 *
 * Shared definitions between the acquisition resource manager, the scoring
 * worker, the supervisor and the reporting tool.
 *
 * Everything that crosses a process boundary lives in this header, because
 * the whole point of the project is that the boundary is explicit and
 * measurable.
 */
#ifndef EMBRYORT_EMBRYO_H
#define EMBRYORT_EMBRYO_H

#include <stdint.h>
#include <stddef.h>

#define EMBRYORT_SHM_NAME   "/embryort_frames"
#define EMBRYORT_MAGIC      0x454D4252u   /* "EMBR" */
#define EMBRYORT_VERSION    2u

#define FRAME_W             96
#define FRAME_H             96
#define FRAME_BYTES         (FRAME_W * FRAME_H)

#define RING_FRAMES         64
#define RING_MASK           (RING_FRAMES - 1)

/* Acquisition cadence used by the demo. A real incubator scans every
 * 5-20 minutes; the demo scales it down so the run fits in a video. */
#define DEFAULT_PERIOD_MS   200

/* A deadline is considered missed when the frame lands later than this
 * fraction of the period. Half a period is the point where the slot is
 * lost for practical purposes: the next frame is already due. */
#define MISS_FRACTION_NUM   1
#define MISS_FRACTION_DEN   10

/* Jitter histogram bounds, microseconds. Coarse on purpose: the demo runs
 * under emulation where microsecond claims would be dishonest. */
#define HIST_BUCKETS        9
extern const uint32_t hist_bounds_us[HIST_BUCKETS];

typedef struct {
    uint64_t seq;
    int64_t  planned_ns;   /* absolute monotonic deadline          */
    int64_t  actual_ns;    /* when the frame was actually captured */
    int64_t  jitter_ns;    /* actual - planned                     */
    uint32_t flags;        /* FRAME_FLAG_*                         */
    uint32_t score;        /* filled by the scorer, 0..100         */
    uint32_t stage;        /* developmental stage, 0..4            */
    uint32_t _pad;
    uint8_t  pixels[FRAME_BYTES];
} frame_t;

#define FRAME_FLAG_MISSED   0x1u
#define FRAME_FLAG_STALE    0x2u   /* ring slot reused before scoring */

typedef struct {
    uint64_t frames_captured;
    uint64_t frames_missed;
    uint64_t jitter_sum_ns;
    uint64_t jitter_max_ns;
    uint64_t hist[HIST_BUCKETS];

    uint64_t scorer_runs;
    uint64_t scorer_faults;
    uint64_t supervisor_restarts;

    int64_t  started_ns;
    int64_t  last_frame_ns;
    uint32_t period_ms;
    uint32_t rt_enabled;      /* 0 = control build, 1 = real-time build */
    uint64_t magic_seq;       /* bumped on every capture loop iteration */

    /* Latency = actual - planned. Its minimum is the fixed cost of the
     * timer tick; jitter is the spread above that floor (max - min). */
    uint64_t jitter_min_ns;
    uint32_t tick_ns;         /* ClockPeriod() at start of the run      */
    uint32_t done;            /* capture loop finished, stats are final */
} stats_t;

/* Resource-manager commands on /dev/embryo/ctl. */
#define DCMD_EMBRYO_STATS   __DIOF(_DCMD_MISC, 1, stats_t)
#define DCMD_EMBRYO_RELEASE __DION(_DCMD_MISC, 2)

/* Per-frame latency samples kept for exact percentiles. */
#define MAX_SAMPLES         8192

typedef struct {
    uint32_t magic;
    uint32_t version;
    uint32_t period_ms;
    uint32_t rt_enabled;
    volatile uint64_t head;        /* frames written, monotonic */
    volatile uint64_t scored;      /* frames scored, monotonic  */
    volatile uint64_t heartbeat;   /* scorer liveness           */
    stats_t  stats;
    int32_t  latency_us[MAX_SAMPLES];
    frame_t  frames[RING_FRAMES];
} shm_t;

/* --- synthetic specimen ------------------------------------------------
 *
 * The demo has no camera. Frames are generated procedurally so the
 * pipeline is reproducible on any machine: same sequence number, same
 * pixels. The generator models a cleavage sequence (1 -> 2 -> 4 -> 8
 * cells -> blastocyst) with acquisition noise.
 */
void embryo_generate(frame_t *f, uint64_t seq, uint32_t period_ms);

/* --- baseline scorer ---------------------------------------------------
 *
 * Deliberately simple and explainable: symmetry, compactness, edge
 * density. It is a placeholder for the CNN from the dissertation, behind
 * the same interface: image in, 0..100 out, plus the stage estimate.
 */
uint32_t embryo_score(const frame_t *f, uint32_t *stage_out);

/* --- helpers ----------------------------------------------------------- */
int64_t now_ns(void);
const char *stage_name(uint32_t stage);

#endif /* EMBRYORT_EMBRYO_H */
