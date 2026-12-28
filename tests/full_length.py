"""One long film through the whole converter, at true size. For two hours, 27 GB have to be free for a while.

    python tests/full_length.py [minutes]
"""
import os
import shutil
import subprocess
import sys
import time

import master
from films import *

minutes = float(sys.argv[1]) if len(sys.argv) > 1 else 120
area = fresh("full")
f, minute = os.path.join(area, "films", "Long.mkv"), save(os.path.join(area, "minute.wav"), full(60))
t = time.time()
subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-stream_loop", "-1", "-i", minute, "-f", "lavfi", "-i", "testsrc2=s=128x72:r=1", "-map", "1:v", "-map", "0:a", "-t", "%.3f" % (minutes * 60),
                "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "ac3", "-b:a", "640k", "-metadata:s:a:0", "language=eng", f], check=True, stdin=subprocess.DEVNULL)
print("film of %g minutes made in %.0f s" % (minutes, time.time() - t), flush=True)


def step(lines, wanted):
    """Takes one step. Each time the app is opened and closed. Returns what the lines print, and how long it took."""
    t = time.time()
    said = app(area, lines + "[void]$w.Step(); Show; $j = $s.Jobs[0]; $j.Master; $j.SyncMs; (Get-Item $s.TrackOf($j) -ErrorAction Ignore).Length", patience=5 * 3600)
    if not said or not said[0].startswith(wanted):
        sys.exit("failed: %s" % said)
    return said, time.time() - t


said, took = step("[void]$s.Add('%s', -1); " % f, "Ready |")
found = master.read(said[1])
if found["faults"]:
    sys.exit("the master is wrong: " + "; ".join(found["faults"]))
print("prepared in %.0f s: master of %.1f GB, %.2f s of %.2f s" % (took, os.path.getsize(said[1] + ".audio") / 1e9, found["frames"] / FS, minutes * 60), flush=True)
said, took = step("", "Ready |")
print("encoded and compared in %.0f s: track of %.2f GB" % (took, int(said[3]) / 1e9), flush=True)
said, took = step("", "Done")
print("new film made in %.0f s: %s (worst of three places: %s ms)" % (took, said[0], said[2]))
ok = abs(found["frames"] / FS - minutes * 60) < 0.1 and not left(area)
shutil.rmtree(area)
sys.exit(0 if ok else 1)
