# Demo video script (under 3 minutes)

No voice-over: the video is captioned. Captions must be readable on a
phone, so one line at a time, large type. English, because the judges
are QNX engineers.

The recording is a real screen capture of the QEMU session and the host
harness. No mockups.

---

## 0:00-0:15 - The problem

Screen: a quiet terminal, then the title card.

Caption:
> IVF incubators photograph embryos every 5-20 minutes for six days.
> The scoring models were trained on that cadence.

## 0:15-0:30 - Why it is a real-time problem

Screen: architecture diagram (docs/architecture.md, rendered).

Caption:
> A late frame is not a slow frame. It is a broken timing feature.
> The AI workload must never move the camera deadline.

## 0:30-0:50 - The system

Screen: repo tree, then the resource manager node.

Caption:
> EmbryoRT: acquisition as a QNX resource manager, absolute deadlines,
> SCHED_FIFO. Scoring at ordinary priority. A watchdog that restarts it.

## 0:50-1:25 - The real-time run

Screen: QEMU boot, then the rt scenario report.

Caption:
> 80 frames, 200 ms period, CPU load on the box.
> Zero deadline misses. Worst jitter: [measured value].

## 1:25-1:55 - The control run

Screen: the nonrt report, then out/jitter.png.

Caption:
> Same binary, same load, ordinary scheduling.
> [N] missed frames. The only change is the scheduling policy.

## 1:55-2:15 - Fault containment

Screen: the supervisor log: scorer fault, restart, scoring resumes.

Caption:
> The scoring worker dies on purpose. The supervisor restarts it.
> Acquisition does not notice.

## 2:15-2:30 - The dissertation hook

Screen: the scorer interface, then the codelab.

Caption:
> The CNN replaces one function behind an unchanged interface.
> The codelab reproduces every number in this video.

## 2:30-2:40 - Close

Screen: repo URL, license.

Caption:
> github.com/Tomiyato/embryort
> MIT. QNX SDP 8.0, QEMU.

---

### Recording notes

* Terminal font 18-20 pt, dark theme, no cursor blink.
* Cut dead time; every caption must be on screen at least 4 s.
* No music, no third-party logos.
* 1920x1080, H.264, uploaded to YouTube as public.
