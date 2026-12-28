"""Films that are hard to convert: recordings with gaps, clocks that jump, tracks that come and go. Each goes the whole way.

    python tests/test_films.py             all
    python tests/test_films.py gaps clock  only tests whose name contains a word
"""
import json
import os
import random
import shutil
import subprocess
import sys

import recordings
from films import *
from harness import check, run, test
from lab import *

SECONDS = 50
WAV, PICTURE = os.path.join(WORK, "films.wav"), os.path.join(WORK, "films.mkv")
AC3, AAC = ("-c:a", "ac3", "-b:a", "448k"), ("-c:a", "aac", "-b:a", "384k")
ENGLISH = ("-metadata:s:a:0", "language=eng")
SPOKEN = (*ENGLISH, "-metadata:s:a:1", "language=fre", "-metadata:s:s:0", "language=eng", "-metadata:s:s:1", "language=fre")


def material():
    """Fifty seconds of 5.1 film sound, and a picture of the same length."""
    if not os.path.exists(WAV):
        n = SECONDS * FS
        left, right = music(SECONDS)
        room = ambience(SECONDS, -38)
        x = np.stack([0.1 * left + room[0], 0.1 * right + room[1], speech(SECONDS), 0.05 * shaped(n, 3, 25, 80), scale(shaped(n, 1, 100, 6000), -34) + room[2], scale(shaped(n, 2, 100, 6000), -34) + room[3]], 1)
        x.astype("<f4").tofile(WAV + ".raw")
        ff("-f", "f32le", "-ar", "48000", "-ch_layout", "5.1(side)", "-i", WAV + ".raw", "-c:a", "pcm_f32le", WAV)
        os.remove(WAV + ".raw")
    if not os.path.exists(PICTURE):
        ff("-f", "lavfi", "-i", "testsrc2=s=320x180:r=24:d=%d" % SECONDS, "-c:v", "libx264", "-preset", "ultrafast", "-g", "24", PICTURE)


def film(area, name, start=0, seconds=SECONDS, codec=AC3, late=0.0, picture=("-c:v", "copy"), extra=()):
    f = os.path.join(area, "films", name)
    ff("-ss", str(start), "-t", str(seconds), "-i", PICTURE, "-ss", str(start), "-t", str(seconds), "-itsoffset", str(late), "-i", WAV, "-map", "0:v", "-map", "1:a", *picture, *codec, *ENGLISH, *extra, f)
    return f


def again(film, name, *args, before=()):
    """The same film once more, copied with other options."""
    f = os.path.join(os.path.dirname(film), name)
    ff(*before, "-i", film, "-map", "0", "-c", "copy", *args, f)
    os.remove(film)
    return f


def convert(area, film, *args):
    """Returns the entry of a film as the app shows it at the end. The app is closed once, as soon as the ceiling sound is there. So the job file has to hold whatever the rest needs to know."""
    app(area, "[void]$s.Add('%s', %s); [void]$w.Step()" % (film, args[1] if args else "-1"))
    return cli(area)[0][-1]


def timeline(path, track):
    """A sound track as mono sound, every frame where its time stamp says. Nothing here relies on the app or on ffmpeg's way of filling gaps."""
    look = lambda *a: subprocess.run(["ffprobe", "-v", "error", "-select_streams", "a:%d" % track, *a, "-of", "csv=p=0", path], capture_output=True, text=True, stdin=subprocess.DEVNULL).stdout.split()
    frames = [l.strip(",").split(",") for l in look("-show_entries", "frame=pts_time,nb_samples")]
    raw = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-threads", "2", "-i", path, "-map", "0:a:%d" % track, "-af", "aformat=sample_fmts=flt:channel_layouts=mono", "-f", "f32le", "pipe:1"], capture_output=True, stdin=subprocess.DEVNULL).stdout
    x = np.frombuffer(raw, np.float32)
    rate = int(look("-show_entries", "stream=sample_rate")[0].strip(","))
    # A frame without a time follows the one before it. If the very first have none, they end where the first one with a time begins.
    first = next(i for i, (t, n) in enumerate(frames) if t != "N/A")
    to, places = round(float(frames[first][0]) * rate) - sum(int(n) for t, n in frames[:first]), []
    for time_, n in frames:
        if time_ != "N/A":
            to = round(float(time_) * rate)
        places.append((to, int(n)))
        to += int(n)
    y = np.zeros(max(to + n for to, n in places) + rate, np.float32)
    at = 0
    for to, n in places:
        skip = max(0, -to)
        part = x[at + skip:at + n]
        y[to + skip:to + skip + len(part)] = part
        at += n
    return y if rate == FS else np.interp(np.arange(len(y) * FS // rate) * rate / FS, np.arange(len(y)), y).astype(np.float32)


def loudness(x):
    """How loud a sound is from moment to moment. It can be compared even if one of two sounds runs a little faster."""
    f = np.fft.rfftfreq(len(x), 1 / FS)
    return np.fft.irfft(np.fft.rfft(np.abs(x)) * (f > 1) * np.exp(-(f / 60) ** 2), len(x)).astype(np.float32)


def apart(path, old=1, rough=False):
    """How many ms the new track of a film is behind an old one, every five seconds."""
    a, b = timeline(path, old), timeline(path, 0)
    return behind(loudness(a), loudness(b)) if rough else behind(a, b)


def behind(a, b):
    """How many ms sound b is behind sound a, every five seconds, wherever both have the same sound."""
    found = []
    for at in range(0, min(len(a), len(b)) - 4 * FS, 5 * FS):
        n = 1 << 19
        p, q = a[at:at + 4 * FS], b[at:at + 4 * FS]
        c = np.fft.irfft(np.conj(np.fft.rfft(p, n)) * np.fft.rfft(q, n), n)
        k = int(np.argmax(np.abs(c)))
        if abs(c[k]) > 0.3 * np.sqrt(np.dot(p, p) * np.dot(q, q)):
            found.append((k if k < n // 2 else k - n) * 1000 / FS)
    return found


def times(path, track):
    """When each packet of a track is due."""
    said = subprocess.run(["ffprobe", "-v", "error", "-select_streams", track, "-show_entries", "packet=pts_time", "-of", "csv=p=0", path], capture_output=True, text=True, stdin=subprocess.DEVNULL).stdout
    return np.array([float(t.strip(",")) for t in said.split()])


def together(old, job, lost=0):
    """Says what is wrong if any packet of the picture or the old sound is missing, or did not move by the same time as all others. lost: pictures that may be missing at the start."""
    moved = []
    for kind, count in (("v", 1), ("a", sum(s["codec_type"] == "audio" for s in probe(old)["streams"]))):
        for i in range(count):
            a, b = times(old, "%s:%d" % (kind, i)), times(job["Output"], "%s:%d" % (kind, i + (kind == "a")))
            if len(b) < len(a) - (lost if kind == "v" else 0):
                return "%d of %d packets of %s:%d" % (len(b), len(a), kind, i)
            moved.append(b - a[-len(b):])
    spread = 1000 * (max(m.max() for m in moved) - min(m.min() for m in moved))
    return "" if spread < 2.5 else "picture and old sound moved apart by %.0f ms" % spread


def shown(path):
    """When each picture is shown, and a fingerprint of it."""
    said = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-threads", "2", "-copyts", "-i", path, "-map", "0:v:0", "-fps_mode", "passthrough", "-enc_time_base", "1:90000", "-f", "framemd5", "-"], capture_output=True, text=True, stdin=subprocess.DEVNULL).stdout
    rows = [l.split(",") for l in said.splitlines() if l[:1] not in ("", "#")]
    return [(int(r[2]) / 90000, r[5].strip()) for r in rows]


def in_step(old, job, still=1.0, mixed=0):
    """For recordings whose clock jumps. At each moment, picture and new sound of the new film must come from the same moment of the material.
    still: how long a picture may stay. mixed: how many seconds may be wrong, for a station sends old sound with new pictures at first."""
    new, place = shown(job["Output"]), {m: k / 24 for k, (t, m) in enumerate(shown(PICTURE))}
    if sum(m in place for t, m in new) < len(new) / 2:  # the pictures were encoded anew
        place = {m: k / 24 for k, (t, m) in enumerate(shown(old))}
    new = [(t, place[m]) for t, m in new if m in place]
    longest = max(b[0] - a[0] for a, b in zip(new, new[1:]))
    if longest > still:
        return "the picture stands still for %.1f s" % longest
    x, y, off = timeline(WAV, 0), timeline(job["Output"], 0), []
    for (t, p), (u, q) in zip(new[::24], new[24::24]):
        if abs((u - t) - (q - p)) > 0.03 or min(t, p) < 1:
            continue  # over a join
        b, a = y[int(t * FS):][:FS], x[int((p - 1) * FS):][:3 * FS]
        if len(b) < FS or np.abs(b).reshape(10, -1).max(axis=1).min() < 0.001:
            continue  # the track pauses
        n = 1 << 18
        power = np.cumsum(np.concatenate(([0.0], a.astype(np.float64) ** 2)))
        c = np.abs(np.fft.irfft(np.fft.rfft(a, n) * np.conj(np.fft.rfft(b, n)), n)[:len(a) - FS]) / np.sqrt(power[FS:-1] - power[:-FS - 1] + 1e-4 * power[-1] + 1e-9)
        k = int(np.argmax(c))
        off.append((FS - k) * 1000 / FS if c[k] > 0.5 * np.linalg.norm(b) else 9999)
    return "" if len(off) > 20 and max(sorted(map(abs, off))[:len(off) - mixed]) < 45 else "picture and new sound apart (ms): %s" % [round(o) for o in off]


def all_done(area, films, most=2, rough=False, look=lambda old, job: ""):
    """Converts films and says what went wrong with any of them. most: how many ms the new track may be off. look: a further check of each film."""
    said, bad = [], []
    for name, make in films.items():
        f = make()
        job = convert(area, f)
        if job["Stage"] != 4:
            bad.append("%s: %s" % (name, job["Note"]))
            continue
        off = apart(job["Output"], rough=rough)
        worst = max(off, key=abs) if off else 999
        wrong = look(f, job) or ("tracks that come later: a false alarm" if any("only in the middle" in r for r in job["Remarks"]) else "")
        if wrong:
            bad.append("%s: %s" % (name, wrong))
            continue
        (said if abs(worst) <= most and len(off) > 0 else bad).append("%s %.0f ms" % (name, worst))
        os.remove(job["Output"])
        os.remove(f)
    check(not bad, ", ".join(said) if not bad else "; ".join(bad))


@test
def short_clips_and_late_sound():
    a = fresh("short")
    named = lambda old, job: "" if (code := tracks(job["Output"])[2][0].get("tags", {}).get("language")) == "eng" else "the new track says %s, not eng" % code
    all_done(a, {
        "10 s, with the code en for English": lambda: film(a, "Clip.mkv", 3, 10, extra=("-metadata:s:a:0", "language=en")),
        "30 s with late sound in MP4": lambda: film(a, "Late.mp4", 3, 30, AAC, late=0.3),
        "47 s with late sound in a recording": lambda: film(a, "Late.ts", 0, 47, late=0.3),
    }, look=named)


@test
def gaps_are_filled():
    a = fresh("gaps")
    lost = lambda source, name, which: again(source, name, "-bsf:a", "noise=drop=" + which.replace(",", "\\,"))
    all_done(a, {
        "one lost piece": lambda: lost(film(a, "x.mkv"), "One.mkv", "eq(n,300)"),
        "two in MP4": lambda: lost(film(a, "x.mp4", codec=AAC), "Two.mp4", "between(n,450,451)"),
        "half a second": lambda: lost(film(a, "x.ts"), "Many.ts", "between(n,200,215)"),
    })


@test
def a_clock_that_runs_wrong():
    a = fresh("drift")
    all_done(a, {"0.07 % fast": lambda: again(film(a, "x.mkv"), "Drift.mkv", "-bsf:a", "setts=pts=PTS*1.0007:dts=DTS*1.0007")}, 30, True)


MPEG2 = ("-c:v", "mpeg2video", "-b:v", "2M")


def joined(area, name, shorter, clock=None, picture=("-c:v", "copy"), kind=()):
    """Two recordings in one file. The second starts its clock anew; the sound of the first ends early."""
    whole = b""
    for start, less, offset in ((0, shorter, None), (25, 0, clock)):
        p = os.path.join(area, "part" + os.path.splitext(name)[1])
        ff("-ss", str(start), "-t", "25", "-i", PICTURE, "-ss", str(start), "-t", str(25 - less), "-i", WAV, "-map", "0:v", "-map", "1:a", *picture, *AC3, *ENGLISH,
           *(["-output_ts_offset", str(clock)] if offset else []), *kind, p)
        whole += open(p, "rb").read()
    f = os.path.join(area, "films", name)
    open(f, "wb").write(whole)
    return f


def channel(area):
    """A recording of a whole channel. The second programme has a clock two hours ahead."""
    f = os.path.join(area, "films", "Channel.ts")
    ff("-i", PICTURE, "-i", WAV, "-f", "lavfi", "-i", "testsrc=s=160x90:r=24:d=%d" % SECONDS, "-map", "0:v", "-map", "1:a", "-map", "2:v", "-map", "1:a", "-c:v:0", "copy", "-c:v:1", "libx264", "-preset", "ultrafast", *AC3,
       *ENGLISH, "-metadata:s:a:1", "language=fre", "-program", "title=One:program_num=1:st=0:st=1", "-program", "title=Two:program_num=2:st=2:st=3", f)
    data = open(f, "rb").read()
    open(f, "wb").write(recordings.shifted(data, {258, 259}, 7200))
    return f


def captioned(area, name, ahead, jump=0):
    """A recording that begins with a subtitle, some time before picture and sound. Its clock can jump in the middle."""
    f, sup = os.path.join(area, "films", name), os.path.join(area, "captions.sup")
    recordings.captions(sup, SECONDS)
    ff("-itsoffset", str(ahead), "-i", PICTURE, "-itsoffset", str(ahead), "-i", WAV, "-fix_sub_duration", "-i", sup, "-map", "0:v", "-map", "1:a", "-map", "2:s", "-c:v", "copy", *AC3, "-c:s", "dvbsub", *ENGLISH, "-muxdelay", "0", f)
    data = open(f, "rb").read()
    at = len(data) // 188 // 2 * 188
    open(f, "wb").write(data[:at] + recordings.shifted(data[at:], recordings.TRACKS, jump))
    return f


@test
def recordings_whose_clock_jumps():
    a = fresh("clock")
    def station():
        """As a station sends it: the picture always 2 s before its sound, also where the clock jumps."""
        whole = b""
        for start, clock in ((0, 10), (25, 80)):
            p = os.path.join(a, "station.ts")
            ff("-ss", str(start), "-t", "25", "-i", PICTURE, "-itsoffset", "2", "-ss", str(start), "-t", "25", "-i", WAV, "-map", "0:v", "-map", "1:a", "-c:v", "copy", *AC3, *ENGLISH, "-muxdelay", "0", "-output_ts_offset", str(clock), p)
            data = recordings.shifted(open(p, "rb").read(), {recordings.SOUND}, -2)
            whole += data[len(data) // 188 // 20 * 188:len(data) // 188 * 23 // 25 * 188]
        f = os.path.join(a, "films", "Station.ts")
        open(f, "wb").write(whole)
        return f
    def misnamed():
        """Some programs save a recording under the name of an MP4 file."""
        f = os.path.join(a, "films", "Not an MP4.mp4")
        os.rename(joined(a, "x.ts", 0.4), f)
        return f
    all_done(a, {
        "back": lambda: joined(a, "Back.ts", 0.4),
        "back, in a file with the wrong name": misnamed,
        "forward": lambda: joined(a, "Forward.ts", 0.2, 70),
        "DVD": lambda: joined(a, "Disc.vob", 0.2, picture=MPEG2, kind=("-f", "vob")),
        "forward, and the sound ends 2.6 s before": lambda: joined(a, "Early.ts", 2.6, 70),
        "forward, and a subtitle comes first": lambda: captioned(a, "Subtitle first.ts", 0.6, 3600),
        "picture sent 2 s before the sound": station,
    }, look=lambda old, job: in_step(old, job, mixed=2 * old.endswith("Station.ts")))


@test
def recordings_whose_clock_jumps_while_a_track_pauses():
    """ffmpeg must take the one for a jump and the other for a pause."""
    a = fresh("both")
    all_done(a, {
        "back": lambda: joined(a, "Back.ts", 13),
        "DVD": lambda: joined(a, "Disc.vob", 13, picture=MPEG2, kind=("-f", "vob")),
        "forward": lambda: joined(a, "Forward.ts", 13, 70),
    }, look=in_step)


def simple(area, seconds, every=5):
    """The pieces of a small recording: a picture, two sound tracks and two subtitle tracks."""
    p, sup = os.path.join(area, "material.ts"), os.path.join(area, "captions.sup")
    recordings.captions(sup, seconds, every)
    ff("-f", "lavfi", "-i", "testsrc2=s=128x72:r=24:d=%d" % seconds, "-f", "lavfi", "-i", "anoisesrc=r=48000:d=%d:a=0.1" % seconds, "-fix_sub_duration", "-i", sup, "-map", "0:v", "-map", "1:a", "-map", "1:a", "-map", "2:s", "-map", "2:s",
       "-c:v", "libx264", "-preset", "ultrafast", "-bf", "2", "-g", "24", "-c:a:0", "ac3", "-ac:a:0", "2", "-b:a:0", "192k", "-c:a:1", "mp2", "-ac:a:1", "2", "-b:a:1", "128k", "-c:s", "dvbsub", *SPOKEN, "-pes_payload_size", "0", "-muxdelay", "0", p)
    return recordings.pieces(open(p, "rb").read())


def surveyed(area, count):
    """What the app finds out about the recordings 0.ts, 1.ts and so on: limit, jumps, end, options for ffmpeg, tracks, filters for subtitles."""
    said = inside("""[void]$tools.GetMethod('Locate').Invoke($null, @()); $go = [Threading.CancellationToken]::None
        foreach ($n in 0..%d) { $m = [Overhead.MediaFile]::Read("%s\\$n.ts", $go); $m.Survey($m.Audio[0], $go); $texts = $m.Retimed.GetEnumerator() | ForEach-Object { $_.Key + '=' + $_.Value }
            "$($m.Limit)|$($m.Jumps)|$($m.End)|$($m.Open)|$(@($m.Pictures) + @($m.Live.Stream) + @($m.Subtitles.Key))|$texts" }""" % (count - 1, os.path.join(area, "films")))
    check(len(said) == count, "\n".join(said[-3:]))
    found = [line.split("|") for line in said]
    return [(float(limit), int(jumps), float(end), options.split(), tracks.split(), dict(t.split("=", 1) for t in texts.split())) for limit, jumps, end, options, tracks, texts in found]


@test
def random_recordings_stay_together():
    """ffmpeg follows the clock of a recording by rules of its own. The app works out beforehand what will come of it, tells ffmpeg how long
    a pause can be, leaves out tracks that would go astray, and gives subtitles the right time."""
    area, seconds, films = fresh("random"), 180, []
    material = simple(area, seconds)
    for n in range(32):
        f, what = os.path.join(area, "films", "%d.ts" % n), recordings.Mishaps(random.Random(182 + n), seconds)  # in some of these, the clock jumps far before a track begins
        data, true = what.record(material)
        open(f, "wb").write(data)
        films.append((f, what, true))
    bad, jumps, longer, left, put = [], 0, 0, 0, 0
    for (f, what, true), (limit, count, end, options, tracks, texts) in zip(films, surveyed(area, len(films))):
        new = recordings.copied(f, options, tracks, texts)
        worst, late = recordings.apart([true[recordings.TRACKS[int(n)]] for n in tracks], new, what.calm), new[1].max() - end
        jumps, longer, left, put = jumps + (count > 0), longer + (limit > 10), left + len(true) - len(tracks), put + sum(t.count("POS") for t in texts.values())
        if worst > 0.15 or abs(late) > 3:  # from there on, the app has a remark about it
            bad.append("%s: apart by %.2f s, end off by %.2f s, limit %s" % (os.path.basename(f), worst, late, limit))
    check(not bad and left and put, "; ".join(bad) or "%d recordings of 3 minutes. The clock jumps in %d, %d need a longer limit, %d tracks were left out, %d subtitles put right." % (len(films), jumps, longer, left, put))


@test
def live_subtitles_and_many_jumps():
    """A new subtitle for every word, and a clock that jumps every ten seconds, as in a stream with advertisements. ffmpeg takes a filter with 97 terms in a row, but not with 98."""
    area, seconds = fresh("live"), 150
    what = recordings.Mishaps(random.Random(0), seconds)
    what.lag, what.jumps, what.losses, what.pauses, what.late, what.early, what.begins = 2, [(9.6 * k, 1800 * k) for k in range(1, 16)], [], [], {}, {}, 1000
    data, true = what.record(simple(area, seconds, 0.4))
    f = os.path.join(area, "films", "0.ts")
    open(f, "wb").write(data)
    limit, jumps, end, options, tracks, texts = surveyed(area, 1)[0]
    new, put = recordings.copied(f, options, tracks, texts), [t.count("POS") for t in texts.values()]
    check(len(new[0]) == len(true[recordings.PICTURE]), "ffmpeg refuses the filter, %s terms" % put)
    off = max(np.abs(b - np.interp(true[k], true[recordings.PICTURE], new[0])).max() for k, b in ((recordings.TEXT, new[3]), (recordings.MORE, new[4])))
    check(min(put) > 97 and off < 0.1, "%d and %d of %d subtitles got another time, all are in their place (%.2f s off at most)" % (*put, len(new[3]), off))


@test
def subtitles_when_the_clock_jumps():
    """The sound is sent two seconds late, so for a moment old and new times come side by side, and a subtitle comes right after old sound. Tracks may begin later.
    In two recordings, the picture is missing meanwhile. In the first of these, it comes back when the clock shows the time at which it stopped.
    In another one, the clock jumps between a subtitle's picture and the subtitle, and shows the same time again a little later."""
    from recordings import MORE, OTHER, PICTURE as SEEN, SOUND, TEXT, TRACKS
    area, said = fresh("subtitles"), []
    p, sup = os.path.join(area, "material.ts"), os.path.join(area, "captions.sup")
    recordings.captions(sup, SECONDS)
    ff("-i", PICTURE, "-i", WAV, "-itsoffset", "0.07", "-fix_sub_duration", "-i", sup, "-map", "0:v", "-map", "1:a", "-map", "1:a", "-map", "2:s", "-map", "2:s", "-c:v", "copy", *AC3, "-ac:a:1", "2", "-c:s", "dvbsub", *SPOKEN, "-pes_payload_size", "0", "-muxdelay", "0", p)
    material, day = recordings.pieces(open(p, "rb").read()), 14 * 3600
    blind, last = dict(lag=0, pauses=[(SEEN, 10.5, 20)]), dict(lag=0.3, wait=0.9, behind=1.2, jumps=[(22.4, -7)])
    for name, jump, late, gone, args, more in (("an hour", 3600, {MORE: 30}, 0, (), {}), ("14 hours", day, {OTHER: 25, MORE: 30}, 2, (), {}), ("14 hours back", -day, {OTHER: 25, MORE: 30}, 0, (), {}),
                                               ("20 s back, no picture", -19.6, {}, 0, (), blind), ("12 s back, no picture", -12, {}, 0, (), blind), ("7 s back, subtitles sent last", -7, {}, 0, (), last),
                                               ("a late track that was chosen", day, {OTHER: 25}, None, ("--track", "1"), {}), ("a late picture", day, {SEEN: 25}, None, (), {})):
        what = recordings.Mishaps(random.Random(0), SECONDS)
        vars(what).update(dict(lag=2, jumps=[(20.5, jump)], losses=[], pauses=[], late=late, early={}, begins=1000) | more)
        data, true = what.record(material)
        f = os.path.join(area, "films", name + ".ts")
        open(f, "wb").write(data)
        job = convert(area, f, *args)
        if gone is None:
            check(job["Stage"] == 6 and "jumps by more than 13 hours" in job["Note"], "%s: stage %d, %s" % (name, job["Stage"], job["Note"]))
            continue
        check(job["Stage"] == 4 and any(r.startswith("%d track(s) were left out" % gone) for r in job["Remarks"]) == (gone > 0), "%s: %s %s" % (name, job["Note"], job["Remarks"]))
        kept = [k for k in TRACKS if not gone or k not in late]
        new = [times(job["Output"], t) for t in ("v:0", "a:1", "a:2", "s:0", "s:1") if gone == 0 or t not in ("a:2", "s:1")]
        guide, moved = (SOUND, new[1]) if more is blind else (SEEN, new[0])
        due = lambda k: np.interp(true[k], true[guide], moved) if len(moved) == len(true[guide]) else 9999
        texts = [np.abs(b - due(k)).max() if len(b) == len(true[k]) else 9999 for k, b in zip(kept, new) if k in (TEXT, MORE)]
        worst, off = recordings.apart([true[k] for k in kept], new, what.calm), apart(job["Output"])
        said.append("%s: %.2f s, sound %.0f ms" % (name, max(texts), max(off, key=abs)))
        check(max(texts) < 0.1 and worst < 0.1 and len(off) > 5 and max(map(abs, off)) < 2, "%s: subtitles off by %s s, tracks apart by %.2f s, sound %s ms" % (name, texts, worst, off))
    check(True, "off after a jump by " + "; ".join(said))


@test
def several_programmes_in_one_recording():
    area = fresh("programmes")
    f = channel(area)
    names = inside("[void]$tools.GetMethod('Locate').Invoke($null, @()); [Overhead.MediaFile]::Read('%s', [Threading.CancellationToken]::None).Audio.Station" % f)
    check(names == ["One", "Two"], "names of the programmes: %s" % names)
    for track, width, language in ((0, 320, "eng"), (1, 160, "fre")):
        job = convert(area, f, "--track", str(track))
        check(job["Stage"] == 4 and any("several programs" in r for r in job["Remarks"]), "track %d: %s %s" % (track, job["Note"], job["Remarks"]))
        s = probe(job["Output"], "stream=codec_type,width:stream_tags=language")["streams"]
        got = [x.get("width") or x["tags"]["language"] for x in s]
        off, first = apart(job["Output"]), [times(job["Output"], t)[0] for t in ("v:0", "a:0", "a:1")]
        wrong = track == 0 and in_step(f, job)
        check(got == [width, language, language] and len(off) > 7 and max(map(abs, off)) < 2 and max(first) < 0.1 and not wrong, "track %d: %s, %s ms, begins at %s %s" % (track, got, off, first, wrong))
        shutil.rmtree(os.path.join(area, "work"))
        os.remove(job["Output"])
    check(True, "the new film has only the programme of the chosen sound, whichever it is")


@test
def a_track_that_begins_after_the_clock_has_jumped():
    """Stereo from the beginning. The 5.1 track is announced, but comes only in the second part, whose clock is another. After more than 13 hours, ffmpeg cannot keep it in step."""
    area, said = fresh("after"), []
    p = [os.path.join(area, n) for n in ("first.ts", "second.ts")]
    for part, seconds, drop in zip(p, (64, 30), ("noise=drop=1", "null")):
        ff("-stream_loop", "1", "-i", PICTURE, "-stream_loop", "1", "-i", WAV, "-map", "0:v", "-map", "1:a", "-map", "1:a", "-t", str(seconds), "-c:v", "copy", "-c:a:0", "mp2", "-ac:a:0", "2", "-c:a:1", "ac3", "-b:a:1", "448k",
           *ENGLISH, "-metadata:s:a:1", "language=eng", "-bsf:a:1", drop, "-output_ts_offset", "200", part)
    for jump, track in ((5000, 1), (-60, 1), (80000, 0)):
        f = os.path.join(area, "films", "Late %d.ts" % jump)
        open(f, "wb").write(open(p[0], "rb").read() + recordings.shifted(open(p[1], "rb").read(), recordings.TRACKS, 64 + jump))
        job = convert(area, f)
        check(job["Stage"] == 4 and job["Track"] == track and any("left out" in r for r in job["Remarks"]) == (not track), "%d s: %s, track %d %s" % (jump, job["Note"], job["Track"], job["Remarks"]))
        wrong, off = in_step(f, job), apart(job["Output"], 1 + track)
        most = 2 if track else 10  # 64 s of mp2 end 8 ms late, so the old stereo may overlap by that at the join. The new sound stays whole there, and the film's entry says "within 8 ms".
        check(not wrong and off and max(map(abs, off)) < most and abs(max(map(abs, off)) - abs(job["SyncMs"])) < 2 and 93 < job["Seconds"] < 95, "%d s: %s %s ms, said %s, %.0f s long" % (jump, wrong, off, job["SyncMs"], job["Seconds"]))
        said.append("%+d s: %s" % (jump, "5.1" if track else "stereo"))
    check(True, "in step with the picture after jumps by " + ", ".join(said))


@test
def a_hole_in_a_recording():
    """400,000 zero bytes where there was no signal. Left to itself, ffprobe gives up after 65,536 of them, and ffmpeg reads on."""
    a = fresh("hole")
    def make():
        f = film(a, "Hole.ts")
        data = bytearray(open(f, "rb").read())
        at = len(data) // 2
        data[at:at + 400000] = bytes(400000)
        open(f, "wb").write(data)
        return f
    all_done(a, {"what comes after it stays in its place": make}, look=lambda old, job: in_step(old, job, still=3.5))



@test
def the_last_check_does_not_depend_on_chance():
    """Asked for everything from some place on, ffprobe 9 uses memory that it never set. What it reads then depends on how large the environment is."""
    area = fresh("chance")
    said = inside("""[void]$tools.GetMethod('Locate').Invoke($null, @()); $go = [Threading.CancellationToken]::None; $film = '%s'
        $reaches = $tools.Assembly.GetType('Overhead.Converter').GetMethod('Reaches', [Reflection.BindingFlags]'NonPublic, Static')
        foreach ($n in 0..99) { $env:PADDING = 'x' * (16 * $n); $reaches.Invoke($null, @($film, 1, 47.5, $go)) }
        $reaches.Invoke($null, @($film, 1, 50.5, $go))""" % film(area, "Film.mkv"))
    check(said == ["True"] * 100 + ["False"], "right for 100 sizes of the environment" if len(said) == 101 else str(said[:3]))


@test
def one_track_pauses():
    """ffmpeg takes ten seconds without any packet of a track for a clock that jumps, and moves all tracks."""
    a = fresh("pause")
    pause = lambda first, last, piece: "noise=drop=between(n\\,%d\\,%d)" % (first / piece, last / piece)
    own = lambda name, first, last: again(film(a, "x" + os.path.splitext(name)[1]), name, "-bsf:a", pause(first, last, 0.032))
    def other():
        f = os.path.join(a, "films", "Other.ts")
        ff("-i", PICTURE, "-i", WAV, "-map", "0:v", "-map", "1:a", "-map", "1:a", "-c:v", "copy", "-c:a:0", "ac3", "-b:a:0", "448k", "-c:a:1", "mp2", "-ac:a:1", "2", "-pes_payload_size", "0",
           "-bsf:a:1", pause(18, 30, 0.024), *ENGLISH, "-metadata:s:a:1", "language=fre", f)
        return f
    all_done(a, {"the film's own sound for 25 s": lambda: own("Own.ts", 12, 37), "another track for 12 s": other, "near the end of an MKV": lambda: own("End.mkv", 35, 49.5)}, look=together)


@test
def recordings_that_begin_in_mid_picture():
    """A recorder starts anywhere: here 7 MB before the first picture that is complete in itself."""
    a = fresh("mid")
    def cut():
        whole = film(a, "x.ts", 0, 24, picture=("-vf", "noise=alls=100:allf=t", "-c:v", "libx264", "-preset", "ultrafast", "-crf", "4", "-g", "96", "-keyint_min", "96", "-sc_threshold", "0"))
        data = open(whole, "rb").read()
        os.remove(whole)
        f = os.path.join(a, "films", "Middle.ts")
        open(f, "wb").write(data[len(data) // 24 // 188 * 188:])
        return f
    all_done(a, {"all pictures from the first complete one on": cut}, look=lambda old, job: together(old, job, 96))


@test
def a_track_that_comes_with_the_film():
    """Stereo from the beginning, and 5.1 only when the film itself starts after 70 seconds."""
    area = fresh("leadin")
    f = os.path.join(area, "films", "Lead-in.ts")
    ff("-f", "lavfi", "-i", "testsrc2=s=160x90:r=10:d=95", "-stream_loop", "1", "-i", WAV, "-itsoffset", "70", "-i", WAV, "-map", "0:v", "-map", "1:a", "-map", "2:a", "-t", "95", "-c:v", "libx264", "-preset", "ultrafast", "-g", "10",
       "-c:a:0", "mp2", "-ac:a:0", "2", "-c:a:1", "ac3", "-b:a:1", "448k", *ENGLISH, "-metadata:s:a:1", "language=eng", f)
    job = convert(area, f)
    check(job["Stage"] == 4 and job["Track"] == 1, "%s, track %d" % (job["Note"], job["Track"]))
    off, wrong = apart(job["Output"], 2), together(f, job)
    check(not wrong and off and max(map(abs, off)) < 2, wrong or "the 5.1 track is found and taken, and it stays in its place (%.0f ms)" % max(off, key=abs))


@test
def what_cannot_be_kept_is_said():
    area = fresh("lost")
    # A station adds French for ten seconds.
    whole, part = b"", os.path.join(area, "part.ts")
    for start, seconds, more in ((0, 20, ()), (20, 10, ("-map", "1:a", "-c:a:1", "mp2", "-ac:a:1", "2", "-metadata:s:a:1", "language=fre")), (30, 20, ())):
        ff("-ss", str(start), "-t", str(seconds), "-i", PICTURE, "-ss", str(start), "-t", str(seconds), "-i", WAV, "-map", "0:v", "-map", "1:a", *more, "-c:a:0", "ac3", "-b:a:0", "448k", *ENGLISH,
           "-vf", "noise=alls=60:allf=t", "-c:v", "libx264", "-preset", "ultrafast", "-b:v", "6M", "-g", "24", "-output_ts_offset", str(start), part)
        whole += open(part, "rb").read()
    f = os.path.join(area, "films", "French.ts")
    open(f, "wb").write(whole)
    french = cli(area, f)[0][-1]
    # And a recording that never says how large its picture is.
    f = film(area, "Blind.ts", 0, 12)
    data = open(f, "rb").read()
    open(f, "wb").write(data.replace(b"\0\0\1\x67", b"\0\0\1\x78"))
    blind = cli(area, f)[0][-1]
    ok = french["Stage"] == 4 and any("begin only in the middle" in r for r in french["Remarks"]) and blind["Stage"] == 5 and "picture of this film cannot be read" in blind["Note"]
    check(ok, "tracks that come and go get a remark; a film without a readable picture is left alone" if ok else str([(j["Stage"], j["Note"], j["Remarks"]) for j in (french, blind)]))


@test
def films_from_windows_own_encoder():
    """The times of Windows Media sound stray by up to 50 ms from where its frames really are. Its sound must not be cut or stretched for that."""
    a = fresh("windows")
    def make(name, rate, bits, kind):
        src = os.path.join(a, "in.mp4")
        ff("-i", PICTURE, "-i", WAV, "-map", "0:v", "-map", "1:a", "-c:v", "copy", "-c:a", "aac", "-ac", "2", "-b:a", "320k", src)
        p = subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", os.path.join(ROOT, "tests", "wmv.ps1"), "-In", src, "-Folder", os.path.join(a, "films"), "-Name", name, "-Rate", str(rate), "-Bits", str(bits), "-Kind", kind],
                           capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=100)
        f = os.path.join(a, "films", name)
        if p.returncode or not os.path.exists(f):
            raise RuntimeError("Windows' encoder: " + p.stdout + p.stderr)
        return f
    def steady(old, job):
        off = behind(timeline(WAV, 0), timeline(job["Output"], 0))
        return "" if len(off) > 7 and max(off) - min(off) < 1 else "cut or stretched: %s" % off
    all_done(a, {"WMA": lambda: make("Old.wmv", 44100, 128000, "WMA8"), "WMA Professional": lambda: make("Pro.wmv", 48000, 440000, "WMA9")}, look=steady)


@test
def avi_films_with_newer_pictures():
    """AVI does not say when H.264 pictures are shown. All of them must be there, evenly spaced and in time with the sound."""
    a = fresh("avi")
    def even(old, job):
        said = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "frame=pts_time", "-of", "csv=p=0", job["Output"]], capture_output=True, text=True, stdin=subprocess.DEVNULL).stdout
        shown, first = np.array([float(t.strip(",")) for t in said.split()]), 24 if old.endswith("Cut.avi") else 0
        off = np.abs(shown - np.arange(first, first + len(shown)) / 24)[:-4]  # the last ones may be a little off
        return "" if len(shown) == 24 * SECONDS - 2 * first and off.max() < 0.005 and abs(times(job["Output"], "a:1")[0]) < 0.005 else "%d pictures, up to %.0f ms off" % (len(shown), 1000 * off.max())
    h264 = lambda *more: ("-c:v", "libx264", "-preset", "veryfast", *more)
    def cut():
        """The first second is cut off, so it begins in the middle of a group of 48 pictures. Only from the next group on can it be seen."""
        whole = film(a, "x.avi", picture=h264("-bf", "3", "-g", "48", "-keyint_min", "48", "-sc_threshold", "0"))
        return again(whole, "Cut.avi", "-copyinkf", "-bsf:v", "noise=drop=lt(n\\,24),setts=dts=DTS-24:pts=PTS-24", "-bsf:a", "noise=drop=lt(n\\,31),setts=ts=TS-31*DURATION")
    all_done(a, {"B-frames": lambda: film(a, "B.avi", picture=h264("-bf", "3", "-b_strategy", "0")), "nested B-frames": lambda: film(a, "Nested.avi", picture=h264("-bf", "4", "-x264-params", "b-pyramid=normal")),
                 "none": lambda: film(a, "None.avi", picture=h264("-bf", "0")), "every picture complete in itself": lambda: film(a, "Intra.avi", picture=h264("-g", "1")), "cut in mid group": cut}, look=even)


@test
def films_that_do_not_start_at_zero():
    a = fresh("zero")
    def ahead():
        """A recording with a data track that starts half a second before picture and sound."""
        data = os.path.join(a, "id3.bin")
        open(data, "wb").write(b"ID3\x04\x00\x00\x00\x00\x00\x0a" + b"\0" * 400)
        f = os.path.join(a, "films", "Data.ts")
        ff("-f", "data", "-i", data, "-itsoffset", "0.5", "-i", PICTURE, "-itsoffset", "0.5", "-i", WAV, "-map", "1:v", "-map", "2:a", "-map", "0:d", "-c:v", "copy", *AC3, "-c:d", "copy", *ENGLISH, f)
        return f
    all_done(a, {
        "cut MP4": lambda: again(film(a, "x.mp4", codec=AAC), "Cut.mp4", before=("-ss", "2.3")),
        "starts at 100 s": lambda: again(film(a, "x.mkv"), "Hundred.mkv", "-output_ts_offset", "100"),
        "data half a second ahead": ahead,
        "a subtitle 1.7 s ahead": lambda: captioned(a, "Subtitle.ts", 1.7),
    })


@test
def a_recording_that_changes_format():
    area = fresh("change")
    def switching(name, parts, pause):
        whole, shifts, at = b"", [], 0
        for start, seconds, channels in parts:
            p = os.path.join(area, "p.ac3")
            ff("-ss", str(start), "-t", str(seconds), "-i", WAV, "-ac", str(channels), *AC3, p)
            whole += open(p, "rb").read()
            at += seconds
            shifts.append("gte(N\\,%d)*%g" % (round(at / 0.032), pause))
        p = os.path.join(area, "j.ac3")
        open(p, "wb").write(whole)
        x = os.path.join(area, "films", "x.mkv")
        ff("-i", PICTURE, "-i", p, "-map", "0:v", "-map", "1:a", "-c", "copy", *ENGLISH, x)
        shift = "(" + "+".join(shifts[:-1]) + ")/TB"
        return again(x, name, "-bsf:a", "setts=pts=PTS+%s:dts=DTS+%s" % (shift, shift))
    job = convert(area, switching("Pauses.mkv", ((0, 8, 2), (8, 24, 6), (32, 16, 2)), 0.2))
    check(job["Stage"] == 4, "with pauses: " + job["Note"])
    off = apart(job["Output"])
    check(off and max(map(abs, off)) < 2, "with pauses: %s ms" % off)
    # One second of 5.1 from the programme before must not make the whole recording 5.1.
    job = cli(area, switching("Mostly stereo.ts", ((0, 0.96, 6), (0.96, 40, 2)), 0))[0][-1]
    y = decoded(job["Output"])[:, 5 * FS:] / 8388608
    check(db(y[2]) > -45 and any("switches" in r for r in job["Remarks"]), "pauses of 0.2 s at each change are kept (%.0f ms); a stereo recording that begins in 5.1 is treated as stereo" % max(off, key=abs))


@test
def sound_that_ends_long_before_the_picture():
    """The app takes samples all over the film, also where there is no sound. ffmpeg 9 crashed there."""
    area = fresh("ends")

    def make(name, *codecs):
        f = os.path.join(area, "films", name)
        ff("-stream_loop", "5", "-i", PICTURE, "-i", WAV, "-map", "0:v", "-map", "1:a", *codecs, *AC3, *ENGLISH, f)
        return f

    def says_nothing():
        f = make("tag.mkv", "-c:v", "copy", "-write_crc32", "0")
        data = open(f, "rb").read()
        at = data.rindex(b"DURATION")  # how long the sound is
        open(f, "wb").write(data[:at] + b"COMMENTS" + data[at + 8:])
        return f

    all_done(area, {"MPEG": lambda: make("film.mpg", "-c:v", "mpeg2video"), "MKV": says_nothing, "MP4": lambda: make("film.mp4", "-c:v", "copy")})


@test
def old_sound_that_a_new_file_cannot_hold():
    area = fresh("repack")
    def samples(path, track):
        return subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-i", path, "-map", "0:a:%d" % track, "-c:a", "pcm_s32le", "-f", "md5", "-"], capture_output=True, text=True, stdin=subprocess.DEVNULL).stdout
    films = {
        "Blu-ray PCM": ("Disc.m2ts", ("-c:a", "pcm_bluray", "-sample_fmt", "s32")), "16-bit Blu-ray PCM": ("Disc 16.m2ts", ("-c:a", "pcm_bluray", "-sample_fmt", "s16")),
        "big-endian PCM": ("Mac.mov", ("-c:a", "pcm_f32be")), "phone sound": ("Phone.mov", ("-c:a", "libopencore_amrnb", "-ar", "8000", "-ac", "1", "-b:a", "12.2k")),
    }
    said = []
    for what, (name, codec) in films.items():
        f = film(area, name, codec=codec)
        job = convert(area, f)
        check(job["Stage"] == 4, "%s: %s" % (what, job["Note"]))
        new = probe(job["Output"])["streams"]
        check(samples(f, 0) == samples(job["Output"], 1) and any("same samples" in r for r in job["Remarks"]), "%s: the old track has other samples now" % what)
        said.append("%s as %s" % (what, [s["codec_name"] for s in new if s["codec_type"] == "audio"][1]))
    check("pcm_s24le" in said[0] and "pcm_s16le" in said[1], ", ".join(said) + ", sample for sample")


@test
def sound_that_is_announced_but_never_comes():
    area = fresh("dead")
    f = os.path.join(area, "films", "Radio.ts")
    ff("-i", PICTURE, "-i", WAV, "-map", "0:v", "-map", "1:a", "-map", "1:a", "-map", "1:a", "-c:v", "copy", "-c:a:0", "mp2", "-ac:a:0", "2", "-b:a:0", "192k", "-bsf:a:0", "noise=drop=1", "-c:a:1", "ac3", "-b:a:1", "448k", "-c:a:2", "ac3", "-ac:a:2", "2",
       "-metadata:s:a:0", "language=eng", "-metadata:s:a:1", "language=eng", "-metadata:s:a:2", "language=fre", f)
    job = convert(area, f)
    check(job["Stage"] == 4, job["Note"])
    tracks = [(s["codec_name"], s["channels"]) for s in probe(job["Output"])["streams"] if s["codec_type"] == "audio"]
    off = apart(job["Output"])
    check(job["Track"] == 1 and tracks == [("dts", 8), ("ac3", 6), ("ac3", 2)] and max(map(abs, off)) < 2 and any("left out" in r for r in job["Remarks"]), "left out with a remark, the others are kept: %s" % tracks)


@test
def very_long_names():
    area = fresh("long")
    f = film(area, "x" * 238 + ".mkv", 0, 12)
    job = convert(area, f)
    check(job["Stage"] == 4 and len(os.path.basename(job["Output"])) < 250, "a name of 242 letters: " + job["Note"])


@test
def folders_that_go_away_and_come_back():
    """One film has its track by then, one its master, and one nothing. Then the work folder is moved too: what is in it stays in use."""
    area = fresh("away")
    films, away, track = os.path.join(area, "films"), os.path.join(area, "unplugged"), "$s.TrackOf($s.Jobs[0])"
    for name in ("One.mkv", "Two.mkv", "Zero.mkv"):
        film(area, name, 0, 12)
    begun = app(area, """[void]$s.Add('%s', -1); [void]$w.Step(); [void]$w.Step(); $s.Jobs[0].Later = [DateTime]::MaxValue; [void]$w.Step(); Show; Test-Path %s; $s.Whole($s.Jobs[1])""" % (films, track))
    os.rename(films, away)
    waits = cli(area)[0]
    os.rename(away, films)
    os.rename(os.path.join(area, "work"), os.path.join(area, "moved"))

    back = app(area, "$s.Close(); $s = [Overhead.Store]::new('%s'); $w = [Overhead.Worker]::new($s, $set); Test-Path %s; $s.Whole($s.Jobs[1]); $n = 0; while ($w.Step()) { $n++ }; $n; Show" % (os.path.join(area, "moved"), track))
    ok = (begun == ["Ready |", "Ready |", "Waiting |", "True", "True"] and [j["Stage"] for j in waits] == [2, 2, 0] and any("can be reached again" in j["Note"] for j in waits)
          and back[:3] == ["True", "True", "6"] and [x.split(" |")[0] for x in back[3:]] == ["Done"] * 3 and len(os.listdir(films)) == 6)  # 1 step for the first, 2 for the second, 3 for the last
    check(ok, "\"%s\" All go on when it is back, also from a work folder that was moved." % [j["Note"] for j in waits if j["Note"]][0] if ok else str((begun, [(j["Stage"], j["Note"]) for j in waits], back, os.listdir(films))))


@test
def only_films_of_the_library_are_taken():
    area = fresh("walk")
    f = film(area, "Film.mkv", 0, 12)
    library = os.path.join(area, "films")
    for place in ("$RECYCLE.BIN\\S-1", "#recycle", "@Recycle", "Overhead\\Jobs\\~aaaaa", "Overhead\\Something else", "Show\\Season 1", "Disc (2001)\\BDMV\\STREAM", "DVD\\VIDEO_TS"):
        os.makedirs(os.path.join(library, place))
        shutil.copy(f, os.path.join(library, place, "In here.mkv"))
    p = subprocess.run([CLI, "run", "--work", os.path.join(library, "Overhead"), library], capture_output=True, text=True, encoding="utf-8", stdin=subprocess.DEVNULL, timeout=100)
    got = [os.path.relpath(json.loads(l)["Source"], library) for l in p.stdout.splitlines()]
    check(got == ["Film.mkv", "Show\\Season 1\\In here.mkv"], "films, but no recycle bins, no parts of discs and nothing from the app's own folder" if len(got) == 2 else str(got))


@test
def no_helper_stays_behind():
    # Two films. The engine is stopped during the first: that must also end its ffmpeg, which would keep the film locked.
    area = fresh("helpers")
    films = os.path.join(area, "films")
    for name in ("a", "b"):
        ff("-f", "lavfi", "-i", "anoisesrc=r=48000:d=900:a=0.1", "-ac", "2", "-c:a", "flac", os.path.join(films, name + ".mkv"))
    with at_work(area, films) as p:
        growing(area, name="a")
        find = "Get-CimInstance Win32_Process -Filter \"Name='overhead-core.exe' and ParentProcessId=%d\" | ForEach-Object { Stop-Process -Id $_.ProcessId -Force }" % p.pid
        subprocess.run(["powershell", "-NoProfile", "-Command", find], stdin=subprocess.DEVNULL, timeout=60)
        growing(area, name="b")
        try:
            os.rename(os.path.join(films, "a.mkv"), os.path.join(films, "free.mkv"))  # fails while an ffmpeg still reads it
            free = True
        except PermissionError:
            free = False
        jobs = [json.loads(l) for l in p.communicate(timeout=200)[0].splitlines()]
    ok = free and [j["Stage"] for j in jobs] == [6, 4] and not left(area)
    check(ok, "\"%s\" The next film goes on, the first is not kept open, and its half master is gone." % jobs[0]["Note"] if ok else str((free, left(area), [(j["Stage"], j["Note"]) for j in jobs])))


@test
def a_helper_that_freezes_is_started_again():
    # Seen for real when somebody connected by Remote Desktop: helpers stand still and never end.
    area = fresh("frozen")
    films = os.path.join(area, "films")
    for name in ("a", "b"):
        ff("-f", "lavfi", "-i", "anoisesrc=r=48000:d=600:a=0.1", "-ac", "2", "-c:a", "flac", os.path.join(films, name + ".mkv"))
    froze = []
    with at_work(area, "--patience", "4", films) as p:
        for letter, helper in (("a", "ffmpeg.exe"), ("b", "overhead-core.exe")):
            growing(area, name=letter)
            froze.append(freeze(p.pid, helper))
        jobs = [json.loads(l) for l in p.communicate(timeout=200)[0].splitlines()]
    ok = all(froze) and [j["Stage"] for j in jobs] == [4, 4] and all(abs(j["Seconds"] - 600) < 0.1 and times(j["Output"], "a:0")[-1] > 599.9 for j in jobs)
    check(ok, "ffmpeg and the engine were frozen in the middle; both films are complete" if ok else str((froze, [(j["Stage"], j["Note"], j["Seconds"]) for j in jobs])))


def freeze(parent, name):
    """Stops every thread of a child process, as if it hung."""
    import ctypes
    k, n = ctypes.windll.kernel32, ctypes.windll.ntdll
    k.OpenProcess.restype = ctypes.c_void_p
    find = "Get-CimInstance Win32_Process -Filter \"Name='%s' and ParentProcessId=%d\" | ForEach-Object { $_.ProcessId }" % (name, parent)
    found = subprocess.run(["powershell", "-NoProfile", "-Command", find], capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=60).stdout.split()
    for pid in found:
        handle = k.OpenProcess(0x0800, False, int(pid))
        n.NtSuspendProcess(ctypes.c_void_p(handle))
        k.CloseHandle(ctypes.c_void_p(handle))
    return len(found)


if __name__ == "__main__":
    material()
    code = run(sys.argv[1:], workers=3)
    if not code:
        tidy()
    sys.exit(code)
