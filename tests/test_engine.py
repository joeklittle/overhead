"""Tests of the upmix engine. Every test plays sounds with a known right answer.

    python tests/test_engine.py            all tests
    python tests/test_engine.py bass master   only tests whose name contains a word
"""
import msvcrt
import sys
import time

import master
from harness import check, run, test
from lab import *

S = 12
N = S * FS
Z = np.zeros(N, np.float32)
FIVE, SEVEN = "L,R,C,LFE,Ls,Rs", "L,R,C,LFE,Ls,Rs,Lb,Rb"


def scenes():
    path = os.path.join(WORK, "scenes.npz")
    if os.path.exists(path):
        return dict(np.load(path))
    d = {"sp": speech(S), "sh": shots(S), "lfe": scale(shaped(N, 77, 25, 90), -30)}
    for i in range(6):
        d["rain%d" % i] = scale(shaped(N, 100 + i, 400, 12000, 1), -34)
        d["rv%d" % i] = scale(reverb(d["sp"], 200 + i), -40)
    ml, mr = music(S)
    g = 10 ** (-30 / 20) / np.sqrt(np.mean(ml ** 2))
    d["ml"], d["mr"] = scale(ml, 20 * np.log10(g) + db(ml)), scale(mr, 20 * np.log10(g) + db(mr))
    for i in range(4):
        d["mrv%d" % i] = scale(reverb(ml + mr, 300 + i), -38)
    d["h0"], d["h1"] = scale(shaped(N, 1, 20, 20000), -65), scale(shaped(N, 2, 20, 20000), -65)
    np.savez(path, **d)
    return d


D = scenes()
sp, sh, ml, mr, lfe = D["sp"], D["sh"], D["ml"], D["mr"], D["lfe"]
rain, rv, mrv = [D["rain%d" % i] for i in range(6)], [D["rv%d" % i] for i in range(6)], [D["mrv%d" % i] for i in range(4)]
FILM = [ml + mrv[0] + rain[0] + rv[0] + sh, mr + mrv[1] + rain[1] + rv[1], sp, lfe, rain[2] + mrv[2] + rv[2], rain[3] + mrv[3] + rv[3]]


def fold_error(y, x, sides):
    worst = -999
    for s in (0, 1):
        want = sum(x[c + s].astype(np.float64) for c in sides)
        got = sum(y[c + s].astype(np.float64) for c in (0, 4, 6, 8, 10))
        worst = max(worst, ratio_db(got - want, want))
    return worst


@test
def film_51_folds_back_to_the_original():
    y, r = upmix(FIVE, FILM, "fold51")
    e = fold_error(y, FILM, (0, 4))
    check(e < -120 and r["foldErrorDb"] < -120, "difference after folding back %.0f dB (engine's own check %.0f dB)" % (e, r["foldErrorDb"]))


@test
def film_71_folds_back_to_the_original():
    x = FILM + [rain[4], rain[5]]
    y, r = upmix(SEVEN, x, "fold71")
    e = fold_error(y, x, (0, 4, 6))
    check(e < -120, "difference after folding back %.0f dB" % e)


@test
def centre_and_lfe_are_bit_exact():
    y, _ = upmix(FIVE, FILM, "exact")
    check(np.array_equal(y[2], FILM[2]) and np.array_equal(y[3], FILM[3]), "all %d samples of C and LFE identical" % N)


@test
def sharp_sounds_stay_out_of_the_heights():
    y, _ = upmix(FIVE, [sh + rain[0], rain[1], sp, Z, rain[2], rain[3]], "sharp1")
    a = share(y, 8, sh) - share(y, 0, sh)
    y, _ = upmix(FIVE, [rain[0], rain[1], sp, Z, sh + rain[2], rain[3]], "sharp2")
    b = share(y, 10, sh) - share(y, 4, sh)
    check(a < -15 and b < -15, "shots in rain, overhead against ear level: front %.0f dB, surround %.0f dB" % (a, b))


@test
def dry_music_stays_out_of_the_heights():
    y, _ = upmix(FIVE, [ml, mr, Z, Z, Z, Z], "dry")
    check(heights(y) < -25, "heights %.0f dB under the bed" % heights(y))


@test
def quiet_ambience_beside_music_goes_overhead():
    # What films are really like. The first engine passed the rain test and still
    # left the ceiling nearly silent here.
    a = ambience(S, -42)
    y, _ = upmix(FIVE, [ml + a[0], mr + a[1], sp, Z, 0.4 * ml + a[2], 0.4 * mr + a[3]], "beside")
    up = ratio_db(above(y[8:]), above(np.stack(a)))
    stay = max(share(y, 8, ml), share(y, 9, mr))
    check(-11 < up < -3 and stay < -28, "ambience 12 dB under the music: %.1f dB of it overhead, music %.0f dB" % (up, stay))


@test
def rain_goes_overhead():
    y, _ = upmix(FIVE, [rain[0], rain[1], Z, Z, rain[2], rain[3]], "rain51")
    lv = [db(c) for c in y[8:]]
    check(-5 < heights(y) < 2 and max(lv) - min(lv) < 2, "heights %.1f dB against the bed, four heights within %.1f dB" % (heights(y), max(lv) - min(lv)))


@test
def rain_beside_a_loud_sound_stays_even():
    # A machine runs on the left, on and off. The rain on the right must not swell with it.
    on = np.convolve(np.arange(N) // (2 * FS) % 2, np.ones(2400) / 2400, "same").astype(np.float32)
    machine = scale(shaped(N, 50, 200, 8000, -2), -16) * on
    def swell(c):
        level = [db(c[int((k + 0.6) * FS):int((k + 1.8) * FS)]) for k in range(4, S, 2)]
        return np.mean(level[1::2]) - np.mean(level[0::2])
    a = swell(upmix(FIVE, [rain[0] + machine, rain[1], Z, Z, Z, Z], "swell1")[0][9])
    b = swell(upmix(FIVE, [Z, Z, Z, Z, rain[0] + machine, rain[1]], "swell2")[0][11])
    check(max(abs(a), abs(b)) < 1, "with the machine on, rain on the other side changes overhead by %+.1f dB (front) and %+.1f dB (surround)" % (a, b))


@test
def ambience_keeps_its_level():
    out = []
    for tag, have, x in (("5.1", FIVE, [rain[0], rain[1], Z, Z, rain[2], rain[3]]),
                         ("7.1", SEVEN, [rain[0], rain[1], Z, Z, rain[2], rain[3], rain[4], rain[5]]), ("stereo", "L,R", rain[:2])):
        y, r = upmix(have, x, "level" + tag[0])
        out.append((tag, ratio_db(np.delete(y, 3, 0), np.stack(x)) - r["gainDb"]))
    check(all(-3 < v < 0.5 for _, v in out), "total power of rain: " + ", ".join("%s %.1f dB" % o for o in out))


@test
def no_bass_overhead():
    rumble = [scale(shaped(N, 500 + i, 20, 110), -24) for i in range(4)]
    y, _ = upmix(FIVE, [rumble[0], rumble[1], Z, Z, rumble[2], rumble[3]], "bass")
    y2, _ = upmix("L,R", rumble[:2], "bass2")
    check(heights(y) < -35 and heights(y2) < -35, "rumble below 110 Hz: heights %.0f dB (5.1), %.0f dB (stereo)" % (heights(y), heights(y2)))


@test
def hiss_stays_put():
    y, _ = upmix(FIVE, [D["h0"], D["h1"], sp, Z, D["h0"][::-1], D["h1"][::-1]], "hiss")
    y2, _ = upmix("L,R", [D["h0"], D["h1"]], "hiss2")
    top = max(db(c) for c in np.concatenate([y[8:], y2[8:]]))
    check(top < -78, "hiss at -65 dB: loudest height %.0f dB" % top)


@test
def stereo_dialogue_goes_to_the_centre():
    y, r = upmix("L,R", [sp + rv[0], sp + rv[1]], "st1")
    c, l, h = share(y, 2, sp), share(y, 0, sp), max(share(y, i, sp) for i in range(8, 12))
    check(c > -2 and l < c - 15 and h < c - 40, "centre %.1f dB, left %.0f dB, loudest height %.0f dB" % (c, l, h))


@test
def stereo_dialogue_in_rain_goes_to_the_centre():
    y, r = upmix("L,R", [sp + rain[0] + ml, sp + rain[1] + mr], "st2")
    c, l, h = share(y, 2, sp), share(y, 0, sp), max(share(y, i, sp) for i in range(4, 12))
    check(c > -3 and l < c - 12 and h < c - 30, "centre %.1f dB, left %.0f dB, loudest surround or height %.0f dB" % (c, l, h))


@test
def stereo_folds_back_to_the_original():
    # Close, not exact, by design. Out-of-phase sound is turned by 90 degrees on its
    # way to the surrounds, which decodes Dolby Surround encoded stereo. The room
    # tail of mono sound goes to different speakers on the left and on the right.
    x = [sp + rain[0] + ml, sp + rain[1] + mr]
    y, r = upmix("L,R", x, "st3")
    worst = -999
    for s in (0, 1):
        got = sum(y[c + s].astype(np.float64) for c in (0, 4, 6, 8, 10)) + np.sqrt(0.5) * y[2]
        want = x[s] * 10 ** (r["gainDb"] / 20)
        worst = max(worst, ratio_db(got - want, want))
    y, r = upmix("L,R", [sp, sp], "st4")
    left = sum(y[c].astype(np.float64) for c in (0, 4, 6, 8, 10)) + np.sqrt(0.5) * y[2]
    plain = ratio_db(left - sp * 10 ** (r["gainDb"] / 20), sp)
    check(worst < -30 and plain < -30, "difference after folding back: film mix %.0f dB, plain dialogue %.0f dB; playback level %.1f dB" % (worst, plain, r["gainDb"]))


@test
def matrix_surround_is_decoded():
    s = scale(shaped(N, 900, 300, 7000), -30)
    q = np.fft.rfft(s)
    turned = np.fft.irfft(q * 1j, N).astype(np.float32)  # what a Dolby Surround encoder does to the surround channel
    y, _ = upmix("L,R", [turned, -turned], "matrix")
    rear = ratio_db(y[4:8], np.delete(y, [3, 4, 5, 6, 7], 0))
    c = np.corrcoef(y[4] + y[6], y[5] + y[7])[0, 1]
    check(rear > 10 and c > 0.95, "surround %.0f dB over the rest, left and right in phase (%.2f)" % (rear, c))


@test
def mono_stays_in_the_centre():
    y, r = upmix("C", [sp + rv[0]], "mono1")
    total = np.sum(y.astype(np.float64), 0)
    e = ratio_db(total - (sp + rv[0]), sp)
    rest = ratio_db(np.delete(y, 2, 0), y[2:3])
    check(r["kind"] == "mono" and e < -110 and rest < -15, "everything else %.0f dB under the centre, sum error %.0f dB" % (rest, e))


@test
def dual_mono_behaves_like_mono():
    y, r = upmix("L,R", [sp, sp], "mono2")
    check(share(y, 2, sp) > -1.5 and heights(y) < -30, "speech in the centre at %.1f dB, heights %.0f dB" % (share(y, 2, sp), heights(y)))


@test
def one_sided_mono_moves_to_the_centre():
    y, r = upmix("L,R", [Z, sp], "mono3", silent="L")
    check(r["kind"] == "mono" and db(y[2]) > db(sp) - 1 and db(y[1]) < -60, "sound on the right track only: centre %.0f dB, right %.0f dB" % (db(y[2]), db(y[1])))


@test
def an_empty_centre_stays_empty():
    # Quad recordings and concerts without a centre: with surrounds of their own they are left as they were mixed.
    x = [ml + rain[0], mr + rain[1], Z, lfe, rain[2], rain[3]]
    silent = core("scan", "--have", FIVE, data=x)["silent"]
    y, r = upmix(FIVE, x, "nocentre", silent=silent)
    y4, r4 = upmix("L,R,Ls,Rs", [x[0], x[1], x[4], x[5]], "quad")
    e = max(fold_error(y, x, (0, 4)), fold_error(y4, [x[0], x[1], Z, Z, x[4], x[5]], (0, 4)))
    check(silent == "C" and np.max(np.abs(y[2])) == 0 and np.max(np.abs(y4[2])) == 0 and r["gainDb"] == r4["gainDb"] == 0 and r["checked"] and r4["checked"] and e < -120,
          "nothing put into the centre, level unchanged, difference after folding back %.0f dB" % e)


@test
def silent_surrounds_are_filled():
    x = [ml + rain[0], mr + rain[1], sp, lfe, Z, Z]
    s = core("scan", "--have", FIVE, data=x)
    y, r = upmix(FIVE, x, "fake51", silent=s["silent"])
    check(s["silent"] == "Ls,Rs" and r["kind"] == "3.0" and db(y[4]) > -60 and np.array_equal(y[2], sp),
          "scan found silent %s; surrounds now %.0f dB, centre untouched" % (s["silent"], db(y[4])))


@test
def shared_surround_sound_reaches_the_back():
    y, _ = upmix(FIVE, [Z, Z, sp, Z, sh, sh], "rear")
    check(share(y, 6, sh) > -4 and share(y, 6, sh) > share(y, 4, sh) + 6, "back %.1f dB, side %.1f dB" % (share(y, 6, sh), share(y, 4, sh)))


@test
def length_and_timing_are_kept():
    ok, notes = True, []
    for n in (1, 7, 511, 2048, 48001):
        x = np.zeros(n, np.float32)
        x[n // 2] = 0.5
        y, r = upmix(FIVE, [x, x * 0, x, x, x * 0, x * 0], "len%d" % n)
        ok &= y.shape[1] == n and int(np.argmax(np.abs(y[0]))) == n // 2 and int(np.argmax(np.abs(y[2]))) == n // 2
        notes.append(str(y.shape[1]))
    check(ok, "a click stays on its sample; lengths " + ", ".join(notes))


@test
def nothing_clips():
    t = np.arange(N) / FS
    loud = np.sign(np.sin(2 * np.pi * 311 * t)).astype(np.float32)
    y, r = upmix("L,R", [loud, loud], "clip1")
    y2, r2 = upmix(FIVE, [loud * 1.4, loud, loud * 1.2, loud, loud, loud], "clip2")
    a, b = np.max(np.abs(y)), np.max(np.abs(y2))
    check(a <= 1 and b <= 1 and r2["deepestLimitDb"] < 0, "full-scale square waves: peaks %.4f and %.4f (limiter %.1f dB)" % (a, b, r2["deepestLimitDb"]))


@test
def normal_levels_are_never_limited():
    _, r = upmix(FIVE, FILM, "nolimit")
    check(r["limitedMs"] == 0 and r["gainDb"] == 0, "limiter 0 ms, level change 0 dB")


@test
def the_limiter_lets_go_again():
    x = [c.copy() for c in FILM]
    x[2][2 * FS] = 1.3
    y, r = upmix(FIVE, x, "letgo")
    later = slice(4 * FS, N)
    check(r["deepestLimitDb"] < -2 and r["limitedMs"] < 1500 and np.array_equal(y[2][later], x[2][later]) and np.array_equal(y[3][later], lfe[later]),
          "one peak of +2.3 dB: limiter on for %.0f ms, two seconds later the centre is bit-exact again" % r["limitedMs"])


@test
def no_echo_before_sharp_sounds():
    y, _ = upmix(FIVE, [sh, sh * 0.3, Z, Z, sh * 0.2, Z], "pre")
    first = int(np.argmax(np.abs(sh) > 0.01))
    before = max(db(c[first - 2400:first - 48]) for c in y[8:])
    check(before < db(sh) - 45, "50 ms before a shot the heights are at %.0f dB, the shot's track at %.0f dB" % (before, db(sh)))


@test
def steady_sound_stays_steady():
    y, _ = upmix(FIVE, [rain[0], rain[1], Z, Z, rain[2], rain[3]], "steady")
    def wobble(x):
        b = x[FS:FS * 11].reshape(-1, 4800)
        return np.std([db(q) for q in b])
    a, b = wobble(rain[0]), max(wobble(c) for c in y[8:])
    check(b < a + 0.6, "level wobble of rain: %.2f dB at the source, %.2f dB overhead" % (a, b))


@test
def strength_zero_leaves_heights_silent():
    y, _ = upmix(FIVE, FILM, "zero", strength=0)
    y2, _ = upmix(FIVE, FILM, "half", strength=0.5)
    y3, _ = upmix(FIVE, FILM, "full", strength=1.5)
    check(np.max(np.abs(y[8:])) == 0 and heights(y2) < heights(y3), "0: silent, 0.5: %.0f dB, 1.5: %.0f dB" % (heights(y2), heights(y3)))


@test
def broken_samples_are_removed():
    x = [c.copy() for c in FILM]
    x[0][1000:1010] = np.nan
    x[4][5000] = np.inf
    y, r = upmix(FIVE, x, "nan")
    clean = [np.where(np.isfinite(c), c, 0) for c in x]
    # Numbers that are far too large would get past the limiter, and end up in the report as something that is no number.
    x[1][7000], x[2][8000], x[5][9000:9003] = 1e10, -3e38, 1000
    y2, r2 = upmix(FIVE, x, "odd")
    for c, at in ((1, 7000), (2, 8000), (5, slice(9000, 9003))):
        clean[c][at] = 0
    y3, r3 = upmix(FIVE, clean, "clean")
    loud, r4 = upmix("L,R,C", [np.full(FS, v, np.float32) for v in (15, -15, 0)], "loud")
    check(np.all(np.isfinite(y)) and r["broken"] == 11 and r2["broken"] == 16 and np.array_equal(y2, y3) and r3["broken"] == r4["broken"] == 0 and np.max(np.abs(loud)) <= 1.01,
          "16 broken samples replaced by silence, the rest is as without them; up to 24 dB too loud is still sound, held at %.4f" % np.max(np.abs(loud)))


def drop(path):
    """Deletes what there is of a master, and says whether an encoder would have found it."""
    there = os.path.exists(path)
    for ending in ("", ".metadata", ".audio"):
        if os.path.exists(path + ending):
            os.remove(path + ending)
    return there


@test
def damaged_stream_is_refused():
    pipe, path = np.stack(FILM[:2], 1).astype("<f4").tobytes(), os.path.join(WORK, "bad.atmos")
    p = subprocess.run([CORE, "upmix", "--have", "L,R", "--out", path], input=b"\xef\xbb\xbf" + pipe, capture_output=True, timeout=60)
    check(p.returncode == 1 and b"damaged" in p.stderr and not drop(path), p.stderr.decode().split("ERROR ")[-1].strip() + "; no master is left for an encoder to find")


@test
def sound_that_cannot_be_written_is_noticed():
    """The drive refuses a thousand bytes, once in the middle and once at the very end, and takes everything else."""
    path, pipe, size = os.path.join(WORK, "hole.atmos"), np.stack(FILM[:2], 1).astype("<f4").tobytes(), 68 + N * 36
    for at in (size // 3, size - 1000):
        drop(path)
        p = subprocess.Popen([CORE, "upmix", "--have", "L,R", "--out", path], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        end = time.time() + 10
        while time.time() < end and not os.path.exists(path + ".audio"):
            time.sleep(0.05)
        with open(path + ".audio", "rb") as f:
            f.seek(at)
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1000)
            try:
                p.stdin.write(pipe)
            except OSError:
                pass  # it has stopped listening
            said = p.communicate(timeout=60)[1].decode()
            f.seek(at)
            msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1000)
        check(p.returncode == 1 and "full or not writable" in said and not drop(path), "at %d of %d bytes: %s %s" % (at, size, p.returncode, said))
    check(True, said.split("ERROR ")[-1].strip() + "; no master is left for an encoder to find")


@test
def the_drive_never_fills_up():
    path, all_of_it = os.path.join(WORK, "room.atmos"), 10 ** 18
    pipe = np.stack(FILM[:2], 1).astype("<f4").tobytes()
    p = subprocess.run([CORE, "upmix", "--have", "L,R", "--out", path, "--leave", str(all_of_it)], input=pipe * 20, capture_output=True, timeout=60)
    written, there = os.path.getsize(path + ".audio"), drop(path)
    core("upmix", "--have", "L,R", "--out", path, "--leave", "1", data=FILM[:2])  # this much is always free
    check(p.returncode == 1 and p.stderr.decode().strip().endswith("ERROR the drive is nearly full") and not there and written < 20 * FS * 36 and drop(path),
          "it stops while others still have room, after %.1f MB at most" % (10 * FS * 36 / 1e6))


@test
def empty_input_is_refused():
    path = os.path.join(WORK, "none.atmos")
    try:
        core("upmix", "--have", "L,R", "--out", path, data=[Z[:0], Z[:0]])
        check(False, "no error")
    except RuntimeError as e:
        check("no audio" in str(e) and not drop(path), str(e))


@test
def same_input_gives_same_output():
    a, _ = upmix(FIVE, FILM, "det1")
    b, _ = upmix(FIVE, FILM, "det2")
    check(np.array_equal(a, b), "two runs are identical")


@test
def master_is_correct():
    path = os.path.join(WORK, "Andrée, it's 5-1! 千 ~aaaaa.atmos")
    core("upmix", "--have", FIVE, "--out", path, data=FILM)
    m, off = master.read(path), 0
    y, _ = upmix(FIVE, FILM, "master")
    off = np.max(np.abs(master.samples(path) - np.minimum(y * 8388608.0, 8388607)))
    q = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_name,channels,sample_rate,duration", "-of", "csv=p=0", path + ".audio"],
                       capture_output=True, text=True, stdin=subprocess.DEVNULL).stdout.strip()
    drop(path)
    check(not m["faults"], "; ".join(m["faults"]))
    check(m["names"] == master.BED + ["Ceiling front left", "Ceiling front right", "Ceiling back left", "Ceiling back right"]
          and m["ceiling"] == [(-1, 1, 1), (1, 1, 1), (-1, -1, 1), (1, -1, 1)] and m["tool"] == "Overhead", "%s, ceiling at %s" % (m["names"], m["ceiling"]))
    check(m["warp"] == "warping" and m["trims"] == {"SomeSurroundsNoHeights": ("0", "-3"), "ManySurroundsNoHeights": ("0", "-3")}, "folds down with %s, %s" % (m["warp"], m["trims"]))
    check(m["frames"] == N and off <= 0.5 and q == "pcm_s24le,48000,12,%.6f" % S, "all 12 tracks to half a step of 24 bits (%.2f); ffprobe reads %s" % (off, q))


@test
def reader_of_masters_finds_planted_mistakes():
    path = os.path.join(WORK, "planted.atmos")
    core("upmix", "--have", FIVE, "--out", path, data=[c[:FS // 10] for c in FILM])
    good = {e: open(path + e, "rb").read() for e in ("", ".metadata", ".audio")}
    clean = master.read(path)["faults"]
    head = good[".audio"][:68]
    missed, plants = [], (
        ("", b"channel: Lss", b"channel: Ls"), ("", b"channel: L\n            ID: 0", b"channel: R\n            ID: 0"), ("", b"ID: 12", b"ID: 14"), ("", b"planted.atmos.audio", b"other.atmos.audio"),
        ("", b"offset: 0.0", b"offset: 1.0"), ("", b"\n", b"\r\n"), ("", b"scBedConfiguration: [3]", b"scBedConfiguration: [2]"), ("", b"warping", b"wrapping"), ("", b"SomeSurroundsNoHeights", b"SomeSurroundNoHeights"),
        ("", b"heightTrim: -3\n", b"heightTrim: -3\n        autoTrim: false\n"),
        (".metadata", b"ID: 13", b"ID: 12"), (".metadata", b"pos: [-1, 1, 1]", b"pos: [-1, 1, 2]"), (".metadata", b"samplePos: 0", b"samplePos: 9"), (".metadata", b"sampleRate: 48000", b"sampleRate: 44100"),
        (".metadata", b"zones: all", b"zones: screen"), (".metadata", b"binauralRenderMode: off", b"binauralRenderMode: near"), (".metadata", b"    headTrackMode: undefined\n", b""), (".metadata", b"dialog: -1", b"dialog: 5"),
        (".metadata", b"depthFactor: 0.25", b"depthFactor: 3"), (".audio", good[".audio"][-5:], b""), (".audio", good[".audio"][-36:], good[".audio"][-36:] + b"more"), (".audio", b"caff", b"RIFF"),
        (".audio", head, head[:56] + b"\xff" * 8 + head[64:]), (".audio", head, head[:63] + bytes([head[63] ^ 32]) + head[64:]), (".audio", head, head[:67] + b"\1"))  # length unknown, wrong length, an edit
    for ending, old, new in plants:
        data = good[ending]
        with open(path + ending, "wb") as f:
            f.write(data.replace(old, new) if ending != ".audio" else new + data[len(old):] if data.startswith(old) else data[:-len(old)] + new)
        if good[ending].count(old) == 0 or not master.read(path)["faults"]:
            missed.append((ending, old[:30]))
        with open(path + ending, "wb") as f:
            f.write(good[ending])
    drop(path)
    check(not clean and not missed, "%d mistakes planted, missed: %s; none seen in the good one (%s)" % (len(plants), missed or "none", clean or "right"))


@test
def master_appears_only_when_it_is_complete():
    path = os.path.join(WORK, "growing.atmos")
    drop(path)
    p = subprocess.Popen([CORE, "upmix", "--have", FIVE, "--out", path], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    pipe = np.stack(FILM, 1).astype("<f4").tobytes()
    p.stdin.write(pipe[:len(pipe) // 2 // 24 * 24])
    p.stdin.flush()
    end = time.time() + 10
    while time.time() < end and not (os.path.exists(path + ".audio") and os.path.getsize(path + ".audio")):
        time.sleep(0.05)
    halfway = [os.path.exists(path + e) for e in ("", ".metadata", ".audio")]
    p.stdin.write(pipe[len(pipe) // 2 // 24 * 24:])
    p.stdin.close()
    p.wait(60)
    p.stderr.close()
    done = not master.read(path)["faults"]
    drop(path)
    check(halfway == [False, False, True] and done and p.returncode == 0, "halfway there is only the growing sound, which encoders do not look for: %s" % halfway)


# ---- loud corners, and the check of the track that is made from a master -----------

ABOVE, FOLD = {0: 8, 1: 9, 6: 10, 7: 11}, 23170 / 32768  # which ceiling channel 7.1 equipment plays in which corner, and how much quieter


def corners(y):
    """The 7.1 sound that is in a DTS:X track: the 12 channels with those on the ceiling in the corners below them."""
    return np.stack([y[c] + (FOLD * y[ABOVE[c]] if c in ABOVE else 0) for c in range(8)])


def around(places, reach):
    """Which samples have one of these places no farther away than that."""
    count, i = np.cumsum(np.concatenate([[0], places])), np.arange(len(places))
    return count[np.minimum(i + reach, len(places))] > count[np.maximum(i - reach, 0)]


@test
def loud_corners_are_held_smoothly():
    """The encoder turns everything down in steps of 85 ms if a corner gets too loud with its ceiling channel. It must never have to."""
    swell = 0.05 + 1.1 * np.sin(np.pi * np.arange(N) / FS / 6) ** 4
    x = [scale(shaped(N, 700 + i, 300, 9000), -9) * swell for i in range(6)]
    x[2], x[3] = scale(sp, -30), scale(lfe, -40)
    held, r = upmix(FIVE, x, "corner_held")
    free = upmix(FIVE, [c / 4 for c in x], "corner_free")[0] * 4  # that quiet, nothing has to be held. Faint sound is placed a little differently then.
    peaks = np.max(np.abs(corners(free)), 0)
    near, loud = around(peaks > 0.3, FS // 4), around(peaks > 0.8, FS // 4)
    gain = np.divide(held, free, out=np.ones_like(free), where=np.abs(free) > 1e-3).astype(np.float64)
    spread = np.max(np.ptp(np.where(np.abs(free) > 0.02, gain, np.median(gain, 0)), 0)[loud])
    step = np.max(np.abs(np.diff(np.median(gain, 0)))[loud[1:]])
    was, now = np.max(peaks), max(np.max(np.abs(corners(held))), np.max(np.abs(held)))
    check(was > 1.02 and now <= 1, "loudest corner %.3f of full scale, held at %.5f" % (was, now))
    check(r["deepestLimitDb"] < 0 and np.array_equal(held[2:4, ~near], np.stack(x[2:4])[:, ~near]) and np.count_nonzero(~near) > FS, "a quarter of a second away from it, centre and bass are as they came in")
    check(spread < 1e-3 and step < 0.011, "all channels go down together (to %.5f), by at most %.4f from one sample to the next" % (spread, step))


@test
def prove_finds_every_difference():
    path = os.path.join(WORK, "proved.atmos")
    n = 2 * FS + 77
    core("upmix", "--have", FIVE, "--out", path, data=[c[:n] for c in FILM])
    y = master.samples(path)
    right = np.round(corners(y))[[0, 1, 2, 3, 6, 7, 4, 5]].astype(np.int64)  # in FFmpeg's order

    def prove(track):
        p = subprocess.run([CORE, "prove", path], input=(track.T << 8).astype("<i4").tobytes(), capture_output=True)
        return json.loads(p.stdout) if p.returncode == 0 else p.stderr.decode().strip()

    def changed(by, channel=5, at=70000):
        track = right.copy()
        track[channel, at] += by
        return track
    good = prove(right)
    check(good["wrong"] == 0 and good["compared"] == good["track"] == good["frames"] == n and good["largest"] <= 0.51 and good["firstAt"] == -1, "the right track: %s" % good)
    one, last, rounding = prove(changed(-2)), prove(changed(2, 7, n - 1)), prove(changed(1, 2))
    check(one["wrong"] == last["wrong"] == 1 and abs(one["firstAt"] - 70000 / FS) < 0.001 and abs(last["firstAt"] - (n - 1) / FS) < 0.001 and rounding["wrong"] == 0,
          "one sample that is off by two steps of 24 bits is found, in the middle and at the end; one step is rounding")
    swap = lambda *o: right[list(o)]
    others = {"left and right": swap(1, 0, 2, 3, 4, 5, 6, 7), "sides and rears": swap(0, 1, 2, 3, 6, 7, 4, 5), "no ceiling": np.round(y[[0, 1, 2, 3, 6, 7, 4, 5]]).astype(np.int64),
              "one sample late": np.roll(right, 1, 1), "0.1 dB quieter": np.round(right * 0.9886).astype(np.int64), "silence": right * 0, "upside down": -right}
    found = {k: prove(v)["wrong"] for k, v in others.items()}
    check(min(found.values()) > n / 4, "found as well: %s" % ", ".join(found))
    short, long_ = prove(right[:, :-100]), prove(np.concatenate([right, right[:, :300]], 1))
    check((short["compared"], short["wrong"], long_["compared"], long_["track"], long_["wrong"]) == (n - 100, 0, n, n + 300, 0), "the length is told too: %d and %d of %d" % (short["track"], long_["track"], n))
    with open(path + ".audio", "ab") as f:
        f.write(b"x")
    damaged = prove(right)
    drop(path)
    check("damaged" in damaged and "cannot open" in prove(right), "%s; %s" % (damaged, prove(right)))


@test
def align_finds_the_offset():
    a, b = os.path.join(WORK, "a.f32"), os.path.join(WORK, "b.f32")
    x = (sp + rain[0])[: 6 * FS]
    out = []
    for shift in (0, 256, -1000, 4801):
        y = np.roll(x, shift) + rain[1][: 6 * FS] * 0.1
        x.tofile(a), y.astype(np.float32).tofile(b)
        r = core("align", a, b)
        out.append((shift, r["lateBySamples"], r["match"]))
    # Nothing may be found in silence, not even where an encoder has left a trace of noise.
    np.zeros_like(x).tofile(a), (rain[1][: 6 * FS] * 1e-5).astype(np.float32).tofile(b)
    quiet = core("align", a, b)["match"]
    (x * 1e-4).tofile(a), x.tofile(b)
    faint = core("align", a, b)
    os.remove(a), os.remove(b)
    check(all(s == g and m > 0.9 for s, g, m in out) and quiet == 0 and faint["lateBySamples"] == 0 and faint["match"] > 0.999,
          "found " + ", ".join("%d" % g for _, g, _ in out) + "; nothing in silence (%.2f), the same sound 80 dB quieter is recognised (%.3f)" % (quiet, faint["match"]))


@test
def scan_reports_levels():
    s = core("scan", "--have", "L,R", data=[sp, sp])
    q = core("scan", "--have", FIVE, data=[ml, mr, Z, Z, Z, Z + 1e-4])
    check(s["lrCorrelation"] > 0.999 and s["silent"] == "" and q["silent"] == "C,LFE,Ls,Rs", "dual mono correlation %.3f; silent channels %s" % (s["lrCorrelation"], q["silent"]))


@test
def live_buffer_survives_clock_drift():
    r = json.loads(json.dumps(core("drift-test")))
    check(all(c["ok"] for c in r) and {c["outBlock"] for c in r} == {480, 512},
          "; ".join("%+d ppm, %d samples at a time: %d faults" % (c["inPpm"] - c["outPpm"], c["outBlock"], c["faults"]) for c in r) + "; delay %.0f ms" % r[0]["latencyMs"])


@test
def live_sound_counts_only_real_dropouts():
    r = core("live-test")
    check(r["pauses"] == 0 and r["jumps"] == 0 and r["opening"] == 0 and r["lateStalls"] == 3 and r["lostStalls"] == 3,
          "three pauses, 13 jumps in the film and a slow start: %d, %d and %d; three stalls: %d (data late), %d (data lost)" % (r["pauses"], r["jumps"], r["opening"], r["lateStalls"], r["lostStalls"]))


@test
def live_sound_survives_nonsense():
    r = core("live-test")["odd"]
    check(r["loudest"] <= 1.001 and abs(r["afterwards"] - 0.2 * np.sqrt(0.5)) < 0.001 and -30 < r["inDb"] < 0 and r["tiny"] == 0,
          "samples of 1000 to 3e38, and some that are no number: at most %.3f comes out, and the sound goes on; what is too small to be heard costs no time" % r["loudest"])


@test
def live_ceiling_channels_of_the_source_go_to_the_ceiling():
    r = core("live-test")
    check(r["ownCeiling"] == 1 and abs(r["level"] - 0.2 * np.sqrt(0.5)) < 0.001 and r["apart"] < 1e-4 and r["elsewhere"] < 1e-4,
          "a 7.1.4 source: its front left ceiling arrives there, in step with front left, and nowhere else")


@test
def live_surrounds_on_the_back_pair_go_to_the_sides():
    r = core("live-test")
    a, b, full = r["rear"], r["both"], 0.2 * np.sqrt(0.5)
    check(abs(a["side"] - full) < 0.001 and a["back"] < 0.001 and a["as71"] == 0 and abs(b["side"] - full) < 0.001 and abs(b["back"] - full) < 0.001 and b["as71"] == 1,
          "5.1 that arrives on the back pair of a 7.1 device plays from the sides (%.3f, back %.3f); real 7.1 stays as it is (%.3f, %.3f)" % (a["side"], a["back"], b["side"], b["back"]))


@test
def live_single_back_channel_plays_from_both_sides():
    old, new, pair, again, hit = core("live-test")["oneBack"]  # 4.0 with nothing on the sides, and 6.1; the same film with two back channels, the first track again, and one broken sample in it
    part = 0.2 * 0.5  # each of the two gets it 3 dB quieter
    same = all(abs(a - b) < 0.001 for a, b in (old["sides"], old["backs"], new["backs"]))
    check(same and abs(sum(old["sides"] + old["backs"]) / 2 - part) < 0.001 and abs(new["backs"][0] - part) < 0.001 and abs(new["sides"][0] - 0.2 * np.sqrt(0.5)) < 0.001 and new["sides"][1] < 0.001,
          "4.0: %.3f left and %.3f right; 6.1: %.3f and %.3f, and the sides keep their own sound" % (old["sides"][0] + old["backs"][0], old["sides"][1] + old["backs"][1], *new["backs"]))
    full = 0.2 * np.sqrt(0.5)
    check(abs(pair["backs"][0] - full) < 0.001 and abs(pair["backs"][1] - full / 2) < 0.001 and max(abs(a - b) for one in (again, hit) for a, b in zip(one["backs"], new["backs"])) < 0.001,
          "a single back channel plays from both sides, %.3f each; after a change to a track with two, both are heard as they are: %.3f and %.3f" % (new["backs"][0], *pair["backs"]))


@test
def spatial_sound_that_is_off_is_not_taken_for_a_format():
    found = core("live-test")
    names = found["formats"]  # for an empty id, one of zeros, an unknown one, then every one that Windows can name
    check(names[:3] == ["off", "off", "other spatial format"] and len(set(names[3:])) == len(names) - 3 >= 6 and names[-1].startswith("DTS:X for home"), ", ".join(names[1:]))
    # what Windows offers for a device: no list at all, one without DTS:X as for a TV that takes no DTS, one with it
    check(found["dtsx"] == ["unknown", "no", "yes"], f"{', '.join(names[1:])}; DTS:X on offer: {', '.join(found['dtsx'])}")


@test
def a_device_without_spatial_sound_gets_every_channel():
    # The twelve channels hold 1, 2, 4, 8 and so on, so a sum tells which of them went in.
    l, r, c, bass, ls, rs, lb, rb, tfl, tfr, trl, trr = [2.0 ** k for k in range(12)]
    h = np.sqrt(0.5)
    want = {
        "7.1": [l + h * tfl, r + h * tfr, c, bass, lb, rb, ls + h * trl, rs + h * trr],
        "5.1 with sides": [l + h * tfl, r + h * tfr, c, bass, ls + lb + h * trl, rs + rb + h * trr],
        "5.1 with backs": [l + h * tfl, r + h * tfr, c, bass, ls + lb + h * trl, rs + rb + h * trr],
        "7.1.4": [l, r, c, bass, lb, rb, ls, rs, tfl, tfr, trl, trr],
        "5.1.2": [l, r, c, bass, ls + lb, rs + rb, tfl + trl, tfr + trr],
        "quad": [l + h * (c + tfl), r + h * (c + tfr), ls + lb + h * trl, rs + rb + h * trr],
        "stereo": [l + h * (c + ls + lb + tfl + trl), r + h * (c + rs + rb + tfr + trr)],
        "mono": [c + h * (l + r + ls + rs + lb + rb + tfl + tfr + trl + trr)],
        "stereo on 4 channels": [l + h * (c + ls + lb + tfl + trl), r + h * (c + rs + rb + tfr + trr), 0, 0],
    }
    got = core("live-test")["plain"]
    bad = [name for (name, w), g in zip(want.items(), got) if len(w) != len(g["gets"]) or np.max(np.abs(np.array(w) - g["gets"])) > 0.01 or g["heights"] != (name in ("7.1.4", "5.1.2"))]
    check(len(got) == len(want) and not bad, "right on " + ", ".join(want) if not bad else "wrong on " + ", ".join(bad))


@test
def the_speaker_test_sounds_where_it_says():
    r = core("live-test")
    round_, place = r["round"], ["front left", "front right", "center", "subwoofer", "side left", "side right", "rear left", "rear right",
                                 "ceiling, front left", "ceiling, front right", "ceiling, rear left", "ceiling, rear right"]
    right = len(round_) == 12 and all(x["place"] == place[x["channel"]] and abs(x["db"] + 26) < 1 for x in round_) and r["noisePeak"] < 0.5
    ears = ["front left", "center", "front right", "side right", "side left", "subwoofer"]
    want = [ears[:4] + ["rear right", "rear left"] + ears[4:], ears, ears, [x["place"] for x in round_], ears[:5] + place[8:10] + ears[5:],
            ["front left", "front right", "side right", "side left"], ["front left", "front right"], ["center"], ["front left", "front right"]]
    check(right and [p["test"] for p in r["plain"]] == want, "all 12 one after the other, each alone and equally loud; speakers that a device does not have are left out")


@test
def one_thread_is_fast_enough():
    x = [np.tile(c, 10) for c in FILM]
    t = time.time()
    core("upmix", "--have", FIVE, "--out", os.path.join(WORK, "speed.atmos"), data=x)
    took = time.time() - t
    drop(os.path.join(WORK, "speed.atmos"))
    check(S * 10 / took > 15, "%.0f times faster than playback while other tests run: a 2 h film in about %.0f min" % (S * 10 / took, 120 * took / (S * 10)))


if __name__ == "__main__":
    sys.exit(run(sys.argv[1:]))
