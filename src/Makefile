# EmbryoRT - QNX 8.0 target build.
#
# Run inside the SDP environment (source ~/qnx800/qnxsdp-env.sh).
# The demo binary has no third-party dependencies on purpose.

CC      ?= qcc
CFLAGS  += -O2 -g -Wall -Wextra -D_QNX_SOURCE -I.
LDLIBS  += -lm -lsocket

COMMON  := common/embryo.c
TARGETS := capture scorer supervisor report stress

.PHONY: all clean
all: $(TARGETS)

capture: capture.c $(COMMON)
	$(CC) $(CFLAGS) -o $@ $^ $(LDLIBS)

scorer: scorer.c $(COMMON)
	$(CC) $(CFLAGS) -o $@ $^ $(LDLIBS)

supervisor: supervisor.c $(COMMON)
	$(CC) $(CFLAGS) -o $@ $^ $(LDLIBS)

report: report.c $(COMMON)
	$(CC) $(CFLAGS) -o $@ $^ $(LDLIBS)

stress: stress.c
	$(CC) $(CFLAGS) -o $@ $^ $(LDLIBS)

clean:
	rm -f $(TARGETS) *.o
