using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Runtime.InteropServices;
using System.Text;
using System.Text.RegularExpressions;

namespace Overhead
{
    /// <summary>Saved as numbers, so new ones go to the end. Encoding comes between Ready and Finishing.</summary>
    public enum Stage { Waiting, Preparing, Ready, Finishing, Done, Skipped, Failed, Encoding }

    /// <summary>One film or episode on its way to ceiling sound. Saved to disk after every step.</summary>
    public class Job
    {
        public string Id { get; set; }
        public string Source { get; set; }
        public string Below { get; set; } = "";     // subfolders for the new film, if new films go to a folder of their own
        public long SourceBytes { get; set; }
        public int WantedTrack { get; set; } = -1;  // the user's choice, or -1
        public int Track { get; set; } = -1;        // the track being converted
        public string TrackText { get; set; } = "";
        public string Language { get; set; } = "";
        public Stage Stage { get; set; }
        public string Note { get; set; } = "";
        public List<string> Remarks { get; set; } = new List<string>();
        public double Seconds { get; set; }         // length of the finished sound
        public string Master { get; set; } = "";    // NAME.atmos, the first of the three files of a master
        public string Output { get; set; } = "";
        public string Part { get; set; } = "";      // the new film while it is written
        public double SyncMs { get; set; }
        public string[] Probe { get; set; }         // how the first half opened the original, for the second half
        public double Limit { get; set; }
        public int[] Astray { get; set; } = { };    // stream numbers of tracks that stay out of the new film
        public Dictionary<string, string> Retimed { get; set; } = new Dictionary<string, string>();  // filters for subtitle tracks, by stream number
        public DateTime Added { get; set; }

        [System.Web.Script.Serialization.ScriptIgnore] public double Progress { get; set; }
        [System.Web.Script.Serialization.ScriptIgnore] public long Room { get; set; }  // bytes the next step needs, if the drive was too full for it
        [System.Web.Script.Serialization.ScriptIgnore] public DateTime Later { get; set; }  // not before this moment, because a drive is away
        [System.Web.Script.Serialization.ScriptIgnore] public int Frozen { get; set; }  // how many times in a row a helper program froze
        [System.Web.Script.Serialization.ScriptIgnore] public int Spoiled { get; set; }  // how many times its DTS:X track came out wrong

        public string Name { get { return Path.GetFileNameWithoutExtension(Source); } }
        /// <summary>The file of the master that holds its 12 channels.</summary>
        public string Sound { get { return Master + ".audio"; } }
    }

    public class Settings
    {
        public string WorkFolder { get; set; } = "";
        public string OutputFolder { get; set; } = "";  // empty: next to the original
        public string Language { get; set; } = "";
        public double Strength { get; set; } = 1;
        public string LiveFrom { get; set; } = "";
        public string LiveTo { get; set; } = "";
        /// <summary>
        /// VLC's audio delay for films that play through Overhead, in milliseconds. Below zero the picture waits: Overhead holds
        /// the sound for about 45 ms, and on both sides of it Windows collects sound for 10 to 20 ms.
        /// </summary>
        public int FilmDelay { get; set; } = -70;

        const string Name = "Overhead settings.json";
        public static string Beside = Path.Combine(AppDomain.CurrentDomain.BaseDirectory, Name), Own = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "Overhead", Name);

        /// <summary>The settings stand next to this program. If nothing can be written there, as in C:\Program Files, they stand in a folder of the user's own.</summary>
        static string Place()
        {
            try { using (new FileStream(Beside + "." + System.Diagnostics.Process.GetCurrentProcess().Id, FileMode.Create, FileAccess.Write, FileShare.None, 1, FileOptions.DeleteOnClose)) return Beside; }
            catch (Exception e) when (e is IOException || e is UnauthorizedAccessException) { return Own; }
        }

        public static Settings Load()
        {
            Settings s = null;
            foreach (var file in new[] { Place(), Beside }.Distinct())
                try { if (s == null && File.Exists(file)) s = Json.Read<Settings>(Store.Read(file)); } catch (Exception) { }  // unreadable: start fresh
            s = s ?? new Settings();
            if (!Tools.Full.IsMatch(s.WorkFolder ?? "")) s.WorkFolder = Usual;
            if (!Tools.Full.IsMatch(s.OutputFolder ?? "")) s.OutputFolder = "";
            if (string.IsNullOrEmpty(s.Language)) s.Language = Languages.Mine;
            return s;
        }

        public void Save()
        {
            var place = Place();
            Directory.CreateDirectory(Path.GetDirectoryName(place));
            Store.WriteSafely(place, Json.Write(this));
        }

        /// <summary>The work folder, as long as nobody has chosen another one.</summary>
        public static string Usual
        {
            get
            {
                return UsualIn(Environment.GetFolderPath(Environment.SpecialFolder.MyVideos), Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
                               new[] { "OneDrive", "OneDriveConsumer", "OneDriveCommercial" }.Select(Environment.GetEnvironmentVariable).ToArray());
            }
        }

        /// <param name="videos">The user's folder for videos, or nothing if there is none.</param>
        /// <param name="clouds">Folders that OneDrive copies into the cloud. Sound of many gigabytes has no business there.</param>
        public static string UsualIn(string videos, string local, string[] clouds)
        {
            bool copied = clouds.Any(c => !string.IsNullOrEmpty(c) && (videos + "\\").StartsWith(c.TrimEnd('\\') + "\\", StringComparison.OrdinalIgnoreCase));
            return Path.Combine(videos.Length == 0 || copied ? local : videos, "Overhead");
        }
    }

    /// <summary>The work folder: the list of films, and what is made of each on its way to a new film.</summary>
    public class Store
    {
        public static readonly string[] Extensions =
            { ".mkv", ".mp4", ".m4v", ".mov", ".avi", ".ts", ".m2ts", ".mts", ".mpg", ".mpeg", ".vob", ".wmv", ".asf", ".webm", ".flv", ".ogm", ".divx", ".mka" };
        /// <summary>What the name of a new film ends with. Windows allows no colon there.</summary>
        public const string Suffix = " - DTS-X upmix";
        const string Older = " - Atmos upmix";  // up to version 1.2, films could also go through Dolby's encoder
        /// <summary>A master is three files: the sound, where each channel plays, and the one that names the other two. Without that one the encoder finds no master.</summary>
        static readonly string[] Parts = { ".audio", ".metadata", "" };

        public readonly string Folder;
        readonly string jobs, history;
        readonly List<Job> all = new List<Job>();
        readonly Dictionary<string, string> converted = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);  // original and new film
        readonly FileStream claim;

        public Store(string folder)
        {
            Folder = folder;
            jobs = Path.Combine(folder, "Jobs");
            history = Path.Combine(jobs, "converted.txt");
            Directory.CreateDirectory(jobs);
            try { claim = new FileStream(Path.Combine(jobs, "in use"), FileMode.OpenOrCreate, FileAccess.ReadWrite, FileShare.None, 1, FileOptions.DeleteOnClose); }
            catch (IOException) { throw new UserError("Overhead is already running with this work folder."); }
            try { Load(); }
            catch (Exception) { claim.Dispose(); throw; }  // so that it can be tried again
        }

        void Load()
        {
            foreach (var file in Directory.GetFiles(jobs, "*.json"))
            {
                // If another program will not let go of it, not to start is better than to lose a film and delete its master.
                var text = Read(file);
                try
                {
                    var job = Json.Read<Job>(text);
                    if (job?.Source != null && job.Id == Path.GetFileNameWithoutExtension(file)) all.Add(job);
                }
                catch (Exception) { }  // a damaged job file costs one job, not the app
            }
            all.Sort((a, b) => a.Added.CompareTo(b.Added));
            // The work folder may have been moved, or its drive has another letter now.
            foreach (var job in all.Where(j => j.Master.Length > 0)) job.Master = Path.Combine(FolderOf(job), Path.GetFileName(job.Master));
            if (File.Exists(history))
                foreach (var line in Read(history).Split('\n').Select(l => l.TrimEnd('\r').Split('\t')).Where(l => l.Length == 2)) converted[line[0]] = line[1];
            foreach (var job in all)
            {
                // The app was closed, or the PC went down, in the middle of a step: take that step again.
                if (job.Stage == Stage.Preparing) job.Stage = Stage.Waiting;
                if (job.Stage == Stage.Encoding) job.Stage = Stage.Ready;
                // A new film gets its name last, after all checks. If it is there, only the note about it was missing.
                if (job.Stage == Stage.Finishing) job.Stage = job.Output.Length > 0 && File.Exists(job.Output) ? Stage.Done : Stage.Ready;
                if (Lost(job)) job.Stage = Stage.Waiting;
                if (!MediaFile.Ours(job.Probe)) job.Probe = null;  // then the film is looked at anew
                if (job.Stage == Stage.Waiting || job.Stage == Stage.Ready) job.Note = "";  // what it waited for may have changed, and it is looked at again
                job.Remarks.RemoveAll(r => r.Contains("Dolby Media Encoder") || r.StartsWith("Dolby's file has"));  // advice of older versions. There is no such choice any more.
            }
            // What this app wrote and nobody needs any more. Try again may need the rest.
            foreach (var folder in Directory.GetDirectories(jobs).Where(f => Regex.IsMatch(Path.GetFileName(f), "^~[a-z2-9]{5}$")))
            {
                var id = Path.GetFileName(folder).Substring(1);
                Encoder.Forget(id);
                Clear(folder, all.Any(j => j.Id == id && (j.Stage == Stage.Ready || j.Stage == Stage.Failed)));
            }
            foreach (var job in all) DeletePart(job);
            TidyUp();
        }

        /// <summary>
        /// Up to version 1.2, films could also go through Dolby's encoder. What this app wrote for that goes, for it is large and of no use any more.
        /// What the encoder made took the user some work. So it stays, and its folder with it. Returns how many of the large files are still open somewhere.
        /// </summary>
        int TidyUp()
        {
            int open = 0;
            string masters = Path.Combine(Folder, "1 Ready for Dolby"), results = Path.Combine(Folder, "2 From Dolby");
            const string Master = @" ~[a-z2-9]{5}( \d+)?\.(atmos(\.audio|\.metadata)?|wav(\.part)?)$";
            Action<string, string> tidy = (folder, ours) =>
            {
                if (!Directory.Exists(folder)) return;
                try
                {
                    foreach (var file in Directory.GetFiles(folder).Where(f => Regex.IsMatch(Path.GetFileName(f), ours)))
                    {
                        DeleteQuietly(file);
                        if (Regex.IsMatch(file, @"\.(audio|wav|wav\.part|mka)$") && File.Exists(file)) open++;
                    }
                    if (folder != jobs && !Directory.EnumerateFileSystemEntries(folder).Any()) Directory.Delete(folder);
                }
                catch (Exception e) when (e is IOException || e is UnauthorizedAccessException) { }  // it does no harm there
            };
            tidy(jobs, Master + @"|^[a-z2-9]{5}\.mka$|^removed\.txt$");
            tidy(masters, Master);
            tidy(Path.Combine(results, "Not usable"), "^$");
            tidy(results, "^$");
            return open;
        }

        public void Close() { claim.Dispose(); }

        /// <summary>Whether the work folder is there now. If somebody deleted its subfolder, that is made again.</summary>
        public bool Reachable()
        {
            if (!Directory.Exists(Folder)) return false;
            try { Directory.CreateDirectory(jobs); return true; }
            catch (Exception e) when (e is IOException || e is UnauthorizedAccessException) { return false; }
        }

        /// <summary>Whether a folder is a work folder of this app, not just any folder that holds something.</summary>
        public static bool Is(string folder)
        {
            var jobs = Path.Combine(folder, "Jobs");
            if (!Directory.Exists(jobs)) return false;
            if (Directory.Exists(Path.Combine(folder, "1 Ready for Dolby"))) return true;  // of an older version
            var names = Directory.EnumerateFileSystemEntries(jobs).Select(Path.GetFileName).ToList();
            return names.Count == 0 || names.Any(n => Regex.IsMatch(n, @"^(in use|converted\.txt|removed\.txt|~[a-z2-9]{5}|[a-z2-9]{5}\.json)$"));
        }

        public List<Job> Jobs { get { lock (all) return all.ToList(); } }

        /// <summary>Disc folders that were left out when folders were added. Their files are parts of films, menus and extras.</summary>
        public int Discs { get; set; }

        /// <summary>
        /// Adds a file, or every film and episode in a folder. Returns how many are new. Films in a folder that
        /// were converted before are left alone, so a whole library can be dropped in again and again.
        /// </summary>
        public int Add(string path, int track = -1)
        {
            bool folder = Directory.Exists(path);
            IEnumerable<string> files = new[] { path };
            if (folder)
                files = Walk(path, Wanted).Where(f => Extensions.Contains(Path.GetExtension(f).ToLowerInvariant())).OrderBy(f => f, StringComparer.CurrentCultureIgnoreCase);
            int count = 0;
            foreach (var file in files)
            {
                if (new[] { Suffix, Older }.Any(Path.GetFileNameWithoutExtension(file).Contains)) continue;  // made by this app
                var before = NewFilm(file);
                if (folder && before != null) continue;
                lock (all)
                {
                    if (all.Any(j => Same(j, file) && j.Stage != Stage.Skipped && (j.Stage != Stage.Done || Kept(j.Output)))) continue;
                    var job = new Job { Id = NewId(), Source = file, WantedTrack = track, Added = DateTime.Now };
                    job.Below = all.Where(j => Same(j, file)).Select(j => j.Below).FirstOrDefault() ?? "";  // a single episode goes back to its show
                    all.RemoveAll(j => Same(j, file) && Forget(j));
                    if (folder) job.Below = Path.Combine(Path.GetFileName(path.TrimEnd('\\')), Path.GetDirectoryName(file).Substring(path.TrimEnd('\\').Length).Trim('\\'));
                    if (before != null && track < 0) LeaveAlone(job, before);
                    all.Add(job);
                    Save(job);
                    count++;
                }
            }
            return count;
        }

        static void LeaveAlone(Job job, string made)
        {
            job.Stage = Stage.Skipped;
            job.Note = "Converted before: " + made + ". Other track converts it again.";
        }

        static bool Same(Job job, string file) { return job.Source.Equals(file, StringComparison.OrdinalIgnoreCase); }

        /// <summary>Whether a new film is still there, or its drive is away.</summary>
        static bool Kept(string film)
        {
            try { return File.Exists(film) || !Directory.Exists(Path.GetPathRoot(film)); }
            catch (ArgumentException) { return false; }  // a damaged entry that names no file
        }

        /// <summary>The film this app made from a file before, if it is still there.</summary>
        string NewFilm(string file)
        {
            string made;
            lock (all) converted.TryGetValue(file, out made);
            if (made != null && Kept(made)) return made;
            var beside = Path.Combine(Path.GetDirectoryName(file), Path.GetFileNameWithoutExtension(file));
            return new[] { Suffix + ".mkv", Suffix + ".mka", Older + ".mkv", Older + ".mp4", Older + ".mka" }.Select(e => beside + e).FirstOrDefault(File.Exists);
        }

        /// <summary>Remembers where the new film is, so that its original is left alone from now on.</summary>
        public void Remember(Job job)
        {
            lock (all) converted[job.Source] = job.Output;
            try { File.AppendAllText(history, "\r\n" + job.Source + "\t" + job.Output); }
            catch (IOException) { }  // costs no more than converting a film twice
        }

        /// <summary>
        /// Moves the list of another work folder here. What was begun there is made again: that takes minutes, and nobody has to do anything for it.
        /// settle: writes down that the next start has to look here. The old list goes only after that. Whatever fails before, it is still complete.
        /// This folder may hold an older list: its drive was away when that was moved from here, or it vanished while the list was moved here.
        /// </summary>
        public void TakeOver(Store old, Action settle)
        {
            var theirs = old.Jobs;
            // Nobody looks into the old folder any more, so none of the large files may stay there.
            foreach (var job in theirs)
            {
                old.Discard(job);
                if (!old.Lost(job)) continue;
                job.Stage = Stage.Waiting;  // here, for the change may still be refused
                job.Note = "";
                job.Room = 0;
            }
            int open = theirs.Count(j => j.Master.Length > 0 && (File.Exists(j.Sound) || File.Exists(old.TrackOf(j)))) + old.TidyUp();
            if (open > 0)
                throw new UserError("Another program still uses the new sound of " + (open == 1 ? "1 film" : open + " films") + " in the old work folder. Close that program, then change the folder.");
            // For these films an entry counts, even if the other list has made them: its own list knows of a new film as well, or the other one still has an entry too.
            var wantedHere = new HashSet<string>(converted.Keys.Concat(theirs.Where(j => j.Stage != Stage.Skipped).Select(j => j.Source)), StringComparer.OrdinalIgnoreCase);
            var wantedThere = new HashSet<string>(old.converted.Keys.Concat(Jobs.Where(j => j.Stage != Stage.Skipped).Select(j => j.Source)), StringComparer.OrdinalIgnoreCase);
            var more = old.converted.Where(p => !converted.ContainsKey(p.Key)).ToList();
            var were = theirs.Select(j => new { Job = j, File = old.FileOf(j), j.Id, j.Master, j.Note, j.Stage, j.Room, j.Below }).ToList();
            var come = new List<Job>();
            lock (all)
                try
                {
                    foreach (var pair in more) converted[pair.Key] = pair.Value;
                    foreach (var job in theirs)
                    {
                        if (all.Any(j => Same(j, job.Source) && !GivesWay(j, job))) continue;
                        if (job.Below.Length == 0) job.Below = all.Where(j => Same(j, job.Source)).Select(j => j.Below).FirstOrDefault() ?? "";  // a single episode goes back to its show
                        all.RemoveAll(j => Same(j, job.Source) && Forget(j));
                        if (all.Any(j => j.Id == job.Id)) job.Id = NewId();
                        job.Master = "";
                        if (job.Room > 0) job.Note = "";
                        job.Room = 0;  // that was about the old drive
                        come.Add(job);
                        all.Add(job);
                        Save(job);
                    }
                    // What still waits on one list may have been done by the other one, and taken off it. If that new film cannot be seen, it is made again.
                    foreach (var job in all.Where(j => j.WantedTrack < 0 && (j.Stage == Stage.Waiting || j.Stage == Stage.Ready)))
                        if (!(come.Contains(job) ? wantedThere : wantedHere).Contains(job.Source) && converted.TryGetValue(job.Source, out string film) && File.Exists(film))
                        {
                            Discard(job);
                            LeaveAlone(job, film);
                            Save(job);
                        }
                    // Only now, so that a second try after a failure ends the same way. And all or nothing, for nobody would notice what is missing there.
                    if (more.Count > 0) WriteSafely(history, string.Concat(converted.Select(p => "\r\n" + p.Key + "\t" + p.Value)));
                    settle();
                }
                catch (Exception e)
                {
                    foreach (var file in come.Select(FileOf)) { DeleteQuietly(file); DeleteQuietly(file + ".new"); }
                    foreach (var w in were) { w.Job.Id = w.Id; w.Job.Master = w.Master; w.Job.Note = w.Note; w.Job.Stage = w.Stage; w.Job.Room = w.Room; w.Job.Below = w.Below; }
                    throw new UserError("The list of films cannot be moved to " + Folder + " (" + e.Message.TrimEnd('.') + "). So the work folder stays where it was.");
                }
            foreach (var w in were) DeleteQuietly(w.File);  // its drive may be away
        }

        /// <summary>
        /// Whether the entry for a film here gives way to one that comes from another list. As a rule it stays, with all that has come of it. But what
        /// is done there need not be done again. And a film that is still wanted there goes on, if its new film from here has been deleted, if this
        /// entry has come to nothing, or if a sound track was chosen there that this entry does not have.
        /// </summary>
        bool GivesWay(Job here, Job comes)
        {
            if (comes.Stage == Stage.Failed || comes.Stage == Stage.Skipped) return false;
            if (comes.Stage == Stage.Done) return here.Stage != Stage.Done;
            if (here.Stage == Stage.Done && !Kept(here.Output)) return true;
            if (here.Stage == Stage.Skipped && NewFilm(here.Source) == null) return true;
            if (here.Stage == Stage.Failed) return here.WantedTrack < 0 || comes.WantedTrack >= 0;  // a chosen sound track is not to be lost, whatever has gone wrong with it
            return comes.WantedTrack >= 0 && comes.WantedTrack != here.WantedTrack && comes.WantedTrack != here.Track;
        }

        /// <summary>Whether to look for films in a folder: not in what was thrown away, in what this app keeps for itself, or in parts of discs.</summary>
        bool Wanted(string folder)
        {
            var name = Path.GetFileName(folder.TrimEnd('\\'));
            if (Regex.IsMatch(name, @"^(\$RECYCLE\.BIN|#recycle|@Recycle|\.Trash.*|System Volume Information)$", RegexOptions.IgnoreCase)) return false;
            if (folder.TrimEnd('\\').Equals(Folder.TrimEnd('\\'), StringComparison.OrdinalIgnoreCase)) return false;
            if (!Regex.IsMatch(name, "^(BDMV|VIDEO_TS)$", RegexOptions.IgnoreCase)) return true;
            Discs++;
            return false;
        }

        /// <summary>All files in a folder and in the folders below it, as far as they may be read.</summary>
        static IEnumerable<string> Walk(string folder, Func<string, bool> wanted)
        {
            if (!wanted(folder)) yield break;
            string[] files, folders;
            try { files = Directory.GetFiles(folder); folders = Directory.GetDirectories(folder); }
            catch (Exception e) when (e is UnauthorizedAccessException || e is IOException) { yield break; }  // not ours to read
            foreach (var f in files) yield return f;
            foreach (var d in folders) foreach (var f in Walk(d, wanted)) yield return f;
        }

        string NewId()
        {
            const string signs = "abcdefghjkmnpqrstuvwxyz23456789";
            var random = new Random();
            for (; ; )
            {
                var id = new string(Enumerable.Range(0, 5).Select(_ => signs[random.Next(signs.Length)]).ToArray());
                if (all.All(j => j.Id != id)) return id;
            }
        }

        string FileOf(Job job) { return Path.Combine(jobs, job.Id + ".json"); }
        public void Save(Job job) { WriteSafely(FileOf(job), Json.Write(job)); }

        /// <summary>Starts a job from the beginning with the sound track the user picked.</summary>
        public void Restart(Job job, int track)
        {
            Forget(job);
            job.Id = NewId();  // so that what was made of the old track can never be taken for the new one, if another program still holds it
            job.Master = "";
            job.WantedTrack = track;
            job.TrackText = job.Output = "";
            job.Remarks.Clear();
            job.Note = "";
            job.Later = default(DateTime);
            job.Stage = Stage.Waiting;
            job.Room = job.Frozen = job.Spoiled = 0;
            Save(job);
        }

        /// <summary>Takes a job off the list. The original and finished films stay; what was made on the way goes.</summary>
        public void Remove(Job job) { lock (all) if (Forget(job)) all.Remove(job); }

        bool Forget(Job job)
        {
            File.Delete(FileOf(job));
            Discard(job);
            DeletePart(job);
            return true;
        }

        public void DeleteMaster(Job job)
        {
            // Only ever the files this app wrote for this job.
            if (job.Master.Length == 0 || !job.Master.StartsWith(FolderOf(job) + "\\", StringComparison.OrdinalIgnoreCase)) return;
            foreach (var part in Parts.Reverse()) { DeleteQuietly(job.Master + part); DeleteQuietly(Draft(job) + part); }
            Clear(FolderOf(job), true);
        }

        // ---- the folder of a film on its way ---------------------------------

        const string Drafts = "draft", Results = "out";

        /// <summary>For everything that becomes a film's DTS:X track.</summary>
        public string FolderOf(Job job) { return Path.Combine(jobs, "~" + job.Id); }

        /// <summary>A film's DTS:X track after it was compared with its master.</summary>
        public string TrackOf(Job job) { return Path.Combine(FolderOf(job), "checked.mka"); }

        /// <summary>
        /// Clears such a folder. half: only what a step that did not get to its end has left there. The encoder may write into one of the folders
        /// below, and it is somebody else's program. So this never goes deeper, and if that folder has become a link, only the link is deleted.
        /// </summary>
        static void Clear(string folder, bool half)
        {
            foreach (var f in new[] { Path.Combine(folder, Drafts), Path.Combine(folder, Results), folder })
                try
                {
                    if ((f != folder || !half) && (File.GetAttributes(f) & FileAttributes.ReparsePoint) == 0) foreach (var file in Directory.GetFiles(f)) DeleteQuietly(file);
                    Directory.Delete(f);  // only if it is empty
                }
                catch (Exception e) when (e is IOException || e is UnauthorizedAccessException) { }
        }

        /// <summary>Takes a DTS:X track that was compared out of reach of the program that made it. The master has served its purpose.</summary>
        public void Accept(Job job)
        {
            var made = Path.Combine(FolderOf(job), Results, Encoder.Result);
            Settle(made);
            DeleteQuietly(TrackOf(job));
            Rename(made, TrackOf(job));
            DeleteMaster(job);
        }

        /// <summary>Deletes a DTS:X track that is not finished, or was not accepted. The master stays.</summary>
        public void Sweep(Job job) { Clear(FolderOf(job), true); }

        /// <summary>Deletes what was made for a job so far.</summary>
        public void Discard(Job job)
        {
            DeleteMaster(job);
            Clear(FolderOf(job), false);
        }

        /// <summary>Gives a job back its place among those that wait, because what was made for it is gone or of no use now.</summary>
        public void Again(Job job)
        {
            Discard(job);
            job.Stage = Stage.Waiting;
            job.Note = "";
            job.Room = 0;
            Save(job);
        }

        /// <summary>Deletes a new film that is not complete. After a power cut, one can be left. If its drive is away now, the next start gets it.</summary>
        public static void DeletePart(Job job)
        {
            if (!job.Part.EndsWith("." + job.Id + ".part")) return;  // only ever what this app wrote for this job
            try { File.Delete(job.Part); job.Part = ""; }
            catch (Exception e) when (e is IOException || e is UnauthorizedAccessException) { }
        }

        public static void DeleteQuietly(string file)
        {
            try { File.Delete(file); }
            catch (Exception e) when (e is IOException || e is UnauthorizedAccessException) { }  // still open somewhere: next start gets it
        }

        /// <summary>A new name for a job's master.</summary>
        public string MasterPath(Job job)
        {
            string name = Path.Combine(FolderOf(job), "sound"), path = name + ".atmos";
            for (int i = 2; Parts.Any(p => File.Exists(path + p)); i++) path = name + " " + i + ".atmos";  // another program may still hold an old one
            return path;
        }

        /// <summary>Where a job's master is written. Only when it is complete does it get its place.</summary>
        public string Draft(Job job) { return Path.Combine(FolderOf(job), Drafts, Path.GetFileName(job.Master)); }

        /// <summary>Gives a complete master its place, where the encoder looks for it.</summary>
        public void Publish(Job job)
        {
            foreach (var part in Parts)
            {
                Settle(Draft(job) + part);
                Rename(Draft(job) + part, job.Master + part);
            }
        }

        /// <summary>Whether a job's master is there with all its files.</summary>
        public bool Whole(Job job) { return job.Master.Length > 0 && Parts.All(p => File.Exists(job.Master + p)); }

        /// <summary>Whether a film can go on where it stands: there is its master, or already the track that was made of it.</summary>
        public bool Halfway(Job job) { return job.Master.Length > 0 && (Whole(job) || File.Exists(TrackOf(job))); }

        /// <summary>Whether a film is on its way, but nothing is there of what was made for it.</summary>
        bool Lost(Job job) { return job.Stage == Stage.Ready && !Halfway(job); }

        /// <summary>A path that does not exist yet. Nothing is ever overwritten.</summary>
        public static string Free(string path)
        {
            var folder = Path.GetDirectoryName(path);
            var name = Path.GetFileNameWithoutExtension(path);
            for (int i = 2; File.Exists(path) || Directory.Exists(path); i++) path = Path.Combine(folder, name + " " + i + Path.GetExtension(path));
            return path;
        }

        /// <summary>Reads a small file. Another program, such as a backup, may hold it for a moment.</summary>
        public static string Read(string path)
        {
            for (int i = 0; ; i++)
                try { return File.ReadAllText(path); }
                catch (IOException) when (i < 30) { System.Threading.Thread.Sleep(100); }
        }

        /// <summary>Writes a small file so that a crash at any moment leaves either the old or the new text.</summary>
        public static void WriteSafely(string path, string text)
        {
            var fresh = path + ".new";
            var bytes = new UTF8Encoding(false).GetBytes(text);
            using (var file = new FileStream(fresh, FileMode.Create, FileAccess.Write, FileShare.Read))
            {
                file.Write(bytes, 0, bytes.Length);
                file.Flush(true);  // all the way to the drive. Opened once more for that, it could be in use: the window would wait.
            }
            for (int i = 0; !MoveFileEx(fresh, path, 9); i++)  // replace, and wait for the drive
            {
                if (i == 10) throw new IOException(path + " cannot be written: " + new System.ComponentModel.Win32Exception().Message);
                System.Threading.Thread.Sleep(100);  // a virus scanner looks at every new file for a moment
            }
        }

        /// <summary>Waits until a file is really on the drive. After a power cut it could be full of zeros otherwise.</summary>
        public static void Settle(string path)
        {
            Patiently(() => { using (var file = new FileStream(path, FileMode.Open, FileAccess.ReadWrite, FileShare.ReadWrite | FileShare.Delete)) file.Flush(true); });
        }

        /// <summary>Gives a finished file its final name.</summary>
        public static void Rename(string from, string to) { Patiently(() => File.Move(from, to)); }

        /// <summary>A virus scanner or a backup can hold a new file for a while. This waits for it, up to a minute.</summary>
        static void Patiently(Action action)
        {
            for (int i = 0; ; i++)
                try { action(); return; }
                catch (IOException e) when (i < 240 && (e.HResult & 0xFFFF) == 32) { System.Threading.Thread.Sleep(250); }  // in use by another program
        }

        /// <summary>The drive that a folder is on, as far as its path says it. Tests put small drives in the place of this and the next one.</summary>
        public static Func<string, string> Drive = Path.GetPathRoot;

        /// <summary>Free space where a folder is or will be. A drive that does not tell counts as empty.</summary>
        public static Func<string, long> FreeBytes = folder =>
        {
            while (!Directory.Exists(folder) && Path.GetDirectoryName(folder) != null) folder = Path.GetDirectoryName(folder);
            long free, size, total;
            return GetDiskFreeSpaceEx(folder.TrimEnd('\\') + "\\", out free, out size, out total) ? free : long.MaxValue;
        };

        public static bool SameDrive(string a, string b) { return string.Equals(Drive(a), Drive(b), StringComparison.OrdinalIgnoreCase); }

        [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)] static extern bool MoveFileEx(string from, string to, int flags);
        [DllImport("kernel32.dll", CharSet = CharSet.Unicode)] static extern bool GetDiskFreeSpaceEx(string folder, out long free, out long size, out long total);
    }
}
