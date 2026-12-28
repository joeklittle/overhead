# Runs a copy of the app with made-up jobs, works its controls the way a screen
# reader does, and saves a picture of every page. Needs a signed-in desktop.
#   pwsh tests/window.ps1 [-Part dtsx|films|live] [-Pictures FOLDER]
# dtsx: a film gets DTS:X. films: the list of films, settings, another work folder. live: playing. The parts can run at the same time.
param([string]$Pictures = "$PSScriptRoot\..\build\test\window\pictures", [ValidateSet('all', 'dtsx', 'films', 'live')][string]$Part = 'all')
if ($Part -eq 'all') {  # each needs an area of its own
    $bad = 0
    foreach ($p in 'dtsx', 'films', 'live') { & $PSCommandPath -Part $p -Pictures $Pictures; $bad += $LASTEXITCODE }
    exit $bad
}
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes, System.Drawing.Common
Add-Type -TypeDefinition @'
using System; using System.Runtime.InteropServices;
public static class Win {
    [DllImport("user32.dll")] public static extern bool PrintWindow(IntPtr w, IntPtr dc, uint flags);
    [DllImport("user32.dll")] public static extern bool GetWindowRect(IntPtr w, int[] leftTopRightBottom);
    [DllImport("user32.dll")] public static extern bool SetWindowPos(IntPtr w, IntPtr after, int x, int y, int cx, int cy, uint flags);
    [DllImport("user32.dll")] public static extern bool SetProcessDpiAwarenessContext(IntPtr c);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] public static extern IntPtr SendDlgItemMessageW(IntPtr dialog, int item, uint message, IntPtr w, string text);
    [DllImport("user32.dll")] public static extern bool PostMessageW(IntPtr w, uint message, IntPtr what, IntPtr l);
}
'@
[void][Win]::SetProcessDpiAwarenessContext(-4)

$area = [IO.Path]::GetFullPath("$PSScriptRoot\..\build\test\window $Part")
if (Test-Path $area) { Remove-Item -Recurse -Force $area }
$work = "$area\work"
New-Item -ItemType Directory -Force "$work\Jobs", $Pictures, "$area\app" | Out-Null
Copy-Item -Recurse "$PSScriptRoot\..\dist\*" "$area\app"
Remove-Item "$area\app\Overhead note.txt" -ErrorAction Ignore  # a note of the owner's own
$script:failed = 0
function Check([bool]$ok, [string]$what) { if ($ok) { "ok    $what" } else { $script:failed++; "FAIL  $what" } }

# Made-up jobs, one in every state. In the part films, settings and work folder are as version 1.2 has left them: one of Dolby's formats was chosen, and two films wait for its encoder.
$old = $Part -eq 'films'
$n = 0
function Job($name, $stage, $track, $note = '', $remarks = @()) {
    $script:n++
    $id = 'aaaa' + 'bcdefghjkm'[$script:n]
    $master = ''
    if ($stage -eq 2) {
        $master = "$work\1 Ready for Dolby\$name ~$id.atmos"
        [void](New-Item -ItemType Directory -Force "$work\1 Ready for Dolby")
        '', '.metadata', '.audio' | ForEach-Object { [IO.File]::WriteAllBytes($master + $_, [byte[]]::new(100)) }
    }
    $job = @{ Id = $id; Source = "$area\away\$name\$name.mkv"; SourceBytes = 1; WantedTrack = -1; Track = 0; TrackText = $track; Language = 'eng'; Stage = $stage; Note = $note
              Remarks = $remarks; Seconds = 7200; Master = $master; Output = ''; SyncMs = 0; Added = [datetime]::new(2026, 1, 1).AddMinutes($script:n).ToString('o') }
    if ($old) { $job.DtsX = $false }
    $job | ConvertTo-Json | Set-Content "$work\Jobs\$id.json"
}
Job 'The Long Harbour (1987)' 4 'English, 5.1, Dolby Digital' 'Done. In sync within 1 ms.'
Job 'Night Ferry (2019)' 5 '' 'Already in Atmos (English).'
Job 'Paper Lanterns S01E01' ($old ? 2 : 0) 'English, 5.1, Dolby Digital Plus' ($old ? 'Ready for Dolby Media Encoder' : '')
Job 'Paper Lanterns S01E02' ($old ? 2 : 0) 'English, 5.1, Dolby Digital Plus' ($old ? 'Dolby Media Encoder made Dolby Digital Plus without Atmos. It must be Dolby Digital Plus or Dolby TrueHD, with Atmos. Load the settings file named below, then encode this film again.' : '')
Job 'An Old Play, Recorded Live (1931)' 6 'English, mono, AAC' 'This film cannot be read to its end (Permission denied). If its drive was away for a moment, press Try again. Otherwise the file or the drive is damaged.' @('Mono source: voices stay in the center, with only a trace of room sound around them.')
$settings = @{ WorkFolder = $work; OutputFolder = ''; Language = 'eng'; Strength = 1; LiveFrom = ''; LiveTo = '' }
if ($old) {
    $settings.Kind = 1; $settings.Lossless = $false; [void](New-Item -ItemType Directory "$work\2 From Dolby\Not usable")
    Set-Content "$area\app\Overhead note.txt" 'Do not plug in the blue cable.'
}
$settings | ConvertTo-Json | Set-Content "$area\app\Overhead settings.json"
function Kept { Get-Content -Raw "$area\app\Overhead settings.json" | ConvertFrom-Json }

$AE = [Windows.Automation.AutomationElement]; $TS = [Windows.Automation.TreeScope]; $CT = [Windows.Automation.ControlType]
function Is($property, $value) { [Windows.Automation.PropertyCondition]::new($property, $value) }
function Find($kind, $name) { $window.FindFirst($TS::Descendants, [Windows.Automation.AndCondition]::new((Is $AE::ControlTypeProperty $kind), (Is $AE::NameProperty $name))) }
function Texts { ($window.FindAll($TS::Descendants, (Is $AE::ControlTypeProperty $CT::Text)) | ForEach-Object { $_.Current.Name }) -join "`n" }
function Chosen($box) { (Find $CT::ComboBox $box).GetCurrentPattern([Windows.Automation.SelectionPattern]::Pattern).Current.GetSelection()[0].Current.Name }
function Until([scriptblock]$what, $seconds = 15) { for ($i = 0; $i -lt $seconds * 5; $i++) { if (& $what) { return $true }; Start-Sleep -Milliseconds 200 }; $false }
function Press($name) { (Find $CT::Button $name).GetCurrentPattern([Windows.Automation.InvokePattern]::Pattern).Invoke(); Start-Sleep -Milliseconds 700 }
function Choose($box, $entry) {
    $b = Find $CT::ComboBox $box
    [void](Until {
        $b.GetCurrentPattern([Windows.Automation.ExpandCollapsePattern]::Pattern).Expand(); Start-Sleep -Milliseconds 300
        $script:found = $b.FindFirst($TS::Descendants, (Is $AE::NameProperty $entry)); $found
    })
    $found.GetCurrentPattern([Windows.Automation.SelectionItemPattern]::Pattern).Select(); Start-Sleep -Milliseconds 300
}
function Comes { foreach ($active in 0, 1) { [void][Win]::PostMessageW($handle, 6, $active, 0) }; Start-Sleep -Milliseconds 900 }  # what Windows tells a window that somebody leaves and comes back to
function Said {  # the text of a message box, which is closed then
    $its = [Windows.Automation.AndCondition]::new((Is $AE::ClassNameProperty '#32770'), (Is $AE::NameProperty 'Overhead'))
    if (-not (Until { ($script:box = $window.FindFirst($TS::Children, $its)) -and $box.FindFirst($TS::Descendants, (Is $AE::NameProperty 'OK')) })) { return '(no message)' }
    ($box.FindAll($TS::Descendants, [Windows.Automation.Condition]::TrueCondition) | ForEach-Object { $_.Current.Name } | Where-Object { $_ -notin '', 'OK', 'Overhead' }) -join ' '
    [void][Win]::PostMessageW([IntPtr]$box.Current.NativeWindowHandle, 0x10, 0, 0)
    Start-Sleep -Milliseconds 500
}

function Page($name) { (Find $CT::TabItem $name).GetCurrentPattern([Windows.Automation.SelectionItemPattern]::Pattern).Select(); Start-Sleep -Milliseconds 900 }
function Picture($name) {
    $r = [int[]]::new(4)
    [void][Win]::GetWindowRect($handle, $r)
    $image = [Drawing.Bitmap]::new($r[2] - $r[0], $r[3] - $r[1])
    $g = [Drawing.Graphics]::FromImage($image)
    $dc = $g.GetHdc()
    [void][Win]::PrintWindow($handle, $dc, 2)
    $g.ReleaseHdc($dc)
    $image.Save("$Pictures\$name.png")
    $g.Dispose(); $image.Dispose()
}
function Open {
    $script:app = Start-Process "$area\app\Overhead.exe" -PassThru
    for ($i = 0; $i -lt 60 -and [long]$app.MainWindowHandle -eq 0 -and -not $app.HasExited; $i++) { Start-Sleep -Milliseconds 200; $app.Refresh() }
    $script:handle = $app.MainWindowHandle
    [void][Win]::SetWindowPos($handle, 1, 40, 40, 0, 0, 0x11)  # to the back, without taking the keyboard
    [void](Until { $script:window = $AE::FromHandle($handle); Find $CT::TabItem 'Limits' })  # one that is taken too early stays empty
    Start-Sleep -Milliseconds 900
}

function Answer($film) {  # Windows' own dialog: its field for the name (1148) gets the text, then "Open" (1) is pressed
    [void](Until { $ask.FindFirst($TS::Children, (Is $AE::AutomationIdProperty '1148')) })
    $dialog = [IntPtr]$ask.Current.NativeWindowHandle
    [void][Win]::SendDlgItemMessageW($dialog, 1148, 0x0C, 0, $film)
    [void][Win]::PostMessageW($dialog, 0x0111, 1, 0)
}
function WorkFolder($path) {  # in the dialog for a folder, the field is 1152, and "Select Folder" (1) wants a click
    $its = Is $AE::NameProperty 'Where to keep large files while a film is in work'
    $ok = [Windows.Automation.AndCondition]::new((Is $AE::AutomationIdProperty '1'), (Is $AE::ClassNameProperty 'Button'))
    $window.FindFirst($TS::Descendants, (Is $AE::AutomationIdProperty 'ChooseWork')).GetCurrentPattern([Windows.Automation.InvokePattern]::Pattern).Invoke()
    [void](Until { ($script:ask = $window.FindFirst($TS::Children, $its)) -and ($script:select = $ask.FindFirst($TS::Descendants, $ok)) })
    [void][Win]::SendDlgItemMessageW([IntPtr]$ask.Current.NativeWindowHandle, 1152, 0x0C, 0, $path); Start-Sleep -Milliseconds 300
    [void][Win]::PostMessageW([IntPtr]$select.Current.NativeWindowHandle, 0xF5, 0, 0)
    [void](Until { -not $window.FindFirst($TS::Children, $its) })
    Start-Sleep -Milliseconds 700
}
function PlayFilm($name) {
    Remove-Item "$area\app\over", "$area\app\film" -ErrorAction SilentlyContinue
    Press 'Play a film'
    [void](Until { $script:ask = $window.FindFirst($TS::Children, (Is $AE::NameProperty 'Choose a film to play')); $ask })
    Answer "$area\$name"
}
function Player { [void](Until { try { $script:told = @(Get-Content "$area\app\film" -ErrorAction Stop); $told.Count -gt 5 } catch { $false } }); $told }  # what VLC was started with

function Films {
    Open
    $r = [int[]]::new(4); [void][Win]::GetWindowRect($handle, $r); "      window $($r[2] - $r[0]) x $($r[3] - $r[1]) pixels"
    Check ($app.MainWindowTitle -eq 'Overhead') "opens; title: $($app.MainWindowTitle)"
    Check (Until { $script:t = Texts; $t.Contains('Set up once') -and ($t.Contains('Choose the HDMI output') -or $t.Contains('is on') -or $t.Contains('Spatial sound is off')) }) 'the first page names the devices and says what is missing'
    Check ((Find $CT::Button 'Play a film') -and -not $t.Contains('Dolby Access')) 'and needs nothing from Dolby'
    $own = $t.IndexOf('Do not plug in the blue cable.')
    Check ($own -ge 0 -and $own -lt $t.IndexOf('Connect this PC by HDMI')) 'and shows a note of one''s own before the first step'
    Picture '2 live'
    Page 'Make film files'
    $states = 'In sync within 1 ms', 'Already in Atmos (English).', "Waits until $area\away", 'cannot be read to its end', '2 waiting, 1 done, 1 left alone, 1 with a problem'
    Check (Until { $script:t = Texts; -not ($states | Where-Object { -not $t.Contains($_) }) }) 'all states are shown'
    Picture '1 films'
    Check (-not $t.Contains('Dolby Media Encoder') -and -not (Test-Path "$work\1 Ready for Dolby") -and -not (Test-Path "$work\2 From Dolby")) 'films that waited for Dolby''s encoder go on without it, and its two folders are gone'
    Page 'Settings'
    Picture '3 settings'
    Check ((Chosen 'Your language') -eq 'English' -and (Texts).Contains('While a two-hour film is in work, 24 GB have to be free here. If the new film goes to the same drive, it can be more: the size of the film plus 13 GB. Afterwards only Overhead''s list of films stays there.') -and -not (Texts).Contains('Dolby')) 'the language is shown by name, and there is no Dolby to choose'
    Choose 'Ceiling sound' 'Stronger'
    Check ((Kept).Strength -eq 1.3 -and -not ((Kept).PSObject.Properties.Name | Where-Object { $_ -in 'Kind', 'Lossless' })) 'another choice is remembered, and what was chosen for Dolby''s encoder is forgotten'
    Page 'Limits'
    Picture '4 limits'
    $file = @(Get-Content "$PSScriptRoot\..\app\Limits.txt" | Where-Object { $_ } | ForEach-Object { $_ -replace '^(# |- )' }); $t = Texts
    Check ($file.Count -gt 40 -and -not ($file | Where-Object { -not $t.Contains($_) }) -and -not $t.Contains('# ')) "the limits page has all $($file.Count) lines of its file"
    Page 'Make film files'
    Press 'Clear finished'
    $t = Texts
    Check (-not $t.Contains('The Long Harbour') -and -not $t.Contains('Night Ferry') -and $t.Contains('Paper Lanterns S01E01')) 'Clear finished removes finished films only'
    Check (@(Get-ChildItem "$work\Jobs\*.json").Count -eq 3) 'and their job files'
    while ($b = Find $CT::Button 'Remove') { $b.GetCurrentPattern([Windows.Automation.InvokePattern]::Pattern).Invoke(); Start-Sleep -Milliseconds 500 }
    Picture '5 empty'
    $t = Texts
    Check ($t.Contains('The free encoder harlettizer does that') -and $t.Contains('Films that already have Atmos or DTS:X in your language are left alone') -and -not (Get-ChildItem "$work\Jobs" | Where-Object Name -ne 'in use')) 'an empty list explains the app, and nothing stays of removed films'
    [void]$app.CloseMainWindow()
    Check ($app.WaitForExit(6000)) 'closes'

    # a real film goes through the window, and one that claims to last five weeks: no drive has the room for that
    @{ Id = 'zzzzz'; Source = "$area\A Real Film.mkv"; Added = [datetime]::Now.ToString('o') } | ConvertTo-Json | Set-Content "$work\Jobs\zzzzz.json"
    @{ Id = 'zzzzy'; Source = "$area\A Long Film.mkv"; Added = [datetime]::Now.AddMinutes(1).ToString('o') } | ConvertTo-Json | Set-Content "$work\Jobs\zzzzy.json"
    Open
    Page 'Make film files'
    $wait = 'Waits for free space on drive'
    Check (Until { $t = Texts; $t.Contains('In sync within') -and $t.Contains($wait) } 90) 'a waiting film is converted without a click. One for which there is no room waits, and says so'
    Check ((Test-Path "$area\A Real Film - DTS-X upmix.mkv") -and -not (Get-ChildItem "$work\Jobs" -Directory)) 'the new film is there, and nothing large stays in the work folder'
    Press 'Pause'
    Check ((Texts).Contains('(paused: nothing new starts)') -and (Find $CT::Button 'Go on')) 'the work can be paused'
    Page 'Settings'
    Press 'Next to the original'
    Page 'Make film files'
    Check ((Texts).Contains('A Long Film') -and -not (Texts).Contains($wait)) 'after a new choice where films are saved, the room for a film has yet to be looked at again'
    Press 'Go on'
    Check ((Until { (Texts).Contains($wait) } 30) -and -not (Texts).Contains('(paused') -and (Find $CT::Button 'Pause')) 'which happens as soon as the work goes on'
    Page 'Settings'
    # The second film cannot be written there. The other file is what makes this a work folder.
    $wall = New-Item -ItemType Directory "$area\another\Jobs\zzzzy.json.new"; [IO.File]::WriteAllText("$area\another\Jobs\converted.txt", '')
    WorkFolder "$area\another"
    $told = Said
    Check ($told.StartsWith("The list of films cannot be moved to $area\another (") -and $told.EndsWith('). So the work folder stays where it was.') -and (Kept).WorkFolder -eq $work -and (Texts).Contains("$work`n") -and
        @(Get-ChildItem "$work\Jobs\*.json").Count -eq 2 -and -not (Test-Path "$area\another\Jobs\*.json")) 'if the list cannot be written in another work folder, everything stays as it was'
    $wall.Delete()
    WorkFolder "$area\another"
    Check ((Kept).WorkFolder -eq "$area\another" -and (Texts).Contains("$area\another") -and -not (Test-Path "$work\Jobs\*.json") -and @(Get-ChildItem "$area\another\Jobs\*.json").Count -eq 2) 'after that, another work folder can be chosen, and the list moves there'
    Page 'Make film files'
    Check (Until { $t = Texts; $t.Contains('A Real Film') -and $t.Contains('A Long Film') -and $t.Contains($wait) } 30) 'where the work goes on'
    [void]$app.CloseMainWindow(); [void]$app.WaitForExit(6000)
}

function DtsX {
    # Besides the made-up films, a real one waits.
    @{ Id = 'zzzzz'; Source = "$area\A Real Film.mkv"; Added = [datetime]::Now.ToString('o') } | ConvertTo-Json | Set-Content "$work\Jobs\zzzzz.json"
    Open
    Page 'Make film files'
    $seen = @{}
    $done = Until { $t = Texts; foreach ($s in 1, 2, 3) { if ($t.Contains("step $s of 3")) { if (-not $seen[$s]) { Picture "21 step $s" }; $seen[$s] = $true } }; $t.Contains('A Real Film') -and $t.Contains('2 waiting, 2 done') } 90
    Check ($done -and $seen.Count -eq 3) "a waiting film becomes DTS:X without a click, in $($seen.Count) steps that can be followed"
    $new = "$area\A Real Film - DTS-X upmix.mkv"
    $tracks = & ffprobe -v error -select_streams a -show_entries stream=profile,channels -of csv=p=0 $new
    Check ($tracks[0] -eq 'DTS-HD MA + DTS:X,8' -and $tracks.Count -eq 3) "its first track is $($tracks[0]), and the old ones are there"
    $t = Texts
    Check ($t.Contains("Waits until $area\away can be reached again.") -and -not (Get-ChildItem "$work\Jobs" -Directory)) 'films whose folder is away wait for it, and nothing large stays in the work folder'
    Check ($window.Current.Name -eq 'Overhead' -and -not $t.Contains('Dolby Media Encoder')) 'nothing asks for work with a program of Dolby'
    Picture '22 films'
    while ($b = Find $CT::Button 'Remove') { $b.GetCurrentPattern([Windows.Automation.InvokePattern]::Pattern).Invoke(); Start-Sleep -Milliseconds 500 }
    Check ((Test-Path $new) -and (Texts).Contains('The free encoder harlettizer does that') -and -not (Get-ChildItem "$work\Jobs" -Directory)) 'the finished film stays when the list is emptied, and the work folder is empty'
    Picture '23 empty'
    Copy-Item $new "$area\Its Own.mkv"
    Press 'Add files'
    [void](Until { $script:ask = $window.FindFirst($TS::Children, (Is $AE::NameProperty 'Choose films or episodes')); $ask })
    Answer "$area\Its Own.mkv"
    Check (Until { (Texts).Contains('Already in DTS:X (English).') }) 'a film that has DTS:X already is left alone'
    Rename-Item "$area\app\harlettizer" away
    Check (Until { (Texts).Contains("harlettizer is missing, the free program that makes the DTS:X track. Get version 0.2.0 from https://github.com/harletty/harlettizer/releases/tag/v0.2.0 and put harlettizer.exe into the folder $area\app\harlettizer.") }) 'an encoder that is missing is reported'
    Check ([bool](Find $CT::Hyperlink 'https://github.com/harletty/harlettizer/releases/tag/v0.2.0')) 'and the address where to get it can be clicked'
    Picture '24 encoder missing'
    Rename-Item "$area\app\away" harlettizer
    Check (Until { -not (Texts).Contains('is missing') }) 'and the message goes when it is back'
    [void]$app.CloseMainWindow()
    Check ($app.WaitForExit(6000)) 'closes'
}

function Live {  # through a stand-in for the engine
    Remove-Item "$area\app\overhead-core.exe"
    $net = "$env:WINDIR\Microsoft.NET\Framework64\v4.0.30319"
    foreach ($made in @('exe', 'overhead-core.exe'), @('winexe', 'vlc.exe')) {
        [void](& "$net\csc.exe" /nologo "/target:$($made[0])" "/out:$area\app\$($made[1])" "$PSScriptRoot\standin.cs")
    }
    Set-Content "$area\app\off" ''  # the devices in the living room and the bedroom are not switched on yet
    Open
    Check (Until { (Texts).Contains('Set to 7.1. Good.') -and (Texts).Contains('Choose the HDMI output with your soundbar') }) 'a device that only a program made, such as FxSound, is not taken for a soundbar'
    Remove-Item "$area\app\off"; Comes
    Check (Until { (Texts).Contains('DTS:X for home theater is on') }) 'when somebody comes back to the window, it has seen that the soundbar is on now'
    Page 'Make film files'
    Rename-Item "$area\app\overhead-core.exe" away.exe
    Check (Until { (Texts).Contains('overhead-core.exe is gone. It belongs next to this program.') }) 'a helper program that is gone is reported'
    Picture '7 helper gone'
    Rename-Item "$area\app\away.exe" overhead-core.exe
    Check (Until { -not (Texts).Contains('is gone') }) 'and the message goes when it is back'
    Page 'Play films and games'
    Check (Until { (Texts).Contains('Set to 7.1. Good.') -and (Texts).Contains('DTS:X for home theater is on') }) "the right devices are chosen: $(Chosen 'Listen to'), $(Chosen 'Play on')"
    $said = { try { [IO.File]::ReadAllText("$area\app\arguments") } catch { '' } }
    Press 'Test the speakers'
    Check ((Until { (Texts).Contains('Speaker test through DTS:X for home theater. You should hear noise from here: ceiling, front left.') }) -and
        (& $said) -eq 'live --from test --to c --strength 1' -and -not (Texts).Contains('Coming in')) 'the speaker test names each place'
    Picture '8 speaker test'
    Check (Until { (Texts).Contains('Play a film here, or press Start') -and (Find $CT::Button 'Start') }) 'and ends by itself'
    Press 'Start'
    Check ((Until { (Texts).Contains('Playing through DTS:X for home theater. The source is 7.1. Delay in Overhead 45 ms.') }) -and (Texts).Contains('On the ceiling')) 'live sound starts'
    Check ((& $said) -eq 'live --from b --to c --strength 1') "the engine is told: $(& $said)"
    $kept = Get-Content -Raw "$area\app\Overhead settings.json" | ConvertFrom-Json
    Check ($kept.LiveFrom -eq 'b' -and $kept.LiveTo -eq 'c') 'the two devices are remembered, although nobody chose them by hand'
    Picture '8 playing'
    $dolby = 'Dolby Atmos for home theater is on, so a program made by Dolby makes the sound there.'
    Set-Content "$area\app\dolby" ''
    $seen = Until { (Texts).Contains('Playing through Dolby Atmos for home theater.') -and (Texts).Contains($dolby) }
    Remove-Item "$area\app\dolby"
    Check ($seen -and (Until { (Texts).Contains('Playing through DTS:X') -and (Texts).Contains('DTS:X for home theater is on') })) 'another format chosen in Windows while it plays is seen without a click'
    Page 'Settings'
    Choose 'Ceiling sound' 'Stronger'
    Check (Until { (& $said) -eq 'live --from b --to c --strength 1.3' }) "a new choice for the ceiling sound is used at once: $(& $said)"
    Page 'Play films and games'
    Set-Content "$area\app\off" ''; Set-Content "$area\app\gone" ''; Comes
    Check (Until { (Texts).Contains('The output went away (code 0x88890004). Trying again') -and (Texts).Contains('This device is switched off or not connected.') }) 'a device that goes away is reported'
    Picture '9 retrying'
    Remove-Item "$area\app\gone", "$area\app\off"
    Check (Until { (Texts).Contains('Playing through') -and (Texts).Contains('DTS:X for home theater is on') }) 'and playing goes on by itself when it is back, and the line under it says so without a click'
    $engines = { @(Get-Process overhead-core -ErrorAction SilentlyContinue | Where-Object Path -eq "$area\app\overhead-core.exe").Count }
    Press 'Stop'
    Check ((Until { -not (Texts).Contains('Playing') }) -and (& $engines) -eq 0) 'Stop ends the engine'

    # the soundbar is switched off, then it has Dolby's spatial sound, then all is well again
    Set-Content "$area\app\off" ''; Comes
    Check ((Until { (Texts).Contains('This device is switched off or not connected.') }) -and (Chosen 'Play on') -eq 'Living room (High Definition Audio) (not connected)') 'a soundbar that is switched off stays chosen'
    PlayFilm 'A Real Film.mkv'
    $refused = Said
    Check ($refused.Contains('does not offer "Living room (High Definition Audio)"') -and -not (Test-Path "$area\app\film")) "and a film does not start without it: $refused"
    Set-Content "$area\app\twin" ''; Comes
    Start-Sleep -Seconds 1
    Check ((Chosen 'Play on') -eq 'Living room (High Definition Audio) (not connected)') 'another TV with the same name does not take its place'
    Rename-Item "$area\app\twin" moved; Comes
    Check (Until { (Chosen 'Play on') -eq '4 - Living room (High Definition Audio)' -and (Texts).Contains('Windows sends only stereo there. Choose DTS:X for home theater') }) 'but the same one at another connector is found again'
    Remove-Item "$area\app\off", "$area\app\moved"; Set-Content "$area\app\dolby" ''; Comes
    Check (Until { (Texts).Contains("$dolby To do without it, choose DTS:X for home theater instead") }) 'spatial sound that comes from Dolby is named as such'
    Set-Content "$area\app\old" ''; Comes
    Check (Until { (Texts).Contains("$dolby Windows does not offer DTS:X for this device. If it is a TV, connect the PC straight to your soundbar") }) 'a TV that takes no DTS:X is told apart from one that does'
    Picture '9 no DTS X'
    Remove-Item "$area\app\dolby", "$area\app\old"; Comes
    [void](Until { (Texts).Contains('DTS:X for home theater is on') })

    # a film: the engine starts first, then the player gets the right track and the right device; when it closes, live sound ends too
    Press 'Test the speakers'  # a film ends a speaker test that is still running
    PlayFilm 'A Real Film.mkv'
    Check (Until { (Texts).Contains('Playing through DTS:X') -and (Texts).Contains('If voices and lips do not match, see Films below.') }) 'a film starts live sound by itself'
    $film = Player
    Check ((& $said) -eq 'live --from b --to c --strength 1.3' -and $film -contains '--audio-desync=-70') 'the picture waits 70 ms at first'
    Check ($film -contains '--mmdevice-audio-device=b' -and $film -contains '--audio-track=1' -and $film -contains '--avcodec-options={drc_scale=0}' -and -not ($film -match 'remap') -and $film[-1] -eq "$area\A Real Film.mkv") 'VLC gets the film, the sound track in the right language and the device that Overhead listens to'
    Picture '10 film playing'
    PlayFilm 'A Real Film.mkv'
    Check ((Said).Contains('A film is playing already.') -and -not (Test-Path "$area\app\film")) 'a second film has to wait'
    Set-Content "$area\app\over" ''
    Check (Until { (Texts).Contains('Play a film here, or press Start') -and (& $engines) -eq 0 }) 'when VLC closes, live sound that was started for the film ends too'
    $field = (Find $CT::Edit 'Audio delay in VLC').GetCurrentPattern([Windows.Automation.ValuePattern]::Pattern)
    foreach ($typed in '-120', '-12o') { $field.SetValue($typed); Start-Sleep -Milliseconds 300 }  # the second one is no number and changes nothing
    PlayFilm 'An Old Film.m2ts'
    $film = Player
    Check ($film -contains '--audio-desync=-120' -and (Get-Content -Raw "$area\app\Overhead settings.json" | ConvertFrom-Json).FilmDelay -eq -120) 'another number for lips and voices is used and remembered'
    Check ($film -contains '--audio-track-id=4352' -and $film -contains '--audio-filter=remap' -and $film -contains '--aout-remap-channel-rearcenter=3' -and (Until { (& $said) -eq 'live --from b --to c --strength 1.3 --one-back yes' })) 'the single back channel of an old film is not lost; in a Blu-ray file the track is named by its number there'
    Press 'Stop'
    [void](Until { (& $engines) -eq 0 })
    Press 'Test the speakers'
    [void](Until { (Texts).Contains('Speaker test through') })
    Set-Content "$area\app\over" ''
    Check ((Until { (Texts).Contains('Play a film here, or press Start') }) -and (& $said) -eq 'live --from test --to c --strength 1') 'a speaker test goes on to its end when VLC is closed meanwhile'

    # a device without spatial sound gets plain 7.1
    Choose 'Play on' 'Bedroom (High Definition Audio)'
    Check (Until { (Texts).Contains('Overhead plays plain 7.1 there, and the ceiling is left to your soundbar') }) 'a device without spatial sound is explained'
    Press 'Start'
    Check ((Until { (Texts).Contains('Playing through plain 7.1.') }) -and -not (Texts).Contains('On the ceiling')) 'and gets plain 7.1, without a level for the ceiling'
    Picture '11 plain'
    PlayFilm 'A Small Film.mkv'
    $film = Player
    Check ($film -contains '--audio-track=0' -and -not (6, 7, 3 | Where-Object { $film -notcontains "--aout-remap-channel-$(@{ 6 = 'rearleft'; 7 = 'rearright'; 3 = 'rearcenter' }[$_])=$_" })) 'in AAC with 6.1, the surrounds go to the sides, and the single back channel is not lost either'
    $during = Until { (& $said) -eq 'live --from b --to e --strength 1.3 --one-back yes' }
    Set-Content "$area\app\over" ''
    Check ($during -and (Until { (& $said) -eq 'live --from b --to e --strength 1.3' }) -and (Until { (Texts).Contains('Playing through plain 7.1.') })) 'live sound that was on before the film stays on after it, and knows two back channels again'
    Press 'Stop'
    foreach ($s in $window.FindAll($TS::Descendants, (Is $AE::IsScrollPatternAvailableProperty $true))) {
        $s = $s.GetCurrentPattern([Windows.Automation.ScrollPattern]::Pattern)
        if ($s.Current.VerticallyScrollable) { $s.SetScrollPercent(-1, 100) }
    }
    Start-Sleep -Milliseconds 500
    Picture '12 end of the live page'
    Press 'Start'
    [void](Until { (Texts).Contains('Playing') })
    [void]$app.CloseMainWindow()
    Check ($app.WaitForExit(6000) -and -not (Get-Process overhead-core -ErrorAction SilentlyContinue | Where-Object Path -eq "$area\app\overhead-core.exe")) 'closing while playing leaves nothing running'
}

# Two languages, and the wanted one is the second. Then an old film in 4.0, as a recording or a Blu-ray file holds it, and one with 6.1 in AAC.
& ffmpeg -nostdin -v error -f lavfi -i color=s=320x180:r=24:d=60 -f lavfi -i anoisesrc=r=48000:d=60:a=0.1 -map 0:v -map 1:a -map 1:a -ac 6 -c:v libx264 -preset ultrafast -c:a ac3 -metadata:s:a:0 language=fre -metadata:s:a:1 language=eng "$area\A Real Film.mkv"
& ffmpeg -nostdin -v error -f lavfi -i color=s=320x180:r=24:d=5 -f lavfi -i anoisesrc=r=48000:d=5:a=0.1 -af "asetpts='if(gt(T,3),PTS+3e6/TB,PTS)'" -c:v libx264 -preset ultrafast -c:a ac3 "$area\A Long Film.mkv"
& ffmpeg -nostdin -v error -f lavfi -i color=s=320x180:r=24:d=5 -f lavfi -i anoisesrc=r=48000:d=5:a=0.1 -af 'pan=4.0|c0=c0|c1=c0|c2=c0|c3=c0' -c:v libx264 -preset ultrafast -c:a ac3 -mpegts_m2ts_mode 1 "$area\An Old Film.m2ts"
& ffmpeg -nostdin -v error -f lavfi -i color=s=320x180:r=24:d=5 -f lavfi -i anoisesrc=r=48000:d=5:a=0.1 -af 'pan=6.1(back)|c0=c0|c1=c0|c2=c0|c3=c0|c4=c0|c5=c0|c6=c0' -c:v libx264 -preset ultrafast -c:a aac "$area\A Small Film.mkv"
try { switch ($Part) { 'dtsx' { DtsX } 'films' { Films } 'live' { Live } } }
finally { if (-not $app.HasExited) { $app.Kill() } }
if ($failed) { "$failed failed"; exit 1 } else { 'all passed' }
