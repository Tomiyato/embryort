/*
 * EmbryoRT - scoring worker.
 *
 * Runs at ordinary priority on purpose. In a real incubator this is where
 * the CNN from the dissertation would live: seconds of compute per frame,
 * unpredictable memory access, occasional model reload. The project's
 * claim is that this load must never move the acquisition deadline, and
 * the demo measures exactly that.
 */
#include "common/embryo.h"

#include <errno.h>
#include <fcntl.h>
#include <pthread.h>
#include <sched.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>

static int env_int(const char *name, int fallback)
{
    const char *v = getenv(name);
    return v && *v ? atoi(v) : fallback;
}

int main(void)
{
    shm_t *s = NULL;
    int fd = -1;
    int delay_ms = env_int("EMBRYORT_SCORE_DELAY_MS", 0);
    int crash_after = env_int("EMBRYORT_SCORE_CRASH_AFTER", 0);
    uint64_t last = 0;
    int local_runs = 0;

    /* Ordinary priority: exactly what a model inference thread gets. */
    struct sched_param sp = { .sched_priority = 0 };
    pthread_setschedparam(pthread_self(), SCHED_OTHER, &sp);

    printf("SCORER starting\n");
    fflush(stdout);

    /* The ring may exist before it is sized, or not exist yet at all:
     * retry until the mapping is real instead of dying on the race. */
    for (int i = 0; i < 600; i++) {
        struct stat st;

        fd = shm_open(EMBRYORT_SHM_NAME, O_RDWR, 0666);
        if (fd < 0) {
            usleep(10000);
            continue;
        }
        if (fstat(fd, &st) != 0 || (size_t)st.st_size < sizeof(shm_t)) {
            close(fd);
            usleep(10000);
            continue;
        }
        s = mmap(NULL, sizeof(shm_t), PROT_READ | PROT_WRITE,
                 MAP_SHARED, fd, 0);
        close(fd);
        if (s != MAP_FAILED)
            break;
        s = NULL;
        usleep(10000);
    }
    if (!s) {
        perror("scorer: shm");
        return 1;
    }

    printf("SCORER started delay_ms=%d crash_after=%d\n", delay_ms,
           crash_after);
    fflush(stdout);

    for (;;) {
        uint64_t head = s->head;
        uint64_t idx = head ? head - 1 : 0;
        frame_t *f;

        s->heartbeat++;

        if (head == 0 || head == last) {
            usleep(5000);
            continue;
        }

        f = &s->frames[idx & RING_MASK];
        last = head;

        if (delay_ms > 0)
            usleep((useconds_t)delay_ms * 1000);

        uint32_t stage = 0;
        uint32_t score = embryo_score(f, &stage);
        f->score = score;
        f->stage = stage;

        s->scored = head;
        s->stats.scorer_runs++;
        local_runs++;

        printf("SCORE seq=%llu score=%u stage=%s\n",
               (unsigned long long)f->seq, score, stage_name(stage));
        fflush(stdout);

        if (crash_after > 0 && local_runs >= crash_after) {
            printf("SCORER simulated fault after %d frames\n", crash_after);
            fflush(stdout);
            raise(SIGSEGV);
        }
    }
}
