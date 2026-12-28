"""Tests of what the app does when drives are nearly full. Folders play the part of small drives, so nothing large is written.

    python tests/test_room.py [words]
"""
import json
import os
import sys

from films import *
from harness import check, run, test

GIB = 1 << 30
MASTER, TRACK = FS * 12 * 3, 1100e3  # bytes a second: 12 channels of 24 bits, and the most that the DTS:X track takes
HOURS, EPISODE = 7200, 1320          # a film of two hours, and an episode of 22 minutes


def on_drives(area, work, lines):
    """Runs the app's own classes. The folders C, D and E of the test area are drives; C is the one with the user's profile.
    Free sets how many bytes one of them has left from now on. It gets fuller as the app writes."""
    return inside("""
        [void]$tools.GetMethod('Locate').Invoke($null, @()); [Overhead.Encoder]::Exe = '%s'
        $area = '%s'; $size = @{}
        function On($path) { if ($path.StartsWith($area + '\\', 'OrdinalIgnoreCase') -and $path.Substring($area.Length + 1) -match '^([CDE])(\\\\|$)') { $matches[1] } }
        function Used($d) { $sum = [long]0; foreach ($f in [IO.Directory]::GetFiles("$area\\$d", '*', 'AllDirectories')) { $sum += [IO.FileInfo]::new($f).Length }; $sum }
        function Free($d, $bytes) { $size[$d] = [long]$bytes + (Used $d) }
        [Overhead.Store]::Drive = [Func[string, string]] { param($path) $d = On $path; if (-not $d -or $d -eq 'C') { [IO.Path]::GetPathRoot($env:APPDATA) } else { "${d}:\\" } }
        [Overhead.Store]::FreeBytes = [Func[string, long]] { param($path) $d = On $path; if (-not $d) { $d = 'C' }; if ($size.ContainsKey($d)) { $size[$d] - (Used $d) } else { [long]1e15 } }
        foreach ($d in 'C', 'D', 'E') { [void][IO.Directory]::CreateDirectory("$area\\$d") }
        $set = [Overhead.Settings]@{ Language = 'eng' }; $s = [Overhead.Store]::new("$area\\%s"); $w = [Overhead.Worker]::new($s, $set)
        function Go { while ($w.Step()) {}; foreach ($j in $s.Jobs) { "$($j.Stage) | $($j.Note)" } }
        try { %s } finally { $s.Close() }""" % (ENCODER, area, work, lines))


def long_film(area, name, seconds=HOURS):
    film = noise(os.path.join(area, "films", name + ".mkv"), 5, "-write_crc32", "0")
    pretend_length(film, seconds)
    return film


@test
def room_for_films_that_wait_already_stays_free():
    """The encoder has yet to make their tracks. A short episode must not take the room that a long film needs."""
    area = fresh("room_others")
    need = EPISODE * (MASTER + TRACK) + HOURS * TRACK + 3 * GIB
    got = on_drives(area, "C\\work", """[void]$s.Add('%s', -1); [void]$w.Step(); $s.Jobs[0].Seconds = %d; $s.Jobs[0].Later = [DateTime]::MaxValue; [void]$s.Add('%s', -1)
        Free C %d; (Go)[1]; Free C %d; (Go)[1]""" % (long_film(area, "a"), HOURS, long_film(area, "b", EPISODE), need - 1e6, need + 1e6))
    ok = len(got) == 2 and got[0] == "Waiting | Waits until some of the films that are ahead of it are finished, so that drive C:\\ does not fill up." and got[1].startswith("Done")
    check(ok, "an episode of 22 minutes behind a film of two hours needs %.1f GB; with 1 MB less it waits" % (need / 1e9) if ok else str(got))


@test
def a_film_whose_master_has_vanished_takes_no_room():
    """Somebody has deleted large files. The film begins anew, and the room that was kept for its track is there for others."""
    area = fresh("room_gone")
    got = on_drives(area, "C\\work", """[void]$s.Add('%s', -1); [void]$w.Step(); $a = $s.Jobs[0]; $a.Seconds = %d; $a.Later = [DateTime]::MaxValue; [void]$s.Add('%s', -1)
        Free C %d; Go; Remove-Item ($a.Master + '*'); $a.Later = [DateTime]::MinValue; Go""" % (long_film(area, "a"), HOURS, long_film(area, "b", EPISODE), EPISODE * (MASTER + TRACK) + 3 * GIB + 1e6))
    ok = (got[:3] == ["Ready | ", "Waiting | Waits until some of the films that are ahead of it are finished, so that drive C:\\ does not fill up.", "Waiting | Waits for free space on drive C:\\ (24 GB needed)."]
          and len(got) == 4 and got[3].startswith("Done"))
    check(ok, "the short one behind it goes on, and the film itself waits for the room that it needs" if ok else str(got))


@test
def a_new_work_folder_makes_waiting_films_look_again():
    area = fresh("room_moved")
    got = on_drives(area, "D\\old", """[void]$s.Add('%s', -1); Free D 5000000000; Go; $new = [Overhead.Store]::new("$area\\E\\new"); $new.TakeOver($s, [Action] { }); $s.Close(); $s = $new
        "[$($s.Jobs[0].Note)] $($s.Jobs[0].Room)"; $w = [Overhead.Worker]::new($s, $set); Go""" % long_film(area, "a"))
    ok = got[:2] == ["Waiting | Waits for free space on drive D:\\ (24 GB needed).", "[] 0"] and len(got) == 3 and got[2].startswith("Done")
    check(ok, "it goes on there at once" if ok else str(got))


@test
def a_master_in_use_does_not_stop_its_film_for_ever():
    """It is the largest file of all, and has served its purpose as soon as there is a track. The film must not wait for ever next to its own master, and keeps the track as long as it waits."""
    area = fresh("room_held")
    got = on_drives(area, "D\\work", """[void]$s.Add('%s', -1); [void]$w.Step(); $j = $s.Jobs[0]; $held = [IO.File]::Open($j.Sound, 'Open', 'Read', 'Read'); [void]$w.Step(); Free D %d; Go; $held.Close()
        Free D %d; $j.Later = [DateTime]::MinValue; Go; "$(Test-Path $j.Sound) $(Test-Path $s.TrackOf($j))"; Free D %d; $j.Later = [DateTime]::MinValue; Go"""
                    % (noise(os.path.join(area, "E", "Films", "a.mkv")), GIB // 4 - 1e6, GIB // 4 - 20e6, GIB // 4 + 1e6))
    ok = (got[:3] == ["Ready | Waits until another program lets go of this film's large files in the work folder.", "Ready | Waits for free space on drive D:\\ (1 GB needed).", "False True"]
          and len(got) == 4 and got[3].startswith("Done"))
    check(ok, "\"%s\" Then: %s" % (got[0][8:], got[3]) if ok else str(got))


@test
def a_master_goes_before_its_film_waits_for_room():
    """If the new film goes to the drive with the work folder, the room of the master is what it needs. Another program held the master when the track was finished, so it is still there."""
    area = fresh("room_own")
    f = noise(os.path.join(area, "D", "Films", "a.mkv"), 20)
    got = on_drives(area, "D\\work", """[void]$s.Add('%s', -1); [void]$w.Step(); $j = $s.Jobs[0]; $held = [IO.File]::Open($j.Sound, 'Open', 'Read', 'Read'); [void]$w.Step(); $held.Close(); Test-Path $j.Sound
        Free D ((Get-Item '%s').Length + (Get-Item $s.TrackOf($j)).Length + 3GB - (Get-Item $j.Sound).Length / 2); Go""" % (f, f))
    ok = len(got) == 2 and got[0] == "True" and got[1].startswith("Done")
    check(ok, "it is deleted first, then the film goes on" if ok else str(got))


@test
def half_a_film_after_a_power_cut_does_not_block_itself():
    """It can be nearly as large as the film. Its drive may also have been away when the app started again."""
    wrong = []
    for away in (False, True):
        area = fresh("room_half")
        f = noise(os.path.join(area, "E", "Films", "Film.mkv"), 60)
        films, size = os.path.dirname(f), os.path.getsize(f)
        id_, track = on_drives(area, "D\\work", "[void]$s.Add('%s', -1); [void]$w.Step(); [void]$w.Step(); $s.Jobs[0].Id; (Get-Item $s.TrackOf($s.Jobs[0])).Length" % f)
        part, entry = os.path.join(films, "Film - DTS-X upmix.mka.%s.part" % id_), os.path.join(area, "D", "work", "Jobs", id_ + ".json")
        text = open(entry, encoding="utf-8").read().replace('"Stage":2', '"Stage":3').replace('"Part":""', '"Part":' + json.dumps(part))
        assert '"Stage":3' in text and ".part" in text, text
        open(entry, "w", encoding="utf-8").write(text)
        open(part, "wb").write(b"\0" * (size * 9 // 10))
        if away:
            os.rename(films, films + " away")
        got = on_drives(area, "D\\work", "%s; $size['E'] = [long]%d; Go" % ("Move-Item '%s away' '%s'" % (films, films) if away else "", 2 * size + int(track) + 3 * GIB + 1e6))  # enough without it
        there = sorted(os.listdir(films)) if os.path.exists(films) else []
        if len(got) != 1 or not got[0].startswith("Done") or there != ["Film - DTS-X upmix.mka", "Film.mkv"]:
            wrong.append((away, got, there))
    check(not wrong, "it is gone first, then the film goes on" if not wrong else str(wrong))


if __name__ == "__main__":
    bad = run(sys.argv[1:])
    if not bad:
        tidy()
    sys.exit(bad)
