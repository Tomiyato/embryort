# EmbryoRT

Deterministic time-lapse monitoring for IVF incubators, built on QNX 8.0.

**Category:** Robotics & Medical (QNX Global Hackathon 2026)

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
| `src/capture.c` | Acquisition resource manager (`/dev/embryo/ctl`). Absolute deadlines on `CLOCK_MONOTONIC`, `SCHED_FIFO`, per-frame jitter measurement. |
| `src/scorer.c` | Image scoring worker at ordinary priority. Stands in for the dissertation's CNN; deliberately heavy and allowed to crash. |
| `src/supervisor.c` | Heartbeat watchdog. Restarts a dead scorer, counts faults. Acquisition is not involved. |
| `src/report.c` | Counters to a report: frames, misses, jitter distribution, scores. |
| `src/stress.c` | Background CPU load, ordinary priority. |
| `src/common/embryo.c` | Deterministic synthetic specimen (1-cell to blastocyst) and the baseline scorer. |
| `host/run_demo.py` | Boots the image, runs both scenarios, parses the report, draws the chart, fails loudly. |

The demo runs the same pipeline twice in one boot:

* **rt** - acquisition at `SCHED_FIFO`, scorer and stress at
  `SCHED_OTHER`;
* **nonrt** - everything at `SCHED_OTHER`, identical code path.

The only difference is scheduling policy. The report shows what that
difference is worth.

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
sudo chrt -f 50 python3 host/run_demo.py --ifs images/embryort.ifs
```

`chrt` is not required for the demo to work, but on a busy host it keeps
the *host's* scheduler from showing up as guest jitter. Without it the
real-time run occasionally records a 10-15 ms outlier that has nothing
to do with QNX; with it the run is repeatable.

Expected output: a table of both scenarios, a jitter chart under
`out/`, and `OVERALL: PASS`.

## Results

Three consecutive runs on the development host (QEMU with KVM, 2 vCPUs,
6 CPU-bound worker threads, period 100 ms, deadline 10% of the period):

| run | rt misses | rt max jitter | non-rt misses | non-rt max jitter |
|---|---|---|---|---|
| 1 | 0 / 80 | 1.04 ms | 33 / 80 | 20.0 ms |
| 2 | 0 / 80 | 1.04 ms | 52 / 80 | 13.0 ms |
| 3 | 0 / 80 | 1.02 ms | 48 / 80 | 18.0 ms |

The scoring worker ran in both scenarios (18-43 frames scored), and the
supervisor restarted it once per real-time run after the injected fault.

Numbers from emulation are honest about being from emulation: the
absolute values depend on the host, the *ratio* between the two
scenarios does not.

## Codelab

`docs/codelab.md` - six steps from a bare SDP install to a measured
deadline miss, with self-checks. It is the same path this repository
was built on.

## License

MIT. See `LICENSE`.
