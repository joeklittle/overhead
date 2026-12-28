"""Tests of the whole way: from a film to the finished file with its DTS:X track, through the encoder that comes with the app.

    python tests/test_dtsx.py [words]      only tests whose name contains a word

Where the encoder has to fail, or to try what it must not do, badencoder.cpp takes its place. That needs the compiler
that also builds the engine. Nothing here was made by a program of Dolby's, except in the test of films that are
already in Atmos.
"""
import ctypes
import socket
import sys
import threading
import winreg

from films import *
from harness import check, run, test
from lab import *

FOLD = 23170 / 32768     # by how much a ceiling channel is quieter in the corner below it
ORDER = [0, 1, 2, 3, 6, 7, 4, 5]                 # the tracks of a master in FFmpeg's order: FL FR FC LFE BL BR SL SR
ABOVE = {0: 8, 1: 9, 4: 10, 5: 11}               # which ceiling channel is in which of them
GIB = 1 << 30


def folded(path):
    """What 7.1 equipment must hear of a master: its bed, with the ceiling channels in the corners below them."""
    y = master.samples(path)
    return np.stack([y[c] + (FOLD * y[ABOVE[i]] if i in ABOVE else 0) for i, c in enumerate(ORDER)])


def container(job_id):
    """Whether Windows still knows the container of a film."""
    places = r"Software\Classes\Local Settings\Software\Microsoft\Windows\CurrentVersion\AppContainer\Mappings"
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, places) as all_of_them:
        for i in range(winreg.QueryInfoKey(all_of_them)[0]):
            with winreg.OpenKey(all_of_them, winreg.EnumKey(all_of_them, i)) as one:
                if winreg.QueryValueEx(one, "Moniker")[0].lower() == ("Overhead.Encoder." + job_id).lower():
                    return True
    return False


# ---- encoders that fail ------------------------------------------------------------

_compiler = {}


def bad(area, name, work=b"", tries=()):
    """badencoder.cpp under the name that says what it does. work: the file that it hands over. tries: what the spy is to try."""
    if not _compiler:
        with open(os.path.join(ROOT, "build", "compiler.txt"), encoding="utf-8", errors="replace") as lines:
            _compiler.update(dict(os.environ), **{k.upper(): v for k, v in (l.rstrip("\n").split("=", 1) for l in lines)})
    folder = os.path.join(area, "tools " + name)
    os.makedirs(folder)
    for file, text in (("work", work), ("tries", "\n".join(tries).encode()), ("all.rc", b'1 RCDATA "work"\n2 RCDATA "tries"\n')):
        open(os.path.join(folder, file), "wb").write(text or b" ")
    for line in ("rc.exe /nologo all.rc", 'cl.exe /nologo /std:c++20 /O1 /EHsc /W4 /WX /MT /DUNICODE /D_UNICODE /DNOMINMAX "%s" /link all.res /OUT:%s.exe' % (os.path.join(ROOT, "tests", "badencoder.cpp"), name)):
        p = subprocess.run(line, cwd=folder, env=_compiler, capture_output=True, text=True, shell=True, stdin=subprocess.DEVNULL)
        assert p.returncode == 0, p.stdout + p.stderr
    return os.path.join(folder, name + ".exe")


def running(name):
    return subprocess.run(["tasklist", "/fi", "imagename eq " + name, "/fo", "csv", "/nh"], capture_output=True, text=True, stdin=subprocess.DEVNULL).stdout.count(name)


# ---- the whole way ---------------------------------------------------------------

@test
def a_film_becomes_dtsx_by_itself():
    area = fresh("whole")
    f = sample_film(area)
    before = digest(f)
    jobs, said = cli(area, f)
    job = jobs[0]
    check(job["Stage"] == 4, "%s %s" % (job["Note"], said))
    p, s, audio = tracks(job["Output"])
    ok = (os.path.basename(job["Output"]) == "Film (2001) - DTS-X upmix.mkv" and "DTS:X" in audio[0]["profile"] and audio[0]["channels"] == 8 and audio[0]["tags"] == {"language": "eng", "title": "DTS:X (upmix)", **{k: v for k, v in audio[0]["tags"].items() if k in ("DURATION", "ENCODER")}}
          and [a["disposition"]["default"] for a in audio] == [1, 0, 0] and audio[1]["codec_name"] == "ac3" and audio[2]["tags"]["language"] == "fre" and len(p["chapters"]) == 2 and p["format"]["tags"]["title"] == "A film"
          and sum(x["codec_type"] == "subtitle" for x in s) == 1 and sum(x["codec_type"] == "attachment" for x in s) == 1 and sum(x["disposition"].get("attached_pic", 0) for x in s) == 1)
    extra = [x for x in packets(job["Output"]) if x not in packets(f)]
    clean = digest(f) == before and not left(area) and not container(job["Id"]) and os.listdir(os.path.dirname(f)).__len__() == 2
    check(ok and clean and len(extra) == 1 and extra[0].startswith("dts") and not job["Remarks"], "DTS:X first, default, English; both old tracks, subtitles, chapters, font and cover kept; %s Nothing else is left." % job["Note"]
          if ok and clean else str((clean, left(area), extra, job["Remarks"], json.dumps(p)[:1200])))


@test
def an_mp4_film_becomes_an_mkv_film():
    area = fresh("mp4")
    f = sample_film(area, "Film (2002).mp4", 12)
    job = cli(area, f)[0][0]
    p, s, audio = tracks(job["Output"] or f)
    ok = (job["Stage"] == 4 and job["Output"].endswith("Film (2002) - DTS-X upmix.mkv") and job["Remarks"] == ["The new film is an MKV file, because hardly any player takes DTS:X from an MP4 file."] and "DTS:X" in audio[0]["profile"] and len(audio) == 3
          and len(p["chapters"]) == 2 and sum(x["codec_name"] == "subrip" for x in s if x["codec_type"] == "subtitle") == 1 and sum(x["disposition"].get("attached_pic", 0) for x in s) == 1)
    check(ok, "with chapters, cover and subtitles; %s" % job["Note"] if ok else str((job["Stage"], job["Note"], job["Remarks"], json.dumps(p)[:900])))


@test
def every_sample_is_the_masters():
    """The app compares them itself. Here somebody else does, with a copy of the master, and with lengths that do not fill the last block of 512 samples."""
    said = []
    for samples in (0, 1, 511, 137):
        area = fresh("exact%d" % samples)
        job = with_masters(area, film(area, x=full(6, samples + 1, samples=samples)))[0]
        check(job["Stage"] == 4, job["Note"])
        above_, want, have = heights(sound(job)), folded(job["Master"]), decoded(job["Output"])
        off = np.max(np.abs(want - have)) if want.shape == have.shape else 9e9
        check(want.shape == have.shape and off <= 0.51 and above_ > -12, "%d samples more: %s and %s, off by %.2f, ceiling %.0f dB" % (samples, want.shape, have.shape, off, above_))
        said.append(want.shape[1])
    check(True, "of 6 seconds and a bit (%s samples) none is off by more than half a 24-bit step" % ", ".join(map(str, said)))


@test
def a_loud_film_is_held_by_the_engine_and_not_by_the_encoder():
    """The encoder holds peaks too, but in steps of 85 ms and in all channels at once. Then the track would differ from its master."""
    area = fresh("loud")
    x = full(12, level=0.9)
    peaks = {}
    for part in (1, 0.5):  # at half the level nothing has to be held, so twice as much is what it would be
        path = os.path.join(area, "part %g.atmos" % part)
        core("upmix", "--have", "L,R,C,LFE,Ls,Rs", "--out", path, data=list((x * part).T))
        peaks[part] = np.max(np.abs(folded(path))) / 8388608 / part
        assert not master.read(path)["faults"], master.read(path)["faults"]
    job = cli(area, film(area, x=x))[0][0]
    ok = peaks[0.5] > 1.05 and 0.99 < peaks[1] < 1 and job["Stage"] == 4
    check(ok, "a corner with the ceiling channel above it would reach %.2f of full scale, the engine holds it at %.4f; %s" % (peaks[0.5], peaks[1], job["Note"]) if ok else str((peaks, job["Note"])))


@test
def quiet_loud_early_and_late_sound_stays_in_step():
    said = []
    area = fresh("step")
    x = full(20)
    for name, late in (("in time", 0), ("late", 2.5), ("a little late", 0.0137)):
        film(area, name + ".mkv", x, late=late)
    film(area, "quiet.mkv", x * 0.003)
    film(area, "sound only.mka", x, picture=False)
    jobs = cli(area, os.path.join(area, "films"))[0]
    for j in jobs:
        said.append("%s %.2f ms" % (j["Name"], j["SyncMs"]))
        check(j["Stage"] == 4 and abs(j["SyncMs"]) < 2 and j["Output"].endswith(".mka" if j["Name"] == "sound only" else ".mkv"), "%s: %s %s" % (j["Name"], j["Note"], j["SyncMs"]))
    check(len(jobs) == 5, ", ".join(said))


@test
def odd_names_do_no_harm():
    area = fresh("names")
    names = ["100% & 'so' ^on^ (1999); [x] {y} $z `q`", "Über Größe – 東京 мир ñ 🎬", "- begins with a dash", "x" * 200, " . dots and spaces  ... ", "Andrée (2001) – Café & Crème", "a%03d b", "two  spaces ", "!important", "& so on",
             "'Quoted', and & more - #1", "(500) Nights, a꞉ b", "_ - _", "…🎬", "null", "2001", "~", "{a} @b %c [d], `e"]
    first = film(area, "a.mkv", full(3))
    for n in names:
        shutil.copy(first, os.path.join(area, "films", n + ".mkv"))
    os.remove(first)
    work = os.path.join(area, "Wörk & (1) 'q' 東京 %TEMP%")
    p = subprocess.run([CLI, "run", "--work", work, "--lang", "eng", os.path.join(area, "films")], capture_output=True, text=True, encoding="utf-8", stdin=subprocess.DEVNULL, timeout=300)
    jobs = [json.loads(l) for l in p.stdout.splitlines() if l.startswith("{")]
    made = [n for n in os.listdir(os.path.join(area, "films")) if "upmix" in n]
    ok = (all(j["Stage"] == 4 and os.path.exists(j["Output"]) for j in jobs) and sorted(made) == sorted(n + " - DTS-X upmix.mkv" for n in names)
          and sorted(os.listdir(os.path.join(work, "Jobs"))) == sorted([j["Id"] + ".json" for j in jobs] + ["converted.txt"]))
    check(ok, "%d films with odd names, in a work folder with an odd name" % len(names) if ok else str(([(j["Stage"], j["Note"], j["Output"]) for j in jobs], made, p.stderr)))


# ---- which films ------------------------------------------------------------------

@test
def films_with_ceiling_sound_are_left_alone():
    area = fresh("already")
    made = cli(area, film(area))[0][0]["Output"]
    own = os.path.join(area, "films", "Own.mkv")
    os.rename(made, own)
    both = os.path.join(area, "films", "Both.mkv")  # DTS:X in French, 5.1 in English
    ff("-i", own, "-map", "0:v", "-map", "0:a:1", "-map", "0:a:0", "-c", "copy", "-metadata:s:a:1", "language=fre", both)
    skipped = cli(area, own)[0][-1]
    asked = app(area, "$s.Restart($s.Jobs[1], 0); Go")
    other = cli(area, both)[0][-1]
    # Played live, it has to have a track that can be read, and then its 7.1 sound will do.
    choice = inside("""[void]$tools.GetMethod('Locate').Invoke($null, @()); $why = ''; $m = [Overhead.MediaFile]::Read('%s', [Threading.CancellationToken]::None)
        foreach ($new in $true, $false) { $t = $m.Choose('eng', $new, [ref]$why); "[$($t.Number)] $why" }""" % own)
    ok = (skipped["Stage"] == 5 and skipped["Note"] == "Already in DTS:X (English)." and asked[1] == "Skipped | That track is already in DTS:X." and other["Stage"] == 4 and other["TrackText"].startswith("English, 5.1")
          and choice == ["[] Already in DTS:X (English).", "[0]"])
    check(ok, "\"%s\" In another language it does not count, and it can still be played live." % skipped["Note"] if ok else str((skipped["Note"], asked, other["Note"], other["TrackText"], choice)))
    for kind, sample in ("Dolby Digital Plus", SAMPLE), ("TrueHD", LOSSLESS):
        if sample:
            ff("-i", sample, "-c", "copy", "-metadata:s:a:0", "language=eng", os.path.join(area, "films", kind + ".mkv"))
            atmos = cli(area, os.path.join(area, "films", kind + ".mkv"))[0][-1]
            asked = app(area, "$s.Restart($s.Jobs[$s.Jobs.Count - 1], 0); Go")[-1]
            check(atmos["Stage"] == 5 and atmos["Note"] == "Already in Atmos (English)." and asked == "Skipped | That track is already in Atmos.", "%s: %s %s" % (kind, atmos["Note"], asked))
            check(True, "\"%s\" \"%s\"" % (skipped["Note"], atmos["Note"]))


@test
def films_converted_before_are_left_alone():
    area = fresh("before")
    x = full(5)
    one, two, three = [film(area, n + ".mkv", x) for n in ("one", "two", "three")]
    open(two[:-4] + " - Atmos upmix.mkv", "w").close()
    films = os.path.join(area, "films")
    first = cli(area, films)[0]
    again = cli(area, films)[0]
    shutil.rmtree(os.path.join(area, "work"))
    anew = cli(area, films)[0]
    single = cli(area, one)[0]
    ok = [j["Name"] for j in first] == ["one", "three"] and all(j["Stage"] == 4 for j in first) and again == first and anew == [] and single[0]["Stage"] == 5 and "one - DTS-X upmix.mkv" in single[0]["Note"] and len(os.listdir(films)) == 6
    check(ok, "also those that got Atmos from an older version, and with a new work folder" if ok else str(([(j["Name"], j["Stage"], j["Note"]) for j in first + again + anew + single], os.listdir(films))))


@test
def a_change_of_the_work_folder_loses_and_leaves_nothing():
    """Nobody looks into the old folder any more."""
    area = fresh("folder")
    move = "$new = [Overhead.Store]::new('%s'); try { $new.TakeOver($s, [Action] { }); 'moved' } catch { Why }; $new.Close()" % os.path.join(area, "new")
    a, b = [film(area, n + ".mkv", full(5, i)) for i, n in enumerate("ab")]
    # One film has its track, one its master, and another program reads that.
    begun = app(area, "[void]$s.Add('%s', -1); [void]$w.Step(); [void]$w.Step(); $w.Paused = $true; [void]$s.Add('%s', -1); $s.Jobs[0].Later = [DateTime]::MaxValue; [void]$w.Step(); Show; $s.Jobs[0].Room = 1; $s.Jobs[0].Note = 'Waits for free space.'; "
                "$file = [IO.File]::OpenRead($s.Jobs[1].Sound); %s; Show; $s.Jobs[0].Room; $file.Close(); %s" % (a, b, move, move))
    none = left(area)
    # And a track that is being read.
    shutil.rmtree(os.path.join(area, "work"))
    shutil.rmtree(os.path.join(area, "new"))
    track = app(area, "[void]$s.Add('%s', -1); [void]$w.Step(); [void]$w.Step(); $file = [IO.File]::OpenRead($s.TrackOf($s.Jobs[0])); %s; $s.Jobs.Count; $file.Close(); %s" % (a, move, move))
    reads = "UserError: Another program still uses the new sound of 1 film in the old work folder. Close that program, then change the folder."
    # And what older versions have written: masters for Dolby's encoder, one of them not finished, and tracks.
    older = [app(area, "[void](mkdir '%s' -Force); $file = [IO.File]::Create('%s'); %s; $file.Close(); %s; Test-Path '%s'" % (os.path.dirname(f), f, move, move, f))
             for f in [os.path.join(area, "work", n) for n in ("1 Ready for Dolby\\x ~aaaab.atmos.audio", "1 Ready for Dolby\\x ~aaaab.wav", "1 Ready for Dolby\\x ~aaaab.wav.part", "Jobs\\aaaab.mka")]]
    rest = left(area)
    # And a film that has its track, but could not be finished.
    shutil.rmtree(os.path.join(area, "work"))
    shutil.rmtree(os.path.join(area, "new"))
    failed = app(area, "$set.OutputFolder = '%s'; [void]$s.Add('%s', -1); Go; $s.FolderOf($s.Jobs[0]) | Get-ChildItem | ForEach-Object Name; %s; Show" % (a, a, move))
    ok = (begun == ["Ready |", "Ready |", reads, "Waiting |", "Waiting |", "0", "moved"] and none == [] and track == [reads, "1", "moved"] and rest == [] and older == [[reads, "moved", "False"]] * 4
          and len(failed) == 4 and failed[0].startswith("Failed | The new film cannot be saved in ") and failed[1:3] == ["checked.mka", "moved"] and left(area) == [])
    check(ok, "\"%s\"" % reads[11:] if ok else str((begun, none, track, rest, older, failed, left(area))))


@test
def an_old_settings_file_leads_to_dtsx():
    """Up to version 1.2, one could choose between DTS:X and two formats of Dolby's. Everything else in that file still counts."""
    area = fresh("settings")
    there = os.path.join(area, "app")
    shutil.copytree(os.path.dirname(CLI), there)
    f, got = film(area, seconds=5), []
    for number, choice in enumerate(({"Lossless": True}, {"Kind": 0}, {"Kind": 1}, {"Kind": 2}, {"Kind": 9})):
        json.dump(dict(choice, WorkFolder=os.path.join(area, "work%d" % number), OutputFolder=os.path.join(area, "new%d" % number), Language="eng", Strength=1, FilmDelay=-70), open(os.path.join(there, "Overhead settings.json"), "w"))
        p = subprocess.run([os.path.join(there, "overhead-cli.exe"), "run", f], capture_output=True, text=True, encoding="utf-8", stdin=subprocess.DEVNULL, timeout=100)
        job = json.loads(p.stdout.splitlines()[0])
        got.append((job["Stage"], os.path.relpath(job["Output"], area)))
    saved = inside("$tools.Assembly.GetType('Overhead.Json').GetMethod('Write').Invoke($null, @([Overhead.Settings]@{ Language = 'eng' }))")
    asked = subprocess.run([CLI, "run", "--work", os.path.join(area, "asked"), "--kind", "plus", f], capture_output=True, text=True, encoding="utf-8", stdin=subprocess.DEVNULL, timeout=100)
    ok = (got == [(4, "new%d\\Film - DTS-X upmix.mkv" % number) for number in range(5)] and '"Language":"eng"' in saved[0] and not any(word in saved[0] for word in ("Kind", "Lossless", "Dolby"))
          and (asked.returncode, asked.stdout, asked.stderr.strip()) == (1, "", "There is no option --kind.") and not os.path.exists(os.path.join(area, "asked")))
    check(ok, "whatever was chosen there; and the command line says \"%s\"" % asked.stderr.strip() if ok else str((got, saved, asked)))


# ---- the lock ----------------------------------------------------------------------

@test
def the_encoder_is_locked_up():
    """A spy in its place tries everything that an encoder has no business with. Run as an ordinary program, it can do all of that."""
    area = fresh("lock")
    room, outside = os.path.join(area, "room"), os.path.join(area, "outside")
    os.makedirs(room)
    os.makedirs(outside)
    for n in ("sound.atmos", "sound.atmos.metadata", "sound.atmos.audio"):
        open(os.path.join(room, n), "w").write("master")
    secret = os.path.join(outside, "secret.txt")
    open(secret, "w").write("secret")
    listener = socket.create_server(("127.0.0.1", 0))
    threading.Thread(target=lambda: [listener.accept() for _ in range(9)], daemon=True).start()
    sound_ = os.path.join(room, "sound.atmos.audio")
    may = ["read " + sound_, "list " + room, "write " + os.path.join(room, "out", "more.txt")]
    must_not = ["read " + secret, "write " + secret, "delete " + secret, "list " + outside, "write " + os.path.join(outside, "new.txt"), "write " + os.path.join(room, "new.txt"), "write " + sound_, "delete " + sound_, "rename " + os.path.join(room, "out"),
                "list " + os.path.expanduser("~"), "write " + os.path.join(os.environ["TEMP"], "overhead spy %d.txt" % os.getpid()), "registry Software", "process %d" % os.getpid(), "clipboard", "connect 127.0.0.1:%d" % listener.getsockname()[1],
                r"start C:\Windows\System32\hostname.exe"]
    exe = bad(area, "spy", tries=may + must_not + ["environment"])
    got = inside("""[Overhead.Encoder]::Exe = '%s'; [Overhead.Encoder]::Sum = (Get-FileHash '%s').Hash
        try { Get-Content -Encoding UTF8 ([Overhead.Encoder]::Run('%s', 'sound.atmos', 'spyyy', [Threading.CancellationToken]::None, [Action[double]] {})) } catch { Why }""" % (exe, exe, room))
    results = {tuple(l.split("|")[:2]): l.split("|")[2] for l in got if l.count("|") == 2}
    answers = lambda tries: {t: results.get(tuple(t.split(" ", 1)) if " " in t else (t, ""), "not tried") for t in tries}
    refused = {t: a for t, a in answers(must_not).items() if not a.startswith("no")}
    allowed = {t: a for t, a in answers(may).items() if a != "yes"}
    seen = results.get(("environment", ""), "?")
    # The same as an ordinary program, or these attempts would prove nothing.
    os.makedirs(os.path.join(room, "out"), exist_ok=True)
    free = os.path.join(area, "free.txt")
    subprocess.run([exe, "dts", "sound.atmos", "--out", free], cwd=room, stdin=subprocess.DEVNULL, timeout=60, check=True)
    lines = [l.split("|") for l in open(free, encoding="utf-8").read().splitlines()]
    could = [l[0] + " " + l[1] for l in lines if l[2] == "yes"]
    leftover = os.path.join(os.environ["TEMP"], "overhead spy %d.txt" % os.getpid())
    if os.path.exists(leftover):
        os.remove(leftover)
    powerless = [t for t in must_not if t not in could and t != "clipboard" and t + " " not in could]
    ok = not refused and not allowed and seen == "LOCALAPPDATA PATH SystemRoot TEMP TMP" and not container("spyyy") and not powerless
    check(ok, "it reads its master and writes into its folder; %d other things are refused: files, clipboard, registry, network, programs" % len(must_not) if ok else str((refused, allowed, seen, powerless, got[:3])))


@test
def a_link_does_not_lead_out_of_the_folder():
    """Overhead may delete everything of the user's. So a folder that turned into a link must not make it do that somewhere else."""
    area = fresh("link")
    precious = os.path.join(area, "precious")
    os.makedirs(precious)
    names = ["sound.mka", "letter.txt"]
    for n in names:
        open(os.path.join(precious, n), "w").write("precious")
    said = app(area, "[void]$s.Add('%s', -1); Go" % film(area), bad(area, "link", tries=[precious]))
    ok = len(said) == 1 and said[0].startswith("Failed | The encoder for DTS:X made ") and sorted(os.listdir(precious)) == sorted(names) and not left(area)
    check(ok, str((said, os.listdir(precious), left(area))))
    # Windows may already have refused that. So here is one that is there for sure, from a run that was cut short.
    for deep in ("~aaaab", "~aaaab\\out", "~aaaab\\draft"):
        jobs = os.path.join(area, "work", "Jobs")
        os.makedirs(os.path.dirname(os.path.join(jobs, deep)), exist_ok=True)
        subprocess.run(["cmd", "/c", "mklink", "/J", os.path.join(jobs, deep), precious], check=True, capture_output=True, stdin=subprocess.DEVNULL)
        cli(area)
        check(sorted(os.listdir(precious)) == sorted(names) and not left(area), "%s: %s %s" % (deep, os.listdir(precious), left(area)))
    check(True, "only the link is deleted; \"%s\"" % said[0][9:])


@test
def only_the_encoder_that_was_tested_is_started():
    area = fresh("other")
    changed = os.path.join(area, "harlettizer.exe")
    data = bytearray(open(ENCODER, "rb").read())
    data[-1] ^= 1
    open(changed, "wb").write(data)
    x = full(5)
    a, b = film(area, "a.mkv", x), film(area, "b.mkv", x)
    said = app(area, """[void]$s.Add('%s', -1); [void]$s.Add('%s', -1); [Overhead.Encoder]::Exe = 'C:\\nowhere\\harlettizer.exe'; Go; $w.Waits
        [Overhead.Encoder]::Exe = '%s'; Go; $w.Waits; Real; Go; $w.Retry($s.Jobs[0]); Go""" % (a, b, changed))
    page = "https://github.com/harletty/harlettizer/releases/tag/v0.2.0"
    waiting = said[:2] == ["Waiting |"] * 2 and said[2].startswith("harlettizer is missing, the free program that makes the DTS:X track. Get version 0.2.0 from " + page + " and put harlettizer.exe into the folder C:\\nowhere.")
    wrong = "harlettizer.exe is not the version that Overhead was tested with (0.2.0), or it is damaged. So it was not started. Get it again from " + page + " and put it into the folder " + os.path.dirname(changed) + "."
    ok = waiting and said[3:6] == ["Ready | " + wrong, "Waiting |", wrong] and said[6:8] == said[3:5] and len(said) == 10 and all(l.startswith("Done") for l in said[8:]) and not left(area)
    check(ok, "without it no film is even begun; one byte changed: \"%s\" Try again goes on at once" % wrong if ok else str((said, left(area))))


@test
def the_lock_needs_a_drive_that_knows_rights():
    said = inside("[Overhead.Encoder]::Exe = '%s'; foreach ($p in 'C:\\Users', '\\\\server\\share\\Overhead') { \"[$([Overhead.Encoder]::Trouble($p))]\" }" % ENCODER)
    check(said[0] == "[]" and said[1].startswith("[For DTS:X, the work folder has to be on a drive of this PC with the file system NTFS."), said[1])


# ---- encoders that fail -------------------------------------------------------------

def encoded(area, x, change=None):
    """What the real encoder makes of a master: of a copy of the app's own, if x is its folder, or of one for the sound x."""
    room = os.path.join(area, "room%d" % len(os.listdir(area)))
    path = os.path.join(room, "sound.atmos")
    if isinstance(x, str):
        shutil.copytree(x, room)
    else:
        os.makedirs(room)
        core("upmix", "--have", "L,R,C,LFE,Ls,Rs", "--out", path, data=list(x.T))
    if change:
        with open(path + ".audio", "r+b") as f:
            change(f)
    # Its progress is told on another thread, where PowerShell runs no script. So a list takes the numbers down.
    made = inside("""[Overhead.Encoder]::Exe = '%s'; $seen = [Collections.Generic.List[double]]::new()
        [Overhead.Encoder]::Run('%s', 'sound.atmos', 'zz%03d', [Threading.CancellationToken]::None, [Delegate]::CreateDelegate([Action[double]], $seen, 'Add')); $seen.Count -gt 50; $seen[-1]""" % (ENCODER, room, len(os.listdir(area))))
    assert made[1:] == ["True", "1"], made
    return open(made[0], "rb").read()


@test
def what_a_bad_encoder_makes_is_refused():
    """Three tries, then the film is given up, and Try again starts from the beginning."""
    area = fresh("bad")
    x = full(8, 3)
    f = film(area, x=x)
    def one_sample(file):  # in the middle of the track, by 3 of 8388608 steps
        file.seek(68 + (5 * FS * 12 + 2) * 3)
        value = (int.from_bytes(file.read(3), "little") + 3) % (1 << 24)
        file.seek(-3, 1)
        file.write(value.to_bytes(3, "little"))
    kept = os.path.join(area, "kept")
    app(area, "[void]$s.Add('%s', -1); [void]$w.Step(); Copy-Item (Split-Path $s.Jobs[0].Master) '%s' -Recurse" % (f, kept))
    right = encoded(area, kept)
    plain = os.path.join(area, "plain.mka")
    ff("-i", save(os.path.join(area, "s.wav"), x), "-c:a", "dca", "-strict", "-2", "-b:a", "1509k", plain)
    holed = bytearray(right)
    holed[len(holed) // 2: len(holed) // 2 + 3000] = bytes(3000)
    cases = {
        "nothing": (b"", "The encoder for DTS:X made no file."), "error": (b"", "The encoder for DTS:X stopped (the master has no bed)."), "mute": (b"", "The encoder for DTS:X stopped (code 101)."), "crash": (b"", "The encoder for DTS:X stopped (code 0xC0000005)."),
        "text": (b"no sound at all " * 999, "The encoder made a file that cannot be read."), "plain": (open(plain, "rb").read(), "The encoder did not make DTS:X, but DTS."),
        "short": (encoded(area, x[: 6 * FS]), "The DTS:X track is 6.0 seconds long, but its master 8.0."), "other": (encoded(area, full(8, 4)), "The DTS:X track differs from its master, at 0:00:00 for the first time."),
        "silent": (encoded(area, x * 0), "The DTS:X track differs from its master, at 0:00:00 for the first time."),
        "changed": (encoded(area, kept, one_sample), "The DTS:X track differs from its master, at 0:00:05 for the first time."), "holed": (bytes(holed), "The DTS:X track differs from its master, at 0:00:0"),
        "right": (right, ""),
    }
    wrong = []
    for name, (work, says) in cases.items():
        shutil.rmtree(os.path.join(area, "work"), ignore_errors=True)
        for n in os.listdir(os.path.dirname(f)):
            if "upmix" in n:
                os.remove(os.path.join(os.path.dirname(f), n))
        said = app(area, "[void]$s.Add('%s', -1); [void]$w.Step(); [void]$w.Step(); Show; Go; $s.Jobs[0].Spoiled; Real; $w.Retry($s.Jobs[0]); Go" % f, bad(area, name, work))
        if name == "right":  # or the others could fail for another reason than theirs
            good = said[1].startswith("Done")
        else:
            good = (len(said) == 4 and said[0].startswith("Ready | " + says) and said[0].endswith(" It is made again.") and said[1].startswith("Failed | " + says) and said[1].endswith(" That was the third time in a row. Press Try again to start over with this film.")
                    and said[2] == "3" and said[3].startswith("Done") and not left(area) and sorted(os.listdir(os.path.dirname(f))) == ["Film - DTS-X upmix.mkv", "Film.mkv"])
        if not good:
            wrong.append((name, said, left(area)))
    check(not wrong, "%d ways to fail, among them one sample that is off by 3 of 8388608 steps; Try again makes the film" % (len(cases) - 1) if not wrong else str(wrong))


@test
def after_a_film_that_is_given_up_comes_the_next_one():
    """An encoder that makes the same track of every film. It is the right one for the second of three."""
    area = fresh("next")
    a, b, c = [film(area, n + ".mkv", full(6, 20 + i)) for i, n in enumerate("abc")]
    kept = os.path.join(area, "kept")
    app(area, "[void]$s.Add('%s', -1); [void]$w.Step(); Copy-Item (Split-Path $s.Jobs[0].Master) '%s' -Recurse" % (b, kept))
    shutil.rmtree(os.path.join(area, "work"))
    said = app(area, "; ".join("[void]$s.Add('%s', -1)" % f for f in (a, b, c)) + "; Go", bad(area, "same", encoded(area, kept)))
    made = sorted(n for n in os.listdir(os.path.dirname(a)) if "upmix" in n)
    ok = [x.split(" |")[0] for x in said] == ["Failed", "Done", "Failed"] and all("differs from its master" in said[i] and "third time" in said[i] for i in (0, 2)) and made == ["b - DTS-X upmix.mkv"] and not left(area)
    check(ok, "of three films, the first and the last are given up, and the one between them is done" if ok else str((said, made, left(area))))


@test
def an_encoder_that_freezes_is_ended():
    area = fresh("freeze")
    said = app(area, "$tools.Assembly.GetType('Overhead.Watch').GetField('Patience').SetValue($null, 2); [void]$s.Add('%s', -1); Go; Real; $w.Retry($s.Jobs[0]); Go" % film(area), bad(area, "freeze"))
    ok = len(said) == 2 and said[0] == "Failed | A helper program froze three times in a row. Restart the PC, then press Try again." and said[1].startswith("Done") and not left(area) and not running("freeze.exe")
    check(ok, "three times, then the film is given up" if ok else str((said, left(area), running("freeze.exe"))))


@test
def the_work_can_be_stopped_and_the_app_closed_while_it_encodes():
    area = fresh("stop")
    f, exe = film(area), bad(area, "freeze")
    wait = "for ($i = 0; $i -lt 200 -and !(Test-Path \"$($s.FolderOf($s.Jobs[0]))\\out\\sound.mka\"); $i++) { [Threading.Thread]::Sleep(50) }; $t = [Diagnostics.Stopwatch]::StartNew()"
    rest = "while ($w.Busy) { [Threading.Thread]::Sleep(20) }; $t.Elapsed.TotalSeconds -lt 3; Show"
    stopped = app(area, "[void]$s.Add('%s', -1); $w.Start(); %s; $s.Jobs[0].Stage; $w.Cancel($s.Jobs[0]); $w.Paused = $true; %s" % (f, wait, rest), exe)
    none = left(area)
    closed = app(area, "$w.Retry($s.Jobs[0]); $w.Start(); %s; \"ended: $($w.Quit())\"; %s" % (wait, rest), exe)
    master_there = left(area)
    done = app(area, "Show; Go")
    ok = (stopped == ["Encoding", "True", "Failed | Stopped."] and not none and closed == ["ended: True", "True", "Ready |"] and [os.path.basename(n) for n in master_there if "\\out\\" not in n][1:] == ["sound.atmos", "sound.atmos.audio", "sound.atmos.metadata"]
          and done[0] == "Ready |" and done[1].startswith("Done") and not running("freeze.exe") and not left(area))
    check(ok, "stopped: nothing is left; closed: the next start goes on with the master that is there" if ok else str((stopped, none, closed, master_there, done, left(area))))


@test
def a_crash_costs_only_one_step():
    area = fresh("crash")
    f = noise(os.path.join(area, "films", "long.mkv"), 900)
    entry = lambda: [json.load(open(os.path.join(area, "work", "Jobs", n), encoding="utf-8")) for n in os.listdir(os.path.join(area, "work", "Jobs")) if n.endswith(".json")][0]
    with at_work(area, f):
        half = growing(area)
        second = cli(area)[1]
    time.sleep(0.7)
    try:
        open(half, "r+b").close()  # fails while a helper program still writes to it
        free = True
    except PermissionError:
        free = False
    first = app(area, "Show") + left(area)
    with at_work(area):
        growing(area, "out\\sound.mka", 2e6)
        busy, known = running("harlettizer.exe"), container(entry()["Id"])
    time.sleep(0.5)
    ended = entry()["Stage"]
    then = app(area, "Show; $s.Whole($s.Jobs[0]); Go", patience=300)
    job = entry()
    ok = ("already running" in second and free and first == ["Waiting |"] and busy and known and ended == 7 and then[:2] == ["Ready |", "True"] and then[2].startswith("Done") and abs(job["Seconds"] - 900) < 0.1
          and not container(job["Id"]) and not left(area))
    check(ok, "killed while it wrote the master and while it encoded: helpers ended too, then it goes on, and Windows has forgotten the container; a second copy was refused" if ok
          else str((second, free, first, busy, known, ended, then, job["Seconds"], container(job["Id"]), left(area))))


@test
def a_finished_track_is_not_made_twice():
    """The folder for new films cannot be used. Then only the last step is taken again, also after a power cut in the middle of it and from a work folder that was moved."""
    area = fresh("last")
    f = film(area)
    blocked = os.path.join(area, "blocked")
    open(blocked, "w").close()
    failed = cli(area, "--out", blocked, f)[0][0]
    track = [n for n in left(area) if n.endswith("checked.mka")]
    again = app(area, "$w.Retry($s.Jobs[0]); Show", bad(area, "crash"))
    entry = os.path.join(area, "work", "Jobs", failed["Id"] + ".json")
    part = os.path.join(area, "films", "Film - DTS-X upmix.mkv.%s.part" % failed["Id"])
    text = open(entry, encoding="utf-8").read().replace('"Stage":2', '"Stage":3').replace('"Part":""', '"Part":' + json.dumps(part))
    open(entry, "w", encoding="utf-8").write(text)
    open(part, "wb").write(b"half a film")
    os.rename(os.path.join(area, "work"), os.path.join(area, "moved"))
    os.rename(os.path.join(area, "moved"), os.path.join(area, "work"))
    done = app(area, "Go", os.path.join(area, "tools crash", "crash.exe"))
    ok = failed["Stage"] == 6 and "cannot be saved" in failed["Note"] and len(track) == 1 and len(left(area)) == 0 and again == ["Ready |"] and done[0].startswith("Done") and sorted(os.listdir(os.path.dirname(f))) == ["Film - DTS-X upmix.mkv", "Film.mkv"]
    check(ok, "the encoder is not started again" if ok else str((failed["Note"], track, again, done, left(area), os.listdir(os.path.dirname(f)))))


@test
def a_work_folder_that_was_moved_by_hand_goes_on():
    """Its drive can have another letter after a restart, too. What is ready there is not made again."""
    area, there = fresh("by hand"), fresh("moved by hand")
    begun = app(area, "[void]$s.Add('%s', -1); [void]$w.Step(); Show" % film(area))
    os.rename(os.path.join(area, "work"), os.path.join(there, "work"))
    said = app(there, "Show; $s.Whole($s.Jobs[0]); $s.Jobs[0].Master.StartsWith($s.Folder); Go")
    ok = begun == ["Ready |"] and said[:3] == ["Ready |", "True", "True"] and said[3].startswith("Done") and not left(there)
    check(ok, "with the master that is in it" if ok else str((begun, said, left(there))))


@test
def a_master_that_is_silent_or_cut_off_is_made_again():
    """A drive that fails for a moment can do that. Three times at most, or it would go on for ever."""
    area = fresh("silent")
    f, long = film(area, seconds=20), film(area, "Long.mkv", seconds=50)
    spoil = """$path = $s.Jobs[0].Sound; $file = [IO.File]::Open($path, 'Open', 'ReadWrite'); %s; $file.Close()"""
    silence = spoil % "$file.Position = 68; $none = [byte[]]::new($file.Length - 68); $file.Write($none, 0, $none.Length)"
    cut = spoil % "$file.SetLength($file.Length - 36000)"
    loop = "for ($i = 0; $i -lt 40; $i++) { if ($s.Jobs[0].Stage -eq 'Ready' -and $s.Whole($s.Jobs[0]) -and $n -gt 0) { $n--; $did++; %s }; if (!$w.Step()) { break } }; Show; $did"
    half = spoil % "$file.Position = 68 + [long]($file.Length / 72) * 36; $none = [byte[]]::new($file.Length - $file.Position); $file.Write($none, 0, $none.Length)"
    for name, what, f in (("silent", silence, f), ("cut off", cut, f), ("silent from the middle on", half, long)):
        once = app(area, "$n = 1; $did = 0; [void]$s.Add('%s', -1); %s" % (f, loop % what))
        os.remove(f[:-4] + " - DTS-X upmix.mkv") if once[0].startswith("Done") else None
        shutil.rmtree(os.path.join(area, "work"))
        always = app(area, "$n = 99; $did = 0; [void]$s.Add('%s', -1); %s" % (f, loop % what))
        none = left(area)
        shutil.rmtree(os.path.join(area, "work"))
        ok = once[0].startswith("Done") and once[1] == "1" and always[0].startswith("Failed | The new sound ") and always[1] == "3" and not none
        check(ok, "%s: %s %s %s" % (name, once, always, none))
    check(True, "once: the film is made all the same; always: \"%s\"" % always[0][9:])


@test
def a_failed_last_step_says_nothing_in_the_end():
    """What it had to say about the new film goes with it. The next try says it again."""
    area = fresh("said")
    f = sample_film(area, "Film (2002).mp4", 12)
    failed = cli(area, "--out", f, f)[0][0]  # new films are to go into a file, which cannot be
    app(area, "$w.Retry($s.Jobs[0])")
    done = cli(area)[0][0]
    ok = (failed["Stage"], failed["Remarks"], done["Stage"]) == (6, [], 4) and [r[:27] for r in done["Remarks"]] == ["The new film is an MKV file"]
    check(ok, "\"%s\" stands there once" % done["Remarks"][0] if ok else str([(j["Stage"], j["Note"], j["Remarks"]) for j in (failed, done)]))


# ---- drives that are nearly full, and lists that move ----------------------------------

@test
def room_is_counted_for_every_step():
    area = fresh("room")
    hours, each = 7200, FS * 36 + 1100e3
    f = film(area)
    long = noise(os.path.join(area, "films", "Long.mkv"), 5, "-write_crc32", "0")
    pretend_length(long, hours)
    size, need = os.path.getsize(f), 8 * 1100e3 + 3 * GIB
    said = app(area, """$free = @{ value = [long]1e15 }; [Overhead.Store]::FreeBytes = [Func[string, long]] { param($path) $free.value }; [Overhead.Store]::Drive = [Func[string, string]] { 'X:\\' }
        [void]$s.Add('%s', -1); $free.value = [long]%d; Go; $s.Remove($s.Jobs[0]); $free.value = [long]1e15; [void]$s.Add('%s', -1); [void]$w.Step(); Show
        $free.value = [long]%d; Go; $free.value = [long]%d; [void]$w.Step(); Show; Test-Path $s.TrackOf($s.Jobs[0]); Test-Path $s.Jobs[0].Sound
        $free.value = [long]%d; Go; $free.value = [long]1e15; Go""" % (long, hours * each + 3 * GIB - 1e6, f, need - 1e6, need + 1e6, 3 * GIB + size))
    ok = (said[0] == "Waiting | Waits for free space on drive X:\\ (%d GB needed)." % -(-(hours * each + 3 * GIB) // 1e9) and said[1] == "Ready |" and said[2] == "Ready | Waits for free space on drive X:\\ (%d GB needed)." % -(-need // 1e9)
          and said[3] == "Ready |" and said[4:6] == ["True", "False"] and said[6].startswith("Ready | Waits for free space on drive X:\\ (") and said[7].startswith("Done"))
    check(ok, "for two hours: %.1f GB; it waits before each step, and its master goes as soon as the track is checked" % ((hours * each + 3 * GIB) / 1e9) if ok else str(said))


@test
def a_film_that_cannot_be_finished_holds_up_nobody():
    """One film has its track, and then its own drive gets full. It takes no more room on the drive with the work folder, so the rest goes on.
    While the last one is prepared, it counts as two hours long: with its track still to be made, there would not be enough room. A film whose own drive is full from the start is not even begun."""
    area = fresh("holds up")
    a, c, d = [film(area, n + ".mkv", full(5, i)) for i, n in enumerate(("full\\a", "c", "full\\d"))]
    said = app(area, """$room = [long]1e15; [Overhead.Store]::FreeBytes = [Func[string, long]] { param($path) if ($path -like '*\\films\\full*') { $room } elseif ($path -like '*\\work*') { [long]5e9 } else { [long]1e15 } }
        [Overhead.Store]::Drive = [Func[string, string]] { param($path) if ($path -like '*\\films\\full*') { 'Y:\\' } else { 'X:\\' } }; [void]$s.Add('%s', -1); [void]$w.Step(); [void]$w.Step(); $room = 1; Go; $j = $s.Jobs[0]; $own = $j.Seconds
        $j.Seconds = 7200; [void]$s.Add('%s', -1); [void]$s.Add('%s', -1); Go; Test-Path $s.TrackOf($j); Test-Path $s.FolderOf($s.Jobs[1]); $j.Seconds = $own; $room = [long]1e15; Go""" % (a, d, c))
    full_ = "Waits for free space on drive Y:\\ (4 GB needed)."
    ok = [x.split(" |")[0] for x in said] == ["Ready"] + ["Ready", "Waiting", "Done", "True", "False"] + ["Done"] * 3 and [said[i].split("| ")[1] for i in (0, 1, 2)] == [full_] * 3
    check(ok, "\"%s\" The next film goes on all the same" % full_ if ok else str(said))


@test
def a_film_without_room_for_its_new_file_is_not_begun():
    """Everything is on one drive. There is room for the sound of these films, but not for the films. Finished tracks would only fill the drive."""
    area = fresh("one drive")
    x = full(5)
    films = [film(area, n + ".mkv", x, 5, 0.0, True, "-map", "1:a", "-c:a:1", "pcm_s32le", "-ar:a:1", "384000") for n in "abc"]
    alone, room = 5 * (FS * 36 + 1100e3), os.path.getsize(films[0]) + 2 * 5 * 660e3
    said = app(area, """$have = [long]%d; $here = '%s'; [Overhead.Store]::Drive = [Func[string, string]] { 'X:\\' }
        [Overhead.Store]::FreeBytes = [Func[string, long]] { $have - [long](Get-ChildItem "$here\\work", "$here\\films\\*upmix*" -Recurse -File | Measure-Object Length -Sum).Sum }
        %s; Go; (Get-ChildItem "$here\\work\\Jobs" -Directory).Count; $have += 2e6; [void]$w.Step(); $s.Jobs.Stage -join ' '; $have += 2e7; Go; (Get-ChildItem "$here\\work\\Jobs" -Directory).Count""" % (3 * GIB + room - 1e6, area, "; ".join("[void]$s.Add('%s', -1)" % f for f in films)))
    waits = "Waiting | Waits for free space on drive X:\\ (%d GB needed)." % -(-(3 * GIB + room) // 1e9)
    ok = alone < room - 20e6 and said[:5] == [waits] * 3 + ["0", "Ready Waiting Waiting"] and said[5].startswith("Done") and said[6:] == [waits] * 2 + ["0"]  # this noise takes more room than the sound of films, so there is more before the end
    check(ok, "with 1 MB less than one film needs, none is begun, though the sound of three would fit; with 1 MB more, one is" if ok else str((alone, room, said)))


@test
def a_film_waits_for_the_drive_of_its_new_file():
    """New films go to a drive that is not connected. No film is begun then, or finished tracks would fill the drive with the work folder. A film that has its track already keeps it."""
    area = fresh("unplugged")
    there = ctypes.windll.kernel32.GetLogicalDrives()
    gone = next(l for l in "QRSTUVWXY" if not there >> (ord(l) - 65) & 1) + ":\\"
    a, b = film(area, "a.mkv", full(5)), film(area, "b.mkv", full(5, 2))
    said = app(area, """function Awake { foreach ($j in $s.Jobs) { $j.Later = [DateTime]::MinValue } }
        $set.OutputFolder = '%sNew films'; [void]$s.Add('%s', -1); [void]$s.Add('%s', -1); Go; "$(@($s.Jobs | Where-Object { $_.Later -gt [DateTime]::UtcNow }).Count) wait, $(@(Get-ChildItem '%s' -Directory).Count) begun"
        try { $w.GetType().GetField('converter', 'NonPublic, Instance').GetValue($w).Prepare($s.Jobs[1], [Threading.CancellationToken]::None) } catch { $_.Exception.InnerException.Place }
        Awake; $before = $set.OutputFolder; $set.OutputFolder = ''; [void]$w.Step(); [void]$w.Step(); $set.OutputFolder = $before; Go; Test-Path $s.TrackOf($s.Jobs[0])
        Awake; $set.OutputFolder = ''; Go""" % (gone, a, b, os.path.join(area, "work", "Jobs")))
    away = "Waits until %s can be reached again." % gone
    ok = (said[:7] == ["Waiting | " + away, "Waiting |", "2 wait, 0 begun", gone, "Ready | " + away, "Waiting |", "True"]  # the place comes with the message, for the drive may be back when the worker asks again
          and len(said) == 9 and all(x.startswith("Done") for x in said[7:]) and not left(area))
    check(ok, "\"%s\"" % said[0][10:] if ok else str((said, left(area))))


@test
def a_film_says_what_it_lacks_now():
    """Two drives are full. Whoever makes room on one has to hear of the other, of a drive that has filled up since, and of one that is back but full. A smaller file in the place of a film is noticed, too."""
    area = fresh("two drives")
    a, small = film(area, "a.mkv", full(5), 5, 0.0, True, "-map", "1:a", "-c:a:1", "pcm_s32le", "-ar:a:1", "384000"), film(area, "small/a.mkv", full(5))
    there = ctypes.windll.kernel32.GetLogicalDrives()
    gone = next(l for l in "QRSTUVWXY" if not there >> (ord(l) - 65) & 1) + ":\\"
    room = 3 * GIB + 5 * 660e3 + (os.path.getsize(a) + os.path.getsize(small)) / 2
    said = app(area, """$free = @{ Y = [long]1e9; X = [long]1e9 }; $all = [long]1e15
        [Overhead.Store]::Drive = [Func[string, string]] { param($path) if ($path -like '*\\films*') { 'Y:\\' } else { 'X:\\' } }
        [Overhead.Store]::FreeBytes = [Func[string, long]] { param($path) if ($path -like '*\\films*') { $free.Y } else { $free.X } }
        [void]$s.Add('%s', -1); Go; $free.Y = $all; Go; $free.Y = [long]1e9; $free.X = $all; Go
        $set.OutputFolder = '%sNew films'; Go; $s.Jobs[0].Room; $set.OutputFolder = ''; $s.Jobs[0].Later = [DateTime]::MinValue; Go
        $free.Y = [long]%d; Go; Copy-Item '%s' '%s'; [void]$w.Step(); Show; Go
        # Two films have their tracks, and now there is room for both. The first one is taken up. Meanwhile, the second one only waits for its turn.
        $free.Y = $all; foreach ($id in 'aaaaa', 'bbbbb') { $j = [Overhead.Job]@{ Id = $id; Source = '%s'; Stage = 'Ready'; Seconds = 5; Room = 1; Note = 'Waits for free space.' }; [void](New-Item -ItemType Directory $s.FolderOf($j))
            [IO.File]::WriteAllText($s.TrackOf($j), 'x'); [Overhead.Store].GetField('all', 'NonPublic, Instance').GetValue($s).Add($j) }; [void]$w.Step(); "$($s.Jobs.Stage) [$($j.Note)]" """ % (a, gone, room, small, a, small))
    y, x, wait = "Y:\\ (4 GB needed)", "X:\\ (4 GB needed)", "Waiting | Waits for free space on "
    ok = said[:8] == [wait + "two drives: " + y + " and " + x + ".", wait + "drive " + x + ".", wait + "drive " + y + ".", "Waiting | Waits until %s can be reached again." % gone, "0", wait + "drive " + y + ".",
                      wait + "drive " + y + ".", "Ready |"] and said[8].startswith("Done") and said[9:] == ["Done Failed Ready []"]  # 0: what the last try found counts, not the one before
    check(ok, "\"%s\"" % said[0][10:] if ok else str(said))


@test
def one_drive_or_two_makes_a_difference():
    """A film of 20 GB, and two hours. If its new file goes to the drive with the work folder, the new track is there twice for a while. Of two needs on one drive, the larger one is told."""
    area = fresh("twice")
    said = app(area, """$j = [Overhead.Job]@{ Stage = 'Waiting'; Room = 1; Seconds = 7200; SourceBytes = [long]20e9; Source = 'C:\\films\\away\\a.mkv' }; $c = $w.GetType().GetField('converter', 'NonPublic, Instance').GetValue($w)
        $free = @{ value = [long]1e9 }; [Overhead.Store]::FreeBytes = [Func[string, long]] { $free.value }
        function Look { "[$($c.Lacks([Overhead.Job[]]@($j), $false)[$j])]" }
        [Overhead.Store]::Drive = [Func[string, string]] { 'X:\\' }; Look; $j.SourceBytes = 1e9; Look; $j.SourceBytes = 20e9
        [Overhead.Store]::Drive = [Func[string, string]] { param($path) if ($path -like '*\\films*') { 'Y:\\' } else { 'X:\\' } }; Look; $free.value = [long]27.9e9; Look; $free.value = [long]28e9; Look
        # Another file has taken the place of that film. Its size only matters if it is the reason to wait. Otherwise nobody asks for it, for its drive may take its time.
        # The list keeps the old size: once the sound is read, another one means that somebody has changed the film, and the last step has to see that.
        $j.Source = '%s'; [Overhead.Store]::FreeBytes = [Func[string, long]] { param($path) if ($path -like '*\\films*') { $free.Y } else { $free.X } }
        $answers = $c.GetType().GetField('answers', 'NonPublic, Instance').GetValue($c)
        foreach ($free in @{ X = [long]1e9; Y = [long]1e15 }, @{ X = [long]1e15; Y = [long]27e9 }) { Look; "$($answers.ContainsKey($j.Source)) $($j.SourceBytes)" }""" % film(area))
    one = "[Waits for free space on drive %s:\\ (%d GB needed).]"
    ok = said == [one % ("X", 33), one % ("X", 24), "[Waits for free space on two drives: Y:\\ (28 GB needed) and X:\\ (24 GB needed).]", one % ("Y", 28), "[]", one % ("X", 24), "False 20000000000", "[]", "True 20000000000"]
    check(ok, "on one drive 33 GB, on two 28 and 24 GB" if ok else str(said))


@test
def nobody_asks_about_a_film_that_waits_no_more():
    """Its drive may be asleep, and there is no reason to wake it."""
    said = app(fresh("no more"), """$asked = [Collections.ArrayList]@(); [Overhead.Store]::FreeBytes = [Func[string, long]] { param($path) [void]$asked.Add((Split-Path $path -Leaf)); [long]1e9 }
        $a, $b = 'one', 'two' | ForEach-Object { [Overhead.Job]@{ Stage = 'Waiting'; Room = 1; Seconds = 5; Source = "C:\\films\\$_\\a.mkv" } }; $c = $w.GetType().GetField('converter', 'NonPublic, Instance').GetValue($w)
        foreach ($look in @($a, $b), @(, $a)) { $asked.Clear(); [void]$c.Lacks([Overhead.Job[]]$look, $false); "$asked" }""")
    check(said == ["work one two", "work one"], "each look asks only for the folders of the films that wait then" if said == ["work one two", "work one"] else str(said))


@test
def a_drive_that_is_away_is_asked_once():
    """Of all films from there one is tried, and then none for a minute. The others go on. It is the same if new films go to a folder that is there."""
    got = []
    for new in "", "new":
        area = fresh("asked once" + new)
        films = [film(area, n, full(5)) for n in ("away\\a.mkv", "away\\b.mkv", "c.mkv")]
        said = app(area, "$set.OutputFolder = '%s'; %s; Rename-Item '%s' gone; [void]$w.Step(); foreach ($j in $s.Jobs) { $j.Later -gt [DateTime]::UtcNow.AddSeconds(30) }; Go"
                   % (new and os.path.join(area, new), "; ".join("[void]$s.Add('%s', -1)" % f for f in films), os.path.dirname(films[0])))
        got.append([x.replace(area, "") for x in said])
    ok = all(said[:5] == ["True", "True", "False", "Waiting | Waits until \\films\\away can be reached again.", "Waiting |"] and len(said) == 6 and said[5].startswith("Done") for said in got)
    check(ok, "and not the films that are elsewhere" if ok else str(got))


@test
def an_answer_that_comes_too_late_starts_nothing():
    """The app is closed, or gets another work folder, while a drive is still being asked. Nobody waits for the answer. But whoever takes up a film after that would do so from a list that is somewhere else by now."""
    area = fresh("late")
    said = app(area, """Add-Type 'public static class Slow { public static int Calls; public static long Ask(string folder) { if (++Calls == 1) System.Threading.Thread.Sleep(1500); return (long)1e15; }
            public static System.Threading.Thread Hold(object door, int time) { var t = new System.Threading.Thread(delegate() { lock (door) System.Threading.Thread.Sleep(time); }); t.Start(); System.Threading.Thread.Sleep(200); return t; } }'
        [Overhead.Store]::FreeBytes = [Delegate]::CreateDelegate([Func[string, long]], [Slow].GetMethod('Ask')); [void]$s.Add('%s', -1); $j = $s.Jobs[0]; $master = $s.FolderOf($j) + '\\film.atmos'
        foreach ($stage in 'Waiting', 'Ready') {
            $w = [Overhead.Worker]::new($s, $set); $j.Stage = $stage; $j.Room = 1; $j.Note = 'Waits for free space.'; $j.Seconds = 5; [Slow]::Calls = 0
            if ($stage -eq 'Ready') { $j.Master = $master; [void](New-Item -ItemType Directory -Force $s.FolderOf($j)); '', '.metadata', '.audio' | ForEach-Object { [IO.File]::WriteAllText($master + $_, 'x') } }
            $w.Start(); while ([Slow]::Calls -lt 1) { [Threading.Thread]::Sleep(10) }; $t = [Diagnostics.Stopwatch]::StartNew(); "$($w.Quit()) $($t.Elapsed.TotalSeconds -lt 1)"; [Threading.Thread]::Sleep(3000); "$($j.Stage) $($j.Room) $($j.Note)" }
        # The same if the work drive hangs just as a film is picked. Then nobody can say yet whether one is in hand, but the window must not hang for longer than five seconds.
        $door = $w.GetType().GetField('door', 'NonPublic, Instance').GetValue($w); $held = [Slow]::Hold($door, 7000); $t = [Diagnostics.Stopwatch]::StartNew(); "$($w.Quit()) $($t.Elapsed.TotalSeconds -gt 4) $($t.Elapsed.TotalSeconds -lt 6)"; $held.Join(); $w.Quit()""" % film(area, seconds=5))
    ok = said == ["True True", "Waiting 1 Waits for free space.", "True True", "Ready 1 Waits for free space.", "False True True", "True"]
    check(ok, "and nobody has waited for it" if ok else str(said))


@test
def whoever_was_told_to_quit_takes_up_nothing():
    """The work drive hangs just as a film is picked, so nobody can say yet whether it is in hand. After five seconds nobody waits any more, and another worker comes. It begins with nothing as long as that is open. And when the drive is back, the first one leaves that film alone."""
    said = app(fresh("told to quit"), """Add-Type 'using System.Threading; public static class Slow { public static object List; static int calls; public static ManualResetEvent Hangs = new ManualResetEvent(false);
            static void Hang() { lock (List) { Hangs.Set(); Thread.Sleep(8000); } }
            public static long Ask(string folder) { if (++calls == 1) { new Thread(Hang).Start(); Hangs.WaitOne(); } return (long)1e15; } }'
        [Slow]::List = [Overhead.Store].GetField('all', 'NonPublic, Instance').GetValue($s); [Overhead.Store]::FreeBytes = [Delegate]::CreateDelegate([Func[string, long]], [Slow].GetMethod('Ask'))
        $j = [Overhead.Job]@{ Id = 'aaaaa'; Source = 'C:\\films\\a.mkv'; Stage = 'Ready'; Seconds = 5; Room = 1 }; $j.Master = "$($s.FolderOf($j))\\sound.atmos"; [Slow]::List.Add($j)
        [void](New-Item -ItemType Directory $s.FolderOf($j)); '', '.metadata', '.audio' | ForEach-Object { [IO.File]::WriteAllText($j.Master + $_, 'x') }
        $w.Start(); [void][Slow]::Hangs.WaitOne(); [Threading.Thread]::Sleep(500); $w.Quit(); $t = [Diagnostics.Stopwatch]::StartNew(); $next = [Overhead.Worker]::new($s, $set, $w); "$($next.Step()) $($t.Elapsed.TotalSeconds -lt 1)"
        [Threading.Thread]::Sleep(4000); "$($j.Stage) $(@(Get-ChildItem "$($s.Folder)\\Jobs\\*.json").Count)"; $w.Quit()""")
    ok = said == ["False", "False True", "Ready 0", "True"]  # 0: whoever takes up a film writes that down
    check(ok, "and the next one waits for that" if ok else str(said))


LISTS = """function Film($id, $name, $stage, $more = @{}) { $j = [Overhead.Job]$more; $j.Id = $id; $j.Source = "C:\\films\\$name.mkv"; $j.Stage = $stage; $j.Added = [DateTime]::new(2026, 1, 1).AddMinutes([int]$name[0] * 30 + [int]$name[-1]); $j }
        function List($folder, $films, $files = { }) { $l = [Overhead.Store]::new($folder); $films | ForEach-Object { $l.Save($_) }; $l.Close(); & $files; [Overhead.Store]::new($folder) }
        """


@test
def a_list_is_never_torn_in_two():
    """The new work folder fails while the list or the history is written there, or the settings cannot be saved. Then everything is as it was. The old list goes only after all three.
    The new folder has been in use before. Of a film that both lists know, the one that is done counts.
    And what still waits there, but was done in the meantime, is left alone, also if the first try has failed."""
    area = fresh("torn")
    said = app(area, """$with = [CodeDom.Compiler.CompilerParameters]::new(@([Overhead.Worker].Assembly.Location)); $with.GenerateInMemory = $true
        Add-Type -CompilerParameters $with 'using Overhead; public static class Window {
            public static Store S; public static Worker W; public static string Seen;
            static int Count(string folder) { return System.IO.Directory.GetFiles(folder + "\\\\Jobs", "*.json").Length; }
            public static string Move(Settings set, string folder, string fault) {
                string old = S.Folder, said = "moved"; Seen = "";
                try { Worker.Move(ref S, ref W, set, folder, () => { Seen = Count(old) + " and " + Count(folder) + ", then "; if (fault != "") throw new System.IO.IOException(fault); }); }
                catch (System.Exception e) { said = e.GetType().Name + ": " + e.Message; }
                return said + " " + Seen + Count(old) + " and " + Count(folder) + ", " + set.WorkFolder.Substring(set.WorkFolder.LastIndexOf((char)92) + 1); } }'
        """ + LISTS + """function Known($films) { "$($films | ForEach-Object { "$($_.Source[9])=$($_.Stage)" })" }
        $new = '%s'; $s.Close(); $s = List $s.Folder @((Film aaaaa a Waiting), (Film bbbbb b Failed), (Film ccccc c Done), (Film ddddd d Waiting), (Film eeeee e Done))
        $theirs = List $new @((Film aaaaa x Waiting), (Film ccccd c Waiting @{ Below = 'Show' }), (Film dddde d Done @{ Output = "$new\\d.mkv" }), (Film eeeef e Failed), (Film fffff f Waiting))
        foreach ($pair in ($theirs, 'g', 'N:\\g.mkv'), ($theirs, 'h', 'N:\\h.mkv'), ($s, 'f', "$new\\f.mkv"), ($s, 'h', 'O:\\h.mkv')) { $pair[0].Remember((Film zzzzz $pair[1] Done @{ Output = $pair[2] })) }; $theirs.Close()
        'd.mkv', 'f.mkv' | ForEach-Object { [IO.File]::WriteAllText("$new\\$_", 'x') }
        $set.WorkFolder = $s.Folder; $w = [Overhead.Worker]::new($s, $set); $w.Paused = $true; $w.Start(); [Window]::S = $s; [Window]::W = $w; $j = $s.Jobs[0]; $j.Room = 1; $j.Note = 'Waits for free space.'
        foreach ($name in 'bbbbb.json', 'converted.txt') { $wall = New-Item -ItemType Directory "$new\\Jobs\\$name.new"; [Window]::Move($set, $new, '').Replace($new, 'NEW'); "$($j.Id) $($j.Room) $($j.Note)$($s.Jobs[2].Below)"; $wall.Delete() }
        [Window]::Move($set, $new, 'There is not enough space on the disk.').Replace($new, 'NEW'); "$($j.Id) $($j.Room) $($j.Note)"; $s = [Window]::S; Known $s.Jobs
        [Window]::Move($set, $new, ''); "$($j.Id -ne 'aaaaa') $($j.Room) [$($j.Note)]"; Known ([Window]::S.Jobs | Sort-Object Source); [void][Window]::W.Quit(); [Window]::S.Close()
        $s = [Overhead.Store]::new($new); Known $s.Jobs; ((Get-Content "$new\\Jobs\\converted.txt" | Where-Object { $_ } | Sort-Object) -replace '\\t', '=' -join ' ').Replace($new, 'NEW')""" % os.path.join(area, "new"))
    refused, as_before = "UserError: The list of films cannot be moved to NEW (%s). So the work folder stays where it was. ", "aaaaa 1 Waits for free space."
    ok = said == [refused % "Access to the path 'NEW\\Jobs\\bbbbb.json.new' is denied" + "5 and 5, work", as_before,
                  refused % "Access to the path 'NEW\\Jobs\\converted.txt.new' is denied" + "5 and 3, work", as_before, refused % "There is not enough space on the disk" + "5 and 7, then 5 and 3, work", as_before, "a=Waiting b=Failed c=Done d=Waiting e=Done",
                  "moved 5 and 7, then 0 and 7, new", "True 0 []"] + ["a=Waiting b=Failed c=Done d=Done e=Done f=Skipped x=Waiting"] * 2 + ["C:\\films\\f.mkv=NEW\\f.mkv C:\\films\\g.mkv=N:\\g.mkv C:\\films\\h.mkv=N:\\h.mkv"]
    check(ok, "\"%s\"" % (refused % "There is not enough space on the disk")[11:-1] if ok else str(said))


@test
def of_two_entries_for_one_film_the_right_one_counts():
    """The new work folder may hold a list already. It can be an older copy of the one that comes, because its drive was away, or vanished in the middle of a move. Or somebody worked there while the other drive was away."""
    nowhere = next(l for l in "QRSTUVWXY" if not ctypes.windll.kernel32.GetLogicalDrives() >> (ord(l) - 65) & 1) + ":\\"
    # The entry in the new folder; the one that comes; the new films that the two lists know; which entry stays, and what is to become of it. A number is the chosen track, @ the track that was used.
    # whole: with its master. lost: that is gone. sent, came: made by version 1.2, with a master for Dolby's encoder, and with a file that this has made. copy: the user has kept one of those.
    cases = [
        ("Waiting", "", "", "there", "here Skipped -1"),          # done since then, and taken off the list
        ("Waiting", "", "", "away", "here Waiting -1"),           # nobody can tell whether that new film still exists
        ("Waiting", "", "gone", "there", "here Waiting -1"),      # its own list knew a new film, so it is wanted once more
        ("Waiting", "", "there", "other", "here Waiting -1"),
        ("Waiting", "Skipped", "", "there", "here Skipped -1"),
        ("Waiting", "Waiting", "", "there", "here Waiting -1"),   # not taken off the other list, so it is wanted there once more
        ("Waiting", "Failed 2", "", "there", "here Waiting -1"),
        ("Ready whole @1", "Waiting 1", "", "there", "here Ready -1"),
        ("Failed", "Waiting", "there", "", "comes Waiting -1"),
        ("Skipped", "Waiting", "there", "", "here Skipped -1"),
        ("Waiting 2", "", "", "there", "here Waiting 2"),
        ("Ready whole", "", "", "there", "here Skipped -1"),
        ("Ready sent", "", "", "there", "here Skipped -1"),
        ("Ready came", "", "", "there", "here Skipped -1"),
        ("Waiting", "", "away", "there", "here Waiting -1"),
        ("", "Waiting", "", "away", "comes Waiting -1"),          # wanted once more, but the drive of the old one is away
        ("", "Waiting", "there", "", "comes Skipped -1"),         # done here before, but nobody could know that there
        ("", "Waiting", "there", "gone", "comes Waiting -1"),
        ("Waiting", "Waiting", "", "", "here Waiting -1"),
        ("Waiting", "Failed", "", "", "here Waiting -1"),
        ("Waiting", "Done", "", "", "comes Done -1"),
        ("Waiting", "Waiting 2", "", "there", "comes Waiting 2"),
        ("Waiting 2", "Waiting", "", "", "here Waiting 2"),       # the only choice of a track that there is
        ("Waiting 2", "Waiting 2", "", "", "here Waiting 2"),
        ("Waiting 2", "Waiting 1", "", "", "comes Waiting 1"),
        ("Waiting 2", "Skipped", "", "there", "here Waiting 2"),
        ("Waiting 2", "Done", "", "", "comes Done -1"),
        ("Ready whole @1", "Waiting", "", "", "here Ready -1"),
        ("Ready whole @1", "Waiting 1", "", "", "here Ready -1"),
        ("Ready whole @1", "Waiting 2", "", "", "comes Waiting 2"),
        ("Ready whole @1", "Done", "", "", "comes Done -1"),
        ("Ready whole @1", "Skipped 2", "", "", "here Ready -1"),  # that choice has come to nothing
        ("Ready whole @1", "Failed 2", "", "", "here Ready -1"),
        ("Ready lost @1", "Waiting", "", "", "here Waiting -1"),
        ("Ready lost @1", "Waiting 1", "", "", "here Waiting -1"),
        ("Ready lost @1", "Waiting 2", "", "", "comes Waiting 2"),
        ("Ready sent @1", "Waiting", "", "", "here Waiting -1"),   # it is made anew, with DTS:X
        ("Ready came @1", "Waiting 1", "", "", "here Waiting -1"),
        ("Ready came @1", "Waiting 2", "", "", "comes Waiting 2"),
        ("Ready came @1", "Done", "", "", "comes Done -1"),
        ("Done there @1", "Waiting", "", "", "here Done -1"),
        ("Done there @1", "Waiting 1", "", "", "here Done -1"),
        ("Done there @1", "Waiting 2", "", "", "comes Waiting 2"),
        ("Done 3 there @3", "Waiting", "", "", "here Done 3"),
        ("Done there @1", "Done", "", "", "here Done -1"),
        ("Done gone @1", "Waiting", "", "", "comes Waiting -1"),
        ("Done gone copy @1", "Waiting", "", "", "comes Waiting -1"),
        ("Done gone @1", "Failed", "", "", "here Done -1"),
        ("Done", "Waiting", "", "", "comes Waiting -1"),           # a damaged entry that names no new film
        ("Skipped", "Waiting", "damaged", "", "comes Waiting -1"),
        ("Done gone @1", "Done", "", "", "here Done -1"),
        ("Skipped", "Waiting", "", "", "comes Waiting -1"),
        ("Skipped 2", "Waiting", "", "", "comes Waiting -1"),
        ("Skipped", "Waiting", "away", "", "here Skipped -1"),
        ("Skipped", "Waiting", "away", "gone", "here Skipped -1"),
        ("Skipped", "Waiting", "gone", "away", "comes Waiting -1"),
        ("Skipped", "Waiting 1", "away", "", "comes Waiting 1"),
        ("Failed", "Waiting", "", "", "comes Waiting -1"),
        ("Failed 2", "Waiting", "", "", "here Failed 2"),
        ("Failed 2", "Waiting 1", "", "", "comes Waiting 1"),
        ("Failed 2", "Waiting 2", "", "", "comes Waiting 2"),
        ("Failed show", "Waiting", "", "", "comes Waiting -1 show"),       # a single episode goes back to its show
        ("Failed show", "Waiting else", "", "", "comes Waiting -1 else"),
        ("Failed whole @1", "Waiting", "", "", "comes Waiting -1"),
        ("Failed came @1", "Waiting", "", "", "comes Waiting -1"),
        ("Failed sent @1", "Failed", "", "", "here Failed -1"),
    ]
    names = [chr(97 + i // 26) + chr(97 + i % 26) for i in range(len(cases))]
    for sort in "an older copy", "a list of its own":
        area = fresh(sort); new = os.path.join(area, "new"); os.makedirs(os.path.join(new, "other"))
        place = lambda name, where: {"there": new + "\\%s.mkv", "other": new + "\\other\\%s.mkv", "gone": new + "\\gone %s.mkv", "away": nowhere + "%s.mkv", "damaged": "C:\\films\\%s|"}[where] % name
        mine, theirs = "%sxxx", "%sxxx" if sort == "an older copy" else "%syyy"
        def entry(name, what, tag):
            stage, *more = what.split(); values = ["WantedTrack = " + m for m in more if m.isdigit()] + ["Track = " + m[1:] for m in more if m[0] == "@"] + ["Output = '%s'" % place(name, m) for m in more if m in ("there", "gone")] + ["Below = '%s'" % m for m in more if m in ("show", "else")]
            if {"whole", "lost"} & {*more}: values += ["Master = 'sound.atmos'"]
            if {"sent", "came"} & {*more}: values += ["Master = '%s\\1 Ready for Dolby\\%s ~%s.atmos'" % (new, name, tag)]
            return "(Film %s %s %s @{ %s })" % (tag, name, stage, "; ".join(values))
        files, stay = [], []
        for n, (here, comes, a, b, want) in zip(names, cases):
            files += [place(n, w) for w in {*here.split(), a, b} & {"there", "other"}]
            for word, where in ("whole", "Jobs\\~%sxxx\\sound.atmos" % n), ("sent", "1 Ready for Dolby\\%s ~%sxxx.atmos" % (n, n)), ("came", "1 Ready for Dolby\\%s ~%sxxx.atmos" % (n, n)):
                parts = [where + end for end in ("", ".audio", ".metadata")] if word in here.split() else []; files += [os.path.join(new, f) for f in parts]
                if word == "whole" and want.startswith("here") and "Skipped" not in want: stay += parts
            for word, where in ("came", ""), ("copy", "kept\\"):  # what Dolby's encoder has made stays, whatever becomes of the entry
                if word in here.split(): stay += ["2 From Dolby\\%s%s ~%sxxx.ec3" % (where, n, n)]; files += [os.path.join(new, stay[-1])]
        know = lambda which, i: "; ".join("$%s.Remember((Film zzzzz %s Done @{ Output = '%s' }))" % (which, n, place(n, c[i])) for n, c in zip(names, cases) if c[i])
        said = app(area, LISTS + """$new = '%s'; $s.Close(); $n = List $new @(%s) { '%s'.Split('|') | ForEach-Object { [void](New-Item -ItemType Directory -Force (Split-Path $_)); [IO.File]::WriteAllText($_, 'x') } }
            $s = List $s.Folder @(%s); %s; %s; $n.TakeOver($s, [Action] { })
            foreach ($time in 1, 2) {
                $n.Jobs | Sort-Object Source | ForEach-Object { "$($_.Name) $($_.Id) $($_.Stage) $($_.WantedTrack) $($_.Below)".Trim() }
                (Get-ChildItem $new -Recurse -File | ForEach-Object { $_.FullName.Substring($new.Length + 1) } | Where-Object { $_ -match '~' } | Sort-Object) -join '|'
                if ($time -eq 1) { $n.Close(); $n = [Overhead.Store]::new($new) } }
            $n.Jobs | Where-Object Note | Sort-Object Source | ForEach-Object { $_.Note.Replace($new, 'NEW') }; "$(@(Get-ChildItem "$($s.Folder)\\Jobs\\*.json").Count)"; $n.Close()""" % (
            new, ", ".join(entry(n, c[0], mine % n) for n, c in zip(names, cases) if c[0]), "|".join(files), ", ".join(entry(n, c[1], theirs % n) for n, c in zip(names, cases) if c[1]), know("n", 2), know("s", 3)))
        rows = ["%s %s %s" % (n, (mine if c[4].startswith("here") else theirs) % n, c[4].split(" ", 1)[1]) for n, c in zip(names, cases)]
        want = (rows + ["|".join(sorted(stay, key=str.lower))]) * 2 + ["Converted before: NEW\\%s.mkv. Other track converts it again." % n for n, c in zip(names, cases) if "Skipped" in c[4] and "there" in c[2:4] and "Skipped" not in c[0]] + ["0"]  # entries on the old list
        if said != want: break
    meant = dict(zip(names, cases))
    check(said == want, "%d cases, with an older copy and with a list of its own" % len(cases) if said == want else sort + ": " + str([(x, y, meant.get(y[:2])) for x, y in zip(said, want) if x != y] or said))


@test
def a_film_in_hand_is_never_in_two_lists():
    """The work folder is changed while a drive still thinks about a film that has just been begun. The first try is refused. When the second one comes, that film is still in hand, and the worker that knows about it is no longer the one that the window asks. Meanwhile the next film is not begun."""
    area = fresh("tried twice")
    old, new = os.path.join(area, "work"), os.path.join(area, "new")
    said = app(area, """$with = [CodeDom.Compiler.CompilerParameters]::new(@([Overhead.Worker].Assembly.Location)); $with.GenerateInMemory = $true
        Add-Type -CompilerParameters $with 'using Overhead; public static class Window {
            public static Store S; public static Worker W; public static int Calls;
            public static long Ask(string folder) { if (++Calls == 1) System.Threading.Thread.Sleep(7000); return (long)1e15; }
            public static string Move(Settings set, string folder) { try { Worker.Move(ref S, ref W, set, folder, () => { }); return "moved"; } catch (System.Exception e) { return e.Message; } } }'
        [Overhead.Store]::FreeBytes = [Delegate]::CreateDelegate([Func[string, long]], [Window].GetMethod('Ask')); [void]$s.Add('%s', -1); [void]$s.Add('%s', -1); $j = $s.Jobs[0]; [Window]::S = $s; [Window]::W = $w; $set.WorkFolder = $s.Folder
        $w.Start(); while ([Window]::Calls -lt 1) { [Threading.Thread]::Sleep(10) }; $w.Paused = $true
        foreach ($try in 1, 2) {
            [Window]::Move($set, '%s'); $now = [Window]::W; "$($j.Stage) $([object]::ReferenceEquals($now.Busy, $j)) $($now.Paused) $($set.WorkFolder -eq [Window]::S.Folder)"; Split-Path -Leaf $set.WorkFolder
            if ($try -eq 1) { $now.Step(); $now.Change($j, [Action] { }) } }
        foreach ($folder in 'work', 'new') { @(Get-ChildItem "$(Split-Path $s.Folder)\\$folder\\Jobs\\*.json").Count }
        $now.Paused = $false; for ($i = 0; $i -lt 600 -and $j.Stage -ne 'Done'; $i++) { [Threading.Thread]::Sleep(100) }; "$($j.Stage)"; $now.Quit(); [Window]::S.Close()""" % (film(area, seconds=5), film(area, "Next.mkv", seconds=3), new))
    ok = (said == ["A drive takes long to answer. Wait a minute, then change the work folder.", "Preparing True True True", "work", "False", "False", "moved", "Waiting False True True", "new", "0", "2", "Done", "True"]
          and not os.listdir(os.path.join(old, "Jobs")))
    check(ok, "refused as long as the film is in hand" if ok else str((said, os.listdir(os.path.join(old, "Jobs")))))


@test
def a_server_that_is_switched_off_holds_up_nobody():
    """Six films are there, each in a folder of its own, and wait for room. The server takes a while for each answer. One question is enough for all of them, and then it gets a rest. But before a film is really begun, its drive is asked again."""
    area = fresh("server")
    films = [film(area, "%d\\a.mkv" % i, seconds=3) for i in range(6)]
    other = film(area, "..\\elsewhere\\b.mkv", seconds=3)
    said = app(area, """Add-Type 'public static class Far { public static int Calls, Wait; public static long First, Free = (long)1e9; public static string Drive(string path) { return path.IndexOf("\\\\films") < 0 ? "X:\\\\" : "Y:\\\\"; }
            public static long Ask(string folder) { if (folder.IndexOf("\\\\films") < 0) return (long)1e15; System.Threading.Thread.Sleep(Wait); return ++Calls == 1 && First > 0 ? First : Free; } }'
        [Overhead.Store]::Drive = [Delegate]::CreateDelegate([Func[string, string]], [Far].GetMethod('Drive')); [Overhead.Store]::FreeBytes = [Delegate]::CreateDelegate([Func[string, long]], [Far].GetMethod('Ask'))
        %s; Go; [Far]::Wait = 1200; $c = $w.GetType().GetField('converter', 'NonPublic, Instance').GetValue($w); $answers, $rests, $clock = 'answers', 'rests', 'Clock' | ForEach-Object { , $c.GetType().GetField($_, 'NonPublic, Instance, Static').GetValue($c) }
        function Sizes { "$($s.Jobs | ForEach-Object { $answers[$_.Source].When })" }; $before = Sizes
        foreach ($look in 1, 2) { [Far]::Calls = 0; $t = [Diagnostics.Stopwatch]::StartNew(); $found = $w.Step(); "$found $([Far]::Calls) $($t.Elapsed.TotalSeconds -lt 3)" }
        (Sizes) -eq $before; $long = $rests['Y:\\'] - $clock.Elapsed.TotalSeconds; $long -gt 6 -and $long -lt 20
        $rests['Y:\\'] = 0; [Far]::Calls = 0; [Far]::First = [long]1e15; $w.Step(); [Far]::Calls; $s.Jobs[1].Note
        [void]$s.Add('%s', -1); $w.Step(); "$($s.Jobs[6].Stage)" """ % ("; ".join("[void]$s.Add('%s', -1)" % f for f in films), os.path.abspath(other)))
    waits = "Waits for free space on drive Y:\\ (4 GB needed)."
    ok = said == ["Waiting | " + waits] * 6 + ["False 1 True", "False 0 True", "True", "True", "True", "2", waits, "True", "Ready"]
    check(ok, "one question for six films, then a rest" if ok else str(said))


@test
def a_stuck_film_does_not_keep_a_slow_drive_to_itself():
    """The first film has its track, and waits for more room than there is. The second one has yet to be begun, and there is enough for that by now. But the drive takes so long that a look has only one question, and films with a track come first."""
    area = fresh("stuck")
    a, b = film(area, "one\\a.mkv", seconds=3), film(area, "two\\b.mkv", seconds=3)
    said = app(area, """Add-Type 'public static class Far { public static long Free = (long)1e9; public static int Wait; public static string Drive(string path) { return path.IndexOf("\\\\films") < 0 ? "X:\\\\" : "Y:\\\\"; }
            public static long Ask(string folder) { if (folder.IndexOf("\\\\films") < 0) return (long)1e15; System.Threading.Thread.Sleep(Wait); return Free; } }'
        [Overhead.Store]::Drive = [Delegate]::CreateDelegate([Func[string, string]], [Far].GetMethod('Drive')); [Overhead.Store]::FreeBytes = [Delegate]::CreateDelegate([Func[string, long]], [Far].GetMethod('Ask'))
        $j = [Overhead.Job]@{ Id = 'aaaaa'; Source = '%s'; Stage = 'Ready'; Seconds = 3; Room = [long]50e9 }; $j.Master = "$($s.FolderOf($j))\\sound.atmos"; [void](New-Item -ItemType Directory $s.FolderOf($j)); [IO.File]::WriteAllText($s.TrackOf($j), 'x')
        [Overhead.Store].GetField('all', 'NonPublic, Instance').GetValue($s).Add($j); [void]$s.Add('%s', -1); [void]$w.Step(); Show; [Far]::Free = [long]11e9; [Far]::Wait = 1200
        $c = $w.GetType().GetField('converter', 'NonPublic, Instance').GetValue($w); $rests = $c.GetType().GetField('rests', 'NonPublic, Instance').GetValue($c); foreach ($look in 1, 2) { $rests['Y:\\'] = 0; "$($w.Step()) $($s.Jobs.Stage)" }""" % (a, b))
    ok = said == ["Ready | Waits for free space on drive Y:\\ (50 GB needed).", "Waiting | Waits for free space on drive Y:\\ (4 GB needed).", "False Ready Waiting", "True Ready Ready"]
    check(ok, "the second one has its turn" if ok else str(said))


@test
def a_slow_drive_is_asked_about_everything_in_turn():
    """Each answer takes so long that a look has only one question. The free space of a folder says nothing about another one with the same letter, for one of them may be a link to a server. And somebody may have put a smaller film in the place of one that waits."""
    area = fresh("in turn")
    a, b = film(area, "one\\a.mkv", seconds=3), film(area, "two\\b.mkv", seconds=3)
    said = app(area, """Add-Type 'using System.Collections.Generic; public static class Far { public static Dictionary<string, long> Free = new Dictionary<string, long>(); public static List<string> Asked = new List<string>();
            public static long Ask(string folder) { string name = folder.Substring(folder.LastIndexOf((char)92) + 1); long free; if (!Free.TryGetValue(name, out free)) return (long)1e15; System.Threading.Thread.Sleep(name == "work" ? 0 : 1200); Asked.Add(name); return free; } }'
        [Overhead.Store]::Drive = [Func[string, string]] { 'X:\\' }; [Overhead.Store]::FreeBytes = [Delegate]::CreateDelegate([Func[string, long]], [Far].GetMethod('Ask'))
        function Look($times, $rested) { $found = foreach ($i in 1..$times) { $c = $w.GetType().GetField('converter', 'NonPublic, Instance').GetValue($w); if ($rested) { $c.GetType().GetField('rests', 'NonPublic, Instance').GetValue($c)['X:\\'] = 0 }; $w.Step() }; "$found" }
        # The work folder is full, and the film's folder is a link to a server with plenty of room.
        [Far]::Free['work'] = [long]1e9; [Far]::Free['one'] = [long]1e15; [void]$s.Add('%s', -1); Look 4; $s.Jobs[0].Note
        # Now there is room for the work, but the folders of both films are full. Then the second one gets room.
        [void][Far]::Free.Remove('work'); [Far]::Free['one'] = [Far]::Free['two'] = [long]1e9; [void]$s.Add('%s', -1); foreach ($j in $s.Jobs) { $j.Room = 0 }; Look 3
        [Far]::Free['two'] = [long]1e15; [Far]::Asked.Clear(); Look 2 $true; "$([Far]::Asked)"; "$($s.Jobs.Stage)"
        # A smaller film has taken the place of the first one, and this worker knows nothing about it yet.
        $s.Remove($s.Jobs[1]); $w = [Overhead.Worker]::new($s, $set); $s.Jobs[0].SourceBytes = [long]20e9; [Far]::Free['one'] = [long]10e9; Look 2 $true; "$($s.Jobs.Stage)" """ % (a, b))
    ok = said == ["True False False False", "Waits for free space on drive X:\\ (4 GB needed).", "True True False", "False True", "one two two", "Waiting Ready", "False True", "Ready"]
    check(ok, "each folder by itself, and the size of a film that was replaced" if ok else str(said))


@test
def a_film_goes_where_it_was_to_go_when_it_was_begun():
    """Somebody presses the button for "next to the original film" while the new film is put together."""
    area = fresh("beside after all")
    said = app(area, """$set.OutputFolder = '%s'; [void]$s.Add('%s', -1); $j = $s.Jobs[0]; $j.Below = 'Show'
        [Overhead.Store]::FreeBytes = [Func[string, long]] { if ($j.Stage -eq 'Finishing') { $set.OutputFolder = '' }; [long]1e15 }; Go; "[$($set.OutputFolder)]"; $j.Output""" % (os.path.join(area, "new"), film(area, seconds=5)))
    ok = len(said) == 3 and said[0].startswith("Done | ") and said[1] == "[]" and os.path.dirname(said[2]) == os.path.join(area, "new", "Show") and os.path.exists(said[2])
    check(ok, "in the folder that was chosen then" if ok else str(said))


@test
def a_film_says_only_what_is_so():
    """What it waited for counts no more after a new start. Why it failed, or was left alone, still does. And a film is not ready any more if what was made for it is gone."""
    said = app(fresh("what is so"), """$at = 0
        foreach ($made in @('Waiting', 'Waits until Y:\\ can be reached again.'), @('Ready', 'Waits for free space on drive Y:\\ (4 GB needed).'), @('Ready', '', 'gone'), @('Failed', 'Stopped.'), @('Skipped', 'Already in Atmos (English).')) {
            $j = [Overhead.Job]@{ Id = 'aaaa' + 'bcdef'[$at]; Source = "C:\\films\\$at.mkv"; Stage = $made[0]; Note = $made[1]; Added = [DateTime]::Now.AddMinutes($at++) }
            if ($made[0] -eq 'Ready' -and !$made[2]) { $j.Master = "$($s.FolderOf($j))\\sound.atmos"; [void](New-Item -ItemType Directory $s.FolderOf($j)); '', '.metadata', '.audio' | ForEach-Object { [IO.File]::WriteAllText($j.Master + $_, 'x') } }
            $s.Save($j) }
        $s.Close(); $s = [Overhead.Store]::new($s.Folder); Show""")
    ok = said == ["Waiting |", "Ready |", "Waiting |", "Failed | Stopped.", "Skipped | Already in Atmos (English)."]
    check(ok, "also after the app was closed and started" if ok else str(said))


@test
def folder_names_that_windows_shortens():
    """Other systems make folders whose names end with a space or with dots. Windows says that there are none, but opens the films in them."""
    area = fresh("shortened")
    films = []
    for folder in "Movie ", "To be continued...":
        os.mkdir(exact(os.path.join(area, "films")) + "\\" + folder)
        films.append(os.path.join(area, "films") + "\\" + folder + "\\a.mkv")
        os.replace(film(area, "a.mkv", full(5)), exact(area) + "\\films\\" + folder + "\\a.mkv")
    said = app(area, "; ".join("[void]$s.Add('%s', -1)" % f for f in films) + "; Go")
    made = {f: sorted(os.listdir(exact(area) + "\\films\\" + f)) for f in os.listdir(os.path.join(area, "films"))}
    ok = len(said) == 2 and all(x.startswith("Done") for x in said) and made == dict.fromkeys(("Movie ", "To be continued..."), ["a - DTS-X upmix.mkv", "a.mkv"])
    check(ok, "the new films are next to the old ones" if ok else str((said, made)))


@test
def a_look_at_full_drives_holds_up_nobody():
    """One film has its master, 19 have their tracks, and 200 wait until those are done, for the drives are short of room. The buttons of the window need the lock of the worker, so it must not ask the drives while it holds that."""
    area = fresh("long list")
    jobs = os.path.join(area, "work", "Jobs")
    for i in range(220):
        id_ = "aa" + "".join("abcdefghjk"[int(d)] for d in "%03d" % i)
        ready = i < 20
        if ready:
            os.makedirs(os.path.join(jobs, "~" + id_))
            for name in ["checked.mka"] if i else ["sound.atmos", "sound.atmos.metadata", "sound.atmos.audio"]: open(os.path.join(jobs, "~" + id_, name), "w").close()
        os.makedirs(jobs, exist_ok=True)
        json.dump({"Id": id_, "Source": os.path.join(area, "films", "%d.mkv" % i), "SourceBytes": 1 << 30, "Stage": 2 if ready else 0, "Seconds": 7200, "Added": "2026-01-01T00:%02d:%02d" % divmod(i, 60),
                   "Master": os.path.join(jobs, "~" + id_, "sound.atmos") if ready else ""}, open(os.path.join(jobs, id_ + ".json"), "w"))
    said = app(area, """$door = [Overhead.Worker].GetField('door', 'NonPublic, Instance').GetValue($w); $seen = @{ all = 0; inside = 0 }
        [Overhead.Store]::FreeBytes = [Func[string, long]] { param($path) $seen.all++; if ([Threading.Monitor]::IsEntered($door)) { $seen.inside++ }; [long]25e9 }
        foreach ($j in $s.Jobs) { $j.Room = 1e12 }; "$($s.Jobs.Count) films"; $t = [Diagnostics.Stopwatch]::StartNew(); $w.Step(); $t.ElapsedMilliseconds; $seen.all; $seen.inside; @($s.Jobs | Where-Object { $_.Note -like 'Waits until some of the films that are ahead of it*' }).Count
        [Threading.Monitor]::Enter($door); [void][Overhead.Store]::FreeBytes.Invoke('C:\\'); $seen.inside; [Threading.Monitor]::Exit($door)""")
    ok = len(said) == 7 and said[:2] == ["220 films", "False"] and int(said[2]) < 2000 and said[3:] == ["4", "0", "200", "1"]  # two looks, and each asks for the work folder and for the folder of the films once
    check(ok, "%s ms for %s" % (said[2], said[0]) if ok else str(said))


@test
def a_refused_track_makes_room_for_the_next_one():
    """The drive has just enough room for one film. The encoder makes a wrong track, and then the right one."""
    area = fresh("refused")
    f = film(area, x=full(8, 3))
    exe = bad(area, "other", encoded(area, full(8, 4)))
    said = app(area, """$have = [long]%d; $here = '%s'; [Overhead.Store]::Drive = [Func[string, string]] { param($path) if ($path -like '*\\films*') { 'Y:\\' } else { 'X:\\' } }
        [Overhead.Store]::FreeBytes = [Func[string, long]] { param($path) if ($path -like '*\\films*') { [long]1e15 } else { $have - [long](Get-ChildItem "$here\\work" -Recurse -File | Measure-Object Length -Sum).Sum } }
        [void]$s.Add('%s', -1); [void]$w.Step(); [void]$w.Step(); Show; [int]((Get-Item "$($s.FolderOf($s.Jobs[0]))\\out\\*").Length / 1e6); Real; Go""" % (3 * GIB + 8 * (FS * 36 + 1100e3) + 1e6, area, f), exe)
    ok = len(said) == 3 and said[0].startswith("Ready | The DTS:X track differs from its master") and int(said[1]) >= 2 and said[2].startswith("Done") and left(area) == []
    check(ok, "the wrong one had %s MB, and 1 MB was to spare" % said[1] if ok else str((said, left(area))))


@test
def films_move_to_another_work_folder_and_off_the_list():
    area = fresh("moves")
    x = full(5)
    films = [film(area, n + ".mkv", x) for n in "abc"]
    said = app(area, """%s; [void]$w.Step(); [void]$w.Step(); [void]$w.Step(); Show
        $new = [Overhead.Store]::new('%s'); $new.TakeOver($s, [Action] { }); foreach ($j in $new.Jobs) { "$($j.Stage)" }; $new.Close()""" % ("; ".join("[void]$s.Add('%s', -1)" % f for f in films), os.path.join(area, "new")))
    none = left(area)
    os.rename(os.path.join(area, "work"), os.path.join(area, "gone"))
    os.rename(os.path.join(area, "new"), os.path.join(area, "work"))
    # Of the two that are left, one is taken off the list with its master and one with its finished track. The third one starts anew when its track is there, because another sound track was chosen.
    os.remove(os.path.join(area, "films", "a - DTS-X upmix.mkv"))
    has = "(Get-ChildItem $s.FolderOf($%s) -File | Where-Object { $_.Name -notmatch '\\.(audio|metadata)$' }).Name"
    off = app(area, "$a, $b, $c = $s.Jobs; $s.Remove($a); [void]$w.Step(); %s; $s.Remove($b); [void]$w.Step(); [void]$w.Step(); %s; $s.Remove($c); [void]$s.Add('%s', -1); $d = $s.Jobs[0]; [void]$w.Step(); [void]$w.Step(); %s; $s.Restart($d, 0); $d.Stage; $s.Jobs.Count"
              % (has % "b", has % "c", films[0], has % "d"))
    rest = left(area)
    ok = said[0].startswith("Done") and said[1:3] == ["Waiting |", "Waiting |"] and said[3:] == ["Done", "Waiting", "Waiting"] and none == [] and off == ["sound.atmos", "checked.mka", "checked.mka", "Waiting", "1"] and rest == []
    check(ok, "nothing stays behind in either folder, neither a master nor a finished track" if ok else str((said, none, off, rest)))


@test
def a_master_in_use_does_not_keep_the_next_one_away():
    """The track was refused, so the film begins anew, but another program still reads its old master. The new one gets another name, and the old one goes with the next start."""
    area = fresh("second")
    said = app(area, """[void]$s.Add('%s', -1); [void]$w.Step(); $j = $s.Jobs[0]; $held = [IO.File]::Open($j.Sound, 'Open', 'Read', 'Read'); $s.Again($j); [void]$w.Step()
        Split-Path -Leaf $j.Master; Go; $held.Close()""" % film(area, seconds=5))
    app(area, "$s.Jobs.Count")
    ok = said[0] == "sound 2.atmos" and len(said) == 2 and said[1].startswith("Done") and left(area) == []
    check(ok, "%s, and nothing stays" % said[0] if ok else str((said, left(area))))


@test
def a_work_folder_is_recognized():
    """Or choosing the same folder once more in Settings would make a second one inside it."""
    area = fresh("known")
    for folder, file in (("new", None), ("version 1.2", "plan.xlsx"), ("theirs", "plan.xlsx"), ("notes", "abcde.txt")):
        os.makedirs(os.path.join(area, folder, "Jobs"))
        if file:
            open(os.path.join(area, folder, "Jobs", file), "w").close()
    os.makedirs(os.path.join(area, "version 1.2", "1 Ready for Dolby"))
    os.makedirs(os.path.join(area, "without"))
    asks = "; ".join("[Overhead.Store]::Is('%s')" % os.path.join(area, f) for f in ("work", "new", "version 1.2", "theirs", "notes", "without"))
    f = film(area, seconds=3)
    empty, filled = app(area, asks), app(area, "[void]$s.Add('%s', -1); %s" % (f, asks))
    check(empty == filled == ["True", "True", "True", "False", "False", "False"], "in use, new, from an older version, and those that belong to others" if empty == filled else str((empty, filled)))


if __name__ == "__main__":
    code = run(sys.argv[1:])
    if not code:
        tidy()
    sys.exit(code)
