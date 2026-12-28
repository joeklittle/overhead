using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Globalization;
using System.IO;
using System.Linq;
using System.Text.RegularExpressions;
using System.Threading;
using Microsoft.Win32;

namespace Overhead
{
    /// <summary>A sound output of this PC.</summary>
    public class SoundDevice
    {
        public string Id { get; set; }
        public string Name { get; set; }
        public string Spatial { get; set; }  // which spatial format is on, or "off", "unsupported", "unknown"
        public string DtsX { get; set; }     // whether Windows offers DTS:X for home theater for it: "yes", "no", "unknown"
        public int Channels { get; set; }
        public bool Default { get; set; }
        public bool Connected { get; set; }  // and switched on
        public bool Software { get; set; }   // no piece of equipment, but made by a program, which has to pass the sound on
        public override string ToString() { return Connected ? Name : Name + " (not connected)"; }

        /// <summary>A spatial sound format is switched on for it in Windows, so it takes the ceiling channels.</summary>
        public bool HasSpatial { get { return Spatial != "off" && Spatial != "unsupported" && Spatial != "unknown"; } }
        /// <summary>... and that format is made for headphones.</summary>
        public bool Headphones { get { return HasSpatial && Spatial.IndexOf("headphone", StringComparison.OrdinalIgnoreCase) >= 0; } }
        /// <summary>... and it is one of Dolby's.</summary>
        public bool Dolby { get { return HasSpatial && Spatial.StartsWith("Dolby"); } }

        /// <summary>A device for passing sound on. Sound sent there is not heard by itself, so it can be caught.</summary>
        public bool Virtual
        {
            get { return Regex.IsMatch(Name, @"virtual|cable|voicemeeter|steam streaming speakers|\bline \d", RegexOptions.IgnoreCase); }
        }

        /// <summary>The name without the number of the connector that Windows puts in front of it: "1 - Living room (...)".</summary>
        public string Equipment { get { return Regex.Replace(Name, @"^\d+ ?- ", ""); } }

        /// <param name="also">Devices to list even if they are not connected, by their ids.</param>
        public static List<SoundDevice> All(params string[] also)
        {
            return Json.Array(Tools.Run(Tools.Core, CancellationToken.None, new[] { "devices" }.Concat(also.Where(id => id.Length > 0).Distinct()).ToArray())).Select(d => new SoundDevice
            {
                Id = d.Text("id"), Name = d.Text("name"), Spatial = d.Text("spatial"), DtsX = d.Text("dtsx"), Channels = (int)d.Number("channels"),
                Default = d.Text("default") == "True", Connected = d.Text("connected") == "True", Software = d.Text("software") == "True",
            }).OrderBy(d => d.Name, StringComparer.CurrentCultureIgnoreCase).ToList();
        }
    }

    /// <summary>Plays a film in VLC, with its sound going to the device that Overhead listens to.</summary>
    static class Player
    {
        /// <summary>Where VLC is, or null. It is free and decodes every kind of film sound itself.</summary>
        static string Find()
        {
            var beside = Path.Combine(AppDomain.CurrentDomain.BaseDirectory, "vlc.exe");
            if (File.Exists(beside)) return beside;
            foreach (var view in new[] { RegistryView.Registry64, RegistryView.Registry32 })
                using (var root = RegistryKey.OpenBaseKey(RegistryHive.LocalMachine, view))
                using (var key = root.OpenSubKey(@"SOFTWARE\VideoLAN\VLC"))
                {
                    var exe = Path.Combine(key?.GetValue("InstallDir") as string ?? "", "vlc.exe");
                    if (key != null && File.Exists(exe)) return exe;
                }
            return null;
        }

        /// <summary>
        /// Whether VLC 3.0.24 would mix up the channels of a track, so that voices come from behind: uncompressed sound in MKV, MP4 and AVI files, and 4.0
        /// and 5.0 from a Blu-ray. The decoder of FFmpeg inside VLC gets them right, but not two in front and two behind, nor .mov and .wav files.
        /// </summary>
        static bool MixesUp(string film, AudioTrack track)
        {
            return track.Codec.StartsWith("pcm_") && track.Channels > 3 && !track.Layout.StartsWith("quad") && !Regex.IsMatch(film, @"\.(mov|wave?|bwf|rf64)$", RegexOptions.IgnoreCase);
        }

        public static Process Play(string film, AudioTrack track, bool oneBack, string device, int delay)
        {
            var vlc = Find();
            if (vlc == null) throw new UserError("Overhead plays films with the free player VLC, and it is not on this PC. Install it (for example with: winget install VideoLAN.VLC), then try again.");
            return Process.Start(new ProcessStartInfo(vlc, Tools.Join(Options(film, track, oneBack, device, delay))) { UseShellExecute = false });
        }

        /// <param name="oneBack">The track has a single back channel, and VLC knows no place for it on this device. It then goes to the back left, and the engine spreads it.</param>
        /// <param name="delay">What VLC calls the audio delay, in milliseconds. Below zero the picture waits for the sound.</param>
        static string[] Options(string film, AudioTrack track, bool oneBack, string device, int delay)
        {
            return new[]
            {
                "--no-one-instance", "--no-one-instance-when-started-from-file",  // a VLC that is open already would not take these settings
                "--aout=mmdevice", "--mmdevice-audio-device=" + device, "--mmdevice-passthrough=0",  // decoded sound, not the packed track
                "--avcodec-options={drc_scale=0}",  // Dolby Digital at its full dynamics: VLC turns loud scenes down otherwise
                "--force-dolby-surround=2",         // stereo stays stereo: the engine finds the surrounds in it by itself
                "--audio-desync=" + delay.ToString(CultureInfo.InvariantCulture),
                track.Pid >= 0 ? "--audio-track-id=" + track.Pid : "--audio-track=" + track.Number,
            }
            .Concat(oneBack ? new[] { "--audio-filter=remap", "--aout-remap-channel-rearcenter=3" } : new string[0])
            // From the back to the sides. Never without the line above: that makes VLC 3.0.24 crash.
            .Concat(oneBack && ChannelPlan.SidesAreBacks(track) ? new[] { "--aout-remap-channel-rearleft=6", "--aout-remap-channel-rearright=7" } : new string[0])
            .Concat(MixesUp(film, track) ? new[] { "--codec=dav1d,avcodec,any" } : new string[0])  // the first one is for pictures in AV1, as usual
            .Concat(new[] { "--play-and-exit", film }).ToArray();
        }
    }

    /// <summary>Runs the live engine, and starts it again when a device goes away and comes back (a TV that was off).</summary>
    class Live
    {
        public enum State { Stopped, Starting, Playing, Retrying }

        readonly object door = new object();
        Process core;
        int run;  // goes up with every start and stop, so an older thread knows it is no longer wanted

        public State Now { get; private set; }
        public bool Testing { get; private set; }  // the speaker test, which ends by itself
        public string Message { get; private set; } = "";
        public Dictionary<string, object> Status { get; private set; }

        public void Test(string to) { Start("test", to, 1); }

        public void Start(string from, string to, double strength, bool oneBack = false)
        {
            Stop();
            int mine = Interlocked.Increment(ref run);
            Now = State.Starting;
            Testing = from == "test";
            var args = new[] { "live", "--from", from, "--to", to, "--strength", strength.ToString(CultureInfo.InvariantCulture) }.Concat(oneBack ? new[] { "--one-back", "yes" } : new string[0]).ToArray();
            new Thread(() => Loop(mine, args)) { IsBackground = true, Name = "live sound" }.Start();
        }

        public void Stop()
        {
            Interlocked.Increment(ref run);
            Process p;
            lock (door) { p = core; core = null; }
            if (p != null)
                try
                {
                    p.StandardInput.Close();  // the engine takes this as "stop"
                    if (!p.WaitForExit(1500)) Tools.Kill(p);
                }
                catch (Exception) { Tools.Kill(p); }
            Over();
        }

        void Over()
        {
            Now = State.Stopped;
            Testing = false;
            Status = null;
            Message = "";
        }

        void Loop(int mine, string[] args)
        {
            while (Volatile.Read(ref run) == mine)
            {
                string error;
                bool done = false;
                try
                {
                    using (var p = Tools.Start(Tools.Core, args, true, false))
                        try
                        {
                            lock (door)
                            {
                                if (run != mine) return;
                                core = p;
                            }
                            var said = p.StandardError.ReadToEndAsync();
                            for (string line; (line = p.StandardOutput.ReadLine()) != null;)
                                if (line.StartsWith("{") && Volatile.Read(ref run) == mine)
                                {
                                    Status = Json.Object(line);
                                    Message = "";
                                    Now = State.Playing;
                                }
                            p.WaitForExit();
                            done = p.ExitCode == 0;
                            error = said.Result.Trim().Split('\n').Last().Trim();
                        }
                        finally { Tools.Kill(p); }  // whatever went wrong here: if it played on, the next one would play the same sound beside it
                }
                catch (Exception e) when (!(e is ThreadAbortException)) { error = e.Message; }
                if (Volatile.Read(ref run) != mine) return;
                if (done) { Over(); return; }
                Status = null;
                Message = error.StartsWith("ERROR ") ? char.ToUpperInvariant(error[6]) + error.Substring(7) : "The live engine stopped unexpectedly";
                Now = State.Retrying;
                for (int i = 0; i < 20 && Volatile.Read(ref run) == mine; i++) Thread.Sleep(100);
            }
        }
    }
}
