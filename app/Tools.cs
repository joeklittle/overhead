using System;
using System.Collections;
using System.Collections.Generic;
using System.Diagnostics;
using System.Globalization;
using System.IO;
using System.Linq;
using System.Runtime.InteropServices;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading;
using System.Threading.Tasks;
using System.Web.Script.Serialization;

namespace Overhead
{
    /// <summary>A problem whose text is written for the user.</summary>
    public class UserError : Exception
    {
        public UserError(string message) : base(message) { }
    }

    /// <summary>The three programs the app runs, and how it runs them.</summary>
    static class Tools
    {
        public static string Core { get; private set; }
        public static string Ffmpeg { get; private set; }
        public static string Ffprobe { get; private set; }

        /// <summary>Returns what is missing, or null.</summary>
        public static string Locate()
        {
            // With a UTF-8 console, .NET would put a byte-order mark in front of the sound it sends to a program.
            try { if (Console.InputEncoding.GetPreamble().Length > 0) Console.InputEncoding = new UTF8Encoding(false); }
            catch (IOException) { }
            Core = Find("overhead-core.exe");
            Ffmpeg = Find("ffmpeg.exe");
            Ffprobe = Find("ffprobe.exe");
            if (Core == null) return "overhead-core.exe is missing. It belongs next to this program.";
            try { Run(Core, CancellationToken.None, "ready"); }
            catch (UserError e) { return char.ToUpperInvariant(e.Message[0]) + e.Message.Substring(1).TrimEnd('.') + "."; }
            catch (Exception e) when (e is Frozen || e is System.ComponentModel.Win32Exception) { return "overhead-core.exe does not start on this PC (" + e.Message.TrimEnd('.') + "). Perhaps a virus scanner holds it back."; }
            if (Ffmpeg == null || Ffprobe == null)
                return "FFmpeg is missing. Install it (for example with: winget install Gyan.FFmpeg.Essentials) and start Overhead again.";
            string said;
            try { said = Run(Ffmpeg, CancellationToken.None, "-version"); }
            catch (Exception e) when (e is UserError || e is Frozen || e is System.ComponentModel.Win32Exception) { return "FFmpeg does not start on this PC (" + Ffmpeg + "). Install it again, then start Overhead again."; }
            var version = Regex.Match(said, @"^ffmpeg version n?(\d+)\.(\d+)");  // test builds have no number
            if (version.Success && int.Parse(version.Groups[1].Value) * 100 + int.Parse(version.Groups[2].Value) < 701)
                return "This PC has FFmpeg " + version.Groups[1].Value + "." + version.Groups[2].Value + ", and Overhead needs 7.1 or newer. Update it (for example with: winget upgrade Gyan.FFmpeg.Essentials) and start Overhead again.";
            return null;
        }

        /// <summary>Which helper program has gone since the start, in words for the user, or null.</summary>
        public static string Gone()
        {
            if (Now(Core) == null) return "overhead-core.exe is gone. It belongs next to this program.";
            if (Now(Ffmpeg) == null || Now(Ffprobe) == null) return "FFmpeg is gone. If it is just being updated, the work goes on by itself afterwards. Otherwise install it again.";
            return null;
        }

        /// <summary>Where a program is now, or null. An update can put FFmpeg into another folder.</summary>
        static string Now(string exe) { return File.Exists(exe) ? exe : Find(Path.GetFileName(exe)); }

        /// <summary>A path that means the same place wherever this program was started.</summary>
        public static readonly Regex Full = new Regex(@"^([A-Za-z]:|[\\/])[\\/]");

        static string Find(string exe)
        {
            // This program's own PATH is as old as its start. The other two also know what was installed since.
            var folders = new[] { AppDomain.CurrentDomain.BaseDirectory }.Concat(
                new[] { EnvironmentVariableTarget.Process, EnvironmentVariableTarget.User, EnvironmentVariableTarget.Machine }
                    .SelectMany(target => (Environment.GetEnvironmentVariable("PATH", target) ?? "").Split(';')));
            foreach (var folder in folders)
            {
                try
                {
                    var path = Path.Combine(folder.Trim().Trim('"'), exe);
                    if (Full.IsMatch(path) && File.Exists(path)) return path;  // an entry such as "." would mean the folder where somebody happens to be, with whatever lies there
                }
                catch (ArgumentException) { }  // a broken PATH entry
            }
            return null;
        }

        /// <summary>Joins arguments the way Windows programs take them apart again.</summary>
        public static string Join(IEnumerable<string> args)
        {
            var all = new StringBuilder();
            foreach (var arg in args)
            {
                if (all.Length > 0) all.Append(' ');
                if (arg.Length > 0 && arg.IndexOfAny(new[] { ' ', '\t', '"' }) < 0) { all.Append(arg); continue; }
                all.Append('"');
                int slashes = 0;
                foreach (var ch in arg)
                {
                    if (ch == '\\') { slashes++; continue; }
                    all.Append('\\', ch == '"' ? slashes * 2 + 1 : slashes).Append(ch);
                    slashes = 0;
                }
                all.Append('\\', slashes * 2).Append('"');
            }
            return all.ToString();
        }

        public static Process Start(string exe, IEnumerable<string> args, bool feed, bool background = true)
        {
            var program = Now(exe);
            if (program == null) throw new UserError(Gone() ?? "A helper program was gone for a moment. Press Try again.");
            var p = new Process
            {
                StartInfo = new ProcessStartInfo(program, Join(args))
                {
                    UseShellExecute = false,
                    CreateNoWindow = true,
                    RedirectStandardInput = true,
                    RedirectStandardOutput = true,
                    RedirectStandardError = true,
                    StandardOutputEncoding = Encoding.UTF8,
                    StandardErrorEncoding = Encoding.UTF8,
                }
            };
            p.Start();
            ChildJob.Add(p);
            if (background)
                try { p.PriorityClass = ProcessPriorityClass.BelowNormal; } catch (InvalidOperationException) { }  // already finished
            if (!feed) p.StandardInput.Close();
            return p;
        }

        /// <summary>Runs a program to its end and returns its output.</summary>
        public static string Run(string exe, CancellationToken stop, params string[] args) { return Run(exe, stop, from => from.ReadToEnd(), args); }

        /// <summary>Runs a program to its end. read takes its output, however long it is. If it leaves some of it, the program is ended.</summary>
        public static T Run<T>(string exe, CancellationToken stop, Func<StreamReader, T> read, params string[] args)
        {
            using (var p = Start(exe, args, false))
            using (stop.Register(() => Kill(p)))
            using (var watch = new Watch(p))
            {
                var errors = p.StandardError.ReadToEndAsync();
                var result = read(p.StandardOutput);
                bool enough = !p.StandardOutput.EndOfStream;
                if (enough) Kill(p);
                p.WaitForExit();
                stop.ThrowIfCancellationRequested();
                watch.Check();
                if (enough) return result;
                if (p.ExitCode != 0) throw new UserError(LastLine(errors.Result, Path.GetFileNameWithoutExtension(exe) + " stopped with an error."));
                return result;
            }
        }

        /// <summary>
        /// Sends decoded sound from one or more ffmpeg runs into the engine and returns the engine's report.
        /// lead: samples of silence to put first. A negative number drops samples instead.
        /// </summary>
        public static Dictionary<string, object> Feed(IEnumerable<string[]> decoders, string[] engine, int channels, long lead,
                                                      CancellationToken stop, Action<long> progress, StringBuilder complaints)
        {
            using (var core = Start(Core, engine, true))
            using (stop.Register(() => Kill(core)))
            using (var watch = new Watch(core))
            {
                var report = core.StandardOutput.ReadToEndAsync();
                var lastError = "";
                var errors = Task.Run(() =>
                {
                    for (string line; (line = core.StandardError.ReadLine()) != null;)
                        if (line.StartsWith("P ")) progress?.Invoke(long.Parse(line.Substring(2), CultureInfo.InvariantCulture));
                        else lastError = line;
                });
                var to = core.StandardInput.BaseStream;
                try
                {
                    var buffer = new byte[1 << 18];
                    for (long left = Math.Max(0, lead) * channels * 4; left > 0;)
                    {
                        int part = (int)Math.Min(left, buffer.Length);
                        to.Write(buffer, 0, part);
                        left -= part;
                    }
                    long drop = Math.Max(0, -lead) * channels * 4;
                    foreach (var args in decoders)
                        using (var ff = Start(Ffmpeg, args, false))
                        using (stop.Register(() => Kill(ff)))
                            try
                            {
                                watch.Over(ff, core);
                                var said = ff.StandardError.ReadToEndAsync();
                                var from = ff.StandardOutput.BaseStream;
                                for (int n; (n = from.Read(buffer, 0, buffer.Length)) > 0;)
                                {
                                    int skip = (int)Math.Min(drop, n);
                                    drop -= skip;
                                    if (n > skip) to.Write(buffer, skip, n - skip);
                                }
                                ff.WaitForExit();
                                stop.ThrowIfCancellationRequested();
                                watch.Check();
                                watch.Over(core);
                                if (ff.ExitCode != 0) throw new UserError("The sound could not be decoded (" + LastLine(said.Result, "ffmpeg stopped with an error.").TrimEnd('.') + "). Press Try again. If it fails again, choose Other track.");
                                RefuseUnreadable(said.Result);
                                complaints?.Append(said.Result);
                            }
                            catch
                            {
                                Kill(ff);  // it would wait for ever for somebody to take its sound, and keep the film open
                                throw;
                            }
                    core.StandardInput.Close();
                }
                catch (IOException)
                {
                    if (!core.WaitForExit(5000)) Kill(core);  // the engine closed the pipe: its own message says why
                }
                catch
                {
                    Kill(core);
                    core.WaitForExit(5000);  // until then the half-written master cannot be deleted
                    throw;
                }
                core.WaitForExit();
                errors.Wait();
                stop.ThrowIfCancellationRequested();
                watch.Check();
                if (core.ExitCode != 0) throw new UserError("The engine stopped (" + LastLine(lastError, "it was ended from outside").TrimEnd('.') + "). Press Try again.");
                return Json.Object(report.Result);
            }
        }

        /// <summary>When a drive fails in the middle of a film, ffmpeg stops there without an error code. Only its messages tell.</summary>
        public static void RefuseUnreadable(string messages)
        {
            var error = Regex.Match(messages, "Error during demuxing: (.+)");
            if (error.Success) throw Unreadable(" (" + error.Groups[1].Value.Trim() + ")");
        }

        public static UserError Unreadable(string why = "")
        {
            return new UserError("This film cannot be read to its end" + why + ". If its drive was away for a moment, press Try again. Otherwise the file or the drive is damaged.");
        }

        public static void Kill(Process p)
        {
            try { p.Kill(); } catch (Exception) { }  // it may have ended by itself
        }

        /// <summary>The last thing a helper said, without the technical names in front.</summary>
        static string LastLine(string text, string otherwise)
        {
            if (text.Contains("Decode error rate")) return "it is damaged almost everywhere";
            var line = text.Split('\n').Select(l => Regex.Replace(l.Trim(), @"^((\[[^\]]*\] *)+|ERROR )", "")).LastOrDefault(l => l.Length > 0);
            return line ?? otherwise;
        }
    }

    /// <summary>A helper program froze. The step is worth another try.</summary>
    class Frozen : Exception
    {
        public Frozen() : base("A helper program froze and was ended. Try again. If it happens again, restart the PC.") { }
    }

    /// <summary>
    /// Ends helpers that neither compute nor read nor write for two minutes. It was seen when somebody connected
    /// by Remote Desktop: every conversion that was just starting a helper froze at that moment.
    /// </summary>
    sealed class Watch : IDisposable
    {
        public static int Patience = 120;  // seconds; a drive that wakes up or a bad spot on a disc takes less

        readonly Timer timer;
        volatile Process[] helpers;
        volatile bool frozen;
        double computed;
        ulong moved;
        int quiet;

        public Watch(params Process[] helpers)
        {
            this.helpers = helpers;
            timer = new Timer(_ => Look(), null, 1000, 1000);  // counts only while the PC is awake
        }

        /// <summary>Watches these from now on.</summary>
        public void Over(params Process[] helpers) { this.helpers = helpers; }

        void Look()
        {
            double seconds = 0;
            ulong bytes = 0;
            foreach (var p in helpers)
                try
                {
                    seconds += p.TotalProcessorTime.TotalSeconds;
                    var io = new ulong[6];  // three numbers of calls, then the bytes read, written and other
                    if (GetProcessIoCounters(p.Handle, io)) bytes += io[3] + io[4] + io[5];
                }
                catch (Exception) { return; }  // it has just ended
            if (Math.Abs(seconds - computed) > 0.5 || bytes != moved) { computed = seconds; moved = bytes; quiet = 0; return; }
            if (++quiet < Patience) return;
            frozen = true;
            foreach (var p in helpers) Tools.Kill(p);
        }

        /// <summary>To be asked when a helper has ended.</summary>
        public void Check() { if (frozen) throw new Frozen(); }

        public void Dispose() { timer.Dispose(); }

        [DllImport("kernel32.dll")] static extern bool GetProcessIoCounters(IntPtr process, [Out] ulong[] counters);
    }

    /// <summary>Ends every helper program together with the app, even if the app crashes.</summary>
    static class ChildJob
    {
        static readonly IntPtr handle = Create();

        public static void Add(Process p)
        {
            try { AssignProcessToJobObject(handle, p.Handle); } catch (InvalidOperationException) { }
        }

        static IntPtr Create()
        {
            var job = CreateJobObject(IntPtr.Zero, null);
            var info = new byte[IntPtr.Size == 8 ? 144 : 112];  // JOBOBJECT_EXTENDED_LIMIT_INFORMATION
            BitConverter.GetBytes(0x2000).CopyTo(info, 16);     // JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            SetInformationJobObject(job, 9, info, info.Length);
            return job;
        }

        [DllImport("kernel32.dll", CharSet = CharSet.Unicode)] static extern IntPtr CreateJobObject(IntPtr security, string name);
        [DllImport("kernel32.dll")] static extern bool SetInformationJobObject(IntPtr job, int kind, byte[] info, int size);
        [DllImport("kernel32.dll")] static extern bool AssignProcessToJobObject(IntPtr job, IntPtr process);
    }

    /// <summary>Keeps Windows from going to sleep while there is work.</summary>
    static class Awake
    {
        public static void Set(bool on) { SetThreadExecutionState(on ? 0x80000001u : 0x80000000u); }
        [DllImport("kernel32.dll")] static extern uint SetThreadExecutionState(uint flags);
    }

    static class Json
    {
        // a new one for every call: several threads use this at once
        static JavaScriptSerializer Serializer { get { return new JavaScriptSerializer { MaxJsonLength = int.MaxValue }; } }

        public static Dictionary<string, object> Object(string text)
        {
            return (Dictionary<string, object>)Serializer.DeserializeObject(text);
        }
        public static object[] Array(string text) { return (object[])Serializer.DeserializeObject(text); }
        public static T Read<T>(string text) { return Serializer.Deserialize<T>(text); }
        public static string Write(object value) { return Serializer.Serialize(value); }

        public static string Text(this object o, string key)
        {
            object v;
            return o is IDictionary<string, object> d && d.TryGetValue(key, out v) && v != null ? Convert.ToString(v, CultureInfo.InvariantCulture) : "";
        }
        public static double Number(this object o, string key, double otherwise = 0)
        {
            double v;
            return double.TryParse(o.Text(key), NumberStyles.Float, CultureInfo.InvariantCulture, out v) ? v : otherwise;
        }
        public static object Child(this object o, string key)
        {
            object v;
            return o is IDictionary<string, object> d && d.TryGetValue(key, out v) ? v : null;
        }
        public static IEnumerable<object> List(this object o, string key)
        {
            return (o.Child(key) as IEnumerable)?.Cast<object>() ?? Enumerable.Empty<object>();
        }
    }
}
