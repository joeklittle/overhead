"""TV recordings (.ts) with the faults that real ones have: the clock jumps, tracks pause, the reception fails for a while.
What happens in them is known, so it can be checked what ffmpeg makes of them."""
import os
import struct
import subprocess
import warnings

import numpy as np

PICTURE, SOUND, OTHER, TEXT, MORE = TRACKS = (256, 257, 258, 259, 260)  # the numbers ffmpeg gives the tracks of a .ts file
WRAP = 2 ** 33 / 90000  # the clock of a recording goes back to zero after 26.5 hours


def stamps(p):
    """Where the time stamps of a packet are, if it has any."""
    if not p[1] & 0x40:
        return []
    q = 4 + (1 + p[4] if p[3] & 0x20 else 0)
    return [q + 9 + 5 * i for i in range({2: 1, 3: 2}.get(p[q + 7] >> 6, 0))] if p[q:q + 3] == b"\0\0\1" else []


def read(p, q):
    return (p[q] >> 1 & 7) << 30 | p[q + 1] << 22 | (p[q + 2] >> 1) << 15 | p[q + 3] << 7 | p[q + 4] >> 1


def write(p, q, ticks):
    v = ticks % 2 ** 33
    p[q:q + 5] = bytes([p[q] & 0xF1 | v >> 30 << 1, v >> 22 & 255, v >> 14 & 254 | 1, v >> 7 & 255, v << 1 & 254 | 1])


def packets(data):
    """Track number and content of each packet."""
    for at in range(0, len(data) - 187, 188):
        p = bytearray(data[at:at + 188])
        yield (p[1] & 31) << 8 | p[2], p


def shifted(data, tracks, seconds):
    """The same recording, but the clock of some tracks goes ahead."""
    out = bytearray()
    for track, p in packets(data):
        for q in stamps(p) if track in tracks else ():
            write(p, q, read(p, q) + round(seconds * 90000))
        out += p
    return bytes(out)


def captions(path, seconds, every=5):
    """Picture subtitles as on a Blu-ray disc, made by hand: a small white box every few seconds, for four tenths of that time."""
    out, dots = bytearray(), bytes([0, 0x90, 1, 0, 0]) * 8  # 8 lines of 16 dots in colour 1

    def add(t, kind, data=b""):
        out.extend(b"PG" + struct.pack(">IIBH", round(t * 90000), 0, kind, len(data)) + data)

    for n, start in enumerate(np.arange(1, seconds - 3, every)):
        for t, on in (start, 1), (start + 0.4 * every, 0):
            add(t, 0x16, struct.pack(">HHBHBBBB", 128, 72, 16, 2 * n + 1 - on, 128 * on, 0, 0, on) + struct.pack(">HBBHH", 0, 0, 0, 50, 50) * on)
            add(t, 0x17, struct.pack(">BBHHHH", 1, 0, 50, 50, 16, 8))
            if on:
                add(t, 0x14, bytes([0, 0, 0, 16, 128, 128, 0, 1, 235, 128, 128, 255]))
                add(t, 0x15, struct.pack(">HBBBHHH", 0, 0, 0xC0, 0, len(dots) + 4, 16, 8) + dots)
            add(t, 0x80)
    with open(path, "wb") as f:
        f.write(out)


def pieces(data):
    """Takes a recording apart: [track, time in s, packets] for each picture and each bit of sound. Tables count as track 0."""
    all_, now = [], {0: [0, 0, []]}
    for track, p in packets(data):
        at = stamps(p) if track in TRACKS else []
        if at:
            now[track] = [track, read(p, at[-1]) / 90000, [p]]
            all_.append(now[track])
        elif track in TRACKS:
            now[track][2].append(p)
        else:
            all_.append([0, all_[-1][1] if all_ else 0, [p]])
    zero = min(t for track, t, _ in all_ if track)
    return [[track, max(0, t - zero), ps] for track, t, ps in all_]


class Mishaps:
    """What happens in a recording, by chance. lag, wait: how much later than their picture the sound and the subtitles are sent.
    behind: by how much the master clock is behind the picture."""

    def __init__(self, chance, seconds):
        any_, one, s = chance.uniform, chance.choice, seconds
        self.lag = one([0, .3, .7, 1.2, 2, 3, 6])
        self.jumps = [(any_(5, s - 5), one([any_(.2, 9), any_(9, 13), any_(12, 100), any_(100, 90000), any_(40000, 90000)]) * one([1, -1])) for _ in range(one([0, 1, 1, 1, 2, 2, 3]))]
        self.losses = [(any_(3, s - 15), one([any_(.1, 3), any_(8, 13), any_(8, 30)]), {k: one([0, any_(0, 2.5)]) for k in TRACKS}) for _ in range(one([0, 0, 0, 1, 1, 2]))]
        self.pauses = [(one(TRACKS), any_(3, s - 20), one([any_(1, 9), any_(9, 14), any_(9, 60)])) for _ in range(one([0, 0, 1, 1, 2]))]
        self.late = {k: any_(1, 90) for k in (OTHER, TEXT, MORE) if chance.random() < .3}
        self.early = {one(TRACKS): any_(s / 2, s - 2)} if chance.random() < .15 else {}
        self.begins = any_(0, WRAP)
        self.wait = self.behind = 0

    def clock(self, t):
        return self.begins + t + sum(by for at, by in self.jumps if t >= at)

    def missing(self, track, t):
        return (any(at <= t < at + long + more[track] for at, long, more in self.losses) or any(track == k and at <= t < at + long for k, at, long in self.pauses)
                or t < self.late.get(track, 0) or t > self.early.get(track, 1e9))

    def record(self, material):
        """The bytes of the recording, and for each track the true times of what is in it."""
        out, true, count = bytearray(), {k: [] for k in TRACKS}, {}
        for track, t, ps in sorted(material, key=lambda u: u[1] + self.lag * (u[0] in (SOUND, OTHER)) + self.wait * (u[0] in (TEXT, MORE)) + 1e-6 * (u[0] > 0)):
            gone = track and self.missing(track, t)
            if track and not gone:
                true[track].append(t)
            ticks = round((self.clock(t) - t) * 90000)
            for p in ps:
                p, timed = bytearray(p), p[3] & 0x20 and p[4] and p[5] & 0x10  # the master clock, which subtitles are timed by
                if gone and not timed:
                    continue
                if gone:  # the master clock goes on
                    p[1], p[3], p[4], p[5], p[12:] = p[1] & 0x1F, p[3] & 0xEF, 183, 0x10, b"\xff" * 176
                if timed:
                    p[6:12] = ((int.from_bytes(p[6:12], "big") + ((ticks - round(self.behind * 90000)) << 15)) % 2 ** 48).to_bytes(6, "big")
                for q in stamps(p) if track else ():
                    write(p, q, read(p, q) + ticks)
                pid = p[1] & 0x1F, p[2]
                count[pid] = count.get(pid, -1) + (p[3] >> 4 & 1) & 15  # so that nothing but the times tells of a loss
                p[3] = p[3] & 0xF0 | count[pid]
                out += p
        return bytes(out), {k: np.array(v) for k, v in true.items()}

    def calm(self, t):
        """Leaves out the moments when two clocks are in the recording at the same time, and the tracks come back one by one."""
        said, near = np.array([self.clock(x) for x in t]) // WRAP, self.lag + 0.6
        ok = np.ones(len(t), bool)
        for at in [at for at, _ in self.jumps] + list(t[1:][np.diff(said) != 0]):
            ok &= np.abs(t - at) > near
        for at, long, more in self.losses:
            ok &= (t < at) | (t > at + long + max(more.values()) + near)
        for at in [at for _, at, _ in self.pauses] + list(self.early.values()):  # the last picture is held back until another one comes
            ok &= np.abs(t - at) > 0.3
        return ok


def copied(path, options, tracks, filters):
    """When ffmpeg puts each packet of some tracks in a new file. filters: for some of these tracks."""
    maps = [a for n in tracks for a in ("-map", "0:" + n)] + [a for n, f in filters.items() for a in ("-bsf:%d" % tracks.index(n), f)]
    p = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", *options, "-i", path, *maps, "-c", "copy", "-f", "framecrc", "pipe:1"], capture_output=True, text=True, stdin=subprocess.DEVNULL)
    unit, found = {}, {}
    for line in p.stdout.splitlines():
        if line.startswith("#tb"):
            track, said = line[4:].split(": ")
            unit[int(track)] = eval(said)
        elif line[0] != "#":
            c = line.split(",")
            found.setdefault(int(c[0]), []).append(int(c[1]) * unit[int(c[0])])
    return [np.array(found.get(i, [])) for i in range(len(tracks))]


def apart(true, new, calm):
    """By how many seconds the tracks of a new file are out of step at worst. true, new: the times of the same packets before and after."""
    t, moved = np.arange(0, max(a[-1] for a in true), 0.25), []
    for a, b in zip(true, new):
        if len(a) != len(b):
            return 9999
        n = np.clip(np.searchsorted(a, t), 1, len(a) - 1)
        n -= t - a[n - 1] < a[n] - t
        moved.append(np.where(np.abs(a[n] - t) < 0.13, b[n] - a[n], np.nan))
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")  # where no track has anything
        return np.nanmax((np.nanmax(moved, 0) - np.nanmin(moved, 0))[calm(t)], initial=0)
