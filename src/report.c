/*
 * EmbryoRT - reporting tool.
 *
 * Turns the counters into something a judge (or a lab engineer) can read:
 * frames, misses, jitter distribution, scorer health, sample scores.
 *
 * The last block is machine-readable; host/run_demo.py parses it and
 * decides PASS/FAIL. That is also how the codelab grades itself.
 */
#include "common/embryo.h"

#include <devctl.h>
#include <errno.h>
#include <fcntl.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <unistd.h>

static int cmp_i32(const void *a, const void *b)
{
    int32_t x = *(const int32_t *)a, y = *(const int32_t *)b;
    return (x > y) - (x < y);
}

static const char *mode_name(uint32_t rt)
{
    return rt ? "rt" : "nonrt";
}

int main(void)
{
    shm_t *s;
    int fd;
    stats_t st;
    int have_devctl = 0;

    /* Ask the acquisition resource manager for its counters, the normal
     * QNX way: open the device node and send a devctl. Poll until the
     * capture loop reports done, then release it so it can exit. */
    for (int tries = 0; tries < 300; tries++) {
        fd = open("/dev/embryo/ctl", O_RDONLY);
        if (fd >= 0)
            break;
        usleep(100000);
    }
    if (fd >= 0) {
        for (int tries = 0; tries < 1200; tries++) {
            int rc = devctl(fd, DCMD_EMBRYO_STATS, &st, sizeof st, NULL);
            if (rc != EOK) {
                fprintf(stderr, "devctl(DCMD_EMBRYO_STATS): %s\n", strerror(rc));
                break;
            }
            if (st.done) {
                have_devctl = 1;
                break;
            }
            usleep(100000);
        }
        devctl(fd, DCMD_EMBRYO_RELEASE, NULL, 0, NULL);
        close(fd);
    } else {
        perror("open /dev/embryo/ctl");
    }

    fd = shm_open(EMBRYORT_SHM_NAME, O_RDWR, 0666);
    if (fd < 0) {
        perror("shm_open");
        return 1;
    }
    s = mmap(NULL, sizeof(shm_t), PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0);
    close(fd);
    if (s == MAP_FAILED) {
        perror("mmap");
        return 1;
    }

    if (!have_devctl)
        memcpy(&st, &s->stats, sizeof st);

    if (s->magic != EMBRYORT_MAGIC) {
        fprintf(stderr, "bad shm magic\n");
        return 1;
    }

    uint64_t total = st.frames_captured;
    uint64_t mean_us = total ? (st.jitter_sum_ns / total) / 1000 : 0;
    uint64_t max_us = st.jitter_max_ns / 1000;
    uint64_t min_us = total ? st.jitter_min_ns / 1000 : 0;
    uint64_t spread_us = max_us - min_us;

    /* Exact percentiles from the per-frame samples. */
    static int32_t sorted[MAX_SAMPLES];
    uint64_t ns = total < MAX_SAMPLES ? total : MAX_SAMPLES;
    memcpy(sorted, s->latency_us, ns * sizeof sorted[0]);
    qsort(sorted, ns, sizeof sorted[0], cmp_i32);
    int64_t p50_us = ns ? sorted[(ns - 1) / 2] : 0;
    int64_t p99_us = ns ? sorted[(ns * 99 + 99) / 100 - 1] : 0;

    /* Sample scores from the ring. */
    uint64_t head = s->head;
    uint64_t n = head < RING_FRAMES ? head : RING_FRAMES;
    uint64_t score_sum = 0, score_n = 0, scored = 0;

    for (uint64_t i = 0; i < n; i++) {
        const frame_t *f = &s->frames[(head - n + i) & RING_MASK];
        if (f->score > 0) {
            score_sum += f->score;
            score_n++;
        }
    }
    for (uint64_t i = 0; i < n; i++) {
        const frame_t *f = &s->frames[(head - n + i) & RING_MASK];
        if (f->score > 0)
            scored++;
    }

    printf("\n=== EmbryoRT report ===\n");
    printf("mode:            %s\n", mode_name(s->rt_enabled));
    printf("period:          %u ms\n", s->period_ms);
    printf("frames captured: %llu\n", (unsigned long long)total);
    printf("deadline misses: %llu\n", (unsigned long long)st.frames_missed);
    printf("timer tick:      %u us\n", st.tick_ns / 1000);
    printf("latency min:     %llu us   (floor set by the timer tick)\n",
           (unsigned long long)min_us);
    printf("latency p50:     %lld us\n", (long long)p50_us);
    printf("latency p99:     %lld us\n", (long long)p99_us);
    printf("latency max:     %llu us\n", (unsigned long long)max_us);
    printf("jitter (max-min): %llu us\n", (unsigned long long)spread_us);
    printf("stats source:    %s\n",
           have_devctl ? "devctl /dev/embryo/ctl" : "shared memory (fallback)");
    printf("scorer runs:     %llu\n", (unsigned long long)st.scorer_runs);
    printf("scorer faults:   %llu\n", (unsigned long long)st.scorer_faults);
    printf("restarts:        %llu\n", (unsigned long long)st.supervisor_restarts);
    if (score_n)
        printf("score mean:      %llu (last %llu frames in ring)\n",
               (unsigned long long)(score_sum / score_n),
               (unsigned long long)score_n);

    printf("\nlast frames:\n");
    printf("  seq   planned_ms   actual_ms   jitter_us  score  stage\n");
    for (uint64_t i = (n > 5 ? n - 5 : 0); i < n; i++) {
        const frame_t *f = &s->frames[(head - n + i) & RING_MASK];
        printf("  %-5llu %-13lld %-11lld %-10lld %-6u %s\n",
               (unsigned long long)f->seq,
               (long long)(f->planned_ns / 1000000),
               (long long)(f->actual_ns / 1000000),
               (long long)(f->jitter_ns / 1000),
               f->score, stage_name(f->stage));
    }

    printf("\nEMBRYORT_REPORT\n");
    printf("mode=%s\n", mode_name(s->rt_enabled));
    printf("period_ms=%u\n", s->period_ms);
    printf("frames=%llu\n", (unsigned long long)total);
    printf("missed=%llu\n", (unsigned long long)st.frames_missed);
    printf("tick_us=%u\n", st.tick_ns / 1000);
    printf("latency_min_us=%llu\n", (unsigned long long)min_us);
    printf("latency_mean_us=%llu\n", (unsigned long long)mean_us);
    printf("latency_p50_us=%lld\n", (long long)p50_us);
    printf("latency_p99_us=%lld\n", (long long)p99_us);
    printf("latency_max_us=%llu\n", (unsigned long long)max_us);
    printf("jitter_us=%llu\n", (unsigned long long)spread_us);
    printf("scorer_runs=%llu\n", (unsigned long long)st.scorer_runs);
    printf("scorer_faults=%llu\n", (unsigned long long)st.scorer_faults);
    printf("restarts=%llu\n", (unsigned long long)st.supervisor_restarts);
    printf("scored_frames=%llu\n", (unsigned long long)scored);
    if (score_n)
        printf("score_mean=%llu\n", (unsigned long long)(score_sum / score_n));
    printf("devctl_path=%d\n", have_devctl);
    printf("RESULT %s\n", st.frames_missed == 0 ? "PASS" : "FAIL");
    fflush(stdout);
    return 0;
}
