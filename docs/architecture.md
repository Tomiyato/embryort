# Architecture

## The clinical setting

Time-lapse incubators (EmbryoScope, Geri, MIRI) keep embryos at 37 C,
5% CO2 and photograph them on a fixed schedule for up to six days. The
resulting sequences feed morphokinetic models: t2, t3, t5, the duration
of each cleavage, the interval between them. Those features are defined
in hours, but they are computed from frame timestamps, and the models
were trained on sequences with a known cadence.

Two failure modes matter:

* **drift** - the interval slowly stretches because the scheduler is
  fair rather than deterministic;
* **a missed frame** - the cleavage event falls into a gap, and the
  timing feature is interpolated or lost.

Neither is visible in the image. Both corrupt the score.

## Why a real-time kernel

The acquisition path is small: wake on a deadline, grab a frame, stamp
it, publish it. The competing load is large and unpredictable: model
inference, a model reload, JPEG encoding, log shipping, a UI.

On a general-purpose kernel the acquisition thread competes with that
load for CPU. The scheduler is fair, so a busy inference thread is
entitled to its share, and the camera thread waits. A collector or a
page fault makes the delay unbounded. On QNX the acquisition thread has
a fixed priority above every other thread in the system, its deadlines
are absolute, and the microkernel makes preemption a constant-time
operation. The heavy thread still runs - it just never runs *instead*
of the deadline.

The demo makes this measurable rather than rhetorical: identical code,
identical load, two scheduling policies, published numbers.

## Components

```
            +---------------------------+
            |  capture (SCHED_FIFO 20)  |
            |  /dev/embryo/ctl          |
            |  absolute deadlines       |
            +-------------+-------------+
                          | frame ring (POSIX shm, seqlock-style publish)
                          v
+----------------+   +----------------+   +------------------+
| scorer         |   | supervisor     |   | stress           |
| SCHED_OTHER    |   | heartbeat 2 s  |   | SCHED_OTHER      |
| 0..n ms/frame  |   | restart, count |   | N busy threads   |
+----------------+   +----------------+   +------------------+
                          |
                          v
                    +-----------+
                    | report    |
                    | counters  |
                    +-----------+
```

### capture

* Creates the shared ring and attaches `/dev/embryo/ctl`
  (`resmgr_attach`, `iofunc_*`, custom `devctl`).
* Computes absolute deadlines on `CLOCK_MONOTONIC`:
  `t0 + n * period`. No relative sleeps, so a late wake-up never shifts
  the following deadlines.
* Stamps `actual_ns` **before** generating the frame, so image work is
  not charged to the acquisition latency.
* Publishes the frame with a release barrier, then bumps `head`.

### scorer

* Ordinary priority. Reads the newest frame, computes the score, writes
  it back.
* Optional `EMBRYORT_SCORE_DELAY_MS` simulates a heavier model, and
  `EMBRYORT_SCORE_CRASH_AFTER` makes it die on purpose.
* This is the seam where the dissertation's CNN goes. The interface is
  `uint32_t score(const frame_t *, uint32_t *stage)`.

### supervisor

* Watches `heartbeat`; a stall longer than `EMBRYORT_WATCHDOG_MS`
  (default 2000) means the worker is gone.
* Kills and respawns it with `posix_spawn`, increments fault counters.
* The acquisition process is untouched: a crashed inference worker is a
  restart, not an outage.

### report

* Reads the counters and the ring, prints a human table and a
  machine-readable block.
* Tries the resource-manager `devctl` path first, falls back to shared
  memory if the RM has already exited.

## What is measured, and what is not

Measured per frame: planned deadline, actual capture time, jitter,
misses (jitter > 10% of the period), histogram, and scorer health.

Not measured: image quality, model accuracy, power. The demo is about
the timing contract; the scorer is intentionally simple so nobody
mistakes a good score for a good model.

## Emulation honesty

The numbers come from QEMU. Absolute jitter depends on the host and on
whether KVM is available; the codelab says so, and the report prints the
mode. The claim the demo supports is the *ratio* between the two
scheduling policies under identical load, not a microsecond figure for
real hardware.

## Production path

1. Replace the synthetic generator with a V4L2/GigE capture driver
   behind the same `frame_t` interface.
2. Replace the baseline scorer with the dissertation model, exported to
   ONNX or TensorRT, still at ordinary priority.
3. Add a persistent frame store (QNX filesystem + fsync policy) and a
   second watchdog on the store.
4. Validate on a Raspberry Pi 5 or an x86 board with a real camera; the
   timing harness does not change.
