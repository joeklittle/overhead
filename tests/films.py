"""What the tests of the converter share: films whose sound is computed, running the app without its window, and looking into files."""
import contextlib
import hashlib
import json
import os
import shutil
import struct
import subprocess
import sys
import threading
import time

import numpy as np

import master
from lab import FS, ROOT, WORK, scale, shaped

CLI = os.path.join(ROOT, "dist", "overhead-cli.exe")
ENCODER = os.path.join(ROOT, "dist", "harlettizer", "harlettizer.exe")
AREA = os.path.join(WORK, os.path.basename(sys.argv[0])[:-3].replace("test_", "") or "app")  # each file with tests has its own, so that several can run at once
used = []


def made_by_dolby(variable, name):
    path = os.path.join(ROOT, "tests", "samples", name)
    return os.environ.get(variable) or (path if os.path.exists(path) else None)


# Sound that is in Atmos already, which the app has to leave alone: as Dolby Digital Plus, and as TrueHD. Other files can be named in these environment variables.
SAMPLE, LOSSLESS = made_by_dolby("OVERHEAD_ATMOS_SAMPLE", "atmos.ec3"), made_by_dolby("OVERHEAD_TRUEHD_SAMPLE", "atmos.mlp")


def exact(path):
    """In this form, Windows takes a name that ends with a space or a dot as it is."""
    return "\\\\?\\" + os.path.abspath(path)


def fresh(name):
    path = os.path.join(AREA, name)
    used.append(path)
    shutil.rmtree(exact(path), ignore_errors=True)
    os.makedirs(os.path.join(path, "films"))
    return path


def tidy():
    for path in used:
        shutil.rmtree(exact(path), ignore_errors=True)


def ff(*args):
    p = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-threads", "2", *args], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120)
    if p.returncode:
        raise RuntimeError("ffmpeg: " + p.stderr[-600:])


# ---- films ------------------------------------------------------------------------

def full(seconds, seed=1, level=0.35, samples=0):
    """5.1 sound of which much goes to the ceiling: rain that swells, all around."""
    n = int(seconds * FS) + samples
    t = np.arange(n) / FS
    swell = 0.1 + 0.9 * np.sin(np.pi * t / 5) ** 2
    rain = [scale(shaped(n, seed * 100 + i, 200, 7000), 20 * np.log10(level)) * swell for i in range(6)]
    rain[2] *= 0.2
    rain[3] = scale(shaped(n, seed * 100 + 9, 20, 80), -40)
    return np.tanh(np.stack(rain, 1)).astype("<f4")


def save(path, x):
    """A sound file with 5.1 channels."""
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "f32le", "-ar", str(FS), "-ch_layout", "5.1(side)", "-i", "pipe:0", "-c:a", "pcm_f32le", path], input=x.tobytes(), check=True)
    return path


def film(area, name="Film.mkv", x=None, seconds=8, late=0.0, picture=True, *more):
    """late: seconds after the picture."""
    f, wav = os.path.join(area, "films", name), os.path.join(area, "sound%d.wav" % threading.get_ident())
    os.makedirs(os.path.dirname(f), exist_ok=True)
    x = full(seconds) if x is None else x
    save(wav, x)
    show = ["-f", "lavfi", "-i", "testsrc2=s=160x90:r=24:d=%.3f" % (len(x) / FS + late)] if picture else []
    ff(*show, *(["-itsoffset", str(late)] if late else []), "-i", wav, *(["-map", "0:v", "-map", "1:a", "-c:v", "libx264", "-preset", "ultrafast"] if picture else []),
       "-c:a", "flac", "-sample_fmt", "s32", "-metadata:s:a:0", "language=eng", *more, f)
    os.remove(wav)
    return f


def sample_film(area, name="Film (2001).mkv", seconds=40):
    """A film with all that can be in one: two sound tracks, subtitles, chapters, a cover, and in an MKV file also a font."""
    f, wav = os.path.join(area, "films", name), save(os.path.join(area, "sound.wav"), full(seconds))
    srt, meta, font, cover = [os.path.join(area, n) for n in ("s.srt", "m.txt", "f.ttf", "cover.jpg")]
    open(srt, "w").write("1\n00:00:01,000 --> 00:00:03,000\nHello\n\n2\n00:00:%02d,000 --> 00:00:%02d,000\nThere\n" % (seconds - 4, seconds - 2))
    open(meta, "w").write(";FFMETADATA1\ntitle=A film\n[CHAPTER]\nTIMEBASE=1/1000\nSTART=0\nEND=%d\ntitle=One\n[CHAPTER]\nTIMEBASE=1/1000\nSTART=%d\nEND=%d\ntitle=Two\n" % (seconds * 500, seconds * 500, seconds * 1000))
    open(font, "wb").write(b"font")
    ff("-f", "lavfi", "-i", "color=red:s=64x64:d=1:r=1", "-frames:v", "1", cover)
    mp4 = name.endswith(".mp4")
    ff("-f", "lavfi", "-i", "testsrc2=s=320x180:r=24:d=%.3f" % seconds, "-i", wav, "-i", srt, "-i", meta, *(["-i", cover] if mp4 else []),
       "-map", "0:v", "-map", "1:a", "-map", "1:a", "-map", "2:s", "-map_metadata", "3", "-map_chapters", "3", *(["-map", "4:v"] if mp4 else []),
       "-c:v:0", "libx264", "-preset", "ultrafast", "-c:a:0", "ac3", "-b:a:0", "640k", "-c:a:1", "aac", "-ac:a:1", "2", "-c:s", "mov_text" if mp4 else "srt",
       "-metadata:s:a:0", "language=eng", "-metadata:s:a:1", "language=fre", "-disposition:a:0", "default",
       *(["-c:v:1", "copy", "-disposition:v:1", "attached_pic"] if mp4 else ["-attach", font, "-metadata:s:t:0", "mimetype=application/x-truetype-font", "-attach", cover, "-metadata:s:t:1", "mimetype=image/jpeg", "-metadata:s:t:1", "filename=cover.jpg"]), f)
    os.remove(wav)
    return f


def noise(path, seconds=5, *more):
    """A small file with stereo sound and no picture."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    ff("-f", "lavfi", "-i", "anoisesrc=r=48000:d=%d:a=0.1" % seconds, "-ac", "2", "-c:a", "flac", *more, path)
    return path


def pretend_length(path, seconds, everywhere=True):
    """Makes an MKV file without checksums claim another length, in its header alone or for its sound track too."""
    data = bytearray(open(path, "rb").read())
    at = data.index(b"\x44\x89\x88") + 3
    data[at:at + 8] = struct.pack(">d", seconds * 1000)
    if everywhere:
        at = data.index(b"DURATION") + 8
        at = data.index(b"00:00:", at)
        data[at:at + 18] = ("%02d:%02d:%012.9f" % (seconds // 3600, seconds // 60 % 60, seconds % 60)).encode()[:18]
    open(path, "wb").write(data)


# ---- the app ------------------------------------------------------------------------

def cli(area, *args, **kw):
    """Makes everything that can be made now. Returns the list of films, and what went wrong."""
    p = subprocess.run([CLI, "run", "--work", os.path.join(area, "work"), "--lang", "eng", *args], capture_output=True, text=True, encoding="utf-8", stdin=subprocess.DEVNULL, timeout=300, **kw)
    jobs = [json.loads(l) for l in p.stdout.splitlines() if l.startswith("{")]
    return jobs, p.stderr.strip()


@contextlib.contextmanager
def at_work(area, *args):
    """The app while it converts, so that a test can disturb it. It ends with the test, also if that fails."""
    p = subprocess.Popen([CLI, "run", "--work", os.path.join(area, "work"), *args], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL, text=True, encoding="utf-8")
    try:
        yield p
    finally:
        p.kill()
        p.wait()


def inside(script, program=CLI, patience=300):
    """Runs lines of PowerShell that use the app's own classes. Why says what went wrong in a catch block."""
    begin = ("$ErrorActionPreference = 'Stop'; $env:PATH = '%s;' + $env:PATH; [void][Reflection.Assembly]::LoadFrom('%s'); $tools = [Overhead.Store].Assembly.GetType('Overhead.Tools')\n"
             "function Why { $_.Exception.InnerException.GetType().Name + ': ' + $_.Exception.InnerException.Message }\n") % (os.path.dirname(program), program)
    clean = {k: v for k, v in os.environ.items() if k.upper() != "PSMODULEPATH"}  # that of PowerShell 7 would hide some of its commands
    p = subprocess.run(["powershell", "-NoProfile", "-Command", begin + script], capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=patience, env=clean)
    return (p.stdout + p.stderr).strip().splitlines()


def app(area, lines, exe=None, program=CLI, patience=300):
    """Runs the app's own classes with the work folder of a test. exe: a program that takes the encoder's place, until Real is called."""
    swap = "[Overhead.Encoder]::Exe = '%s'; [Overhead.Encoder]::Sum = (Get-FileHash '%s').Hash" % (exe, exe) if exe else ""
    return inside("""[void]$tools.GetMethod('Locate').Invoke($null, @()); $sum = [Overhead.Encoder]::Sum
        function Real { [Overhead.Encoder]::Exe = '%s'; [Overhead.Encoder]::Sum = $sum }; Real; %s
        $set = [Overhead.Settings]@{ Language = 'eng' }; $s = [Overhead.Store]::new('%s'); $w = [Overhead.Worker]::new($s, $set)
        function Show { foreach ($j in $s.Jobs) { "$($j.Stage) | $($j.Note)".TrimEnd() } }
        function Go { while ($w.Step()) {}; Show }
        try { %s } finally { $s.Close() }""" % (ENCODER, swap, os.path.join(area, "work"), lines), program, patience)


def with_masters(area, *films):
    """Converts films, and keeps a copy of each master. The app deletes it as soon as it has the DTS:X track. Returns the list of films, in which "Master" names the copy."""
    kept = os.path.join(area, "masters")
    os.makedirs(kept)
    ids = app(area, """%s; while ($w.Step()) { foreach ($j in $s.Jobs) { $to = "%s\\$($j.Id)"; if ($s.Whole($j) -and !(Test-Path $to)) { Copy-Item (Split-Path $j.Master) $to -Recurse } } }; $s.Jobs.Id"""
              % ("; ".join("[void]$s.Add('%s', -1)" % f for f in films), kept), patience=300)
    jobs = [json.load(open(os.path.join(area, "work", "Jobs", i + ".json"), encoding="utf-8")) for i in ids]
    return [dict(j, Master=os.path.join(kept, j["Id"], "sound.atmos")) for j in jobs]


def sound(job):
    """The 12 channels of such a copy, if a stranger finds nothing wrong with it. Only of short films: two hours of them would fill the memory of any PC."""
    found = master.read(job["Master"])
    assert not found["faults"], found["faults"]
    assert found["frames"] < 200 * FS, "too long to load"
    return master.samples(job["Master"]).astype(np.float32) / 8388608


def left(area):
    """What lies in the work folder apart from the list of films."""
    work = os.path.join(area, "work")
    return sorted(os.path.relpath(os.path.join(d, n), work) for d, folders, names in os.walk(work) for n in names + [f for f in folders if f.startswith("~")] if not n.endswith(".json") and n != "converted.txt")


def growing(area, file="draft\\sound.atmos.audio", size=5e6, name=""):
    """Waits until the app is in the middle of writing one of its large files, for the film whose name begins like this. Returns the path."""
    jobs = os.path.join(area, "work", "Jobs")
    for _ in range(2400):
        for entry in [n for n in os.listdir(jobs) if n.endswith(".json")] if os.path.isdir(jobs) else ():
            path = os.path.join(jobs, "~" + entry[:-5], file)
            try:
                if os.path.getsize(path) > size and os.path.basename(json.load(open(os.path.join(jobs, entry), encoding="utf-8"))["Source"]).startswith(name):
                    return path
            except (OSError, ValueError):
                pass  # not there yet, or being written just now
        time.sleep(0.05)
    raise AssertionError("nothing is written")


# ---- looking into files ----------------------------------------------------------------

def probe(path, entries="stream=index,codec_type,codec_name,profile,channels,start_time:stream_tags:stream_disposition=default,attached_pic:format=duration:format_tags"):
    p = subprocess.run(["ffprobe", "-v", "error", "-show_entries", entries, "-show_chapters", "-of", "json", path], capture_output=True, text=True, encoding="utf-8", stdin=subprocess.DEVNULL)
    return json.loads(p.stdout)


def tracks(path):
    """What ffprobe says about a film, then only about its streams, then only about its sound tracks."""
    p = probe(path)
    return p, p["streams"], [s for s in p["streams"] if s["codec_type"] == "audio"]


def packets(path):
    p = subprocess.run(["ffprobe", "-v", "error", "-count_packets", "-show_entries", "stream=codec_name,nb_read_packets", "-of", "csv=p=0", path], capture_output=True, text=True, stdin=subprocess.DEVNULL)
    return sorted(p.stdout.replace("\r", "").split())


def decoded(path, track=0):
    """The 7.1 sound of a track as whole 24-bit numbers, one row per channel."""
    p = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-i", path, "-map", "0:a:%d" % track, "-c:a", "pcm_s32le", "-f", "s32le", "pipe:1"], capture_output=True, stdin=subprocess.DEVNULL, check=True)
    return np.frombuffer(p.stdout, "<i4").reshape(-1, 8).T / 256


def digest(path):
    return hashlib.sha256(open(path, "rb").read()).hexdigest()
