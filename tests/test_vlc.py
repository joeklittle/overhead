"""Plays every kind of sound track in VLC itself, with the options that Overhead gives it, and looks where each channel arrives.

    python tests/test_vlc.py [words]

VLC writes what it would send to a device with 7.1 into a file, so nothing is heard and no sound device is needed.
Worth repeating with every new version of VLC: Overhead's options make up for mistakes of VLC 3.0.24.
"""
import os
import subprocess
import sys

from films import *
from harness import check, run, test

VLC = next((p for p in (os.path.join(os.environ.get(v, ""), "VideoLAN", "VLC", "vlc.exe") for v in ("ProgramFiles", "ProgramFiles(x86)")) if os.path.exists(p)), None)
PLACES = ["L", "R", "SL", "SR", "BL", "BR", "C", "LFE"]  # the order in VLC's file
TONES = {"FL": 300, "FR": 400, "FC": 500, "LFE": 60, "BL": 600, "BR": 700, "BC": 800, "SL": 900, "SR": 1000}
LAYOUTS = {"mono": "FC", "stereo": "FL FR", "2.1": "FL FR LFE", "3.0": "FL FR FC", "3.0(back)": "FL FR BC", "4.0": "FL FR FC BC", "quad": "FL FR BL BR", "quad(side)": "FL FR SL SR",
           "3.1": "FL FR FC LFE", "FL+FR+LFE+BC": "FL FR LFE BC", "4.1": "FL FR FC LFE BC", "5.0": "FL FR FC BL BR", "5.0(side)": "FL FR FC SL SR", "5.1": "FL FR FC LFE BL BR", "5.1(side)": "FL FR FC LFE SL SR",
           "6.0": "FL FR FC BC SL SR", "6.1": "FL FR FC LFE BC SL SR", "6.1(back)": "FL FR FC LFE BL BR BC", "7.0": "FL FR FC BL BR SL SR", "7.1": "FL FR FC LFE BL BR SL SR"}
SOUND = "wav", "w64", "aiff", "caf"  # files without a picture


def wanted(speakers, one_back):
    """Where each of these speakers may arrive. The engine plays a single pair of surrounds from the sides, wherever it comes, and a single back channel on the back left from both."""
    both, single = "BL" in speakers and "SL" in speakers, "BC" in speakers
    places = {"FL": ["L"], "FR": ["R"], "FC": ["C"], "LFE": ["LFE"], "BC": ["BL"] if one_back else []}
    for pair in ("SL", "BL"), ("SR", "BR"):
        for s in pair:
            places[s] = [s] if both else [pair[0]] if single else list(pair)
    return places


def play(name, box, codec, layouts, *more):
    """Makes a film for every layout, with a tone of its own in each channel, and plays all of them."""
    if not VLC:
        raise AssertionError("VLC is not on this PC")
    area, films = fresh("vlc_" + name), []
    for layout in layouts:
        film = os.path.join(area, layout + "." + box)
        tones = "|".join("0.1*sin(2*PI*%d*t)" % TONES[s] for s in LAYOUTS[layout].split())
        picture = [] if box in SOUND else ["-f", "lavfi", "-i", "color=s=160x90:r=24:d=3", "-c:v", "libx264", "-preset", "ultrafast", "-shortest"]
        ff("-f", "lavfi", "-i", "aevalsrc=%s:s=48000:c=%s:d=3" % (tones, layout), *picture, "-c:a", codec, *more, film)
        films.append(film)
    lines = inside("""
        [void]$tools.GetMethod('Locate').Invoke($null, @())
        $options = [Overhead.Store].Assembly.GetType('Overhead.Player').GetMethod('Options', [Reflection.BindingFlags]'NonPublic,Static')
        foreach ($film in '%s') {
            $track = [Overhead.MediaFile]::Read($film, @(), [Threading.CancellationToken]::None).Audio[0]
            $one = [Overhead.ChannelPlan]::OneBack($track, 8)
            "$one`t" + ($options.Invoke($null, @($film, $track, $one, 'none', 0)) -join "`t")
        }""" % "','".join(films), os.path.join(ROOT, "dist", "Overhead.exe"))
    assert len(lines) == len(films) and all(line.startswith(("True\t", "False\t")) for line in lines), "\n".join(lines)
    wrong, right = [], []
    for layout, line in zip(layouts, lines):
        one_back, *options = line.split("\t")
        raw = os.path.join(area, layout + ".raw")
        filters = ",afilter=remap" if "--audio-filter=remap" in options else ""
        chain = "--sout=#transcode{acodec=f32l,channels=8,samplerate=48000%s}:std{access=file,mux=dummy,dst='%s'}" % (filters, raw)
        done = subprocess.run([VLC, "-I", "dummy", "--no-crashdump", "--no-media-library", "--no-video", "--no-sout-video", chain, *options, "vlc://quit"],
                              stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=60, creationflags=subprocess.CREATE_NO_WINDOW)
        if done.returncode or not os.path.exists(raw) or os.path.getsize(raw) < 48000 * 32 * 2:
            wrong.append("%s: VLC ended with %s and wrote %d bytes" % (layout, hex(done.returncode & 0xFFFFFFFF), os.path.getsize(raw) if os.path.exists(raw) else 0))
            continue
        x = np.fromfile(raw, "<f4")
        x = x[:len(x) // 8 * 8].reshape(-1, 8)[24000:72000]
        strength = np.abs(np.fft.rfft(x * np.hanning(len(x))[:, None], axis=0)) / len(x) * 4
        speakers, bad = LAYOUTS[layout].split(), []
        for s in speakers:
            heard = {PLACES[k]: strength[TONES[s], k] for k in range(8) if strength[TONES[s], k] > 0.004}
            # VLC itself plays mono from the left and the right, which the engine takes for the middle.
            fine = set(heard) == {"L", "R"} if layout == "mono" else len(heard) == 1 and next(iter(heard)) in wanted(speakers, one_back == "True")[s]
            # Opus keeps the bass only roughly, and ffmpeg writes that of DTS too quietly.
            if not fine or any(abs(v / 0.1 - 1) > (0.1 if s != "LFE" else 0.3 if codec != "dca" else 1) for v in heard.values()):
                bad.append("%s at %s" % (s, " and ".join("%s (%.2f)" % (p, v / 0.1) for p, v in heard.items()) or "no place"))
        (wrong if bad else right).append(layout + (": " + ", ".join(bad) if bad else ""))
        os.remove(raw)
    check(not wrong, "; ".join(wrong) if wrong else "every channel of %s is in its place" % ", ".join(right))


@test
def vlc_dolby_digital():
    play("ac3", "mkv", "ac3", ["mono", "stereo", "2.1", "3.0", "3.0(back)", "3.1", "FL+FR+LFE+BC", "4.0", "4.1", "quad(side)", "5.0(side)", "5.1(side)"], "-b:a", "448k")


@test
def vlc_dolby_digital_plus_and_truehd():
    play("eac3", "mkv", "eac3", ["stereo", "5.1(side)"], "-b:a", "640k")
    play("truehd", "mkv", "truehd", ["stereo", "5.0(side)", "5.1(side)"], "-strict", "-2")


@test
def vlc_dts():
    play("dts", "mkv", "dca", ["stereo", "quad(side)", "5.0(side)", "5.1(side)"], "-strict", "-2")


@test
def vlc_aac():
    play("aac", "mp4", "aac", ["mono", "stereo", "3.0", "4.0", "5.0", "5.1", "6.1(back)", "7.1"], "-b:a", "640k")


@test
def vlc_lossless():
    play("flac", "mkv", "flac", ["stereo", "3.0", "quad", "5.0", "5.1", "6.1", "7.1"])
    play("alac", "mp4", "alac", ["stereo", "5.1", "6.1(back)"])


@test
def vlc_opus_and_vorbis():
    play("opus", "mkv", "libopus", ["stereo", "quad", "5.1", "7.1"])  # ffmpeg 9.0.1 writes 5.0 and 6.1 in a wrong order, and reads them back wrong too
    play("vorbis", "mkv", "libvorbis", ["stereo", "5.1", "6.1", "7.1"])


@test
def vlc_uncompressed_in_mkv():
    play("pcm_mkv", "mkv", "pcm_s24le", ["stereo", "4.0", "5.0", "5.1", "5.1(side)", "6.1", "7.1"])


@test
def vlc_uncompressed_in_mp4_and_avi():
    play("pcm_mp4", "mp4", "pcm_s24le", ["stereo", "3.0", "4.0", "quad", "5.0", "5.1", "5.1(side)", "6.1", "7.1"])
    play("pcm_avi", "avi", "pcm_s16le", ["stereo", "3.0", "4.0", "quad", "5.0", "5.1", "5.1(side)", "6.1", "7.1"])


@test
def vlc_uncompressed_in_mov():
    play("pcm_mov", "mov", "pcm_s24le", ["stereo", "3.0", "4.0", "quad", "5.0", "5.1"])


@test
def vlc_uncompressed_on_blu_ray():
    play("pcm_bluray", "m2ts", "pcm_bluray", ["stereo", "3.0", "4.0", "quad(side)", "5.0(side)", "5.1(side)", "7.0", "7.1"], "-sample_fmt:a", "s16")


@test
def vlc_uncompressed_without_a_picture():
    play("pcm_wav", "wav", "pcm_s24le", ["stereo", "3.0", "4.0", "quad", "5.0", "5.1", "5.1(side)", "6.1", "7.1"])
    play("pcm_rf64", "wav", "pcm_s16le", ["5.1", "7.1"], "-rf64", "always")
    for box, codec in ("w64", "pcm_s24le"), ("aiff", "pcm_s16be"), ("caf", "pcm_s16le"):
        play("pcm_" + box, box, codec, ["5.1", "7.1"])


if __name__ == "__main__":
    sys.exit(run(sys.argv[1:], 3))
