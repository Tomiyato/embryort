/*
 * EmbryoRT - acquisition resource manager.
 *
 * Owns the camera cadence and the frame ring. Exposes a device node
 * (/dev/embryo/ctl) so other processes ask for statistics through the
 * normal QNX resource-manager path instead of reading shared memory
 * behind the driver's back.
 *
 * The interesting part is the loop: absolute deadlines on
 * CLOCK_MONOTONIC, SCHED_FIFO when EMBRYORT_RT=1, and a per-frame
 * measurement of how far the actual capture landed from the deadline.
 */
#include "common/embryo.h"

#include <sys/neutrino.h>
#include <sys/iofunc.h>
#include <sys/dispatch.h>
#include <sys/mman.h>

#include <devctl.h>
#include <errno.h>
#include <fcntl.h>
#include <pthread.h>
#include <sched.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

static shm_t *g_shm;
static volatile int g_stop;
static volatile int g_released;   /* report has read the final stats */

/* ------------------------------------------------------------- shm ---- */

static shm_t *shm_create(int reset)
{
    int fd;

    if (reset)
        shm_unlink(EMBRYORT_SHM_NAME);

    fd = shm_open(EMBRYORT_SHM_NAME, O_RDWR | O_CREAT, 0666);
    if (fd < 0) {
        perror("shm_open");
        return NULL;
    }

    if (ftruncate(fd, sizeof(shm_t)) != 0) {
        perror("ftruncate");
        close(fd);
        return NULL;
    }

    void *p = mmap(NULL, sizeof(shm_t), PROT_READ | PROT_WRITE,
                   MAP_SHARED, fd, 0);
    close(fd);
    if (p == MAP_FAILED) {
        perror("mmap");
        return NULL;
    }

    shm_t *s = p;
    memset(s, 0, sizeof *s);
    s->magic = EMBRYORT_MAGIC;
    s->version = EMBRYORT_VERSION;
    return s;
}

/* ------------------------------------------------- resource manager ---- */

static int io_devctl(resmgr_context_t *ctp, io_devctl_t *msg,
                     iofunc_ocb_t *ocb)
{
    int status = iofunc_devctl_default(ctp, msg, ocb);
    if (status != _RESMGR_DEFAULT)
        return status;

    void *data = _DEVCTL_DATA(msg->o);

    switch (msg->i.dcmd) {
    case DCMD_EMBRYO_STATS:
        memcpy(data, &g_shm->stats, sizeof(stats_t));
        memset(&msg->o, 0, sizeof msg->o);
        msg->o.nbytes = sizeof(stats_t);
        return _RESMGR_PTR(ctp, &msg->o, sizeof msg->o + sizeof(stats_t));
    case DCMD_EMBRYO_RELEASE:
        g_released = 1;
        memset(&msg->o, 0, sizeof msg->o);
        return _RESMGR_PTR(ctp, &msg->o, sizeof msg->o);
    default:
        return EINVAL;
    }
}

static void *rm_thread(void *arg)
{
    dispatch_t *dpp;
    resmgr_io_funcs_t io_funcs;
    resmgr_connect_funcs_t connect_funcs;
    iofunc_attr_t attr;
    resmgr_attr_t rattr;
    resmgr_context_t *ctp;

    (void)arg;

    dpp = dispatch_create();
    if (!dpp) {
        perror("dispatch_create");
        return NULL;
    }

    memset(&rattr, 0, sizeof rattr);
    rattr.nparts_max = 1;
    rattr.msg_max_size = 2048;

    iofunc_func_init(_RESMGR_CONNECT_NFUNCS, &connect_funcs,
                     _RESMGR_IO_NFUNCS, &io_funcs);
    iofunc_attr_init(&attr, S_IFCHR | 0666, NULL, 0);
    io_funcs.devctl = io_devctl;

    if (resmgr_attach(dpp, &rattr, "/dev/embryo/ctl", _FTYPE_ANY, 0,
                      &connect_funcs, &io_funcs, &attr) < 0) {
        perror("resmgr_attach");
        return NULL;
    }

    ctp = resmgr_context_alloc(dpp);
    if (!ctp) {
        perror("resmgr_context_alloc");
        return NULL;
    }

    printf("CAPTURE rm: /dev/embryo/ctl attached\n");
    fflush(stdout);

    while (!g_stop) {
        ctp = resmgr_block(ctp);
        if (!ctp) {
            perror("resmgr_block");
            break;
        }
        resmgr_handler(ctp);
    }
    return NULL;
}

/* ------------------------------------------------------ acquisition ---- */

static void hist_add(int64_t jitter_ns)
{
    uint64_t us = (uint64_t)(jitter_ns < 0 ? 0 : jitter_ns / 1000);
    int b = HIST_BUCKETS - 1;

    for (int i = 0; i < HIST_BUCKETS; i++) {
        if (us < hist_bounds_us[i]) {
            b = i;
            break;
        }
    }
    g_shm->stats.hist[b]++;
}

static int env_int(const char *name, int fallback)
{
    const char *v = getenv(name);
    return v && *v ? atoi(v) : fallback;
}

int main(void)
{
    pthread_t rm_tid;
    int period_ms = env_int("EMBRYORT_PERIOD_MS", DEFAULT_PERIOD_MS);
    int rt = env_int("EMBRYORT_RT", 1);
    int run_frames = env_int("EMBRYORT_RUN_FRAMES", 0);
    int verbose = env_int("EMBRYORT_VERBOSE", 1);
    int prio = env_int("EMBRYORT_PRIO", 20);
    int reset = env_int("EMBRYORT_RESET", 0);
    int64_t t0, deadline_ns;
    uint64_t n = 0;

    if (period_ms < 10)
        period_ms = 10;

    g_shm = shm_create(reset);
    if (!g_shm)
        return 1;

    g_shm->period_ms = (uint32_t)period_ms;
    g_shm->rt_enabled = (uint32_t)rt;
    g_shm->stats.period_ms = (uint32_t)period_ms;
    g_shm->stats.rt_enabled = (uint32_t)rt;
    g_shm->stats.jitter_min_ns = UINT64_MAX;

    {
        /* The timer tick sets the floor of every wake-up latency. Record it
         * so the report can separate the fixed tick cost from jitter. */
        struct _clockperiod cp;
        if (ClockPeriod(CLOCK_REALTIME, NULL, &cp, 0) == 0)
            g_shm->stats.tick_ns = (uint32_t)cp.nsec;
        printf("CAPTURE tick_us=%u\n", g_shm->stats.tick_ns / 1000);
    }

    if (rt) {
        struct sched_param sp = { .sched_priority = prio };
        if (pthread_setschedparam(pthread_self(), SCHED_FIFO, &sp) != 0)
            perror("pthread_setschedparam(SCHED_FIFO)");
        if (mlockall(MCL_CURRENT | MCL_FUTURE) != 0)
            perror("mlockall");
        printf("CAPTURE mode=rt prio=%d period_ms=%d\n", prio, period_ms);
    } else {
        printf("CAPTURE mode=nonrt period_ms=%d\n", period_ms);
    }
    fflush(stdout);

    if (pthread_create(&rm_tid, NULL, rm_thread, NULL) != 0) {
        perror("pthread_create");
        return 1;
    }

    /* Let the resource manager attach before the first deadline. */
    usleep(20000);

    g_shm->stats.started_ns = now_ns();
    t0 = g_shm->stats.started_ns + (int64_t)period_ms * 1000000LL;

    while (!g_stop && (run_frames == 0 || (int)n < run_frames)) {
        struct timespec ts;
        int64_t actual;
        int64_t jitter;
        frame_t *f;

        deadline_ns = t0 + (int64_t)n * (int64_t)period_ms * 1000000LL;
        ts.tv_sec = (time_t)(deadline_ns / 1000000000LL);
        ts.tv_nsec = (long)(deadline_ns % 1000000000LL);

        int rc = clock_nanosleep(CLOCK_MONOTONIC, TIMER_ABSTIME, &ts, NULL);
        if (rc != 0 && rc != EINTR) {
            fprintf(stderr, "clock_nanosleep: %s\n", strerror(rc));
            break;
        }

        actual = now_ns();
        jitter = actual - deadline_ns;

        f = &g_shm->frames[n & RING_MASK];
        f->seq = n;
        f->planned_ns = deadline_ns;
        f->actual_ns = actual;
        f->jitter_ns = jitter;
        f->flags = 0;
        f->score = 0;
        embryo_generate(f, n, (uint32_t)period_ms);

        uint64_t miss_ns = (uint64_t)period_ms * 1000000ULL *
                           MISS_FRACTION_NUM / MISS_FRACTION_DEN;
        if (jitter > (int64_t)miss_ns) {
            f->flags |= FRAME_FLAG_MISSED;
            g_shm->stats.frames_missed++;
        }

        hist_add(jitter);
        g_shm->stats.frames_captured++;
        g_shm->stats.jitter_sum_ns += (uint64_t)(jitter < 0 ? 0 : jitter);
        if ((uint64_t)jitter > g_shm->stats.jitter_max_ns)
            g_shm->stats.jitter_max_ns = (uint64_t)jitter;
        if (jitter >= 0 && (uint64_t)jitter < g_shm->stats.jitter_min_ns)
            g_shm->stats.jitter_min_ns = (uint64_t)jitter;
        if (n < MAX_SAMPLES)
            g_shm->latency_us[n] = (int32_t)(jitter / 1000);
        g_shm->stats.last_frame_ns = actual;
        g_shm->stats.magic_seq = n;

        __sync_synchronize();
        g_shm->head = n + 1;

        if (verbose)
            printf("CAP seq=%llu jitter_us=%lld%s\n",
                   (unsigned long long)n, (long long)(jitter / 1000),
                   (f->flags & FRAME_FLAG_MISSED) ? " MISSED" : "");
        if (verbose)
            fflush(stdout);

        n++;
    }

    printf("CAPTURE_DONE frames=%llu missed=%llu\n",
           (unsigned long long)g_shm->stats.frames_captured,
           (unsigned long long)g_shm->stats.frames_missed);
    fflush(stdout);

    /* Stay attached until the report has read the final counters through
     * /dev/embryo/ctl (DCMD_EMBRYO_RELEASE), or give up after 10 s. The
     * resource-manager thread dies with the process. */
    __sync_synchronize();
    g_shm->stats.done = 1;
    for (int i = 0; i < 1000 && !g_released; i++)
        usleep(10000);
    printf("CAPTURE_EXIT released=%d\n", g_released);
    fflush(stdout);
    return 0;
}
