/*
 * EmbryoRT - supervisor.
 *
 * A medical device cannot lose its acquisition pipeline because an
 * inference worker died. The supervisor watches the scorer's heartbeat
 * and restarts it, counting faults. The acquisition process is not
 * involved and does not notice.
 */
#include "common/embryo.h"

#include <errno.h>
#include <fcntl.h>
#include <pthread.h>
#include <signal.h>
#include <spawn.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

extern char **environ;

static int env_int(const char *name, int fallback)
{
    const char *v = getenv(name);
    return v && *v ? atoi(v) : fallback;
}

static pid_t spawn_scorer(void)
{
    posix_spawn_file_actions_t fa;
    char *argv[] = { "scorer", NULL };
    pid_t pid = -1;
    int rc;

    posix_spawn_file_actions_init(&fa);
    rc = posix_spawn(&pid, "/proc/boot/scorer", &fa, NULL, argv, environ);
    posix_spawn_file_actions_destroy(&fa);

    if (rc != 0) {
        fprintf(stderr, "SUP spawn failed: %s\n", strerror(rc));
        return -1;
    }
    return pid;
}

int main(void)
{
    shm_t *s = NULL;
    int fd = -1;
    int timeout_ms = env_int("EMBRYORT_WATCHDOG_MS", 2000);
    int run_ms = env_int("EMBRYORT_SUP_RUN_MS", 12000);
    uint64_t last_hb = 0;
    int64_t last_change = now_ns();
    pid_t child;
    int restarts = 0;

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
        perror("supervisor: shm");
        return 1;
    }

    child = spawn_scorer();
    printf("SUP started scorer pid=%d timeout_ms=%d\n", (int)child,
           timeout_ms);
    fflush(stdout);

    /* The supervisor is part of the safety layer, not of the AI load:
     * it runs above the workers but below acquisition. */
    {
        struct sched_param sp = { .sched_priority = 10 };
        pthread_setschedparam(pthread_self(), SCHED_FIFO, &sp);
    }

    int64_t start = now_ns();
    int64_t grace_until = start + (int64_t)timeout_ms * 2 * 1000000LL;

    while ((now_ns() - start) / 1000000LL < run_ms) {
        uint64_t hb = s->heartbeat;

        if (hb != last_hb) {
            last_hb = hb;
            last_change = now_ns();
        } else if ((now_ns() - last_change) / 1000000LL > timeout_ms &&
                   now_ns() > grace_until) {
            printf("SUP FAULT: heartbeat stalled %d ms, restarting\n",
                   timeout_ms);
            fflush(stdout);

            if (child > 0)
                kill(child, SIGKILL);
            if (child > 0)
                waitpid(child, NULL, 0);

            s->stats.scorer_faults++;
            restarts++;
            s->stats.supervisor_restarts = (uint64_t)restarts;

            /* The injected fault is one-shot: the restarted worker comes
             * back clean, which is what a real recovery looks like. */
            setenv("EMBRYORT_SCORE_CRASH_AFTER", "0", 1);
            child = spawn_scorer();
            last_change = now_ns();
            printf("SUP restarted scorer pid=%d restarts=%d\n", (int)child,
                   restarts);
            fflush(stdout);
        }

        usleep(100000);
    }

    printf("SUP_DONE restarts=%d faults=%llu\n", restarts,
           (unsigned long long)s->stats.scorer_faults);
    fflush(stdout);
    return 0;
}
