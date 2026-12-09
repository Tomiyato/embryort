/*
 * EmbryoRT - background load generator.
 *
 * Stands in for everything else that shares the box: the imaging UI, a
 * model reload, log shipping, whatever. It is deliberately ordinary
 * priority, so on QNX it can never outrank the acquisition thread.
 */
#include <pthread.h>
#include <sched.h>
#include <stdio.h>
#include <stdlib.h>
#include <unistd.h>

static volatile int g_stop;

static void *burn(void *arg)
{
    volatile double x = (double)(long)arg;
    while (!g_stop) {
        for (int i = 0; i < 100000; i++)
            x = x * 1.0000001 + 0.5;
        if (x > 1e12)
            x = 1.0;
    }
    return NULL;
}

int main(void)
{
    int n = 3;
    const char *v = getenv("EMBRYORT_STRESS_THREADS");
    if (v && *v)
        n = atoi(v);
    if (n < 1)
        n = 1;
    if (n > 16)
        n = 16;

    struct sched_param sp = { .sched_priority = 0 };
    pthread_setschedparam(pthread_self(), SCHED_OTHER, &sp);

    printf("STRESS starting %d threads\n", n);
    fflush(stdout);

    for (int i = 0; i < n; i++) {
        pthread_t t;
        if (pthread_create(&t, NULL, burn, (void *)(long)(i + 1)) != 0) {
            perror("pthread_create");
            return 1;
        }
        pthread_detach(t);
    }

    /* Run long enough to cover both scenarios; the init script kills us. */
    sleep(120);
    g_stop = 1;
    printf("STRESS done\n");
    fflush(stdout);
    return 0;
}
