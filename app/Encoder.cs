using System;
using System.Collections.Generic;
using System.ComponentModel;
using System.Diagnostics;
using System.Globalization;
using System.IO;
using System.IO.Pipes;
using System.Linq;
using System.Runtime.InteropServices;
using System.Security.AccessControl;
using System.Security.Cryptography;
using System.Security.Principal;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading;
using System.Threading.Tasks;

namespace Overhead
{
    /// <summary>The encoder for DTS:X cannot run here at all. Nothing is wrong with the film, and the next one would fare no better.</summary>
    class NoEncoder : Exception
    {
        public NoEncoder(string message) : base(message) { }
    }

    /// <summary>The encoder for DTS:X failed, or what it made is not right. Another try can help.</summary>
    class BadEncode : Exception
    {
        public BadEncode(string message) : base(message) { }
    }

    /// <summary>
    /// Runs harlettizer, the encoder that turns a master into a DTS:X track. It is somebody else's program, and it need not be trusted:
    /// it runs in what Windows calls an app container. There it has no network, it can read none of the user's files but the master, it
    /// can write only into one empty folder, and it cannot start other programs or reach the clipboard. Whatever it makes is checked afterwards.
    /// </summary>
    public static class Encoder
    {
        // The program file and its SHA-256. For another version, change the sum and the number, run tests/test_dtsx.py, and listen to a film.
        // Tests put other programs in its place, which fail in all the ways that this one never showed.
        public static string Exe = Path.Combine(AppDomain.CurrentDomain.BaseDirectory, "harlettizer", "harlettizer.exe");
        public static string Sum = "93700DE79C9847196E72D013A6E6FF246218F60E087EC4B3A95F59C820468C86";
        const string Version = "0.2.0", Page = "https://github.com/harletty/harlettizer/releases/tag/v" + Version;

        /// <summary>The name of the file that it makes, in the folder "out".</summary>
        public const string Result = "sound.mka";

        /// <summary>What keeps the encoder from working at all, in words for the user, or null. A quick look. The program file itself is checked before every run.</summary>
        public static string Trouble(string folder)
        {
            if (!File.Exists(Exe))
                return "harlettizer is missing, the free program that makes the DTS:X track. Get version " + Version + " from " + Page + " and put harlettizer.exe into the folder " + Path.GetDirectoryName(Exe) + ". Then the work goes on by itself. If a virus scanner took it away, put it back from there.";
            try
            {
                // Without rights on files, there is no lock.
                var drive = new DriveInfo(Path.GetPathRoot(folder));
                if (drive.DriveType != DriveType.Network && Regex.IsMatch(drive.DriveFormat, "^(NTFS|ReFS)$", RegexOptions.IgnoreCase)) return null;
            }
            catch (ArgumentException) { }  // the folder of a server
            return "For DTS:X, the work folder has to be on a drive of this PC with the file system NTFS. Choose another work folder in Settings.";
        }

        /// <summary>Encodes a master (NAME.atmos) in the folder room, and returns the path of what came out. id: the job, which gives the container its name.</summary>
        public static string Run(string room, string master, string id, CancellationToken stop, Action<double> progress)
        {
            var before = Trouble(room);
            if (before != null) throw new NoEncoder(before);
            var into = Path.Combine(room, "out");
            var made = Path.Combine(into, Result);
            Directory.CreateDirectory(into);
            File.Delete(made);  // from a run that was cut short
            var name = Name(id);
            var sid = IntPtr.Zero;
            try
            {
                int code = CreateAppContainerProfile(name, name, "Overhead's encoder", IntPtr.Zero, 0, out sid);
                if (code == AlreadyThere) code = DeriveAppContainerSidFromAppContainerName(name, out sid);  // from a run that was cut short
                if (code != 0) throw new NoEncoder("Windows does not let Overhead lock up the encoder for DTS:X (code 0x" + code.ToString("X8") + "), so it was not started.");
                Allow(room, sid, FileSystemRights.ReadAndExecute);
                Allow(into, sid, FileSystemRights.Modify);
                using (var file = new FileStream(Exe, FileMode.Open, FileAccess.Read, FileShare.Read))  // nobody can exchange it while it is open
                {
                    using (var sum = SHA256.Create())
                        if (BitConverter.ToString(sum.ComputeHash(file)).Replace("-", "") != Sum)
                            throw new NoEncoder("harlettizer.exe is not the version that Overhead was tested with (" + Version + "), or it is damaged. So it was not started. Get it again from " + Page + " and put it into the folder " + Path.GetDirectoryName(Exe) + ".");
                    Work(new[] { "dts", master, "--out", @"out\" + Result, "--progress" }, room, into, sid, stop, progress);
                }
            }
            finally
            {
                if (sid != IntPtr.Zero) FreeSid(sid);
                DeleteAppContainerProfile(name);
            }
            if (!File.Exists(made)) throw new BadEncode("The encoder for DTS:X made no file.");
            // Overhead may read everything, so it must not follow a link that leads out of there.
            if (((File.GetAttributes(into) | File.GetAttributes(made)) & FileAttributes.ReparsePoint) != 0) throw new BadEncode("The encoder for DTS:X made a link instead of a file.");
            return made;
        }

        /// <summary>Removes what Windows keeps for a container whose run was cut short.</summary>
        public static void Forget(string id) { DeleteAppContainerProfile(Name(id)); }

        static string Name(string id) { return "Overhead.Encoder." + id; }

        /// <summary>Gives the container a right on a folder and on everything in it, now and later.</summary>
        static void Allow(string folder, IntPtr sid, FileSystemRights what)
        {
            try
            {
                var access = Directory.GetAccessControl(folder, AccessControlSections.Access);
                access.SetAccessRule(new FileSystemAccessRule(new SecurityIdentifier(sid), what, InheritanceFlags.ContainerInherit | InheritanceFlags.ObjectInherit, PropagationFlags.None, AccessControlType.Allow));
                Directory.SetAccessControl(folder, access);
            }
            catch (UnauthorizedAccessException) { throw new NoEncoder("Windows does not let Overhead decide who may read the folder " + folder + ". The encoder for DTS:X needs that. Choose another work folder in Settings."); }
        }

        static void Work(string[] args, string room, string into, IntPtr sid, CancellationToken stop, Action<double> progress)
        {
            // It gets nothing to read and one pipe to write to. These two are all that it inherits.
            using (var nothing = new AnonymousPipeServerStream(PipeDirection.Out, HandleInheritability.Inheritable))
            using (var says = new AnonymousPipeServerStream(PipeDirection.In, HandleInheritability.Inheritable))
            {
                Started info;
                using (var attributes = new Attributes(4))
                {
                    attributes.Add(0x00020009, new Capabilities { Container = sid });           // the container, with no capability at all
                    attributes.Add(0x00020002, nothing.ClientSafePipeHandle.DangerousGetHandle(), says.ClientSafePipeHandle.DangerousGetHandle());
                    attributes.Add(0x0002000E, 1);                                              // no child processes
                    attributes.Add(0x00020007, 1L << 28);                                       // nothing that has to do with windows, so no clipboard and no look at the screen
                    var start = new StartupEx();
                    start.Size = Marshal.SizeOf(typeof(StartupEx));
                    start.Flags = 0x100;                                                        // use these three
                    start.Input = nothing.ClientSafePipeHandle.DangerousGetHandle();
                    start.Output = start.Error = says.ClientSafePipeHandle.DangerousGetHandle();
                    start.Attributes = attributes.List;
                    // It gets no more than a program needs to start. The usual environment can hold names, paths and keys. Without LOCALAPPDATA, Windows starts nothing in a container.
                    var root = Environment.GetFolderPath(Environment.SpecialFolder.Windows);
                    var environment = Marshal.StringToHGlobalUni(string.Join("\0", "LOCALAPPDATA=" + into, "PATH=" + root + @"\System32", "SystemRoot=" + root, "TEMP=" + into, "TMP=" + into) + "\0\0");
                    try
                    {
                        // No console, not even one without a window: that would be another program, which it may not start.
                        const uint Suspended = 0x4, Detached = 0x8, Unicode = 0x400, Below = 0x4000, Extended = 0x80000;
                        if (!CreateProcessW(Exe, new StringBuilder(Tools.Join(new[] { Exe }.Concat(args))), IntPtr.Zero, IntPtr.Zero, true, Suspended | Detached | Unicode | Below | Extended, environment, room, ref start, out info))
                            throw new NoEncoder("The encoder for DTS:X cannot be started (" + new Win32Exception().Message.TrimEnd('.') + "). If a virus scanner blocks harlettizer.exe, allow it there.");
                    }
                    finally { Marshal.FreeHGlobal(environment); }
                }
                try
                {
                    using (var p = Process.GetProcessById(info.Id))  // it still waits, so this is it
                    {
                        nothing.DisposeLocalCopyOfClientHandle();
                        says.DisposeLocalCopyOfClientHandle();
                        ChildJob.Add(p);
                        string last = "";
                        var reading = Task.Run(() =>
                        {
                            using (var lines = new StreamReader(says, new UTF8Encoding(false)))
                                for (string line; (line = lines.ReadLine()) != null;)
                                {
                                    var percent = Regex.Match(line, @"^progress (\d+)%");
                                    if (percent.Success) progress(int.Parse(percent.Groups[1].Value, CultureInfo.InvariantCulture) / 100.0);
                                    else if (line.Trim().Length > 0 && !line.StartsWith("note:")) last = line.Trim();
                                }
                        });
                        using (stop.Register(() => Tools.Kill(p)))
                        using (var watch = new Watch(p))
                        {
                            ResumeThread(info.Thread);
                            p.WaitForExit();
                            // Another program that started at the same moment may hold the pipe open. So this does not wait for its end for ever.
                            try { reading.Wait(3000); } catch (AggregateException) { }
                            stop.ThrowIfCancellationRequested();
                            watch.Check();
                        }
                        uint code;
                        bool known = GetExitCodeProcess(info.Process, out code);
                        if (known && code == NoLibrary)
                            throw new NoEncoder("The encoder for DTS:X needs the \"Visual C++ Redistributable\" (x64), a free package from Microsoft that is missing on this PC. Install it, and the work goes on by itself.");
                        if (!known || code != 0)
                            throw new BadEncode("The encoder for DTS:X stopped (" + (last.Length > 0 && code < 0x80000000 ? Regex.Replace(last, "^(error|Error):? *", "").TrimEnd('.') : "code " + (code < 0x80000000 ? code.ToString() : "0x" + code.ToString("X8"))) + ").");
                    }
                }
                finally
                {
                    TerminateProcess(info.Process, 1);  // only if something above went wrong while it was still waiting
                    CloseHandle(info.Thread);
                    CloseHandle(info.Process);
                }
            }
        }

        // ---- what .NET does not offer ---------------------------------------

        const int AlreadyThere = unchecked((int)0x800700B7);
        const uint NoLibrary = 0xC0000135;

        /// <summary>The extras for a new process. The list keeps only pointers, so their memory has to stay until the process has started.</summary>
        sealed class Attributes : IDisposable
        {
            public readonly IntPtr List;
            readonly List<IntPtr> memory = new List<IntPtr>();

            public Attributes(int count)
            {
                var size = IntPtr.Zero;
                InitializeProcThreadAttributeList(IntPtr.Zero, count, 0, ref size);
                var list = Marshal.AllocHGlobal(size);
                memory.Add(list);
                if (!InitializeProcThreadAttributeList(list, count, 0, ref size)) throw new Win32Exception();
                List = list;
            }

            public void Add<T>(int what, T value) where T : struct { Add(what, Marshal.SizeOf(typeof(T)), at => Marshal.StructureToPtr(value, at, false)); }
            public void Add(int what, params IntPtr[] handles) { Add(what, handles.Length * IntPtr.Size, at => Marshal.Copy(handles, 0, at, handles.Length)); }

            void Add(int what, int size, Action<IntPtr> write)
            {
                var at = Marshal.AllocHGlobal(size);
                memory.Add(at);
                write(at);
                if (!UpdateProcThreadAttribute(List, 0, (IntPtr)what, at, (IntPtr)size, IntPtr.Zero, IntPtr.Zero)) throw new Win32Exception();
            }

            public void Dispose()
            {
                DeleteProcThreadAttributeList(List);
                foreach (var at in memory) Marshal.FreeHGlobal(at);
            }
        }

        [StructLayout(LayoutKind.Sequential)] struct Capabilities { public IntPtr Container, List; public uint Count, Reserved; }
        [StructLayout(LayoutKind.Sequential)]
        struct StartupEx
        {
            public int Size;
            IntPtr reserved, desktop, title;
            int x, y, width, height, columns, rows, fill;
            public int Flags;
            short show, more;
            IntPtr bytes;
            public IntPtr Input, Output, Error, Attributes;
        }
        [StructLayout(LayoutKind.Sequential)] struct Started { public IntPtr Process, Thread; public int Id, ThreadId; }

        [DllImport("userenv.dll", CharSet = CharSet.Unicode)] static extern int CreateAppContainerProfile(string name, string display, string about, IntPtr capabilities, uint count, out IntPtr sid);
        [DllImport("userenv.dll", CharSet = CharSet.Unicode)] static extern int DeriveAppContainerSidFromAppContainerName(string name, out IntPtr sid);
        [DllImport("userenv.dll", CharSet = CharSet.Unicode)] static extern int DeleteAppContainerProfile(string name);
        [DllImport("advapi32.dll")] static extern IntPtr FreeSid(IntPtr sid);
        [DllImport("kernel32.dll", SetLastError = true)] static extern bool InitializeProcThreadAttributeList(IntPtr list, int count, int flags, ref IntPtr size);
        [DllImport("kernel32.dll", SetLastError = true)] static extern bool UpdateProcThreadAttribute(IntPtr list, uint flags, IntPtr what, IntPtr value, IntPtr size, IntPtr previous, IntPtr returned);
        [DllImport("kernel32.dll")] static extern void DeleteProcThreadAttributeList(IntPtr list);
        [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        static extern bool CreateProcessW(string exe, StringBuilder line, IntPtr process, IntPtr thread, bool inherit, uint flags, IntPtr environment, string folder, ref StartupEx start, out Started info);
        [DllImport("kernel32.dll")] static extern uint ResumeThread(IntPtr thread);
        [DllImport("kernel32.dll")] static extern bool GetExitCodeProcess(IntPtr process, out uint code);
        [DllImport("kernel32.dll")] static extern bool TerminateProcess(IntPtr process, uint code);
        [DllImport("kernel32.dll")] static extern bool CloseHandle(IntPtr handle);
    }
}
