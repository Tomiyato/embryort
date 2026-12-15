#!/bin/sh
#
# EmbryoRT demo scenario, executed from the boot image.
#
# One boot, two runs of the same pipeline: real-time scheduling, then
# ordinary scheduling, both under identical CPU load. The reports are
# the evidence; host/run_demo.py parses them.
#
# Order matters: acquisition creates the frame ring before the scoring
# worker maps it, so the worker never scores into a stale object.
#
export PATH=/proc/boot:/bin:/sbin:/usr/bin:/usr/sbin

echo
echo "=============================================="
echo " EmbryoRT - deterministic time-lapse pipeline"
echo " QNX 8.0 / QEMU"
echo "=============================================="
echo

echo "SCENARIO rt: acquisition SCHED_FIFO, scorer+stress SCHED_OTHER"
export EMBRYORT_RESET=1
export EMBRYORT_RT=1
export EMBRYORT_PERIOD_MS=100
export EMBRYORT_RUN_FRAMES=300
export EMBRYORT_VERBOSE=1
export EMBRYORT_SCORE_DELAY_MS=15
export EMBRYORT_SCORE_CRASH_AFTER=10
export EMBRYORT_WATCHDOG_MS=1500
export EMBRYORT_SUP_RUN_MS=40000
export EMBRYORT_STRESS_THREADS=6

stress &
STRESS_PID=$!
capture &
CAP_PID=$!
sleep 1
supervisor &
SUP_PID=$!
# report talks to capture through /dev/embryo/ctl while it is alive
report
wait $CAP_PID
kill $STRESS_PID 2>/dev/null
kill $SUP_PID 2>/dev/null
slay -f scorer 2>/dev/null
sleep 1

echo
echo "SCENARIO nonrt: everything SCHED_OTHER, identical code"
export EMBRYORT_RESET=1
export EMBRYORT_RT=0
export EMBRYORT_PERIOD_MS=100
export EMBRYORT_RUN_FRAMES=300
export EMBRYORT_VERBOSE=1
export EMBRYORT_SCORE_DELAY_MS=15
export EMBRYORT_SCORE_CRASH_AFTER=0
export EMBRYORT_WATCHDOG_MS=1500
export EMBRYORT_SUP_RUN_MS=40000
export EMBRYORT_STRESS_THREADS=6

stress &
STRESS_PID=$!
capture &
CAP_PID=$!
sleep 1
supervisor &
SUP_PID=$!
# report talks to capture through /dev/embryo/ctl while it is alive
report
wait $CAP_PID
kill $STRESS_PID 2>/dev/null
kill $SUP_PID 2>/dev/null
slay -f scorer 2>/dev/null

echo
echo "DEMO_COMPLETE"
