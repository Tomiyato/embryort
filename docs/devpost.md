# Devpost submission draft

## Name

EmbryoRT

## Tagline

Deterministic time-lapse acquisition for IVF incubators: the camera keeps
its deadline even when the AI does not.

## Category

Robotics & Medical

## Inspiration

Time-lapse embryo monitoring in ART/IVF depends on cadence: the
morphokinetic models that score an embryo were trained on sequences
acquired at a fixed interval, and a late frame or a gap changes the
timing features the model reads. The device has to run for five to six
days inside an incubator, while heavier and heavier image analysis runs
on the same box. That is a real-time scheduling problem before it is a
machine-learning problem.

## What it does

EmbryoRT is a QNX 8.0 system image that acquires frames on absolute
deadlines, publishes them to a scoring worker, and measures the timing
contract end to end:

* acquisition as a resource manager (`/dev/embryo/ctl`) at `SCHED_FIFO`
  with `CLOCK_MONOTONIC` absolute deadlines and per-frame wake-up
  latency accounting, serving its statistics over `devctl`;
* a scoring worker at ordinary priority, allowed to be slow and allowed
  to die;
* a heartbeat supervisor that restarts a dead worker without touching
  acquisition;
* a report that reads those statistics through `devctl` on
  `/dev/embryo/ctl`, and a host harness that turns them into a pass/fail
  check.

The demo runs the identical code twice in one boot, once with the
acquisition thread at real-time priority and once at ordinary priority,
under the same CPU load (six busy threads on two vCPUs), and publishes
both distributions. It is the priority that protects the deadline: with
`SCHED_FIFO` left on but the priority lowered to the workers' level, the
same thread missed 96 of 300 frames. Three consecutive runs, 300 frames per scenario,
period 100 ms, deadline 10 ms, QEMU 8.2 with TCG software emulation (no
KVM):

| run | real-time misses | real-time latency p99 / max | real-time jitter | control misses | control latency p99 / max | control jitter |
|---|---|---|---|---|---|---|
| 1 (video) | 0 / 300 | 0.83 / 0.97 ms | 0.35 ms | 96 / 300 | 13.0 / 20.0 ms | 11.1 ms |
| 2 | 0 / 300 | 0.80 / 2.61 ms | 1.98 ms | 101 / 300 | 13.2 / 20.9 ms | 12.9 ms |
| 3 | 0 / 300 | 0.91 / 0.93 ms | 0.22 ms | 115 / 300 | 19.9 / 47.9 ms | 39.1 ms |

Latency is programmed wake-up to actual run; jitter is max minus min.

The scoring worker kept running in both scenarios, and the supervisor
restarted it after an injected fault in every run without a gap in
acquisition.

## How we built it

C on QNX SDP 8.0, POSIX timers and shared memory, the QNX resource
manager framework, `mkifs` for the boot image, QEMU for the target, and
a dependency-free Python harness for boot, parsing and grading. The
specimen is generated procedurally (1-cell to blastocyst) so every run
is byte-identical and the timing claims are reproducible.

## Challenges

The interesting part is not the scheduler call, it is the evidence: a
jitter number without a control run proves nothing. Building the
control (same binary, same load, ordinary scheduling) and making the
difference visible in one chart was most of the work. Two honest
lessons on the way: our first "jitter" figure was really the 1 ms timer
tick, so we now report latency and jitter separately; and the
statistics path through the resource manager silently fell back to
shared memory until we fixed a `_DEVCTL_DATA` misuse and a shutdown
race, so the harness now fails a run unless the numbers came through
`devctl`.

## Accomplishments

* Zero deadline misses in the real-time scenario under CPU load, with
  the control run missing frames under the same load.
* Recovery from an injected worker fault with no gap in acquisition.
* A six-step codelab that takes a QNX beginner from a bare SDP install to
  their own `devctl` client and a policy-versus-priority experiment,
  with a check after every step.

## What's next

The baseline scorer is the seam for the dissertation's CNN: the model
replaces one function behind an unchanged interface, and the real-time
path does not move. Next: a V4L2 capture driver, a persistent frame
store, and validation on a Raspberry Pi 5 with a real camera.

## Built with

qnx, qnx-sdp-8, c, posix, qemu, python, mkifs

## Links

* Repository: https://github.com/Tomiyato/embryort
* Video: https://youtu.be/ClRxFJCnIh0
* Codelab: https://github.com/Tomiyato/embryort/blob/master/docs/codelab.md
