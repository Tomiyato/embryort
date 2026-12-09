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

#define DCMD_EMBRYO_STATS __DIOT(_DCMD_MISC, 1, stats_t)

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

    fd = open("/dev/embryo/ctl", O_RDONLY);
    if (fd >= 0) {
        if (devctl(fd, DCMD_EMBRYO_STATS, &st, sizeof st, NULL) == EOK)
            have_devctl = 1;
        close(fd);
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

    /* p99 upper bound from the histogram: coarse but honest. */
    uint64_t p99_us = 0, acc = 0;
    for (int i = 0; i < HIST_BUCKETS; i++) {
        acc += st.hist[i];
        if (total && acc * 100 >= total * 99) {
            p99_us = hist_bounds_us[i];
            break;
        }
    }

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
        if (f->seq + 1 == head)
            ;
    }
    for (uint64_t i = 0; i < n; i++) {
        const frame_t *f = &s->frames[(head - n + i) & RING_MASK];
        if (f->flags == 0 && f->score > 0)
            scored++;
    }

    printf("\n=== EmbryoRT report ===\n");
    printf("mode:            %s\n", mode_name(s->rt_enabled));
    printf("period:          %u ms\n", s->period_ms);
    printf("frames captured: %llu\n", (unsigned long long)total);
    printf("deadline misses: %llu\n", (unsigned long long)st.frames_missed);
    printf("jitter mean:     %llu us\n", (unsigned long long)mean_us);
    printf("jitter p99:      <= %llu us\n", (unsigned long long)p99_us);
    printf("jitter max:      %llu us\n", (unsigned long long)max_us);
    printf("scorer runs:     %llu\n", (unsigned long long)st.scorer_runs);
    printf("scorer faults:   %llu\n", (unsigned long long)st.scorer_faults);
    printf("restarts:        %llu\n", (unsigned long long)st.supervisor_restarts);
    if (score_n)
        printf("score mean:      %llu (%llu frames)\n",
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
    printf("jitter_mean_us=%llu\n", (unsigned long long)mean_us);
    printf("jitter_p99_us=%llu\n", (unsigned long long)p99_us);
    printf("jitter_max_us=%llu\n", (unsigned long long)max_us);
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
