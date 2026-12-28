using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Globalization;
using System.IO;
using System.Linq;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading;

namespace Overhead
{
    /// <summary>The drive is too full for the next step of a film. It waits, and smaller films go first.</summary>
    class NoRoom : Exception
    {
        public NoRoom(string message) : base(message) { }
    }

    /// <summary>A drive or folder that a film needs is not there. The film waits for it.</summary>
    class NotThere : IOException
    {
        public readonly string Place;
        public NotThere(string place) { Place = place; }
    }

    /// <summary>
    /// The steps of a conversion. Prepare: read the film's sound and write it as a 7.1.4 master for the encoder. Encode: have a DTS:X track
    /// made of that, and check it. Finish: put the new track into a copy of the film, and check that.
    /// </summary>
    class Converter
    {
        const int Rate = 48000;
        const double BytesPerSecond = Rate * 12 * 3;  // of a master
        const int Head = 68;                // bytes in front of its sound
        const double DtsXBytesPerSecond = 1100e3;      // of the track that is made of it: as much as the loudest minute of a film took
        const double WholeDtsXBytesPerSecond = 660e3;  // the most that a whole film took. The least was 250e3.
        const double AllowMs = 25;          // the most a finished file may be off
        const double StrayMs = 50;          // how far the times of Windows Media sound can be from where its frames really are

        readonly Store store;
        readonly Settings settings;

        public Converter(Store store, Settings settings) { this.store = store; this.settings = settings; }

        // ---- room on the drives ---------------------------------------------

        const long Gigabyte = 1L << 30, Spare = 3 * Gigabyte;  // Spare stays free on every drive

        /// <summary>
        /// Free space that the work drive must have before a master is written: for that, and for the track that is made of it.
        /// others: the lengths of the films that wait for the encoder already. It has yet to make their tracks as well.
        /// </summary>
        static long RoomToPrepare(double seconds, params double[] others)
        {
            return (long)(seconds * BytesPerSecond + (seconds + others.Sum()) * DtsXBytesPerSecond) + Spare;
        }

        /// <summary>The films that the encoder has yet to work on. A film that waits for something else takes no more room here, and may wait for long.</summary>
        double[] LengthsReady() { return store.Jobs.Where(j => j.Stage == Stage.Ready && !File.Exists(store.TrackOf(j))).Select(j => j.Seconds).ToArray(); }

        /// <summary>
        /// Free space that the drive for the new film must have before a master is written. Otherwise the finished track would only lie there,
        /// and perhaps take up the very room that its film waits for. On one drive with the work folder, the track is there twice in the end.
        /// </summary>
        long RoomForFilm(Job job, long bytes)
        {
            return (long)(bytes + job.Seconds * WholeDtsXBytesPerSecond * (Store.SameDrive(Target(job), store.Folder) ? 2 : 1)) + Spare;
        }

        // A drive that is asleep, or a server that is switched off, takes long to answer. The worker would do nothing but ask it about one film after
        // the other, again and again, while films elsewhere could go on. So once a look has cost more than a second there, that drive gets a rest,
        // ten times as long. Until then its last answers count. What could not be asked waits for a later look, whichever films that is about, and
        // the oldest answer comes first. So every question has its turn. An answer is about one folder only: behind one letter there may be several disks.
        struct Answer { public long Value; public double When; }
        static Dictionary<string, T> ByPath<T>() { return new Dictionary<string, T>(StringComparer.OrdinalIgnoreCase); }
        static readonly Stopwatch Clock = Stopwatch.StartNew();          // nobody can set it back, as they can the time of day
        const double Patience = 1;                                       // seconds
        readonly Dictionary<string, Answer> answers = ByPath<Answer>();  // about a folder: the free space there. About a film: its size, or -1 if it is not there
        readonly Dictionary<string, bool> open = ByPath<bool>();         // what is still to be asked, and whether that is a film
        readonly Dictionary<string, double> spent = ByPath<double>();    // on each drive, since the last look began
        readonly Dictionary<string, double> rests = ByPath<double>();    // how long each drive is left alone

        bool Rests(string path) { return rests.TryGetValue(Store.Drive(path), out double end) && Clock.Elapsed.TotalSeconds < end; }

        /// <summary>Asks a drive now, however long that takes.</summary>
        long Ask(string path, bool film)
        {
            open.Remove(path);
            double begin = Clock.Elapsed.TotalSeconds;
            var file = film ? new FileInfo(path) : null;
            long value = !film ? Store.FreeBytes(path) : file.Exists ? file.Length : -1;
            double end = Clock.Elapsed.TotalSeconds;
            var drive = Store.Drive(path);
            spent.TryGetValue(drive, out double all);
            spent[drive] = all += end - begin;
            if (all > Patience) rests[drive] = end + Math.Min(300, 10 * all);
            answers[path] = new Answer { Value = value, When = end };
            return value;
        }

        long Free(string folder) { return Ask(folder, false); }

        /// <summary>
        /// What each of these jobs lacks room for now, in words for the user, or null. Only those are looked at that have been refused before.
        /// first: the first one that can go on is enough.
        /// </summary>
        public Dictionary<Job, string> Lacks(IEnumerable<Job> jobs, bool first)
        {
            var these = jobs.ToList();
            var ahead = new Lazy<double[]>(LengthsReady);  // once for all of them, because it looks for many files
            var asked = new HashSet<string>(StringComparer.OrdinalIgnoreCase);  // in this look
            Func<string, bool, long> last = (path, film) =>
            {
                if (!asked.Contains(path)) open[path] = film;
                return answers.TryGetValue(path, out Answer known) ? known.Value : -1;  // as long as nobody knows, there is no room
            };
            spent.Clear();
            while (true)
            {
                var lacks = new Dictionary<Job, string>();
                foreach (var job in these)
                {
                    lacks[job] = job.Room == 0 ? null : Lack(job, ahead, last);
                    if (first && lacks[job] == null) break;
                }
                int so = asked.Count;
                foreach (var question in open.OrderBy(o => answers.TryGetValue(o.Key, out Answer known) ? known.When : 0).ToList())
                    if (!Rests(question.Key) && asked.Add(question.Key)) Ask(question.Key, question.Value);
                if (asked.Count == so) return lacks;  // nothing new
            }
        }

        /// <summary>answer: tells the free space at a folder (false), or the size of a film (true). Below zero: it is not known.</summary>
        string Lack(Job job, Lazy<double[]> ahead, Func<string, bool, long> answer)
        {
            string place = Target(job);
            if (job.Stage == Stage.Ready)
            {
                if (store.Whole(job)) place = store.Folder;  // with its master, a film waits for its DTS:X track
                return answer(place, false) >= job.Room ? null : Full(place, job.Room);
            }
            // Every question once, for each may take long.
            long work = RoomToPrepare(job.Seconds), here = answer(store.Folder, false), film = RoomForFilm(job, job.SourceBytes), there = answer(place, false);
            bool tight = here < work, full = there < film;
            // Somebody may have put a smaller or larger file in the place of this film. Nobody asks for that unless it matters.
            long bytes = full && there >= 0 ? answer(job.Source, true) : -1;
            if (bytes >= 0) full = there < (film = RoomForFilm(job, bytes));
            if (Store.SameDrive(place, store.Folder) && (tight || full)) return Full(place, Math.Max(work, film));
            if (tight && full) return string.Format("Waits for free space on two drives: {0} ({1:N0} GB needed) and {2} ({3:N0} GB needed).",
                                                    Store.Drive(place), Math.Ceiling(film / 1e9), Store.Drive(store.Folder), Math.Ceiling(work / 1e9));
            if (tight || full) return full ? Full(place, film) : Full(store.Folder, work);
            return here >= RoomToPrepare(job.Seconds, ahead.Value) ? null :
                "Waits until some of the films that are ahead of it are finished, so that drive " + Store.Drive(store.Folder) + " does not fill up.";
        }

        // Right before a step the drives are always asked.

        void NeedRoomToPrepare(Job job)
        {
            var lack = Lack(job, new Lazy<double[]>(LengthsReady), Ask);
            job.Room = lack == null ? 0 : RoomToPrepare(job.Seconds);
            if (lack != null) throw new NoRoom(lack);
        }

        void NeedRoomToEncode(Job job)
        {
            long need = (long)(job.Seconds * DtsXBytesPerSecond) + Spare;
            job.Room = Free(store.Folder) < need ? need : 0;
            if (job.Room > 0) throw new NoRoom(Full(store.Folder, need));
        }

        /// <summary>Room for the new film, and a little on the work drive, where excerpts of its sound are compared.</summary>
        void NeedRoomToFinish(Job job, string folder, long film)
        {
            bool shared = Store.SameDrive(folder, store.Folder);
            long need = film + Spare, beside = Gigabyte / 4;
            if (Free(store.Folder) < (shared ? need : beside))
            {
                store.DeleteMaster(job);  // it has served its purpose, but another program may have held it
                if (File.Exists(job.Sound)) throw NotNow(job, new NoRoom("Waits until another program lets go of this film's large files in the work folder."));
            }
            job.Room = Free(folder) < need ? need : 0;
            if (job.Room > 0) throw new NoRoom(Full(folder, need));
            if (!shared && Free(store.Folder) < beside) throw NotNow(job, new NoRoom(Full(store.Folder, beside)));
        }

        static string Full(string folder, long need) { return string.Format("Waits for free space on drive {0} ({1:N0} GB needed).", Store.Drive(folder), Math.Ceiling(need / 1e9)); }

        static NoRoom NotNow(Job job, NoRoom why)
        {
            job.Later = DateTime.UtcNow.AddMinutes(1);
            return why;
        }

        /// <summary>The folder for the new film.</summary>
        string Target(Job job)
        {
            return string.IsNullOrEmpty(settings.OutputFolder) ? Path.GetDirectoryName(job.Source) : Path.Combine(settings.OutputFolder, job.Below);
        }

        /// <summary>Whether a film is in a place, or its new file is to go there.</summary>
        public bool Needs(Job job, string place)
        {
            Func<string, bool> there = path => path.StartsWith(place.TrimEnd('\\') + "\\", StringComparison.OrdinalIgnoreCase);
            return there(job.Source) || there(Target(job) + "\\");
        }

        /// <summary>The drive or folder that a job needs for its next step and that is not there now, or null. target: whether that step needs the drive for the new film.</summary>
        public string Away(Job job, bool target)
        {
            if (Tools.Gone() != null) return "the missing helper program";
            // Windows does not find a folder whose name ends with a space or a dot, but it finds a film in it.
            foreach (var folder in new[] { store.Folder, File.Exists(job.Source) ? null : Path.GetDirectoryName(job.Source), target ? Path.GetPathRoot(Target(job)) : null })
            {
                string missing = null;
                for (var f = folder; f != null && !Directory.Exists(f); f = Path.GetDirectoryName(f)) missing = f;
                if (missing != null) return missing;
            }
            return null;
        }

        // ---- first half -----------------------------------------------------

        public void Prepare(Job job, CancellationToken stop) { Prepare(job, new int[0], stop); }

        /// <summary>without: stream numbers of tracks that are to be left out.</summary>
        void Prepare(Job job, int[] without, CancellationToken stop)
        {
            store.Discard(job);  // what an earlier try has left
            job.Remarks.Clear();
            var away = Away(job, true);
            if (away != null) throw new NotThere(away);  // without a place for the new film, its track would only lie there
            var media = MediaFile.Read(job.Source, stop);
            job.SourceBytes = media.Bytes;
            string reason = "";
            AudioTrack track;
            if (job.WantedTrack >= 0 && job.WantedTrack < media.Audio.Count)
            {
                track = media.Audio[job.WantedTrack];
                if (track.Atmos || track.DtsX) { Skip(job, "That track is already in " + (track.Atmos ? "Atmos." : "DTS:X.")); return; }
            }
            else
            {
                media.Remove(without);
                track = media.Choose(settings.Language, true, out reason);
            }
            if (track == null) { Skip(job, reason); return; }
            if (media.Keep(track)) job.Remarks.Add("This recording holds several programs. The new film has only the one of this sound track.");
            if (media.Unreadable.Count > 0 && media.Pictures.Count == 0) { Skip(job, "The picture of this film cannot be read, so the new film would have none."); return; }
            if (media.Unreadable.Count > 0) job.Remarks.Add(media.Unreadable.Count + " picture track(s) that cannot be read were left out.");

            job.Track = track.Number;
            job.TrackText = track.Describe();
            job.Language = track.Language;

            double late;
            var plan = Look(media, track, job, stop, out late);
            if (plan.Problem != null) { Skip(job, plan.Problem); return; }

            bool seen = media.Pictures.Count > 0;
            media.Survey(track, stop);
            job.Astray = without.Concat(media.Astray).ToArray();
            bool heard = media.Live.Contains(track);
            if (seen && media.Pictures.Count == 0 || !heard && (job.WantedTrack >= 0 || media.Live.Count == 0))
                throw new UserError("The clock of this recording jumps by more than 13 hours before its picture or this sound track begins. FFmpeg cannot keep them in step then. If there is another sound track, choose Other track.");
            if (!heard) { Prepare(job, job.Astray, stop); return; }
            job.Probe = media.Probe;
            job.Limit = media.Limit;
            job.Retimed = media.Retimed;
            if (job.Astray.Length > 0) job.Remarks.Add(job.Astray.Length + " track(s) were left out. They begin only after the clock of this recording has jumped by more than 13 hours, and FFmpeg cannot keep them in step then.");
            if (media.Later) job.Remarks.Add("Some tracks, for example subtitles, begin only in the middle of this file. They are not in the new film.");
            if (media.End > 0) late += media.Shift;
            // Where the clock jumps, ffprobe can take a short recording for one of 26 hours. The survey knows better.
            double seconds = media.End > 0 ? media.End : track.Duration > 0 ? track.Duration : media.Duration;
            job.Seconds = seconds;
            NeedRoomToPrepare(job);
            long lead = late > -600 && late < Math.Max(600, seconds) ? (long)Math.Round(late * Rate) : 0;  // or nonsense time stamps
            var silent = FindSilent(media, track, plan, seconds, stop);
            job.Master = store.MasterPath(job);
            Directory.CreateDirectory(Path.GetDirectoryName(store.Draft(job)));
            var engine = new List<string> { "upmix", "--have", plan.Have, "--out", store.Draft(job), "--strength", Number(settings.Strength) };
            if (silent.Length > 0) engine.AddRange(new[] { "--silent", silent });
            var complaints = new StringBuilder();
            var report = Tools.Feed(new[] { Decode(media, track, plan) }, engine.ToArray(), plan.Channels, lead, stop,
                                    frames => job.Progress = Math.Min(1, frames / Rate / Math.Max(1, seconds)), complaints);

            job.Seconds = report.Number("frames") / Rate;  // from the start of the film to the end of the sound
            // The survey did not come as far as the sound goes, so it may have missed a pause. A drive that fails for a moment does not tell.
            if (media.End > 0 && job.Seconds > media.End + 9 + 0.05 * media.Jumps) throw Tools.Unreadable();
            if (report.Text("checked") == "True" && report.Number("foldErrorDb") > -80)
                throw new UserError("The self-check failed: the new channels do not add up to the original sound, so nothing was kept. Press Try again. If it fails again, choose Other track.");
            if (new FileInfo(store.Draft(job) + ".audio").Length < job.Seconds * BytesPerSecond) throw new UserError("The new sound was not written completely. Press Try again.");
            // A file may say how long the track is, or where it ends. If nothing in it fits, it was probably cut short.
            var said = media.End > 0 ? new[] { media.End } : new[] { track.Duration, track.Tagged, media.Duration };
            double off = said.Where(d => d > 0).SelectMany(d => new[] { d, d + lead / (double)Rate }).Select(d => d - job.Seconds).OrderBy(Math.Abs).FirstOrDefault();
            if (Math.Abs(off) > 3) job.Remarks.Add(string.Format("The sound is {0:N0} seconds {1} than the file says.", Math.Abs(off), off > 0 ? "shorter" : "longer"));
            // Only what ffmpeg says about this track. Recordings often begin in the middle of a picture, and it complains about that too.
            if (Regex.IsMatch(complaints.ToString(), @"^\[(aist#|" + (track.Codec == "dts" ? "dca" : Regex.Escape(track.Codec)) + ")", RegexOptions.Multiline))
                job.Remarks.Add("The original track has damaged spots. They were bridged as well as possible.");
            switch (report.Text("kind"))
            {
                case "mono": job.Remarks.Add("Mono source: voices stay in the center, with only a trace of room sound around them."); break;
                case "stereo": case "3.0": job.Remarks.Add("The source has no surround sound of its own, so all of it was made from left and right."); break;
            }
            store.Publish(job);
            job.Stage = Stage.Ready;
        }

        static void Skip(Job job, string why) { job.Stage = Stage.Skipped; job.Note = why; }

        /// <summary>
        /// Looks at the track in a dozen places. TV recordings can switch between stereo and 5.1, and a track
        /// can start later than the picture. late is that delay in seconds.
        /// </summary>
        static ChannelPlan Look(MediaFile media, AudioTrack track, Job job, CancellationToken stop, out double late)
        {
            const string start = "%+#20";
            var places = Enumerable.Range(1, media.Duration > 0 ? 12 : 0).Select(i => Number(media.Start + media.Duration * i / 13) + "%+#2");
            var frames = new List<object>();
            foreach (var ranges in new[] { string.Join(",", new[] { start }.Concat(places)), start })
                try
                {
                    frames = Json.Object(Tools.Run(Tools.Ffprobe, stop, new[] { "-v", "error" }.Concat(media.Probe).Concat(new[] { "-select_streams", "a:" + track.Number,
                        "-read_intervals", ranges, "-show_entries", "frame=pts_time,nb_samples,channels,channel_layout", "-of", "json", media.Path }).ToArray())).List("frames").ToList();
                    break;
                }
                catch (UserError) { }  // cannot jump inside this file: its beginning has to do
            late = 0;
            if (frames.Count == 0) return ChannelPlan.For(track.Layout, track.Channels);

            // For ffmpeg, a first frame without a time begins with the film. Where times stray, the earliest one counts.
            double first = media.Start, count = 0;
            if (frames[0].Text("pts_time") != "")
            {
                var begins = new List<double>();
                foreach (var f in frames.Take(20))
                {
                    if (f.Text("pts_time") != "") begins.Add(f.Number("pts_time") - count);
                    count += f.Number("nb_samples") / Math.Max(1, track.Rate);
                }
                first = Strays(track) ? begins.Min() : begins[0];
            }
            late = first - media.Start;

            var kinds = frames.Skip(frames.Count > 20 ? 18 : 0)  // the beginning counts as much as every other place
                              .GroupBy(f => new { Layout = f.Text("channel_layout"), Channels = (int)f.Number("channels") })
                              .Select(g => new { g.Key.Layout, g.Key.Channels, Count = g.Count() }).OrderByDescending(k => k.Channels).ToList();
            var best = kinds[0].Count * 4 >= kinds.Sum(k => k.Count) ? kinds[0] : kinds.OrderByDescending(k => k.Count).First();
            var sizes = frames.Select(f => (int)f.Number("channels")).Distinct().OrderByDescending(c => c).ToList();
            if (sizes.Count > 1) job.Remarks.Add("The track switches between " + string.Join(" and ", sizes.Select(c => c + (c == 1 ? " channel" : " channels"))) + ".");
            return ChannelPlan.For(best.Layout, best.Channels);
        }

        /// <summary>
        /// Channels that never carry sound. Many "5.1" tracks hold stereo. A few samples settle the normal case;
        /// only if a channel looks silent is the whole track read.
        /// </summary>
        static string FindSilent(MediaFile media, AudioTrack track, ChannelPlan plan, double seconds, CancellationToken stop)
        {
            if (plan.Channels == 1) return "";
            var engine = new[] { "scan", "--have", plan.Have };
            if (seconds > 200)
            {
                var spots = Enumerable.Range(0, 16).Select(i => Decode(media, track, plan, seconds * (0.04 + 0.92 * i / 15) - 4, 8));
                var some = Tools.Feed(spots, engine, plan.Channels, 0, stop, null, null).Text("silent");
                if (some.Split(',').All(c => c == "" || c == "LFE")) return some;
            }
            return Tools.Feed(new[] { Decode(media, track, plan) }, engine, plan.Channels, 0, stop, null, null).Text("silent");
        }

        /// <summary>Whether the times of a track are only roughly right.</summary>
        static bool Strays(AudioTrack track) { return track.Codec.StartsWith("wma"); }

        static string[] Decode(MediaFile media, AudioTrack track, ChannelPlan plan, double from = -1, double length = 0)
        {
            var a = new List<string> { "-nostdin", "-v", "error", "-threads", "2" };
            a.AddRange(media.Open);
            if (track.Codec == "ac3" || track.Codec == "eac3") a.AddRange(new[] { "-drc_scale", "0" });  // no loudness compression
            if (from >= 0) a.AddRange(new[] { "-ss", Number(from), "-t", Number(length) });
            a.AddRange(new[] { "-i", media.Path });
            a.AddRange(InPlace(track.Number, "aresample=48000" + (track.Rate == Rate ? "" : ":filter_size=64:cutoff=0.97") +
                ",aformat=sample_fmts=flt:channel_layouts=" + plan.Layout + "," + plan.Mapping + (from >= 0 ? NeverNothing : ""), false, Strays(track)));
            a.Add("pipe:1");
            if (from < 0 && media.Recording) a.AddRange(Along(media));
            return a.ToArray();
        }

        /// <summary>
        /// Where the clock of a joined recording jumps, ffmpeg sees it by the first track that jumps, which is mostly the picture. And it
        /// starts the clock with the first track of all, even a subtitle. So all tracks of the new film are read along whenever its sound
        /// is decoded, or the sound would end up elsewhere.
        /// </summary>
        static IEnumerable<string> Along(MediaFile media)
        {
            return media.Pictures.Concat(media.Live.Select(t => t.Stream)).Concat(media.Texts).SelectMany(n => new[] { "-map", "0:" + n }).Concat(new[] { "-c", "copy", "-f", "null", "-" });
        }

        /// <summary>For excerpts: one silent sample at the end. ffmpeg 9 crashes if the second filter graph gets no sound at all, as behind the end of a film that was cut short.</summary>
        const string NeverNothing = ",apad=pad_len=1";

        /// <summary>
        /// Two filter graphs in a row. ffmpeg starts the first one anew wherever a recording changes its format. The second sees
        /// one stream without a break and puts silence into its gaps, so that all later sound stays in its place.
        /// fromZero: also in front of the first sound. strays: only what is off by more than 50 ms is a gap, not 20.
        /// </summary>
        static string[] InPlace(int track, string filters, bool fromZero, bool strays = false)
        {
            return new[] { "-filter_complex", "[0:a:" + track + "]" + filters + "[one]",
                "-filter_complex", "[one]aresample=48000:async=1:min_hard_comp=" + (strays ? "0.05" : "0.02") + (fromZero ? ":first_pts=0" : "") + "[all]", "-map", "[all]", "-c:a", "pcm_f32le", "-f", "f32le" };
        }

        // ---- the DTS:X track ------------------------------------------------

        /// <summary>
        /// Has the DTS:X track made, and compares it with its master. The format is lossless. So every sample of its 7.1 sound must be there,
        /// with the ceiling channels in the corners below them. What is told apart from that and goes to the ceiling cannot be read by FFmpeg.
        /// </summary>
        public void Encode(Job job, CancellationToken stop)
        {
            if (Math.Abs(new FileInfo(job.Sound).Length - Head - job.Seconds * BytesPerSecond) > 1) { store.Discard(job); throw new BadEncode("The new sound of this film is not complete."); }
            store.Sweep(job);  // a track that was refused takes up the room for the next one
            NeedRoomToEncode(job);
            var made = Encoder.Run(store.FolderOf(job), Path.GetFileName(job.Master), job.Id, stop, done => job.Progress = 0.7 * done);
            AudioTrack track = null;
            try { track = MediaFile.Read(made, stop).Audio.FirstOrDefault(); } catch (UserError) when (Tools.Gone() == null) { }
            if (track == null) throw new BadEncode("The encoder made a file that cannot be read.");
            if (!track.DtsX || track.Channels != 8) throw new BadEncode("The encoder did not make DTS:X, but " + track.Describe().Split(',').Last().Trim() + ".");
            Dictionary<string, object> report;
            try
            {
                report = Tools.Feed(new[] { new[] { "-nostdin", "-v", "error", "-threads", "2", "-i", made, "-map", "0:a:0", "-c:a", "pcm_s32le", "-f", "s32le", "pipe:1" } }, new[] { "prove", job.Master }, 8, 0, stop,
                                    frames => job.Progress = 0.7 + 0.3 * Math.Min(1, frames / Rate / Math.Max(1, job.Seconds)), null);
            }
            catch (UserError e) when (Tools.Gone() == null) { throw new BadEncode("The DTS:X track could not be compared with its master (" + Regex.Match(e.Message, @"\((.+)\)").Groups[1].Value + ")."); }
            double all = report.Number("frames");
            if (report.Number("track") != all || report.Number("compared") != all)
                throw new BadEncode(string.Format("The DTS:X track is {0:N1} seconds long, but its master {1:N1}.", report.Number("track") / Rate, all / Rate));
            if (report.Number("wrong") > 0)
                throw new BadEncode("The DTS:X track differs from its master, at " + TimeSpan.FromSeconds(report.Number("firstAt")).ToString(@"h\:mm\:ss") + " for the first time.");
            store.Accept(job);
            job.Stage = Stage.Ready;
        }

        // ---- second half ----------------------------------------------------

        public void Finish(Job job, CancellationToken stop)
        {
            var media = job.Probe == null ? MediaFile.Read(job.Source, stop) : MediaFile.Read(job.Source, job.Probe, stop);
            if (media.Bytes != job.SourceBytes) throw new UserError("The original file has changed since its sound was prepared. Remove this entry and add the film again.");
            var old = media.Live.FirstOrDefault(t => t.Number == job.Track);
            if (old == null) throw new UserError("The original file has lost its sound track. Remove this entry and add the film again.");
            media.Keep(old);
            media.Remove(job.Astray ?? new int[0]);
            media.Limit = job.Limit;

            string folder = Target(job), track = store.TrackOf(job);
            long size = media.Bytes + new FileInfo(track).Length;
            Store.DeletePart(job);
            NeedRoomToFinish(job, folder, size);
            if (!media.Recording && Regex.IsMatch(Path.GetExtension(job.Source), @"^\.(mp4|m4v)$", RegexOptions.IgnoreCase))
                job.Remarks.Add("The new film is an MKV file, because hardly any player takes DTS:X from an MP4 file.");
            var name = job.Name.Length > 215 ? job.Name.Substring(0, 215).TrimEnd() : job.Name;  // Windows allows 255 letters in all
            var target = Path.Combine(folder, name + Store.Suffix + (media.Pictures.Count == 0 ? ".mka" : ".mkv"));
            var part = target + "." + job.Id + ".part";
            job.Part = part;
            store.Save(job);
            try
            {
                if (folder != Path.GetDirectoryName(job.Source)) Directory.CreateDirectory(folder);
                File.WriteAllText(part, "");
            }
            catch (Exception e) when (e is IOException || e is UnauthorizedAccessException)
            {
                throw new UserError("The new film cannot be saved in " + folder + " (" + e.Message.TrimEnd('.') + "). Connect that drive, or choose another folder for new films in Settings. Then press Try again.");
            }
            try
            {
                job.Progress = 0.02;
                Join(job, media, track, part, size, stop);
                try { Check(job, media, part, stop); }
                catch (BadEncode) { store.Discard(job); throw; }  // the track matches its master, so the fault was there before
                Store.Settle(part);
                job.Output = Store.Free(target);
                store.Save(job);
                Store.Rename(part, job.Output);
            }
            finally { Store.DeletePart(job); }

            job.Note = string.Format("Done. In sync within {0:N0} ms.", Math.Max(1, Math.Ceiling(Math.Abs(job.SyncMs))));
            job.Stage = Stage.Done;
            store.Remember(job);
        }

        // Sound that a new file cannot hold in its old form, and a form for the same samples.
        static readonly Dictionary<string, string> repack = new Dictionary<string, string>
        {
            {"pcm_bluray", "pcm_s24le"}, {"pcm_dvd", "pcm_s24le"}, {"pcm_f32be", "pcm_f32le"}, {"pcm_f64be", "pcm_f64le"}, {"pcm_s8", "pcm_s16le"},
            {"pcm_u16be", "pcm_s16le"}, {"pcm_u16le", "pcm_s16le"}, {"adpcm_ima_qt", "pcm_s16le"}, {"amr_nb", "pcm_f32le"}, {"amr_wb", "pcm_f32le"},
        };

        /// <summary>
        /// For H.264 that only says when to decode each picture. ffmpeg works out when each is shown, but it begins a few pictures
        /// late and can leave the last one without a time. Both are put right here.
        /// </summary>
        const string InOrder = @"dts2pts,setts=pts=if(eq(PTS\,NOPTS)\,DTS+DURATION\,PTS-STARTPTS+STARTDTS):dts=DTS-STARTPTS+STARTDTS";

        /// <summary>Writes the new film: everything from the original, untouched, plus the new track in first place.</summary>
        void Join(Job job, MediaFile media, string sound, string part, long expected, CancellationToken stop)
        {
            if (media.Unordered.Count > 0)
            {
                // ffmpeg's way drops a picture where two in a row are complete in themselves, as all are in films made for cutting.
                try
                {
                    Copy(job, media, sound, InOrder, part, expected, stop);
                    if (media.Unordered.All(p => Complete(media, part, p, stop))) return;
                }
                catch (UserError) { }
            }
            // Then they are shown in the order in which they are stored. If they are not, ffmpeg's guess has to do, which is off by a picture or two.
            Copy(job, media, sound, media.Unordered.Count > 0 && !media.Mixed ? "setts=pts=DTS" : "", part, expected, stop);
        }

        /// <summary>order: the bitstream filters that say when pictures without display times are shown.</summary>
        void Copy(Job job, MediaFile media, string sound, string order, string part, long expected, CancellationToken stop)
        {
            var a = new List<string> { "-nostdin", "-v", "error", "-y" };
            Action<string[]> add = a.AddRange;
            add(media.Open);
            if ((media.Recording || media.Untimed) && order.Length == 0) add(new[] { "-fflags", "+genpts" });
            add(new[] { "-i", media.Path, "-i", sound });
            foreach (var stream in media.Pictures) add(new[] { "-map", "0:" + stream });
            add(new[] { "-map", "1:a:0" });
            foreach (var track in media.Live) add(new[] { "-map", "0:a:" + track.Number });
            int empty = media.Audio.Count - media.Live.Count;
            if (empty > 0) job.Remarks.Add(empty + " sound track(s) without readable sound near the beginning were left out.");
            if (media.Thumbnails > 0) job.Remarks.Add("The small pictures of the chapter menu were left out. The chapters are there.");

            int texts = 0, lost = 0;
            foreach (var text in media.Subtitles)
            {
                bool convert = text.Value == "mov_text";
                if (!convert && !MediaFile.MkvText.Contains(text.Value)) { lost++; continue; }
                string filter;
                if (job.Retimed != null && job.Retimed.TryGetValue(text.Key.ToString(), out filter)) add(new[] { "-bsf:s:" + texts, filter });
                add(new[] { "-map", "0:" + text.Key, "-c:s:" + texts++, convert ? "srt" : "copy" });
            }
            if (lost > 0) job.Remarks.Add(lost + " subtitle track(s) of a kind that MKV cannot hold were left out.");
            add(new[] { "-map", "0:t?", "-map_metadata", "0", "-map_chapters", "0", "-c:v", "copy", "-c:a", "copy", "-c:t", "copy", "-strict", "-2" });
            if (order.Length > 0) foreach (var picture in media.Unordered) add(new[] { "-bsf:v:" + picture, order });
            var label = media.Live.First(t => t.Number == job.Track).Label;
            if (job.Language != "und") add(new[] { "-metadata:s:a:0", "language=" + (label.Length == 3 ? label : job.Language) });
            add(new[] { "-metadata:s:a:0", "title=DTS:X (upmix)", "-disposition:a:0", "default" });
            for (int i = 1; i <= media.Live.Count; i++)
            {
                add(new[] { "-disposition:a:" + i, "-default" });
                string form;
                if (!repack.TryGetValue(media.Live[i - 1].Codec, out form)) continue;
                add(new[] { "-c:a:" + i, form == "pcm_s24le" && media.Live[i - 1].Sixteen ? "pcm_s16le" : form });
                job.Remarks.Add("Old track " + i + " was saved as ordinary PCM with the same samples, because the new file cannot hold its old form.");
            }

            // MKV keeps cover pictures as attachments. ffmpeg would turn them into a second video track.
            var pictures = new List<string>();
            try
            {
                for (int i = 0; i < media.Covers.Count; i++)
                {
                    var picture = Path.Combine(store.Folder, "Jobs", job.Id + "-" + i + (media.CoverTypes[i].EndsWith("png") ? ".png" : ".jpg"));
                    Tools.Run(Tools.Ffmpeg, stop, "-nostdin", "-v", "error", "-y", "-i", media.Path, "-map", "0:" + media.Covers[i], "-c", "copy", "-frames:v", "1", "-update", "1", "-f", "image2", picture);
                    pictures.Add(picture);
                    var at = "-metadata:s:t:" + (media.Attachments + i);
                    add(new[] { "-attach", picture, at, "mimetype=" + media.CoverTypes[i], at, "filename=" + media.CoverNames[i] });
                }
                add(new[] { "-f", "matroska", part });

                using (var p = Tools.Start(Tools.Ffmpeg, a, false))
                using (stop.Register(() => Tools.Kill(p)))
                using (var watch = new Watch(p))
                {
                    var said = p.StandardError.ReadToEndAsync();
                    while (!p.WaitForExit(500))
                        try { job.Progress = Math.Min(0.99, 0.02 + 0.97 * new FileInfo(part).Length / expected); } catch (IOException) { }
                    p.WaitForExit();
                    stop.ThrowIfCancellationRequested();
                    watch.Check();
                    if (p.ExitCode != 0)
                    {
                        var line = said.Result.Split('\n').Select(l => l.Trim()).LastOrDefault(l => l.Length > 0) ?? "unknown error";
                        throw new UserError("The film could not be copied into a new file (" + line.TrimEnd('.') + "). " + Advice);
                    }
                    Tools.RefuseUnreadable(said.Result);
                }
            }
            finally
            {
                foreach (var picture in pictures) try { File.Delete(picture); } catch (IOException) { }
            }
        }

        const string Advice = "Press Try again. If it fails again, save the original anew with the free program MKVToolNix and add that file instead.";

        /// <summary>Trusts nothing: opens the finished file and measures it against the original.</summary>
        void Check(Job job, MediaFile media, string part, CancellationToken stop)
        {
            Action<bool, string> refuse = (bad, why) => { if (bad) throw new UserError("The new file " + why + ", so it was deleted. The original is unchanged. " + Advice); };
            var made = MediaFile.Read(part, stop);
            refuse(made.Audio.Count != media.Live.Count + 1 || !made.Audio[0].DtsX, "lost its DTS:X marker");
            refuse(made.Pictures.Count != media.Pictures.Count, "does not have the same picture tracks as the original");
            refuse(media.DolbyVision && !made.DolbyVision, "lost its Dolby Vision data");
            foreach (var picture in media.Unordered) refuse(!Complete(media, part, picture, stop), "has fewer pictures than the original");
            // The old track must reach as far as the first half heard it. What the headers say about lengths can be wrong.
            int old = media.Live.FindIndex(t => t.Number == job.Track) + 1;
            refuse(!Reaches(part, made.Audio[old].Stream, job.Seconds * 0.99 - 2, stop), "is shorter than the original");
            // recordings (.ts and the like) carry filler that a new file does not need, so only like is compared with like
            refuse(!media.Recording && Regex.IsMatch(Path.GetExtension(media.Path), @"^\.(mkv|mp4|m4v)$", RegexOptions.IgnoreCase) && made.Bytes < media.Bytes * 0.9, "is smaller than the original");

            var late = Measure(part, old, job.Seconds, stop);
            refuse(late.Count == 0, "has a DTS:X track that does not match the original track, or the film has too little sound to compare");
            job.SyncMs = late.OrderByDescending(Math.Abs).First();
            refuse(Math.Abs(job.SyncMs) > AllowMs + (Strays(media.Live[old - 1]) ? StrayMs : 0), string.Format("has a DTS:X track that is {0:N0} ms out of step with the original track", Math.Abs(job.SyncMs)));
        }

        /// <summary>
        /// Whether a track of the new film has sound at this time or later. A look near the end is quick; the whole film is only read before
        /// a no. ffprobe must be told where to stop: "from here to the end" makes ffprobe 9 use memory that it never set, and on some PCs it
        /// then always stops at once.
        /// </summary>
        static bool Reaches(string part, int stream, double time, CancellationToken stop)
        {
            const string ToTheEnd = "%+1000000";
            Func<string, bool> found = from => Tools.Run(Tools.Ffprobe, stop, lines =>
            {
                bool yes = false;
                double at;
                for (string line; (line = lines.ReadLine()) != null;)
                {
                    var p = line.Trim().Split(',');
                    yes |= p.Length > 1 && p[0] == stream.ToString() && double.TryParse(p[1], NumberStyles.Float, CultureInfo.InvariantCulture, out at) && at >= time;
                }
                return yes;
            }, "-v", "error", "-read_intervals", from + ToTheEnd, "-show_entries", "packet=stream_index,pts_time", "-of", "csv=p=0", part);
            try { if (found(Number(Math.Max(0, time)))) return true; } catch (UserError) { }
            return found("");
        }

        /// <summary>Whether one of the pictures has come over whole. It is counted from its first image on that is complete in itself, for a copy begins with that one.</summary>
        static bool Complete(MediaFile media, string part, int picture, CancellationToken stop)
        {
            Func<string, string, int> count = (path, stream) =>
                Tools.Run(Tools.Ffprobe, stop, "-v", "error", "-select_streams", stream, "-show_entries", "packet=flags", "-of", "csv=p=0", path)
                    .Split('\n').SkipWhile(f => !f.StartsWith("K")).Count(f => f.Trim().Length > 0);
            return count(part, "v:" + picture) >= count(media.Path, media.Pictures[picture].ToString()) * 0.99;
        }

        // ---- measuring sync -------------------------------------------------

        /// <summary>How many ms the first sound track of a new film is behind another one, in up to three places. Empty if they cannot be compared.</summary>
        List<double> Measure(string film, int old, double seconds, CancellationToken stop)
        {
            string a = Path.Combine(store.Folder, "Jobs", "compare a.f32"), b = Path.Combine(store.Folder, "Jobs", "compare b.f32");
            var found = new List<double>();
            double length = seconds < 45 ? Math.Min(30, seconds) : 8;
            var spots = seconds < 45 ? new[] { 0.0 } : new[] { .1, .5, .9, .25, .75, .35, .65, .05, .95, .18, .58, .82 }.Select(x => x * (seconds - length));
            try
            {
                foreach (var at in spots)
                {
                    Tools.Run(Tools.Ffmpeg, stop, Excerpt(film, old, at, length, a));
                    Tools.Run(Tools.Ffmpeg, stop, Excerpt(film, 0, at, length, b));
                    if (new FileInfo(a).Length == 0 || new FileInfo(b).Length == 0) continue;
                    var r = Json.Object(Tools.Run(Tools.Core, stop, "align", a, b));
                    if (r.Number("firstDb") > -60 && r.Number("secondDb") < -90) throw new BadEncode("The new sound was silent where the film has sound.");
                    if (Math.Abs(r.Number("match")) < 0.5) continue;  // silence, or too little in common to be sure
                    found.Add(r.Number("lateByMs"));
                    if (found.Count == 3) break;
                }
            }
            finally
            {
                foreach (var f in new[] { a, b }) try { File.Delete(f); } catch (IOException) { }
            }
            return found;
        }

        // The engine takes samples of more than +24 dB for damage and leaves them out (plausible in core/live.h). In a silent place, a single one would count as sound here.
        // At other rates than 48 kHz, Decode turns such a sample into a crack of a millisecond before the engine sees it. That is no reason to refuse the film.
        const string OnlySound = "aeval='if(lte(abs(val(ch)),16),val(ch),0)':c=same,";

        static string[] Excerpt(string film, int track, double from, double length, string into)
        {
            return new[] { "-nostdin", "-v", "error", "-y", "-ss", Number(from), "-t", Number(length), "-i", film }
                .Concat(InPlace(track, OnlySound + "aresample=48000,aformat=channel_layouts=mono" + NeverNothing, true)).Concat(new[] { into }).ToArray();
        }

        static string Number(double v) { return v.ToString("0.######", CultureInfo.InvariantCulture); }
    }

    /// <summary>Works through the jobs one at a time in the background.</summary>
    public class Worker
    {
        readonly Store store;
        readonly Converter converter;
        readonly Thread thread;
        readonly Worker previous;           // on the same list. It was told to quit, but had not come to an end yet.
        readonly CancellationTokenSource quit = new CancellationTokenSource();
        readonly object door = new object();  // held while a job is picked or changed
        CancellationTokenSource current;
        Job busy;
        string trouble;     // why the encoder for DTS:X could not even start
        DateTime calm;      // not before this moment another try

        public bool Paused { get; set; }
        public Job Busy { get { return busy ?? previous?.Busy; } }
        /// <summary>What all work waits for, in words for the user, or an empty text.</summary>
        public string Waits { get; private set; } = "";

        public Worker(Store store, Settings settings) : this(store, settings, null) { }

        /// <summary>previous: a worker on the same list that was told to quit, and has not come to an end yet. This one waits for that.</summary>
        public Worker(Store store, Settings settings, Worker previous)
        {
            this.store = store;
            this.previous = previous;
            converter = new Converter(store, settings);
            thread = new Thread(Loop) { IsBackground = true, Name = "conversion" };
        }

        public void Start() { thread.Start(); }

        /// <summary>Stops the step that is running for this job, if any.</summary>
        public void Cancel(Job job) { lock (door) if (busy == job) current?.Cancel(); }

        /// <summary>Changes a job that is not being worked on. Returns false if it is.</summary>
        public bool Change(Job job, Action change)
        {
            lock (door)
            {
                if (Busy == job) return false;
                change();
                return true;
            }
        }

        /// <summary>
        /// Takes up no film any more, and stops the step that is running. Returns false if that has not ended after five seconds, because a drive takes
        /// long to answer. A look for the next film may take as long, but nobody needs to wait for that, because nothing comes of it any more.
        /// </summary>
        public bool Quit()
        {
            quit.Cancel();
            current?.Cancel();
            for (var clock = Stopwatch.StartNew(); !Idle(); Thread.Sleep(20)) if (clock.Elapsed.TotalSeconds > 5) return false;
            return true;
        }

        /// <summary>Whether no film is in hand, nor just being picked. The work drive may take long for that, too. After Quit it stays so.</summary>
        bool Idle()
        {
            if (previous != null && !previous.Idle() || !Monitor.TryEnter(door, 100)) return false;
            try { return busy == null; }
            finally { Monitor.Exit(door); }
        }

        /// <summary>Moves the list to another work folder. If that is refused or fails, it stays where it is. In both cases a new worker goes on. save: writes down the settings.</summary>
        public static void Move(ref Store store, ref Worker worker, Settings settings, string folder, Action save)
        {
            var next = new Store(folder);
            var before = settings.WorkFolder;
            bool paused = worker.Paused, ended = worker.Quit();
            try
            {
                // It may have begun with a film while the folder was chosen, and that must not end up in both lists.
                if (!ended) throw new UserError("A drive takes long to answer. Wait a minute, then change the work folder.");
                next.TakeOver(store, () => { settings.WorkFolder = folder; save(); });
                store.Close();
                store = next;
            }
            catch (Exception) { settings.WorkFolder = before; next.Close(); throw; }
            finally
            {
                worker = new Worker(store, settings, ended ? null : worker) { Paused = paused };
                worker.Start();
            }
        }

        void Loop()
        {
            while (!quit.IsCancellationRequested)
            {
                bool worked = false;
                try { worked = !Paused && Step(); } catch (Exception e) when (!(e is ThreadAbortException)) { }  // a folder that vanished for a moment
                if (!worked) quit.Token.WaitHandle.WaitOne(1500);
            }
        }

        /// <summary>What keeps all work from going on, in words for the user, or null.</summary>
        string Obstacle()
        {
            if (!store.Reachable()) return "The work folder " + store.Folder + " cannot be reached. The work goes on when it is back.";
            return Tools.Gone() ?? Encoder.Trouble(store.Folder) ?? (DateTime.UtcNow < calm ? trouble : null);
        }

        /// <summary>Does one step of one job. Finishing comes first, then encoding, because both free disk space.</summary>
        public bool Step()
        {
            if (previous != null && !previous.Idle()) return false;
            Waits = Obstacle() ?? "";
            if (Waits.Length > 0) return false;
            Job job = null;
            var step = Stage.Preparing;
            // Asked before the door is closed, because the buttons of the window wait at it.
            var lacks = converter.Lacks(Due(Stage.Ready), false);
            lock (door)
            {
                if (quit.IsCancellationRequested) return false;  // The answer took long. The list may be in another work folder by now.
                foreach (var ready in Able(Stage.Ready, lacks))
                {
                    if (File.Exists(store.TrackOf(ready))) { job = ready; step = Stage.Finishing; break; }
                    if (!store.Whole(ready)) store.Again(ready);
                    else if (job == null) { job = ready; step = Stage.Encoding; }  // unless another one can be finished
                }
                if (quit.IsCancellationRequested) return false;  // once more, for all those files were on the work drive. Another worker may be on this list now.
                if (job != null) Take(job);
            }
            if (job == null)
            {
                lacks = converter.Lacks(Due(Stage.Waiting), true);  // not earlier, for one of those above may just have given up its room
                lock (door)
                {
                    if (quit.IsCancellationRequested) return false;
                    job = Able(Stage.Waiting, lacks).FirstOrDefault();
                    if (job == null) return false;
                    Take(job);
                }
            }
            Do(job, step);
            return true;
        }

        IEnumerable<Job> Due(Stage stage) { return store.Jobs.Where(j => j.Stage == stage && j.Later < DateTime.UtcNow); }

        /// <summary>The films that can go on. The others get to say what they lack now. lacks: as found out before the door was closed. Since then, somebody may have pressed a button.</summary>
        List<Job> Able(Stage stage, Dictionary<Job, string> lacks)
        {
            var here = store.Jobs.Where(j => j.Stage == stage && lacks.ContainsKey(j)).ToList();
            foreach (var job in here.Where(j => j.Room > 0))
            {
                job.Note = lacks[job] ?? "";
                if (lacks[job] == null) job.Room = 0;
            }
            return here.Where(j => lacks[j] == null).ToList();
        }

        void Take(Job job)
        {
            current = CancellationTokenSource.CreateLinkedTokenSource(quit.Token);
            busy = job;
        }

        void Do(Job job, Stage step)
        {
            var before = job.Stage;
            var remarks = job.Remarks.ToList();
            string away = null;
            job.Room = 0;
            job.Progress = 0;
            job.Stage = step;
            job.Note = "";
            Awake.Set(true);
            try
            {
                store.Save(job);
                if (step == Stage.Finishing) converter.Finish(job, current.Token);
                else if (step == Stage.Encoding) converter.Encode(job, current.Token);
                else converter.Prepare(job, current.Token);
                job.Frozen = 0;
            }
            catch (OperationCanceledException)
            {
                // Closing the app is not a failure: the step runs again next time.
                job.Stage = quit.IsCancellationRequested ? before : Stage.Failed;
                job.Note = quit.IsCancellationRequested ? "" : "Stopped.";
            }
            catch (NoRoom e) { job.Stage = before; job.Note = e.Message; }
            catch (Frozen)
            {
                bool again = ++job.Frozen < 3;
                job.Stage = again ? before : Stage.Failed;
                job.Note = again ? "A helper program froze and was ended. This step starts again." : "A helper program froze three times in a row. Restart the PC, then press Try again.";
            }
            catch (Exception e) when ((away = (e as NotThere)?.Place ?? converter.Away(job, step == Stage.Finishing)) != null)
            {
                // A drive was unplugged, or a server is asleep. Nothing is wrong with the film, nor with the others from there.
                job.Stage = before;
                job.Note = "Waits until " + away + " can be reached again.";
                foreach (var other in store.Jobs.Where(j => j == job || converter.Needs(j, away))) other.Later = DateTime.UtcNow.AddMinutes(1);
            }
            catch (NoEncoder e)
            {
                // Every other film would get no further than this one. So all of them wait.
                job.Stage = before;
                job.Note = trouble = e.Message;
                calm = DateTime.UtcNow.AddMinutes(1);
            }
            catch (BadEncode e)
            {
                bool again = ++job.Spoiled < 3;
                if (!again) store.Discard(job);  // so that Try again begins with the film itself
                job.Stage = !again ? Stage.Failed : store.Halfway(job) ? Stage.Ready : Stage.Waiting;
                job.Note = e.Message + (again ? " It is made again." : " That was the third time in a row. Press Try again to start over with this film.");
            }
            catch (UserError e) { job.Stage = Stage.Failed; job.Note = e.Message; }
            catch (Exception e) { job.Stage = Stage.Failed; job.Note = "Unexpected problem: " + e.Message.TrimEnd('.') + ". Press Try again."; }
            finally
            {
                Awake.Set(false);
                job.Remarks = step == Stage.Finishing && job.Stage != Stage.Done ? remarks : job.Remarks.Distinct().ToList();  // what a result made us say goes with it
                if (job.Stage != Stage.Ready && step != Stage.Finishing) store.DeleteMaster(job);
                try
                {
                    store.Save(job);
                    if (job.Stage == Stage.Done) store.Discard(job);  // its track is in the new film now, which is complete, checked and on the drive
                }
                finally { lock (door) busy = null; }
            }
        }

        /// <summary>Takes up a failed job again where it makes sense.</summary>
        public void Retry(Job job)
        {
            Change(job, () =>
            {
                job.Stage = store.Halfway(job) ? Stage.Ready : Stage.Waiting;
                job.Note = "";
                job.Room = job.Frozen = job.Spoiled = 0;
                calm = default(DateTime);
                job.Later = default(DateTime);
                store.Save(job);
            });
        }
    }
}
