"""Tests of the converter: reading any kind of film, the work folder, and what can go wrong with files and drives.

    python tests/test_app.py               all tests
    python tests/test_app.py late folder   only tests whose name contains a word

Two files in tests/samples have sound that is in Atmos already, to see that the app leaves it alone. Others can be named
in the environment variables OVERHEAD_ATMOS_SAMPLE (Dolby Digital Plus) and OVERHEAD_TRUEHD_SAMPLE (TrueHD).
"""
import ctypes
import json
import msvcrt
import os
import shutil
import subprocess
import sys
import threading
import time

from films import *
from harness import check, run, test
from lab import *


# ---- roll call: every channel says its name -----------------------------------

LAYOUTS = {
    "mono": "FC", "stereo": "FL FR", "2.1": "FL FR LFE", "3.0": "FL FR FC", "quad": "FL FR BL BR", "4.0": "FL FR FC BC",
    "5.0(side)": "FL FR FC SL SR", "5.1": "FL FR FC LFE BL BR", "5.1(side)": "FL FR FC LFE SL SR", "6.1": "FL FR FC LFE BC SL SR",
    "7.1": "FL FR FC LFE BL BR SL SR",
}
TONE = {"FL": 440, "FR": 520, "FC": 610, "LFE": 60, "BL": 700, "BR": 810, "SL": 930, "SR": 1050, "BC": 1180}


def roll_call(path, layout, codec, *opts, rate=48000, picture=True):
    """A film whose channels play one after the other, each with a tone of its own."""
    names = LAYOUTS[layout].split()
    n = int(rate * (0.6 * len(names) + 0.4))
    t = np.arange(int(rate * 0.4)) / rate
    x = np.zeros((n, len(names)), np.float32)
    for i, name in enumerate(names):
        a = int(rate * (0.2 + 0.6 * i))
        x[a:a + len(t), i] = 0.25 * np.sin(2 * np.pi * TONE[name] * t) * np.minimum(1, np.minimum(t, t[::-1]) / 0.02)
    raw = path + ".raw"
    x.tofile(raw)
    video = ["-f", "lavfi", "-i", "testsrc2=s=160x90:r=24:d=%.3f" % (n / rate)] if picture else []
    vcodec = ["-c:v", "mpeg4"] if path.endswith((".avi", ".mpg", ".wmv")) else ["-c:v", "libx264", "-preset", "ultrafast"]
    if path.endswith(".mpg"):
        vcodec = ["-c:v", "mpeg2video"]
    if path.endswith(".webm"):
        vcodec = ["-c:v", "libvpx", "-deadline", "realtime"]
    ff("-f", "f32le", "-ar", str(rate), "-ch_layout", layout, "-i", raw, *video, "-map", "0:a", *(["-map", "1:v", *vcodec] if picture else []),
       "-c:a", codec, "-strict", "-2", "-metadata:s:a:0", "language=eng", *opts, path)
    os.remove(raw)
    return names


def expected(names):
    """Where each source channel must come out, and how loud."""
    sides, backs = "SL" in names, "BL" in names
    gain = 1.0 if "FC" in names or sides or backs or "BC" in names else np.sqrt(0.5)  # a centre is only made where there are no surrounds
    at = {"FL": [0], "FR": [1], "FC": [2], "LFE": [3], "SL": [4], "SR": [5], "BL": [6 if sides else 4], "BR": [7 if sides else 5], "BC": [6, 7] if sides or backs else [4, 5]}
    return {n: (at[n], gain * (np.sqrt(0.5) if n == "BC" else 1)) for n in names}


def heard(y, names, late=0.0, any_lfe=False):
    """Finds every channel's tone in the result. Returns a list of faults."""
    faults = []
    want = expected(names)
    behind = "BC" in names and "SL" not in names and "BL" not in names
    for i, name in enumerate(names):
        a = int(FS * (late + 0.2 + 0.6 * i + 0.05))
        t = np.arange(int(FS * 0.3)) / FS
        ref = np.exp(-2j * np.pi * TONE[name] * t)
        level = [abs(np.dot(c[a:a + len(t)], ref)) * 2 / len(t) / 0.25 for c in y]
        for c in range(12):
            target = want[name][1] if c in want[name][0] else 0
            if name == "LFE" and c == 3 and any_lfe:
                continue
            if name == "BC" and behind and c in (4, 5, 6, 7):  # one channel straight behind: four fifths belong in the rear pair
                target = np.sqrt(0.5) * (0.8 if c > 5 else 0.2)
            # Right after a tone on the other side, a trace of the next one (-24 dB) goes overhead.
            if abs(level[c] - target) > (0.15 if target else 0.1):
                faults.append("%s in %s: %.2f instead of %.2f" % (name, OUT[c], level[c], target))
        # the tone must also start on time
        total = np.sum(np.abs(y), 0)[int(FS * (late + 0.6 * i + 0.1)):int(FS * (late + 0.6 * i + 0.4))]
        start = np.argmax(total > 0.06) / FS if np.max(total) > 0.06 else 9
        if abs(start - 0.1 - 0.006) > 0.012:
            faults.append("%s starts %.0f ms off" % (name, 1000 * (start - 0.106)))
    return faults


FORMATS = [
    ("ac3 stereo", ".mkv", "stereo", "ac3", 48000), ("ac3 5.1", ".mkv", "5.1(side)", "ac3", 48000), ("eac3 5.1", ".mkv", "5.1(side)", "eac3", 48000),
    ("eac3 mp4", ".mp4", "5.1(side)", "eac3", 48000), ("aac mono", ".m4v", "mono", "aac", 48000), ("aac stereo", ".mp4", "stereo", "aac", 48000),
    ("aac 5.1", ".mp4", "5.1", "aac", 48000), ("aac 5.1 44k", ".mkv", "5.1", "aac", 44100), ("aac 7.1", ".mkv", "7.1", "aac", 48000),
    ("truehd 5.1", ".mkv", "5.1(side)", "truehd", 48000), ("dts 5.1", ".mkv", "5.1(side)", "dca", 48000), ("flac 7.1", ".mkv", "7.1", "flac", 48000),
    ("flac 6.1", ".mkv", "6.1", "flac", 48000), ("flac 4.0", ".mkv", "4.0", "flac", 48000), ("flac quad", ".mkv", "quad", "flac", 48000),
    ("flac 3.0 96k", ".mkv", "3.0", "flac", 96000), ("pcm 2.1", ".mkv", "2.1", "pcm_s16le", 48000), ("pcm 5.0", ".mov", "5.0(side)", "pcm_s24le", 48000),
    ("opus 5.1", ".webm", "5.1", "libopus", 48000), ("opus 7.1", ".mkv", "7.1", "libopus", 48000), ("vorbis 5.1", ".mkv", "5.1", "libvorbis", 48000),
    ("mp3 avi", ".avi", "stereo", "libmp3lame", 48000), ("mp2 mpg", ".mpg", "stereo", "mp2", 48000), ("ac3 ts", ".ts", "5.1(side)", "ac3", 48000),
    ("wma wmv", ".wmv", "stereo", "wmav2", 44100), ("alac mov", ".mov", "stereo", "alac", 48000),
]


@test
def every_format_and_layout_is_read():
    """And becomes a film with DTS:X, in which every channel plays in its place."""
    area = fresh("formats")
    names = {}
    for tag, ext, layout, codec, rate in FORMATS:
        names[tag] = roll_call(os.path.join(area, "films", tag + ext), layout, codec, rate=rate)
    jobs = with_masters(area, *[os.path.join(area, "films", f) for f in sorted(os.listdir(os.path.join(area, "films")))])
    bad = [] if len(jobs) == len(FORMATS) else ["%d jobs for %d files" % (len(jobs), len(FORMATS))]
    for j in jobs:
        tag = os.path.splitext(os.path.basename(j["Source"]))[0]
        if j["Stage"] != 4 or abs(j["SyncMs"]) > 3:
            bad.append("%s: %s %.1f ms off" % (tag, j["Note"], j["SyncMs"]))
            continue
        # What the encoders that made these files did to them: any player plays it the same way.
        late = {"wma wmv": 0.045, "mp3 avi": 0.023}.get(tag, 0)
        lfe = tag in ("dts 5.1", "vorbis 5.1")  # 10 dB too low, 2 dB too high
        bad += ["%s: %s" % (tag, f) for f in heard(sound(j), names[tag], late, lfe) if not (lfe and f.startswith("LFE starts"))]
        if "DTS:X" not in tracks(j["Output"])[2][0]["profile"]:
            bad.append(tag + " has no DTS:X")
    bad += left(area)
    check(not bad, "%d files, every channel in its place, on time and at its level; at most %.1f ms off in the end" % (len(jobs), max(abs(j["SyncMs"]) for j in jobs)) if not bad else "; ".join(bad[:12]))


@test
def one_broken_sample_spoils_no_film():
    """It is far louder than any sound. The engine leaves such samples out, so the last check, which compares the new sound with the old one, has to do the same."""
    area = fresh("one_sample")
    for name, seconds, quiet, value in (("1000 in silence.mkv", 60, 15, 1000), ("20 in silence.mkv", 60, 15, 20), ("1000 in a short film.mkv", 10, 0, 1000)):
        x = full(seconds)
        x[:quiet * FS] = 0
        x[8 * FS, 0] = value
        film(area, name, x, seconds, 0.0, True, "-c:a", "pcm_f32le", "-sample_fmt", "flt")
    jobs, said = cli(area, os.path.join(area, "films"))
    ok = len(jobs) == 3 and all(j["Stage"] == 4 for j in jobs)
    check(ok, "in silence and in a short film" if ok else str([(j["Name"], j["Note"]) for j in jobs]) + said)


@test
def sound_that_starts_late_stays_late():
    area = fresh("late")
    f = os.path.join(area, "films", "x.mkv")
    roll_call(f, "5.1(side)", "ac3")
    late = os.path.join(area, "films", "late.mkv")
    ff("-i", f, "-itsoffset", "0.7", "-i", f, "-map", "0:v", "-map", "1:a", "-c", "copy", late)
    ts = os.path.join(area, "films", "late.ts")
    ff("-i", late, "-c", "copy", ts)
    jobs = with_masters(area, late, ts)
    bad = [os.path.basename(j["Source"]) + ": " + x for j in jobs for x in (heard(sound(j), LAYOUTS["5.1(side)"].split(), 0.7) if j["Stage"] == 4 else [j["Note"]])]
    check(len(jobs) == 2 and not bad, "0.7 s late in MKV and in a transport stream" if len(jobs) == 2 and not bad else "%d films; " % len(jobs) + "; ".join(bad[:6]))


@test
def recording_that_switches_formats_keeps_its_length():
    area = fresh("switch")
    a, b = os.path.join(area, "a.ac3"), os.path.join(area, "b.ac3")
    ff("-f", "lavfi", "-i", "sine=440:r=48000:d=20", "-af", "volume=0.5,pan=stereo|c0=c0|c1=0*c0", "-c:a", "ac3", a)
    ff("-f", "lavfi", "-i", "sine=880:r=48000:d=60", "-af", "volume=0.5,pan=5.1(side)|c0=0*c0|c1=0*c0|c2=0*c0|c3=0*c0|c4=c0|c5=0*c0", "-c:a", "ac3", b)
    joined = os.path.join(area, "j.ac3")
    with open(joined, "wb") as f:
        for p in (a, b, a):
            f.write(open(p, "rb").read())
    film = os.path.join(area, "films", "tv.ts")
    ff("-f", "lavfi", "-i", "testsrc2=s=160x90:r=25:d=100", "-i", joined, "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "copy", film)
    j = with_masters(area, film)[0]
    y = sound(j)
    at = lambda c, s, hz: abs(np.dot(y[c][int(s * FS):int(s * FS) + FS], np.exp(-2j * np.pi * hz * np.arange(FS) / FS))) * 2 / FS
    good = j["Stage"] == 4 and abs(y.shape[1] / FS - 100) < 0.1 and at(0, 10, 440) > 0.03 and at(4, 50, 880) > 0.03 and at(0, 90, 440) > 0.03 and at(4, 10, 880) < 0.003
    check(good and any("switches" in r for r in j["Remarks"]), "stereo, 5.1, stereo: %.2f s of 100 s, 5.1 part on the left surround" % (y.shape[1] / FS) if good else str((j["Stage"], j["Note"], j["Remarks"], y.shape)))


@test
def the_right_track_is_chosen():
    area = fresh("choice")
    films = os.path.join(area, "films")
    base = os.path.join(area, "b.mka")
    ff("-f", "lavfi", "-i", "anoisesrc=r=48000:d=4:a=0.1", "-ac", "6", "-c:a", "ac3", base)
    st = os.path.join(area, "s.mka")
    ff("-i", base, "-ac", "2", "-c:a", "aac", st)
    def film(name, *tracks):
        args, maps, tags = [], [], []
        for i, (src, lang, title, disp) in enumerate(tracks):
            args += ["-i", src]
            maps += ["-map", "%d:a" % i]
            tags += ["-metadata:s:a:%d" % i, "language=" + lang, "-metadata:s:a:%d" % i, "title=" + title, "-disposition:a:%d" % i, disp or "0"]
        ff(*args, *maps, "-c", "copy", *tags, os.path.join(films, name + ".mkv"))
    film("english second", (base, "fre", "", "default"), (base, "eng", "", ""))
    film("commentary first", (base, "eng", "Commentary by the director", "default"), (st, "eng", "Stereo", ""))
    film("no english", (st, "jpn", "", ""), (base, "kor", "", "default"))
    film("untagged", (base, "und", "", ""))
    film("best of two", (st, "eng", "", "default"), (base, "eng", "Surround", ""))
    want = {"english second": (1, 4), "commentary first": (1, 4), "no english": (1, 4), "untagged": (0, 4), "best of two": (1, 4)}
    if SAMPLE:
        film("korean atmos", (SAMPLE, "kor", "", "default"), (base, "eng", "", ""))
        film("english atmos", (base, "eng", "", "default"), (SAMPLE, "eng", "", ""))
        want.update({"korean atmos": (1, 4), "english atmos": (-1, 5)})
    jobs, said = cli(area, films)
    got = {os.path.splitext(os.path.basename(j["Source"]))[0]: (j["Track"], j["Stage"]) for j in jobs}
    note = [j["Note"] for j in jobs if j["Stage"] == 5]
    check(got == want, "%d films: right language, no commentary, best track%s" % (len(want), "; Atmos left alone: " + note[0] if note else "") if got == want else str((got, [j["Note"] for j in jobs])) + said)


@test
def fake_surround_is_noticed():
    area = fresh("fake")
    f = os.path.join(area, "films", "fake.mkv")
    ff("-f", "lavfi", "-i", "anoisesrc=r=48000:d=20:a=0.1:seed=1", "-f", "lavfi", "-i", "anoisesrc=r=48000:d=20:a=0.1:seed=2",
       "-filter_complex", "[0][1]amerge=2,pan=5.1(side)|c0=c0|c1=c1|c2=0*c0|c3=0*c0|c4=0*c0|c5=0*c0", "-c:a", "ac3", f)
    job = with_masters(area, f)[0]
    y = sound(job)
    check(job["Stage"] == 4 and db(y[4]) > -60 and any("no surround sound of its own" in r for r in job["Remarks"]), "5.1 track with stereo inside: surrounds were made, side left at %.0f dB; %s" % (db(y[4]), job["Note"]))


@test
def damaged_and_foreign_files_are_handled():
    area = fresh("damage")
    films = os.path.join(area, "films")
    good = os.path.join(area, "good.mkv")
    ff("-f", "lavfi", "-i", "testsrc2=s=160x90:r=24:d=30", "-f", "lavfi", "-i", "anoisesrc=r=48000:d=30:a=0.1", "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "ac3", "-ac", "6", good)
    data = bytearray(open(good, "rb").read())
    for at in range(len(data) // 3, len(data) // 3 + 60000, 997):
        data[at:at + 40] = b"\0" * 40
    open(os.path.join(films, "damaged.mkv"), "wb").write(data)
    open(os.path.join(films, "cut off.mkv"), "wb").write(data[: len(data) // 4])
    open(os.path.join(films, "not a film.mkv"), "wb").write(b"hello " * 5000)
    ff("-i", good, "-an", "-c", "copy", os.path.join(films, "silent film.mkv"))
    jobs, said = cli(area, films)
    r = {os.path.basename(j["Source"]): j for j in jobs}
    d = r["damaged.mkv"]
    ok = (d["Stage"] == 4 and abs(d["Seconds"] - 30) < 0.3 and d["Remarks"] and r["not a film.mkv"]["Stage"] == 6 and "cannot be read" in r["not a film.mkv"]["Note"]
          and r["silent film.mkv"]["Stage"] == 5 and "no sound" in r["silent film.mkv"]["Note"] and r["cut off.mkv"]["Stage"] == 4 and not left(area))
    check(ok, "damaged film: %.2f of 30 s kept in place, %s; other files: \"%s\" \"%s\"" % (d["Seconds"], d["Note"], r["not a film.mkv"]["Note"], r["silent film.mkv"]["Note"]) if ok else str([(k, v["Stage"], v["Seconds"], v["Note"], v["Remarks"]) for k, v in r.items()] + left(area)))


@test
def scripts_learn_whether_all_films_are_done():
    area = fresh("exitcode")
    f = noise(os.path.join(area, "films", "a.mkv"))
    calm = os.path.join(area, "films", "silent picture.mkv")
    ff("-f", "lavfi", "-i", "testsrc2=s=128x72:r=24:d=2", "-c:v", "libx264", "-preset", "ultrafast", calm)
    codes, bad = [], os.path.join(area, "films", "no film.mkv")
    with open(bad, "wb") as x:
        x.write(b"x" * 1000)
    for work, films in (("nothing", []), ("made", [f]), ("left alone", [calm]), ("fails", [calm, bad]), ("waits", [calm, os.path.join(area, "nowhere", "b.mkv")])):
        p = subprocess.run([CLI, "run", "--work", os.path.join(area, work), "--out", os.path.join(area, "new"), *films], capture_output=True, text=True, encoding="utf-8", stdin=subprocess.DEVNULL, timeout=100)
        codes.append((p.returncode, [json.loads(l)["Stage"] for l in p.stdout.splitlines()]))
    ok = codes == [(0, []), (0, [4]), (0, [5]), (1, [5, 6]), (1, [5, 0])]
    check(ok, "exit code 0 if nothing is left to do, 1 if a film failed or still waits" if ok else str(codes))


@test
def a_utf8_console_does_not_spoil_the_sound():
    area = fresh("console")
    f = os.path.join(area, "films", "x.mkv")
    roll_call(f, "5.1(side)", "ac3")
    made = []
    for number, page in enumerate(("chcp 65001 >nul & ", "")):
        p = subprocess.run('cmd /c "%s"%s" run --work "%s" --out "%s" --lang eng "%s""' % (page, CLI, os.path.join(area, "work%d" % number), os.path.join(area, "new%d" % number), f),
                           capture_output=True, text=True, encoding="utf-8", stdin=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW, timeout=60)
        made.append(json.loads([l for l in p.stdout.splitlines() if l.startswith("{")][0]))
    ok = [j["Stage"] for j in made] == [4, 4] and np.array_equal(*[decoded(j["Output"]) for j in made])
    check(ok, "same sound in a UTF-8 console" if ok else str([j["Note"] for j in made]))


# ---- the work folder --------------------------------------------------------------

@test
def a_job_file_gives_ffmpeg_no_strange_options():
    area = fresh("options")
    f = noise(os.path.join(area, "films", "a.mkv"))
    own, strange = "'-probesize','120M','-analyzeduration','100000M','-resync_size','100000000'", "'-probesize','7M','-no_such_option','1'"
    ours = inside("foreach ($p in @(%s), @(), @(%s), @('-probesize'), @('-probesize','-y')) { [Overhead.MediaFile]::Ours([string[]]$p) }; [Overhead.MediaFile]::Ours($null)" % (own, strange))
    said = app(area, """[void]$s.Add('%s', -1); [void]$w.Step()
        foreach ($p in @(%s), @(%s)) { $s.Jobs[0].Probe = $p; $s.Save($s.Jobs[0]); $s.Close(); $s = [Overhead.Store]::new($s.Folder); "[$($s.Jobs[0].Probe)]" }
        $w = [Overhead.Worker]::new($s, $set); Go""" % (f, own, strange))
    ok = ours == ["True", "True", "False", "False", "False", "False"] and said[:2] == ["[-probesize 120M -analyzeduration 100000M -resync_size 100000000]", "[]"] and len(said) == 3 and said[2].startswith("Done")
    check(ok, "it takes back the options that the app gives, and looks at the film anew if there are others" if ok else str((ours, said)))


@test
def what_a_crash_leaves_behind_is_put_right():
    area = fresh("ruins")
    jobs = os.path.join(area, "work", "Jobs")
    film, new = noise(os.path.join(area, "films", "a.mkv")), os.path.join(area, "films", "a - DTS-X upmix.mkv")
    other = noise(os.path.join(area, "films", "b.mkv"))
    halves = [os.path.join("~" + id_, name) for id_ in ("aaaab", "aaaac", "aaaag") for name in ("sound.atmos", "sound.atmos.audio", "sound.atmos.metadata", "draft\\sound.atmos.audio", "out\\sound.mka", "checked.mka")]
    theirs = ["Holiday\\sound.atmos", "~Their own\\sound.atmos", "a ~aaaab.txt", "package.json"]
    for name in halves + theirs:
        os.makedirs(os.path.dirname(os.path.join(jobs, name)), exist_ok=True)
        open(os.path.join(jobs, name), "w").write('{"name": "x"}')
    open(new, "wb").write(b"x")
    # The PC went down after a new film got its name, but before that was noted. Another film was being read.
    entry = lambda id_, source, stage, **more: json.dump(dict({"Id": id_, "Source": source, "SourceBytes": os.path.getsize(source), "Stage": stage, "Added": "2026-01-01"}, **more), open(os.path.join(jobs, id_ + ".json"), "w"))
    entry("aaaab", film, 3, Output=new, Master=os.path.join(jobs, "~aaaab", "sound.atmos"))
    entry("aaaac", other, 1, Master=os.path.join(jobs, "~aaaac", "sound.atmos"))
    open(os.path.join(jobs, "aaaad.json"), "wb").close()              # empty,
    open(os.path.join(jobs, "aaaae.json"), "wb").write(b"\0" * 700)   # full of zeros
    # The drive of a third film was away when it could not be saved, so its half new film stayed there. The last one names a file that is not Overhead's.
    away = [os.path.join(area, "films", n) for n in ("c - DTS-X upmix.mkv.aaaaf.part", "d - DTS-X upmix.mkv.aaaaa.part")]
    for id_, part in zip(("aaaaf", "aaaah"), away):
        open(part, "w").close()
        entry(id_, other, 6, Note="The new film cannot be saved.", WantedTrack=1 + away.index(part), Part=part, Added="2026-01-02")
    list_, said = cli(area)
    there = sorted(os.path.relpath(os.path.join(d, n), jobs) for d, _, names in os.walk(jobs) for n in names if n not in ["converted.txt"] + ["aaaa%s.json" % c for c in "bcdefh"])
    others = os.path.exists(away[1])
    if others:
        os.remove(away[1])
    ok = [j["Stage"] for j in list_] == [4, 4, 6, 6] and list_[0]["Output"] == new and there == sorted(theirs) and others and sorted(os.listdir(os.path.join(area, "films"))) == ["a - DTS-X upmix.mkv", "a.mkv", "b - DTS-X upmix.mka", "b.mkv"] and os.path.getsize(new) == 1
    check(ok, "a finished film is recognised, not made twice, and the other one is made; %d leftovers are gone, files of others stay; damaged job files do no harm" % (len(halves) + 1)
          if ok else str(([(j["Stage"], j["Note"], j["Output"]) for j in list_], said, there, os.listdir(os.path.join(area, "films")))))


@test
def what_older_versions_left_behind_is_put_right():
    """Up to version 1.2, films could go through Dolby's encoder, by hand. Those that wait for it are made with DTS:X now. What it has made took somebody work, so that stays."""
    area = fresh("older")
    work, films = os.path.join(area, "work"), os.path.join(area, "films")
    jobs, masters, results = [os.path.join(work, d) for d in ("Jobs", "1 Ready for Dolby", "2 From Dolby")]
    for d in (jobs, masters, os.path.join(results, "Not usable")):
        os.makedirs(d)
    said = "The source has no surround sound of its own, so all of it was made from left and right."
    def entry(id_, name, stage, note="", **more):
        source = noise(os.path.join(films, name + ".mkv"))
        text = json.dumps(dict({"Id": id_, "Source": source, "Below": "", "SourceBytes": os.path.getsize(source), "WantedTrack": -1, "Track": 0, "TrackText": "Unknown language, stereo, FLAC", "Language": "und", "Stage": stage, "Note": note,
                                "Remarks": [said], "Seconds": 5, "DtsX": False, "Master": "", "Output": "", "Part": "", "SyncMs": 0, "Probe": [], "Limit": 10, "Astray": [], "Retimed": {}, "Added": "/Date(17984197789%d)/" % (ord(id_[4]) - ord("a") + 10),
                                "Name": name, "Mark": "~" + id_}, **more))
        open(os.path.join(jobs, id_ + ".json"), "w").write(text.replace("/", "\\/"))  # as .NET writes a time
    master_ = lambda id_, name: [os.path.join(masters, "%s ~%s.atmos%s" % (name, id_, end)) for end in ("", ".audio", ".metadata")]
    entry("aaaab", "a", 2, "Ready for Dolby Media Encoder", Master=master_("aaaab", "a")[0])
    entry("aaaac", "b", 2, "Encode this film again.", Master=master_("aaaac", "b")[0])                                   # its result was refused
    entry("aaaad", "c", 2, "Ready for Dolby Media Encoder", Wav=os.path.join(masters, "c ~aaaad.wav"))                     # version 1.0 knew no masters
    entry("aaaae", "d", 6, "The new film cannot be saved.", Master=master_("aaaae", "d")[0])
    entry("aaaaf", "e", 4, "Done. In sync within 1 ms.", Output=os.path.join(films, "e - Atmos upmix.mkv"),
          Remarks=["This film has Dolby TrueHD, but Dolby Digital Plus is chosen in Settings. The settings file was probably not loaded in Dolby Media Encoder.", said, "Dolby's file has 384 kbit/s. Choose 768 for the best sound."])
    entry("aaaag", "f", 3, Output=os.path.join(films, "f - Atmos upmix.mkv"), Master=master_("aaaag", "f")[0])           # the PC went down before it was noted
    entry("aaaah", "g", 2, DtsX=True, Master=os.path.join(jobs, "~aaaah", "sound.atmos"))                                  # on its way to DTS:X, and its master is gone
    ours = [f for id_, name in (("aaaab", "a"), ("aaaac", "b"), ("aaaae", "d"), ("aaaag", "f"), ("zzzzz", "gone")) for f in master_(id_, name)] + [os.path.join(masters, n) for n in ("c ~aaaad.wav", "gone ~zzzzz.wav.part", "gone ~zzzzz 2.atmos")]
    ours += [os.path.join(jobs, n) for n in ("a ~aaaab.atmos", "a ~aaaab.atmos.audio", "gone ~zzzzz 2.atmos.metadata", "aaaab.mka", "removed.txt")]
    dolbys = [os.path.join(results, n) for n in ("a ~aaaab.ec3", "b ~aaaac.mlp", "b ~aaaac.mlp.log.html", "Mine\\b ~aaaac.mlp")] + [os.path.join(masters, "a ~aaaab.ec3"), os.path.join(results, "Not usable", "b ~aaaac.ec3")]
    theirs = [os.path.join(masters, n) for n in ("Holiday.wav", "a ~aaaab.txt", "Their own.atmos", "Their own.atmos.audio", "music.mka", "removed.txt")] + [os.path.join(jobs, "package.json"), os.path.join(results, "a ~aaaab.atmos")]
    finished = [os.path.join(films, n) for n in ("e - Atmos upmix.mkv", "f - Atmos upmix.mkv", "h - Atmos upmix.mkv")]
    for f in ours + dolbys + theirs + finished:
        os.makedirs(os.path.dirname(f), exist_ok=True)
        open(f, "wb").write(b"x")
    noise(os.path.join(films, "h.mkv"))
    open(os.path.join(jobs, "converted.txt"), "w").write("\r\n%s\t%s" % (os.path.join(films, "h.mkv"), finished[2]))
    everything = lambda: {os.path.join(d, n) for d, _, names in os.walk(work) for n in names} - {os.path.join(jobs, n) for n in os.listdir(jobs) if len(n) == 10 and n.endswith(".json")} - {os.path.join(jobs, "converted.txt")}
    got = {j["Name"]: j for j in cli(area, films)[0]}
    stages = "".join(str(got[n]["Stage"]) for n in sorted(got))
    ok = (stages == "4446444" and all(got[n]["Output"].endswith(n + " - DTS-X upmix.mka") for n in "abcg") and all(got[n]["Remarks"] == [said] for n in "abceg") and got["d"]["Note"] == "The new film cannot be saved." and got["f"]["Output"] == finished[1]
          and everything() == {*dolbys, *theirs} and all(os.path.getsize(f) == 1 for f in finished) and "h.mkv\t" in open(os.path.join(jobs, "converted.txt")).read())
    check(ok, str((stages, [(j["Name"], j["Note"], j["Remarks"], j["Output"]) for j in got.values()], everything() ^ {*dolbys, *theirs})))
    # A film that has failed goes on as well, once its user wants that. And folders of which nothing is left go at the next start.
    for f in dolbys + theirs:
        os.remove(f)
    os.rmdir(os.path.join(results, "Mine"))
    again = app(area, "$s.Jobs[3].Name; $w.Retry($s.Jobs[3]); Go")
    ok = again[0] == "d" and [x.split(" |")[0] for x in again[1:]] == ["Done"] * 7 and sorted(os.listdir(work)) == ["Jobs"] and not left(area)
    check(ok, "4 films that waited are made with DTS:X, and the one that had failed as well; %d files are gone, and what Dolby's encoder has made stays with all that belongs to others" % len(ours) if ok else str((again, os.listdir(work), left(area))))


@test
def a_full_drive_makes_films_wait():
    """With the free space that there really is."""
    area = fresh("room")
    films = os.path.join(area, "films")
    for name in ("a first", "b endless", "c long", "d last", "e nonsense"):
        ff("-f", "lavfi", "-i", "anoisesrc=r=48000:d=20:a=0.1", "-ac", "2", "-c:a", "flac", "-write_crc32", "0", os.path.join(films, name + ".mkv"))
    second = FS * 36 + 1100e3  # of the master, and of the track that is made of it
    free = shutil.disk_usage(area).free
    pretend_length(os.path.join(films, "b endless.mkv"), 2 * free / second)
    pretend_length(os.path.join(films, "c long.mkv"), (free - 15e9) / second)
    pretend_length(os.path.join(films, "e nonsense.mkv"), 4295020, False)  # as a subtitle that never ends does it
    jobs, said = cli(area, films)
    a, b, c, d, e = jobs
    ok = ([j["Stage"] for j in jobs] == [4, 0, 4, 4, 4] and not any("than the file says" in r for r in e["Remarks"]) and b["Note"].startswith("Waits for free space on drive ") and abs(c["Seconds"] - 20) < 0.1 and any("shorter" in r for r in c["Remarks"])
          and not left(area))
    check(ok, "\"%s\" The others go on." % b["Note"] if ok else str([(j["Source"][-14:], j["Stage"], j["Note"], j["Remarks"]) for j in jobs] + left(area)) + said)


@test
def nothing_stays_of_a_film_that_is_taken_off_the_list():
    """Or for which another track is chosen. Another program may just hold its large files: then the next start clears up."""
    area = fresh("offlist")
    films = [noise(os.path.join(area, "films", n + ".mkv")) for n in "abcd"]
    said = app(area, """$c = $w.GetType().GetField('converter', 'NonPublic, Instance').GetValue($w); %s; foreach ($j in $s.Jobs) { $c.Prepare($j, [Threading.CancellationToken]::None); $s.Save($j) }; Show
        $a, $b, $c, $d = $s.Jobs; $held = $c, $d | ForEach-Object { [IO.File]::OpenRead($_.Sound) }; "$(@(Get-ChildItem "$($s.Folder)\\Jobs" -Recurse -File -Filter 'sound.atmos*').Count) files"
        $s.Remove($a); $s.Restart($b, 0); $s.Remove($c); $s.Restart($d, 0); Show
        (Get-ChildItem "$($s.Folder)\\Jobs" -Recurse -File -Filter 'sound.atmos*').Name; $held | ForEach-Object { $_.Close() }""" % "; ".join("[void]$s.Add('%s', -1)" % f for f in films))
    then = cli(area)[0]
    ok = said == ["Ready |"] * 4 + ["12 files"] + ["Waiting |"] * 2 + ["sound.atmos.audio"] * 2 and [j["Stage"] for j in then] == [4, 4] and not left(area) and len(os.listdir(os.path.join(area, "films"))) == 6
    check(ok, "its master is gone, the film itself is not; the same if another track is chosen; what another program held is gone after the next start" if ok else str((said, [(j["Stage"], j["Note"]) for j in then], left(area), os.listdir(os.path.join(area, "films")))))


@test
def the_list_moves_with_the_work_folder():
    area = fresh("move")
    films = os.path.join(area, "films")
    for name in ("one", "two"):
        noise(os.path.join(films, name + ".mkv"))
    ff("-f", "lavfi", "-i", "testsrc2=s=160x90:r=24:d=5", "-c:v", "libx264", "-preset", "ultrafast", os.path.join(films, "silent.mkv"))
    jobs = cli(area, films)[0]
    old, new = os.path.join(area, "work"), os.path.join(area, "elsewhere")
    with open(os.path.join(old, "Jobs", "converted.txt"), "a") as f:
        f.write("\nD:\\a.mkv\tD:\\a - Atmos upmix.mkv")
    said = app(area, "$b = [Overhead.Store]::new('%s'); $b.TakeOver($s, [Action] { }); Show; $b.Close(); $s.Close(); $b = [Overhead.Store]::new('%s'); $b.Jobs.Stage; $b.Close()" % (new, new))
    there = sorted((j["Source"], j["Stage"], j["Note"], j["Output"]) for j in (json.load(open(os.path.join(new, "Jobs", f), encoding="utf-8")) for f in os.listdir(os.path.join(new, "Jobs")) if f.endswith(".json")))
    history = open(os.path.join(new, "Jobs", "converted.txt"), encoding="utf-8").read()
    ok = (said[3:] == ["Done", "Skipped", "Done"] and [n for n in os.listdir(os.path.join(old, "Jobs")) if n.endswith(".json")] == [] and there == sorted((j["Source"], j["Stage"], j["Note"], j["Output"]) for j in jobs)
          and all(line in history for line in ["D:\\a.mkv\tD:\\a - Atmos upmix.mkv"] + ["%s\t%s" % (j["Source"], j["Output"]) for j in jobs if j["Stage"] == 4]))
    check(ok, "all %d entries and the history move" % len(there) if ok else str((said, there, history, os.listdir(os.path.join(old, "Jobs")))))


# ---- other PCs --------------------------------------------------------------------

@test
def settings_find_a_place_on_every_pc():
    """Nothing can be written in C:\\Program Files, some PCs have no folder for videos, and some copy it into the cloud."""
    area = fresh("settings")
    program, own = os.path.join(area, "program"), os.path.join(area, "own", "Overhead settings.json")
    os.makedirs(program)
    beside = os.path.join(program, "Overhead settings.json")
    with open(beside, "w") as f:
        json.dump({"FilmDelay": -5, "WorkFolder": "Overhead", "OutputFolder": "films"}, f)
    begin = "[Overhead.Settings]::Beside = '%s'; [Overhead.Settings]::Own = '%s'; $a = [Overhead.Settings]::Load(); $a.FilmDelay; " % (beside, own)
    rights = lambda *change: subprocess.run(["icacls", program, *change], check=True, capture_output=True, stdin=subprocess.DEVNULL)
    rights("/deny", "*S-1-1-0:(WD,AD)")  # nobody may write there
    try:
        said = inside(begin + "$a.WorkFolder -eq [Overhead.Settings]::Usual; '[' + $a.OutputFolder + ']'; $a.FilmDelay = -123; $a.Save(); [Overhead.Settings]::Load().FilmDelay")
    finally:
        rights("/remove:d", "*S-1-1-0")
    again = inside(begin + "$a.FilmDelay = -6; $a.Save(); [Overhead.Settings]::Load().FilmDelay")  # what stands next to the program counts where it can be written
    kept = [json.load(open(f, encoding="utf-8"))["FilmDelay"] for f in (beside, own)]
    videos = ["C:\\Me\\Videos", "C:\\Me\\OneDrive\\Videos", "C:\\Me\\OneDrive 2\\Videos", ""]
    usual = inside("foreach ($v in %s) { [Overhead.Settings]::UsualIn($v, 'C:\\Me\\Local', @($null, '', 'c:\\me\\onedrive')) }" % ", ".join("'%s'" % v for v in videos))
    ok = (said == ["-5", "True", "[]", "-123"] and again == ["-5", "-6"] and kept == [-6, -123] and os.listdir(program) == ["Overhead settings.json"]
          and usual == [v + "\\Overhead" for v in (videos[0], "C:\\Me\\Local", videos[2], "C:\\Me\\Local")])
    check(ok, "next to the program, or in a folder of the user's own; large files stay out of OneDrive" if ok else str((said, again, kept, os.listdir(program), usual)))


def standin(there):
    """Puts a stand-in for the engine into a copy of the app. It only pretends to play."""
    engine = os.path.join(there, "overhead-core.exe")
    os.remove(engine)
    subprocess.run([os.path.join(os.environ["WINDIR"], "Microsoft.NET", "Framework64", "v4.0.30319", "csc.exe"), "/nologo", "/out:" + engine, os.path.join(ROOT, "tests", "standin.cs")],
                   check=True, capture_output=True, stdin=subprocess.DEVNULL)


@test
def a_pc_that_lacks_something_is_told():
    area = fresh("lacks")
    f, there = noise(os.path.join(area, "films", "a.mkv")), os.path.join(area, "app")
    shutil.copytree(os.path.dirname(CLI), there)

    def say(*args):
        p = subprocess.run([os.path.join(there, "overhead-cli.exe"), "run", "--work", os.path.join(area, "work"), *args, f], capture_output=True, text=True, encoding="utf-8", stdin=subprocess.DEVNULL, timeout=60)
        return p.returncode, p.stderr.strip()
    numbers = [say("--strength", s) for s in ("0,7", "0,0", "NaN", "1.6", "-1", "much")]
    begun = os.path.exists(os.path.join(area, "work"))
    shutil.rmtree(os.path.join(there, "harlettizer"))
    encoder, engine = say(), os.path.join(there, "overhead-core.exe")
    with open(engine, "wb") as x:
        x.write(b"no program")
    broken = say()
    standin(there)
    open(os.path.join(there, "weak"), "w").close()
    weak = say()
    ok = (numbers == [(1, "--strength takes a number from 0 to 1.5, for example 0.7.")] * 6 and not begun
          and encoder[0] == 1 and encoder[1].startswith("harlettizer is missing, the free program that makes the DTS:X track. Get version 0.2.0 from https://")
          and broken[0] == 2 and broken[1].startswith("overhead-core.exe does not start on this PC (") and weak == (2, "This processor is too old for Overhead: it does not know AVX2."))
    check(ok, "\"%s\"" % weak[1] if ok else str((numbers, begun, encoder, broken, weak)))


@test
def one_engine_plays_at_a_time():
    """If the app cannot understand what the engine says, it starts another one. The first one has to end before that, or both play the same sound."""
    there = os.path.join(fresh("oneengine"), "app")
    shutil.copytree(os.path.dirname(CLI), there)
    standin(there)
    open(os.path.join(there, "garbled"), "w").close()
    said = inside("""[void]$tools.GetMethod('Locate').Invoke($null, @()); $live = [Activator]::CreateInstance($tools.Assembly.GetType('Overhead.Live'), $true); $here = '%s'
        function Playing { @(Get-Process overhead-core -ErrorAction Ignore | Where-Object Path -eq "$here\\overhead-core.exe").Count }
        $starts = @{}; $most = 0; $end = [DateTime]::Now.AddSeconds(60); $live.Start('b', 'c', 1)
        while ($starts.Count -lt 4 -and [DateTime]::Now -lt $end) {
            if (Test-Path "$here\\arguments") { $starts[(Get-Item "$here\\arguments").LastWriteTimeUtc.Ticks] = 1 }
            $most = [Math]::Max($most, (Playing)); Start-Sleep -Milliseconds 30 }
        "$($starts.Count) starts, $most at a time: $($live.Message)"; Remove-Item "$here\\garbled"
        while ("$($live.Now)" -ne 'Playing' -and [DateTime]::Now -lt $end) { Start-Sleep -Milliseconds 100 }
        "$($live.Now), $(Playing)"; $live.Stop(); "$($live.Now), $(Playing)" """ % there, os.path.join(there, "Overhead.exe"))
    check(said == ["4 starts, 1 at a time: The live engine stopped unexpectedly", "Playing, 1", "Stopped, 0"], "; ".join(said))


# ---- files and drives that make trouble -------------------------------------------

@test
def a_read_error_leaves_no_half_written_file():
    area = fresh("badspot")
    f = noise(os.path.join(area, "films", "Bad spot.mkv"), 120)
    with open(f, "rb") as held:
        spot = int(os.path.getsize(f) * 0.97)
        held.seek(spot)
        msvcrt.locking(held.fileno(), msvcrt.LK_NBLCK, 4096)
        job = cli(area, f)[0][0]
        held.seek(spot)
        msvcrt.locking(held.fileno(), msvcrt.LK_UNLCK, 4096)
    check(job["Stage"] == 6 and "cannot be read to its end" in job["Note"] and not left(area), "no gigabytes stay on the drive" if not left(area) else "left behind: %s; %s" % (left(area), job["Note"]))


@test
def a_read_error_that_ffprobe_does_not_report():
    """If it cannot read on, ffprobe just stops. Then the app would know the clock of a recording only up to there."""
    area = fresh("hidden")
    there, f = os.path.join(area, "app"), noise(os.path.join(area, "films", "a.mkv"), 60)
    recording = os.path.join(area, "films", "a.ts")
    ff("-i", f, "-c:a", "ac3", "-b:a", "448k", recording)
    shutil.copytree(os.path.dirname(CLI), there)
    subprocess.run([os.path.join(os.environ["WINDIR"], "Microsoft.NET", "Framework64", "v4.0.30319", "csc.exe"), "/nologo", "/out:" + os.path.join(there, "ffprobe.exe"), os.path.join(ROOT, "tests", "badspot.cs")],
                   check=True, capture_output=True, stdin=subprocess.DEVNULL)
    p = subprocess.run([os.path.join(there, "overhead-cli.exe"), "run", "--work", os.path.join(area, "work"), recording], capture_output=True, text=True, encoding="utf-8", stdin=subprocess.DEVNULL, timeout=100,
                       env=dict(os.environ, REAL_FFPROBE=os.path.realpath(shutil.which("ffprobe"))))
    job = json.loads(p.stdout.splitlines()[0])
    check(job["Stage"] == 6 and "cannot be read to its end" in job["Note"] and not left(area), "it is noticed when the sound goes on for longer" if job["Stage"] == 6 else "taken as good: %s" % job)


@test
def a_folder_that_is_away_holds_up_only_its_own_films():
    area = fresh("similar")
    first, second = [noise(os.path.join(area, "films", n, n + ".mkv")) for n in ("Tide", "Tides")]
    os.rename(os.path.dirname(first), os.path.dirname(first) + " (1979)")
    jobs = cli(area, first, second)[0]
    check([j["Stage"] for j in jobs] == [0, 4] and "can be reached again" in jobs[0]["Note"], "\"Tide\" waits, \"Tides\" goes on" if jobs[1]["Stage"] == 4 else str([(j["Stage"], j["Note"]) for j in jobs]))


@test
def the_window_does_not_wait_for_other_programs():
    """A click can write a job file. Here another program opens these files as soon as they are there, and lets nobody write to them for four seconds."""
    path, open_file, caught, end = os.path.join(fresh("grab"), "job.json"), ctypes.windll.kernel32.CreateFileW, [], time.time() + 40
    open_file.restype = ctypes.c_void_p
    def grab():
        while len(caught) < 4 and time.time() < end:
            file = open_file(path + ".new", 0x80000000, 1, None, 3, 0, None)  # to read, and others may do no more than read
            if file != ctypes.c_void_p(-1).value:
                caught.append(file)
                time.sleep(4)
                ctypes.windll.kernel32.CloseHandle(ctypes.c_void_p(file))
    other = threading.Thread(target=grab)
    other.start()
    said = inside("""$worst = 0; $held = 0; $end = [DateTime]::UtcNow.AddSeconds(30)
        while ($held -lt 4 -and [DateTime]::UtcNow -lt $end) {
            $t = [Diagnostics.Stopwatch]::StartNew(); $good = $true
            try { [Overhead.Store]::WriteSafely('%s', 'x' * 1000) } catch { $good = $false }
            $worst = [Math]::Max($worst, $t.Elapsed.TotalSeconds)
            if (!$good -or $t.Elapsed.TotalSeconds -gt 1) { $held++; [Threading.Thread]::Sleep(4500) } }
        $held; $worst.ToString([Globalization.CultureInfo]::InvariantCulture); [Overhead.Store]::WriteSafely('%s', 'new'); [IO.File]::ReadAllText('%s')""" % (path, path, path))
    other.join()
    check(len(said) == 3 and int(said[0]) > 0 and float(said[1]) < 2 and said[2] == "new", "held %s times, each time given up after %.1f s at most, and later written" % (said[0], float(said[1])) if len(said) == 3 else str(said))


@test
def files_that_other_programs_hold():
    area = fresh("held")
    job = cli(area, noise(os.path.join(area, "films", "a.mkv")))[0][0]
    # A job file is held open while the app starts. Then the app is started again.
    said = inside("""$w = '%s'; $held = [IO.File]::Open("$w\\Jobs\\%s.json", 'Open', 'Read', 'None')
        try { $s = [Overhead.Store]::new($w); "opened with $($s.Jobs.Count) films"; $s.Close() } catch { Why }
        $held.Close(); $s = [Overhead.Store]::new($w); "$($s.Jobs.Count) film, $($s.Jobs[0].Stage)"; $s.Close()""" % (os.path.join(area, "work"), job["Id"]))
    check(len(said) == 2 and said[0].startswith("IOException") and said[1] == "1 film, Done", "job file: %s" % said)
    # A virus scanner looks at a new film while it is to get its name.
    new = os.path.join(area, "new.part")
    held = open(new, "wb")
    threading.Timer(5, held.close).start()
    said = inside("""$t = [Diagnostics.Stopwatch]::StartNew(); [Overhead.Store]::Rename('%s', '%s'); $t.Elapsed.TotalSeconds -gt 0.2""" % (new, new[:-5] + ".mkv"))
    check(said == ["True"] and os.path.exists(new[:-5] + ".mkv"), "a job file in use costs no film; a new film gets its name as soon as it can" if said == ["True"] else "rename: %s" % said)


@test
def ffmpeg_is_updated_while_the_app_is_open():
    area = fresh("update")
    f, old = noise(os.path.join(area, "films", "a.mkv")), os.path.join(area, "ffmpeg-1.0", "bin")
    os.makedirs(old)
    for exe in ("ffmpeg.exe", "ffprobe.exe"):
        shutil.copy(os.path.realpath(shutil.which(exe)), old)
    said = inside("""$env:PATH = '%s;' + $env:PATH; $trouble = $tools.GetMethod('Locate').Invoke($null, @()); if ($trouble) { $trouble }
        Remove-Item -Recurse '%s'
        [Overhead.MediaFile]::Read('%s', [Threading.CancellationToken]::None).Audio.Count; "gone: $($tools.GetMethod('Gone').Invoke($null, @()))\"""" % (old, os.path.dirname(old), f))
    check(said == ["1", "gone:"], "the new version is found" if said[-1:] == ["gone:"] else str(said))


@test
def programs_are_taken_only_from_full_paths():
    """An entry such as "." in PATH means the folder where somebody happens to be, and there can lie anything."""
    area = fresh("here")
    there = os.path.join(area, "films", "bin")
    os.makedirs(there)
    for exe in ("ffmpeg.exe", "ffprobe.exe"):
        open(os.path.join(there, exe), "w").close()
        shutil.copy(os.path.join(there, exe), os.path.dirname(there))
    said = inside("""Set-Location '%s'; [Environment]::CurrentDirectory = '%s'; $env:PATH = '.;;bin;\\bin;C:bin;C:;' + $env:PATH; $trouble = $tools.GetMethod('Locate').Invoke($null, @()); if ($trouble) { $trouble }
        'Ffmpeg', 'Ffprobe' | ForEach-Object { $tools.GetProperty($_).GetValue($null) }""" % (os.path.dirname(there), os.path.dirname(there)))
    only = os.path.join(there, "only here.exe")  # Windows itself takes both kinds of slashes
    open(only, "w").close()
    both = [inside("$env:PATH = '%s;' + $env:PATH; $tools.GetMethod('Find', [Reflection.BindingFlags]'NonPublic, Static').Invoke($null, @('only here.exe'))" % p) for p in (there, there.replace("\\", "/"))]
    ok = len(said) == 2 and all(os.path.isabs(p) and os.path.getsize(p) > 0 and not p.startswith(area) for p in said) and all(len(b) == 1 and os.path.samefile(b[0], only) for b in both)
    check(ok, "the program that lies there is not taken" if ok else str((said, both)))


@test
def things_that_vanish_while_the_app_is_open():
    # A master of which one file is missing is none. The encoder would not take it.
    for part in ("", ".metadata", ".audio", "*"):
        area = fresh("vanish")
        said = app(area, "[void]$s.Add('%s', -1); [void]$w.Step(); Show; $s.Whole($s.Jobs[0]); Remove-Item ($s.Jobs[0].Master + '%s'); $s.Whole($s.Jobs[0]); Go" % (noise(os.path.join(area, "films", "a.mkv")), part))
        check(said[:3] == ["Ready |", "True", "False"] and len(said) == 4 and said[3].startswith("Done") and not left(area), "without its %s: %s %s" % (part or "first file", said, left(area)))
    # Then the work folder is gone, and a helper program.
    area = fresh("vanish")
    a, b = [noise(os.path.join(area, "films", n + ".mkv")) for n in "ab"]
    said = app(area, """[void]$s.Add('%s', -1); [void]$w.Step(); [void]$s.Add('%s', -1); Show; $s.Close(); Rename-Item '%s' unplugged; "$($w.Step()): $($w.Waits)"
        $n = [Overhead.Store]::new('%s'); $n.TakeOver($s, [Action] { }); "$($n.Jobs.Count) films, $($n.Jobs.Stage)"; $n.Close()
        $tools.GetProperty('Ffprobe').SetValue($null, 'C:\\nowhere\\ffprobe that is gone.exe')
        try { [Overhead.MediaFile]::Read('%s', [Threading.CancellationToken]::None) } catch { Why }""" % (a, b, os.path.join(area, "work"), os.path.join(area, "elsewhere"), a))
    ok = len(said) == 5 and said[:2] == ["Ready |", "Waiting |"] and said[2].startswith("False: The work folder") and "cannot be reached" in said[2] and said[3] == "2 films, Waiting Waiting" and said[4].startswith("UserError: FFmpeg is gone")
    check(ok, "a master that was deleted, or a part of one, is made again; a work folder that is away can be exchanged" if ok else str(said))


@test
def the_window_follows_the_list():
    said = inside("""Add-Type -AssemblyName PresentationFramework; [Overhead.Row]::Colour = { [Windows.Media.Brushes]::Gray }; $made = @{}
        $rows = New-Object 'System.Collections.ObjectModel.ObservableCollection[Overhead.Row]'
        foreach ($names in 'Garden Harbor', 'Attic Bridge Garden Harbor', 'Bridge Harbor', 'Bridge Harbor Jetty', '') {
            $jobs = New-Object 'System.Collections.Generic.List[Overhead.Job]'
            foreach ($n in $names.Split(' ', [StringSplitOptions]::RemoveEmptyEntries)) { if (-not $made[$n]) { $made[$n] = [Overhead.Job]::new(); $made[$n].Source = "D:\\$n.mkv" }; $jobs.Add($made[$n]) }
            [Overhead.Row]::Follow($rows, $jobs); "= $($rows.Name)" }""", os.path.join(ROOT, "dist", "Overhead.exe"))
    check(said == ["= Garden Harbor", "= Attic Bridge Garden Harbor", "= Bridge Harbor", "= Bridge Harbor Jetty", "="], "also when the list of another work folder comes in front" if len(said) == 5 else str(said))


# ---- new films --------------------------------------------------------------------

@test
def nothing_is_ever_overwritten():
    area = fresh("again")
    f = sample_film(area, seconds=12)
    mine = os.path.join(area, "films", "Film (2001) - DTS-X upmix.mkv")
    open(mine, "wb").write(b"mine")
    job = cli(area, "--track", "0", f)[0][0]
    again = cli(area, os.path.join(area, "films"))[0]
    ok = job["Stage"] == 4 and open(mine, "rb").read() == b"mine" and os.path.basename(job["Output"]) == "Film (2001) - DTS-X upmix 2.mkv" and os.path.exists(job["Output"]) and again == [job]
    check(ok, "existing file kept, new one named \"%s\"; adding the folder again changes nothing" % os.path.basename(job["Output"]) if ok else str((job, len(again))))


@test
def a_film_that_cannot_be_read_to_its_end_is_refused():
    """The drive reports an error for a few blocks near the end. ffmpeg then stops there and claims success."""
    area = fresh("unreadable")
    f = sample_film(area)
    def with_bad_spot(*args):
        with open(f, "rb") as h:
            h.seek(int(os.path.getsize(f) * 0.985))
            msvcrt.locking(h.fileno(), msvcrt.LK_NBLCK, 4096)
            try:
                return cli(area, *args)[0][0]
            finally:
                h.seek(int(os.path.getsize(f) * 0.985))
                msvcrt.locking(h.fileno(), msvcrt.LK_UNLCK, 4096)
    first = with_bad_spot(f)
    shutil.rmtree(os.path.join(area, "work"))
    halfway = app(area, "[void]$s.Add('%s', -1); [void]$w.Step(); [void]$w.Step(); Show; Test-Path $s.TrackOf($s.Jobs[0])" % f)
    second = with_bad_spot()
    ok = halfway == ["Ready |", "True"] and first["Stage"] == second["Stage"] == 6 and all("cannot be read to its end" in j["Note"] for j in (first, second)) and os.listdir(os.path.dirname(f)) == [os.path.basename(f)]
    check(ok, "refused while its sound is read, and while the new film is written: " + second["Note"] if ok else str((halfway, first["Stage"], first["Note"], second["Stage"], second["Note"], os.listdir(os.path.dirname(f)))))


@test
def a_changed_original_is_noticed():
    """After its sound was prepared, somebody puts another file in its place. It may even be as large."""
    said = []
    for way in ("longer", "another one"):
        area = fresh("changed")
        raw = ("-c:a", "pcm_s24le")  # so that both are equally large
        f = film(area, "Film.mka", full(20), 20, 0, False, *raw)
        halfway = app(area, "[void]$s.Add('%s', -1); [void]$w.Step(); [void]$w.Step(); Show" % f)
        size = os.path.getsize(f)
        if way == "longer":
            open(f, "ab").write(b"\0" * 5000)
        else:
            film(area, "Film.mka", full(20, 7), 20, 0, False, *raw)
        job = cli(area)[0][0]
        ok = halfway == ["Ready |"] and job["Stage"] == 6 and ("changed" if way == "longer" else "does not match the original track") in job["Note"] and (way == "longer" or os.path.getsize(f) == size) and os.listdir(os.path.join(area, "films")) == ["Film.mka"]
        check(ok, "%s: %s" % (way, (halfway, job["Stage"], job["Note"], size, os.path.getsize(f), os.listdir(os.path.join(area, "films")))))
        said.append(job["Note"])
    check(True, "\"%s\"" % "\" \"".join(said))


@test
def equal_names_from_two_shows_stay_apart():
    area = fresh("shows")
    first = film(area, "Episode 1.mkv", seconds=5)
    shows = os.path.join(area, "TV")
    episodes = [os.path.join(shows, show, "Season 1", "Episode 1.mkv") for show in ("Harbour", "Lanterns")]
    for e in episodes:
        os.makedirs(os.path.dirname(e))
        shutil.copy(first, e)
    out = os.path.join(area, "new")
    made = [os.path.relpath(j["Output"], out) for j in cli(area, "--out", out, shows)[0] if j["Stage"] == 4]
    want = [os.path.join("TV", show, "Season 1", "Episode 1 - DTS-X upmix.mkv") for show in ("Harbour", "Lanterns")]
    for f in os.listdir(os.path.join(area, "work", "Jobs")):
        if f.endswith(".json"):
            os.remove(os.path.join(area, "work", "Jobs", f))  # as "Clear finished" does
    later = cli(area, shows)[0]
    single = cli(area, episodes[1])[0]
    ok = made == want and later == [] and len(single) == 1 and single[0]["Stage"] == 5 and want[1] in single[0]["Note"]
    check(ok, "in subfolders of their own; both are recognised after the folder for new films was changed" if ok else str((made, later, single)))


@test
def a_film_can_be_made_again():
    """Its new version is deleted and the original added once more. A single episode goes back to its show."""
    area = fresh("once more")
    out, episode = os.path.join(area, "new"), os.path.join(area, "TV", "Harbour", "Episode 1.mkv")
    os.makedirs(os.path.dirname(episode))
    shutil.move(film(area, "Episode 1.mkv", seconds=5), episode)
    first = cli(area, "--out", out, os.path.join(area, "TV"))[0][0]
    still = cli(area, "--out", out, episode)[0]  # its new version is there, so there is nothing to do
    os.remove(first["Output"])
    second = cli(area, "--out", out, episode)[0]
    ok = first["Stage"] == 4 and still == [first] and [j["Stage"] for j in second] == [4] and second[0]["Id"] != first["Id"] and second[0]["Output"] == first["Output"] == os.path.join(out, "TV", "Harbour", "Episode 1 - DTS-X upmix.mkv")
    # Another version lies next to the original. Then the entry says so, and nothing is done before the user has seen it.
    told = []
    for ending in (" - DTS-X upmix.mkv", " - Atmos upmix.mkv"):  # the second one from an older version of this app
        if os.path.exists(first["Output"]):
            os.remove(first["Output"])
        other = episode[:-4] + ending
        open(other, "w").close()
        told.append(cli(area, "--out", out, episode)[0])
        ok = ok and [j["Stage"] for j in told[-1]] == [5] and told[-1][0]["Note"].startswith("Converted before: " + other)
        os.remove(other)
    check(ok, "it is, and in the same place" if ok else str([[(j["Stage"], j["Note"], j["Output"]) for j in js] for js in [[first], still, second] + told]))


if __name__ == "__main__":
    for name, sample in (("OVERHEAD_ATMOS_SAMPLE", SAMPLE), ("OVERHEAD_TRUEHD_SAMPLE", LOSSLESS)):
        if not sample:
            print(name + " is not set: nothing tests that such films are left alone")
    code = run(sys.argv[1:])
    if not code:
        tidy()
    sys.exit(code)
