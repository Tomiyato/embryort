# Codelab: keep a camera on schedule with QNX 8.0

In this codelab you boot a small QNX 8.0 image, measure how punctual a
camera loop is under heavy CPU load, write your own client for a QNX
resource manager, and then break the timing on purpose to find out what
was protecting it.

**You will learn how to:**

* build QNX programs with `qcc` and a bootable image with `mkifs`;
* write a periodic loop that does not drift;
* query a QNX resource manager with `devctl()`;
* tell scheduling *policy* and *priority* apart, by experiment.

**You need:** basic C and a Linux shell. No QNX experience and no
hardware: everything runs in QEMU.

**Time:** about an hour, plus the SDP download. One demo run takes a
little over a minute.

The sample outputs below come from real runs on QEMU 8.2.2 without KVM.
Your numbers will differ; each **Check** says what has to match.

---

## Step 0 - Set up

1. Get the free non-commercial QNX license and install QNX SDP 8.0 by
   following
   <https://qnx.software/en/developers/get-started/qnx-everywhere>.
2. On a Linux host (Ubuntu 24.04 in WSL2 works), install the tools:

   ```sh
   sudo apt install git make python3 python3-matplotlib qemu-system-x86
   ```

   `python3-matplotlib` is optional. It only draws the chart.
3. Get the code and load the SDP environment. Adjust the path if your
   SDP is not in `~/qnx800`:

   ```sh
   git clone https://github.com/Tomiyato/embryort.git
   cd embryort
   source ~/qnx800/qnxsdp-env.sh
   qcc --version
   ```

**Check:** the last command prints the compiler version:

```text
Toolchain:  gcc	Version:  12.2.0
```

Run `source` again in every new terminal. **All commands from here on
start in the `embryort` folder.**

## Step 1 - Build the programs and the boot image

```sh
make -C src
file src/capture
```

**Check:** there are no warnings, and `file` names the QNX loader,
`ldqnx-64.so.2`. These are QNX programs; they will not run on Linux.

```text
src/capture: ELF 64-bit LSB pie executable, x86-64, ... interpreter /usr/lib/ldqnx-64.so.2 ...
```

| Program | Job | Scheduling |
|---|---|---|
| `capture` | the camera loop and the `/dev/embryo/ctl` driver | `SCHED_FIFO`, priority 20 |
| `scorer` | analyses frames, crashes once on purpose | ordinary, priority 10 |
| `supervisor` | restarts the scorer when its heartbeat stops | `SCHED_FIFO`, priority 10 |
| `stress` | six threads that burn CPU | ordinary, priority 10 |
| `report` | asks `capture` for its statistics and prints them | ordinary, priority 10 |

Now pack the kernel, the programs and the demo script into one bootable
file:

```sh
(cd images && rm -f embryort.ifs && \
 mkifs -r "$QNX_TARGET/x86_64:$QNX_TARGET/x86_64/boot/sys:$QNX_TARGET" \
       embryort.build embryort.ifs)
ls -l images/embryort.ifs
```

**Check:** the file is about 3.8 MB. `mkifs` prints nothing when it
succeeds. `rm -f` matters: if `mkifs` fails, it leaves the old image in
place and you would test yesterday's code.

You will repeat these two commands after every change. Below they are
called **rebuild**.

Open `images/embryort.build`. It is the whole system: a startup program,
the `procnto` kernel, a serial driver, a shell, a few libraries and our
five programs.

## Step 2 - Run it

```sh
python3 host/run_demo.py --ifs images/embryort.ifs
```

The script boots the image in QEMU and runs the same programs twice,
under the same load. In `rt` the camera thread has real-time scheduling;
in `nonrt` it has the same scheduling as everything else.

```text
[rt] frames=300 missed=0 latency min/p99/max=643/900/1637us jitter=994us result=PASS
[nonrt] frames=300 missed=115 latency min/p99/max=8722/19768/21777us jitter=13055us result=FAIL
...
OVERALL: PASS
```

**Check:** `rt` has `missed=0` and the last line is `OVERALL: PASS`.

`nonrt ... result=FAIL` is expected. It is the control run, and it is
supposed to miss deadlines.

The numbers mean:

* **latency** - how long after its planned time the camera thread
  really ran;
* **missed** - frames with latency above 10 ms, which is 10% of the
  100 ms period;
* **jitter** - largest latency minus smallest.

Now open `out/jitter.png`. The top panel is `rt`, the bottom one is
`nonrt`, and the dashed line is the deadline. Look at the worst frames,
not the average: a camera that is late once is still late.

## Step 3 - See how it works

### A loop that does not drift

A common first version sleeps for one period after each frame. Every
delay then pushes all later frames back. `src/capture.c` computes each
wake-up from the start time instead:

```c
deadline_ns = t0 + (int64_t)n * (int64_t)period_ms * 1000000LL;
/* ... convert to struct timespec ts ... */
clock_nanosleep(CLOCK_MONOTONIC, TIMER_ABSTIME, &ts, NULL);
```

`TIMER_ABSTIME` means "wake me *at* this time", not "after this long".
If frame 7 is late, frame 8 is still planned for the right moment.

### A driver that is an ordinary process

On QNX, a driver can be a normal program. `capture` puts a name in the
file system and answers messages sent to it:

```c
iofunc_func_init(_RESMGR_CONNECT_NFUNCS, &connect_funcs,
                 _RESMGR_IO_NFUNCS, &io_funcs);
io_funcs.devctl = io_devctl;    /* our handler; the rest stay default */

resmgr_attach(dpp, &rattr, "/dev/embryo/ctl", _FTYPE_ANY, 0,
              &connect_funcs, &io_funcs, &attr);
```

This is a *resource manager*. When another process calls `open()` or
`devctl()` on that path, the kernel delivers a message to `capture`, and
`io_devctl()` writes the reply.

The reply is where this project had a real bug. The data goes right
after the output header, so the macro needs the header itself:

```c
void *data = _DEVCTL_DATA(msg->o);   /* correct */
void *data = _DEVCTL_DATA(msg);      /* compiles, points at the wrong memory */
```

With the second line the client gets a successful reply full of wrong
numbers. Keep this in mind when you write your own driver.

**Check:** you can answer this: why does a late frame 7 not make frame 8
late? (Because frame 8's wake-up time is computed from `t0`, not from
frame 7.)

## Step 4 - Write your own client

Now talk to the driver yourself while it is running. Create
`src/peek.c`:

```c
/* peek: ask the capture driver for live statistics over devctl. */
#include "common/embryo.h"

#include <devctl.h>
#include <errno.h>
#include <fcntl.h>
#include <stdio.h>
#include <string.h>
#include <unistd.h>

int main(void)
{
    stats_t st;
    int fd = open("/dev/embryo/ctl", O_RDONLY);

    if (fd < 0) {
        perror("open /dev/embryo/ctl");
        return 1;
    }
    for (int i = 0; i < 5; i++) {
        /* devctl() returns the error code; it does not set errno. */
        int rc = devctl(fd, DCMD_EMBRYO_STATS, &st, sizeof st, NULL);
        if (rc != EOK) {
            fprintf(stderr, "devctl: %s\n", strerror(rc));
            return 1;
        }
        printf("PEEK frames=%llu missed=%llu worst_us=%llu\n",
               (unsigned long long)st.frames_captured,
               (unsigned long long)st.frames_missed,
               (unsigned long long)(st.jitter_max_ns / 1000));
        fflush(stdout);
        sleep(1);
    }
    close(fd);
    return 0;
}
```

1. Compile it:

   ```sh
   (cd src && qcc -O2 -Wall -Wextra -D_QNX_SOURCE -I. -o peek peek.c)
   ```

2. Add it to the image. Append this line to `images/embryort.build`:

   ```text
   /proc/boot/peek=../src/peek
   ```

3. Start it during the first scenario. In `images/start.sh`, find the
   **first** line that says only `report` and add a line above it:

   ```sh
   peek &
   report
   ```

4. Rebuild, run the demo, and look at the console log:

   ```sh
   python3 host/run_demo.py --ifs images/embryort.ifs
   grep -a PEEK out/serial.log
   ```

**Check:** you see five lines, and `frames` grows by about 10 per
second, one frame every 100 ms:

```text
PEEK frames=67 missed=0 worst_us=1637
PEEK frames=77 missed=0 worst_us=1637
PEEK frames=88 missed=0 worst_us=1637
PEEK frames=98 missed=0 worst_us=1637
PEEK frames=108 missed=0 worst_us=1637
```

The result is still `OVERALL: PASS`. Your client asked the driver
questions in the middle of the run, and the camera kept its schedule.

## Step 5 - Break it: policy or priority?

The `rt` camera differs from the `nonrt` one in two ways: its policy is
`SCHED_FIFO`, and its priority is 20 instead of 10. Which one protects
the deadline? Write down your guess, then test it.

### Experiment A: remove both

In `images/start.sh`, in the **first** scenario, change
`EMBRYORT_RT=1` to:

```sh
export EMBRYORT_RT=0
```

Rebuild and run.

**Check:** the result is now `OVERALL: FAIL`, because neither scenario
is real-time any more:

```text
[nonrt] frames=300 missed=126 latency min/p99/max=8795/19871/21833us ...
[nonrt] frames=300 missed=97 latency min/p99/max=8843/13078/19865us ...
FAIL  rt scenario present in the log - no report with mode=rt
```

### Experiment B: keep SCHED_FIFO, lower the priority

Change the same place to:

```sh
export EMBRYORT_RT=1
export EMBRYORT_PRIO=10
```

Rebuild and run.

**Check:** the camera is `SCHED_FIFO` again, and it still misses
deadlines:

```text
[rt] frames=300 missed=96 latency min/p99/max=8796/12904/13961us jitter=5165us result=FAIL
```

### What happened

**Priority protects the deadline, not the policy name.** QNX always runs
the ready thread with the highest priority. At 20, the camera preempts
the workers as soon as its timer fires. At 10, it has to queue behind
other threads of priority 10, and `SCHED_FIFO` does not let it jump that
queue. The policy only decides how threads of *equal* priority take
turns.

You can see the queue in the numbers. The smallest latency jumps from
about 0.6 ms to almost 9 ms, which is roughly two turns of the default
4 ms QNX timeslice.

Before you go on, undo the experiment: set `EMBRYORT_RT=1` and delete
the `EMBRYORT_PRIO` line.

## Step 6 - Make the analysis heavier

In a real device, the scorer would be a neural network, and the next
model is always bigger. Simulate that. In `src/common/embryo.c`, add one
line at the very start of the body of `embryo_score()`:

```c
for (volatile uint32_t i = 0; i < 100000000u; i++) { }
```

Rebuild, run, and compare `scorer_runs` with your earlier run:

```sh
grep -a -E "^(mode|missed|scorer_runs)=" out/serial.log
```

**Check:** `scorer_runs` in `rt` drops, and `missed` in `rt` is still 0.
In our runs:

| | `rt` scored | `rt` missed | `nonrt` scored | `nonrt` missed |
|---|---|---|---|---|
| original scorer | 232 | 0 / 300 | 244 | 102 / 300 |
| heavier scorer | 74 | 0 / 300 | 34 | 229 / 300 |

With real-time scheduling the analysis got slower and the camera did
not. Without it, a heavier model made the camera worse too.

To plug in a real model, replace the body of `embryo_score()` and keep
its signature:

```c
uint32_t embryo_score(const frame_t *f, uint32_t *stage_out);
```

Keep the scorer at ordinary priority. If one frame takes longer than
`EMBRYORT_WATCHDOG_MS` (1500 ms in `start.sh`), raise that value too, or
the supervisor will treat the slow model as a dead one.

## Final self-check

Go back to the original code. This discards your edits to the files in
`images` and `src`, but keeps `src/peek.c`:

```sh
git checkout -- images src
```

Rebuild, then let the script grade the run:

```sh
python3 host/run_demo.py --ifs images/embryort.ifs
echo $?
```

An exit code of `0`
means that the real-time run missed nothing, its jitter and worst
latency are at least twice as low as in the control run, the statistics
came through the driver, and the scorer recovered from its crash.

## If something goes wrong

| You see | Cause and fix |
|---|---|
| `make: qcc: No such file or directory` | The SDP environment is not loaded. Run `source ~/qnx800/qnxsdp-env.sh` in this terminal. |
| `Host file '../src/peek' not available` | `mkifs` cannot find a program listed in `embryort.build`. Compile it first, then rebuild. |
| Your change has no effect | You are booting an old image. Delete `images/embryort.ifs` and rebuild. |
| `'EOK' undeclared` | Add `#include <errno.h>`. |
| `qemu-system-x86_64 not found in PATH` | Install `qemu-system-x86`. |
| `matplotlib not installed, skipped the image` | Only the chart is missing. Grading still works. |
| `rt` misses a few deadlines in the unmodified demo | The host is busy. Without KVM, QEMU is an ordinary program, and its delays look like guest latency. Close heavy programs and run again. |
| `demo did not finish` | The script prints the last 40 console lines. Look there for the first error. On a slow host, add `--timeout 400`. |

## Where to go next

* Add a second command to the driver, for example one that resets the
  statistics. Start from `DCMD_EMBRYO_RELEASE` in
  `src/common/embryo.h`.
* Give `peek` priority 30 and make it burn CPU. What happens to the
  camera, and what does that say about choosing priorities?
* Replace `embryo_generate()` with a real camera and repeat the
  measurement on a board. Numbers from an emulator show the behaviour,
  not the speed of real hardware.
