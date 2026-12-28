"""Test sounds whose right answer is known, and a way to run the engine on them.

Needs only Python 3 and numpy. Nothing is downloaded: speech comes from the
voice built into Windows, everything else is computed.
"""
import json
import os
import subprocess
import wave

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
CORE = os.path.join(ROOT, "dist", "overhead-core.exe")
WORK = os.path.join(ROOT, "build", "test")
FS = 48000
OUT = ["L", "R", "C", "LFE", "Ls", "Rs", "Lrs", "Rrs", "Lfh", "Rfh", "Lrh", "Rrh"]
os.makedirs(WORK, exist_ok=True)

LINES = ("We have about four minutes before the storm reaches the harbour. Get everyone below deck, "
         "and do not touch the radio until I tell you. She said the light would still be on. "
         "I counted seven, maybe eight. Why would anybody leave the door open in this weather?")


def db(x):
    return 20 * np.log10(np.sqrt(np.mean(np.square(x, dtype=np.float64))) + 1e-12)


def ratio_db(part, whole):
    """Total energy of one set of channels against another, in dB."""
    return 10 * np.log10((np.sum(np.square(part, dtype=np.float64)) + 1e-20) / (np.sum(np.square(whole, dtype=np.float64)) + 1e-20))


def scale(x, level_db):
    return (x * 10 ** ((level_db - db(x)) / 20)).astype(np.float32)


def rng(seed):
    return np.random.default_rng(seed)


def shaped(n, seed, lo, hi, tilt=0.0):
    """Noise between two frequencies; tilt in dB per octave."""
    f = np.fft.rfftfreq(n, 1 / FS)
    s = np.fft.rfft(rng(seed).standard_normal(n))
    g = 1 / np.sqrt((1 + (lo / np.maximum(f, 1)) ** 6) * (1 + (f / hi) ** 6)) * (np.maximum(f, 1) / 1000) ** (tilt / 6.02)
    return np.fft.irfft(s * g, n).astype(np.float32)


def speech(seconds):
    path = os.path.join(WORK, "speech.wav")
    if not os.path.exists(path):
        ps = ("Add-Type -AssemblyName System.Speech; $s=New-Object System.Speech.Synthesis.SpeechSynthesizer; "
              "$f=New-Object System.Speech.AudioFormat.SpeechAudioFormatInfo(48000,[System.Speech.AudioFormat.AudioBitsPerSample]::Sixteen,"
              "[System.Speech.AudioFormat.AudioChannel]::Mono); $s.SetOutputToWaveFile('%s',$f); $s.Speak('%s'); $s.Dispose()" % (path, LINES))
        subprocess.run(["powershell.exe", "-NoProfile", "-Command", ps], check=True, timeout=60, stdin=subprocess.DEVNULL)
    with wave.open(path) as w:
        x = np.frombuffer(w.readframes(w.getnframes()), np.int16).astype(np.float32) / 32768
    return scale(np.resize(x, int(seconds * FS)), -27)


def reverb(x, seed, t60=1.1, late=True):
    """The same dry sound in another corner of the same room."""
    n = int(t60 * 1.2 * FS)
    t = np.arange(n) / FS
    ir = shaped(n, seed, 120, 7000) * 10 ** (-3 * t / t60)
    if late:
        ir[: int(0.012 * FS)] = 0
    size = 1 << int(np.ceil(np.log2(len(x) + n)))
    return np.fft.irfft(np.fft.rfft(x, size) * np.fft.rfft(ir, size), size)[: len(x)].astype(np.float32)


def music(seconds, seed=5):
    """Chords with instruments placed across L and R. Returns the dry stereo pair."""
    n = int(seconds * FS)
    t = np.arange(n) / FS
    left, right = np.zeros(n), np.zeros(n)
    r = rng(seed)
    for bar, chord in enumerate([(220, 277.2, 329.6), (196, 246.9, 293.7), (174.6, 220, 261.6), (196, 246.9, 392)] * 8):
        a = bar * 2.0
        if a >= seconds:
            break
        for note in chord:
            pan = r.uniform(0.1, 0.9)
            tone = sum(np.sin(2 * np.pi * note * h * t + r.uniform(0, 6.28)) / h for h in range(1, 9))
            env = np.clip((t - a) / 0.02, 0, 1) * np.exp(-np.maximum(t - a, 0) / 1.2) * (t >= a) * (t < a + 2.2)
            left += tone * env * np.cos(pan * np.pi / 2)
            right += tone * env * np.sin(pan * np.pi / 2)
    return left.astype(np.float32), right.astype(np.float32)


def ambience(seconds, level_db, alike=0.5, seed=500):
    """Room tone, crowd or wind as films have it: little treble, and partly the same
    in left and right. Returns L, R, Ls, Rs."""
    n = int(seconds * FS)
    part = [scale(shaped(n, seed + i, 120, 9000, -4), level_db) for i in range(6)]
    return [np.sqrt(alike) * part[4 + i // 2] + np.sqrt(1 - alike) * part[i] for i in range(4)]


def above(x, hz=200):
    """Only what lies above a frequency."""
    f = np.fft.rfftfreq(x.shape[-1], 1 / FS)
    return np.fft.irfft(np.fft.rfft(x, axis=-1) / np.sqrt(1 + (hz / np.maximum(f, 1)) ** 8), x.shape[-1], axis=-1).astype(np.float32)


def shots(seconds, seed=9, every=1.5):
    n = int(seconds * FS)
    x = np.zeros(n, np.float32)
    burst = shaped(4096, seed, 80, 14000) * np.exp(-np.arange(4096) / 500)
    for a in np.arange(0.7, seconds - 0.2, every):
        i = int(a * FS)
        x[i:i + 4096] += burst[: n - i]
    return x * 0.5 / np.max(np.abs(x))


def core(*args, data=None):
    """Runs the engine. data: list of channels, in the order of --have."""
    pipe = None if data is None else np.stack(data, 1).astype("<f4").tobytes()
    kw = {"stdin": subprocess.DEVNULL} if pipe is None else {"input": pipe}
    p = subprocess.run([CORE, *args], capture_output=True, timeout=300, **kw)
    if p.returncode:
        raise RuntimeError(p.stderr.decode("utf-8", "replace").strip())
    return json.loads(p.stdout.decode("utf-8").strip().splitlines()[-1])


def upmix(have, data, name="out", **opt):
    """Returns (12 output channels, engine report)."""
    path = os.path.join(WORK, name + ".f32")
    args = ["upmix", "--have", have, "--out", path, "--raw"]
    for k, v in opt.items():
        args += ["--" + k.replace("_", "-"), str(v)]
    report = core(*args, data=data)
    y = np.fromfile(path, "<f4").reshape(-1, 12).T
    os.remove(path)
    return y, report


def heights(y):
    return ratio_db(y[8:], np.concatenate([y[:3], y[4:8]]))


def share(y, ch, stem):
    """Average gain with which a known sound appears in one output channel, in dB."""
    s = stem.astype(np.float64)
    return 20 * np.log10(abs(np.dot(y[ch].astype(np.float64), s)) / (np.dot(s, s) + 1e-20) + 1e-9)
