# Codelab: a deterministic acquisition loop on QNX 8.0

You will build a small QNX 8.0 image that acquires frames on an exact
cadence, measure the jitter under CPU load, and then break the
guarantee on purpose by switching the acquisition thread to ordinary
scheduling. The last step is the point: the difference between the two
runs is what a real-time kernel buys you.

Time: 60-90 minutes. Hardware: none, QEMU is enough.

The self-check at the end is the same one CI uses.

---

## Step 0 - Get the toolchain

1. Create a myQNX account and request the free non-commercial license
   at <https://www.qnx.com/products/everywhere/>. The license is
   deposited into the myQNX License Manager; accept it and deploy it to
   your own account.
2. Download QNX Software Center (Linux or Windows host) from
   <https://www.qnx.com/download/group.html?programid=29178> and
   install QNX SDP 8.0 from it.
3. On a Linux host:

```sh
source ~/qnx800/qnxsdp-env.sh
qcc --version
```

Check: `qcc --version` prints the 8.0 toolchain banner.

## Step 1 - Build the binaries

```sh
cd embryort/src
make
ls -l capture scorer supervisor report stress
```

Check: five executables, no warnings.

## Step 2 - Build the boot image

```sh
cd ../images
mkifs -r "$QNX_TARGET/x86_64:$QNX_TARGET/x86_64/boot/sys:$QNX_TARGET" \
      embryort.build embryort.ifs
```

Check: `embryort.ifs` exists and `mkifs` reports a nonzero image size.

## Step 3 - Run the real-time scenario

```sh
cd ..
python3 host/run_demo.py --ifs images/embryort.ifs
```

The harness boots QEMU, waits for the boot script, and parses the two
reports. In the `rt` scenario the acquisition thread runs `SCHED_FIFO`
above the scorer and the stress threads.

Check: `missed=0` for the `rt` scenario, latency stays under the
deadline line (10% of the period), and both reports say
`stats source: devctl /dev/embryo/ctl`.

Read the latency lines carefully. `latency min` is the floor set by
the timer tick (`timer tick: 1000 us`); `jitter (max-min)` is the spread
above it. They answer different questions.

## Step 4 - Look at the distribution, not the average

Open `out/jitter.png`. The top panel is the real-time run, the bottom
one is the same code at ordinary priority under the same load.

Questions to answer before moving on:

* How many frames in the bottom panel cross the deadline line?
* Does the top panel drift upward over time, or stay flat?
* What happens to the worst frame when the scorer is restarted by the
  watchdog?

## Step 5 - Break it on purpose

Edit `images/start.sh`, change the first scenario to:

```sh
export EMBRYORT_RT=0
```

Rebuild and rerun. The code is identical; only the scheduling policy
changed.

Check: `missed` is no longer zero, and `OVERALL` becomes `FAIL`. That
failure is the lesson: on a fair scheduler, a busy worker is entitled to
the CPU the camera needs.

## Step 6 - Put your own scorer in

`src/common/embryo.c` exposes:

```c
uint32_t embryo_score(const frame_t *f, uint32_t *stage_out);
```

Replace the body with a call into your model (ONNX Runtime, TensorRT,
plain C - anything that links). Keep two rules:

* the scorer stays at ordinary priority;
* it never allocates on the acquisition thread.

Rebuild, rerun, and confirm `missed=0` still holds while the score
changes. That is the whole contract: the model may take longer, the
camera may not be late.

## Self-check

```sh
python3 host/run_demo.py --ifs images/embryort.ifs
echo $?
```

`0` means: zero deadline misses in the real-time run, jitter and
worst-case latency each at least 2x lower than the control run, both
reports read through the `/dev/embryo/ctl` devctl, and the scorer
recovered from the injected fault. Anything else prints which check failed and why.

## Where to go next

* Replace `embryo_generate()` with a V4L2 capture path on real hardware.
* Add a persistent store and a second watchdog on it.
* Move the scorer to a separate partition with adaptive partitioning and
  measure again.
