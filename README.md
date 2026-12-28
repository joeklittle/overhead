# Overhead

**Ceiling sound for films, TV shows and games that have none.** Overhead takes ordinary stereo, 5.1 or 7.1 sound, works out which parts of it belong above you (rain, wind, crowds, echo, room sound), and spreads the sound over 12 speakers, four of them on the ceiling (7.1.4).

![An example of the page "Make film files", with invented films: one is done, one is in work, others wait](pictures/films.png)

There are two ways to use it:

- **Make film files.** Drop films or whole folders on the window. For each one, Overhead makes a new file that has a lossless DTS:X sound track in addition to the old sound. The original is never changed.
- **Play films and games.** Overhead adds the ceiling sound while something plays on the PC, and sends it to your soundbar or receiver over HDMI.

Overhead runs on your own Windows PC. It is free, has no ads, needs no account and does not use the internet.

**It is an estimate, not a studio's mix.** Ordinary sound does not say what belongs on the ceiling. Many soundbars and receivers can also spread sound to the ceiling by themselves, for example with Dolby Surround or DTS Neural:X. Try that first. If you like it just as much, you do not need Overhead.

## What you need

| For | You need |
|---|---|
| Both ways | A soundbar or receiver that plays DTS:X and has ceiling speakers (on the ceiling or pointing up), Windows 11 or 10 (64-bit), a processor with AVX2 (most PCs since about 2015), and the free program [FFmpeg](https://ffmpeg.org), version 7.1 or newer |
| Making film files | The free encoder [harlettizer 0.2.0](https://github.com/harletty/harlettizer/releases/tag/v0.2.0) by another developer, and Microsoft's Visual C++ Redistributable |
| Playing the new files | A player that passes the sound on untouched |
| Playing films and games on the PC | The PC connected to the soundbar or receiver by HDMI, Windows 11 with [DTS Sound Unbound](https://apps.microsoft.com/detail/9PJ0NKL8MCSJ) from the Microsoft Store (the part for home theaters is free), a virtual sound device such as Steam Streaming Speakers (it comes with Steam: play a game from this PC once on another device with the app Steam Link, and if Steam then asks on the PC to update its audio driver, agree), and for films [VLC](https://www.videolan.org) |

No program made by Dolby is needed.

## Install it

1. Download `Overhead-1.3.0-windows.zip` from the [latest release](../../releases/latest), not one of the files called "Source code". Unpack it into a folder where you may write, for example in Documents.
2. Install FFmpeg. Open PowerShell from the Start menu and type `winget install Gyan.FFmpeg.Essentials`. That installs the newest version. Overhead was tested with versions 9.0.1 and 9.1. If a newer one makes trouble, type `winget uninstall Gyan.FFmpeg.Essentials`, then `winget install Gyan.FFmpeg.Essentials --version 9.1`.
3. To make film files, download `harlettizer-v0.2.0-windows-x86_64.zip` from [harlettizer's page](https://github.com/harletty/harlettizer/releases/tag/v0.2.0). Put `harlettizer.exe` from it into the folder `harlettizer` next to `Overhead.exe`. Overhead checks the file and starts only this version. If the Visual C++ Redistributable is missing, Overhead says so. `winget install Microsoft.VCRedist.2015+.x64` installs it.
4. Start `Overhead.exe`, the one with blue arcs on black. Windows may show it only as "Overhead".

**Windows will probably warn you**, because the program is not signed. The release page gives the SHA-256 checksum of the ZIP file. Compare it with what `Get-FileHash $HOME\Downloads\Overhead-1.3.0-windows.zip` says in PowerShell. If the two match, you have the file from this page, and you can choose "More info", then "Run anyway". Or [build it yourself](#build-it-yourself). If Windows says that Smart App Control blocked it, there is no "Run anyway": Overhead does not run while Smart App Control is on.

**To remove Overhead,** delete its folder and its work folder. The page "Settings" shows where the work folder is, usually `Overhead` in your Videos folder. If you had new films saved in there, move them out first. If the PC or Overhead went down in the middle of a film, start Overhead once more before you delete it, then close it. That clears the unfinished new film away. Then type `%LOCALAPPDATA%` into the address bar of File Explorer. If there is a folder `Overhead`, delete that one too. If you sent a game to the virtual device, set it back to "Default" in Windows' volume mixer, or you will not hear it. Overhead installs nothing and changes no settings of Windows.

## Make film files

Drop films, episodes or whole folders on the page "Make film files". The new film appears next to the original, for example `Film (2001) - DTS-X upmix.mkv`.

- **Originals are never changed**, and no existing file is ever overwritten.
- **The old sound stays** in the new film, right behind the new track. Subtitles, chapters, covers, HDR and Dolby Vision are kept. If one of these cannot be kept, the film's entry says so.
- **Every sample is checked.** Overhead compares the finished track with the sound that it was made from. A film counts as done only after Overhead has opened it again and checked its picture and sound tracks, its length and the sync. The one thing that no program here can read is what sends the ceiling channels to the ceiling.
- **Films that already have Atmos or DTS:X in your language are left alone**, and so are films that were converted before. You can drop in a whole library again later.
- You can close Overhead at any time. It goes on when you start it again.
- **It takes room.** The new film is a copy with one more track. For a two-hour film, that track usually takes 4 to 5 GB. While such a film is in work, 24 GB have to be free on the drive with the work folder. If the new film goes to the same drive, it can be more: the size of the film plus 13 GB. The drive with the work folder has to be one of the PC, with the file system NTFS.
- **It takes time.** On the PC where Overhead was written, a film of almost two hours took 8 to 12 minutes.

**To play the new film,** the player has to pass DTS on untouched. The display of your soundbar or receiver should then show "DTS:X".

- **Plex** shows the old and the new film as one title and may play the old one. Choose the new one with "Watch Version" or "Play Version", which can be behind three dots. It is the one with more Mbps. It has to run as "Direct Play". If the Plex app has a setting "Passthrough", set it to "HDMI", not "Optical". If your Plex app lets you choose no version, save new films to a folder of their own (page "Settings") and make that a separate Plex library.
- **Kodi:** switch the soundbar or receiver on first. Open Settings, System, Audio, and press the gear at the bottom left until it says "Advanced". Switch on "Allow passthrough". Under "Passthrough output device", choose your soundbar or receiver, or on Android devices the one with "recommended" in its name. Then switch on "DTS capable receiver" and "DTS-HD capable receiver". If these are missing, close Kodi with the power button on its first page and open it again. The Home button of a remote does not close it.
- **If a TV lies in between,** it has to pass DTS on as well, and many do not. Then connect the player straight to the soundbar or receiver.

## Play films and games

![An example of the page "Play films and games", with made-up devices](pictures/live.png)

The devices in this picture are made up. Nobody has tried this page with real ceiling speakers yet, see [How it was checked](#how-it-was-checked).

The page leads through the setup and has a button for each step. "Test the speakers" plays noise in one place after the other and names each place. Turn the volume down before you press it.

- **Films** play in VLC. Press "Play a film" or drop one on the page.
- **Games:** choose 7.1 sound in the game, send its sound to the virtual device in Windows' volume mixer, and press "Start" in Overhead. Overhead reads only what Windows plays. It does not touch the game.
- **The sound comes later:** by about 45 ms in Overhead, plus Windows and the receiver. That is fine for story games, but not for fast shooters or music games. In films, the picture waits for the sound.

## What it cannot do

- Rain, wind, crowds, echo and room sound go up. Voices, shots, steps and everything else with a clear direction stay down, and so does bass. A helicopter is above you only if the film's own sound already spreads it around you.
- Two different steady sounds, one left and one right, can fool it. They go up as if they were rain.
- 5.1 and 7.1 sound works best. Stereo has less to work with. Mono stays in the middle.
- It cannot convert protected films (Netflix, Disney+ and the like, encrypted discs) or whole disc folders.
- It makes no Dolby Atmos files. If your equipment takes no DTS:X, new film files bring you no ceiling sound.
- **Changing a game's own sound files does not make it Atmos.** The game decides while it runs where each sound is, then mixes everything down. Height is lost there, whatever the files contain.

The whole list is on the page "Limits" of the app, and in [app/Limits.txt](app/Limits.txt).

## How it was checked

- **Automatic tests** cover the sound itself, the conversion, difficult recordings, full and missing drives, crashes, the real VLC and the window. All of them pass on the one PC where Overhead was written (Windows 11, FFmpeg 9.0.1 and 9.1, VLC 3.0.24).
- **Two whole films** went the whole way. A second program compared them with their originals: the picture, the old sound and all other tracks are the same to the last bit, and the new sound is less than 1 ms away from the old one.
- **By ear**, with one soundbar that has ceiling speakers: in short test films, the ceiling channels came from above. The first 50 minutes of a converted film played without a fault that anybody noticed.

**What nobody has checked yet:**

- **How good it sounds.** Nobody has compared it with what a soundbar or receiver makes of ordinary sound by itself.
- **Live playing with real ceiling speakers.** It was tried only in simulation and with a stereo output.
- **Whether a whole film plays without clicks.** Nobody has listened to one to its end.
- Windows 10, and versions of FFmpeg other than 9.0.1 and 9.1.
- Other soundbars, receivers and players. Plex and Kodi were tried on one device only.
- How Steam installs its virtual sound device. That PC had it already.

**harlettizer** is not approved by DTS. Two people [heard a few clicks](https://github.com/harletty/harlettizer/issues/80) in films made with it, always in the same spots. If you hear some, choose the old sound track. It is still in the film.

## Build it yourself

You need Visual Studio 2022 or its Build Tools, with C++ and .NET. In PowerShell:

```powershell
powershell -ExecutionPolicy Bypass -File build-core.ps1
powershell -ExecutionPolicy Bypass -File build-app.ps1
```

The programs land in `dist`. The same source and the same compilers give the same programs, bit for bit, so you can compare yours with those in the release. The release says which compilers it was built with.

| Folder | What is in it |
|---|---|
| `core` | The sound engine and live playing (C++) |
| `app` | The window and the conversion (C#, .NET Framework 4.8) |
| `tests` | The tests (Python 3.13 with numpy and PyYAML, and PowerShell 7 for the window). Put `harlettizer.exe` into the folder `harlettizer` before you build. Then run for example `python tests\test_engine.py` |

Without the window: `dist\overhead-cli.exe run --work "C:\Work" "C:\Films\Film.mkv"`.

Overhead, its tests and this page were written with the help of Claude, an AI model by Anthropic.

## License and liability

Overhead is free software under the [MIT License](LICENSE). Anyone may use, copy, change, share and sell it, privately and commercially. The text of the license has to stay with it.

**No warranty.** Overhead is provided "as is", without warranty of any kind, express or implied. There is no promise that it works, that it is free of faults, that it suits your purpose, or that anybody will help you with it or keep it up to date.

**No liability.** You use Overhead entirely at your own risk. To the fullest extent permitted by law, its authors, contributors and copyright holders are not liable for any claim, damage or loss that arises from Overhead, from its use, or from the fact that it cannot be used. This includes lost or damaged files, lost time or profit, damage to speakers, other equipment or the PC, damage to hearing, and claims by others. It applies whatever the legal ground, and even if somebody was told that such damage is possible.

**What is up to you:**

- Make sure that you have the right to use your films, shows and games in this way. Overhead does not break any copy protection.
- Keep copies of files that matter to you.
- Open only films from sources that you trust, and keep FFmpeg and VLC up to date. A film file can be built to attack the program that opens it.
- Start at a low volume, above all with new equipment, new settings and the speaker test.
- Formats and methods for surround sound can be covered by patents. The MIT License gives you no rights to patents or trademarks of others. If you need such rights, you have to get them from their owners.

**No connection with other companies.** Overhead is not made, approved or supported by Dolby, DTS, Xperi, Microsoft, Valve, VideoLAN, Plex, Kodi, the FFmpeg project or the developer of harlettizer. All names and trademarks belong to their owners. They are used here only to say what works with what.

**Programs of others** such as FFmpeg, VLC and harlettizer are not part of Overhead and are not included. They have licenses of their own.
