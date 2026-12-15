# EmbryoRT

Deterministic time-lapse monitoring for IVF incubators, built on QNX 8.0.

**Category:** Robotics & Medical (QNX Global Hackathon 2026)

**Demo video (2:20):** https://youtu.be/ClRxFJCnIh0

## The problem

Embryo selection in ART/IVF increasingly relies on time-lapse imaging:
an incubator-mounted camera captures the embryo every 5-20 minutes for
5-6 days, and morphokinetic models score the sequence. Those models are
sensitive to the *interval*, not just the image. A frame that lands 40
seconds late, or a gap where a cleavage event should be, changes the
timing features the model was trained on.

The clinical device therefore has two requirements that pull in opposite
directions:

1. acquire on an exact cadence, for days, without drift;
2. run heavy image analysis (today: CNNs; tomorrow: something larger) on
   the same box, without disturbing requirement 1.

A general-purpose OS cannot promise the second. A garbage collector, a
model reload, or a burst of log shipping moves the acquisition thread
and the frame is late. On QNX the acquisition thread has a fixed
priority, absolute deadlines, and no stop-the-world anywhere in the
path.

## What this repository contains

A working QNX 8.0 system image that demonstrates the argument end to end,
in QEMU, with numbers:

| Component | Role |
|---|---|
| `src/capture.c` | Acquisition resource manager (`/dev/embryo/ctl`). Absolute deadlines on `CLOCK_MONOTONIC`, `SCHED_FIFO`, per-frame wake-up latency measurement; serves its stats over `devctl`. |
| `src/scorer.c` | Image scoring worker at ordinary priority. Stands in for the dissertation's CNN; deliberately heavy and allowed to crash. |
| `src/supervisor.c` | Heartbeat watchdog. Restarts a dead scorer, counts faults. Acquisition is not involved. |
| `src/report.c` | Reads stats from `/dev/embryo/ctl` over `devctl`, then reports frames, misses, latency min/p50/p99/max, jitter and scores. |
| `src/stress.c` | Background CPU load, ordinary priority. |
| `src/common/embryo.c` | Deterministic synthetic specimen (1-cell to blastocyst) and the baseline scorer. |
| `host/run_demo.py` | Boots the image, runs both scenarios, parses the report, draws the chart, fails loudly. |

The demo runs the same pipeline twice in one boot:

* **rt** - acquisition at `SCHED_FIFO`, priority 20; scorer and stress
  at ordinary scheduling, priority 10;
* **nonrt** - everything at ordinary scheduling, priority 10, identical
  code path.

The only difference is how the acquisition thread is scheduled. It is
the priority that does the work: with `SCHED_FIFO` at priority 10 the
same thread missed 96 of 300 deadlines. Step 5 of the codelab
reproduces that experiment.

## Why there is no camera

The point of the project is the timing contract, not the optics. Frames
are generated procedurally and deterministically: frame N is
byte-identical on every machine, so a failed run is reproducible and the
codelab can grade itself. The scorer is a real (if simple) feature
extractor - symmetry, compactness, fragmentation - behind the interface
where a CNN plugs in.

## Build

Requires QNX SDP 8.0 (free for non-commercial use via QNX Everywhere)
and QEMU.

```sh
# inside the QNX SDP environment
source ~/qnx800/qnxsdp-env.sh
cd src && make
cd ../images
mkifs -r "$QNX_TARGET/x86_64:$QNX_TARGET/x86_64/boot/sys:$QNX_TARGET" \
      embryort.build embryort.ifs
```

Run:

```sh
python3 host/run_demo.py --ifs images/embryort.ifs
```

Run it on an idle host. QEMU here is pure software emulation, so heavy
load on the host shows up as guest latency that has nothing to do with
QNX (one run during a 24-core host job recorded 69 ms outliers and was
discarded).

Expected output: a table of both scenarios, a jitter chart under
`out/`, and `OVERALL: PASS`.

## Results

Three consecutive runs on the development host (QEMU 8 in WSL2, TCG
software emulation without KVM, 2 vCPUs, 6 CPU-bound worker threads,
period 100 ms, deadline 10% of the period, 300 frames per scenario):

| run | rt misses | rt latency p99 / max | rt jitter (max-min) | non-rt misses | non-rt latency p99 / max | non-rt jitter |
|---|---|---|---|---|---|---|
| 1 (video) | 0 / 300 | 0.83 / 0.97 ms | 0.35 ms | 96 / 300 | 13.0 / 20.0 ms | 11.1 ms |
| 2 | 0 / 300 | 0.80 / 2.61 ms | 1.98 ms | 101 / 300 | 13.2 / 20.9 ms | 12.9 ms |
| 3 | 0 / 300 | 0.91 / 0.93 ms | 0.22 ms | 115 / 300 | 19.9 / 47.9 ms | 39.1 ms |

Latency is the time from the programmed absolute wake-up to the moment
the capture thread actually runs; jitter is max minus min. The ~0.6 ms
floor in the real-time run comes from the 1 ms system timer tick and
emulation overhead, and it is the same for every frame, so it is not
jitter. The scorer was killed on
purpose once per run and the supervisor restarted it every time
(209-231 scoring passes per run); acquisition did not miss a frame.
Every number above was read from the capture resource manager through
`devctl` on `/dev/embryo/ctl` (`devctl_path=1` in `out/results.json`).

Numbers from emulation are honest about being from emulation: the
absolute values depend on the host, the *ratio* between the two
scenarios does not.

## Codelab

[`docs/codelab.md`](docs/codelab.md) - about an hour, six steps, no
hardware and no QNX experience needed. You build and boot the image,
write your own `devctl` client for the capture driver, and find out by
experiment whether policy or priority protects a deadline. Every step
has a check and real sample output.

## License

MIT. See `LICENSE`.
