using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Linq;
using System.Text.RegularExpressions;
using System.Threading;

namespace Overhead
{
    /// <summary>One audio track of a file, as ffprobe describes it.</summary>
    public class AudioTrack
    {
        public int Number;       // counts audio tracks only: ffmpeg's 0:a:N
        public int Stream;       // counts all tracks of the file: ffmpeg's 0:N
        public int Pid = -1;     // the number that a recording or a Blu-ray file (.ts, .m2ts) gives the track. A TrueHD track there shares it with its Dolby Digital twin, and VLC takes the two for one.
        public string Codec, Profile, Layout, Title;
        public string Language, Label;      // in the one form that is used here, and as the file says it: French is "fra" or "fre"
        public int Channels, Rate;
        public double BitRate, Duration;
        public double Tagged;    // the length that an MKV file notes for this track, or where the track ends: programs differ
        public bool Default, Sixteen, Extra;  // Sixteen: 16 bits. Extra: commentary, audio description and the like
        public string Station = "";           // the programme it belongs to, if a recording holds several

        public bool Atmos { get { return Profile.IndexOf("Atmos", StringComparison.OrdinalIgnoreCase) >= 0; } }
        public bool DtsX { get { return Profile.IndexOf("DTS:X", StringComparison.OrdinalIgnoreCase) >= 0; } }
        public bool Lossless
        {
            get { return Regex.IsMatch(Codec, "^(truehd|mlp|flac|alac|pcm_|tta|wavpack|ape)") || Profile.StartsWith("DTS-HD MA"); }
        }

        public string Describe()
        {
            string size = Channels == 1 ? "mono" : Channels == 2 ? "stereo" : Regex.Replace(Layout, @"\(.*\)", "");
            if (size.Length == 0) size = Channels + " channels";
            string codec;
            switch (Codec)
            {
                case "ac3": codec = "Dolby Digital"; break;
                case "eac3": codec = "Dolby Digital Plus"; break;
                case "truehd": codec = "Dolby TrueHD"; break;
                case "dts": codec = DtsX ? "DTS:X" : Profile.StartsWith("DTS") ? Profile : "DTS"; break;
                default: codec = Codec.StartsWith("pcm_") ? "PCM" : Codec.ToUpperInvariant(); break;
            }
            return Languages.Name(Language) + ", " + size + ", " + codec + (Atmos ? " Atmos" : "");
        }
    }

    public class MediaFile
    {
        // Picture subtitles and text that an MKV file can hold
        public static readonly string[] MkvText = { "subrip", "ass", "ssa", "webvtt", "hdmv_pgs_subtitle", "dvd_subtitle", "dvb_subtitle", "hdmv_text_subtitle", "text" };

        public string Path;
        public double Start, Duration;
        public long Bytes;
        public List<AudioTrack> Audio = new List<AudioTrack>();
        public List<int> Pictures = new List<int>();        // stream numbers of the video tracks
        public List<int> Covers = new List<int>();          // stream numbers of embedded pictures
        public List<string> CoverNames = new List<string>(), CoverTypes = new List<string>();
        public List<KeyValuePair<int, string>> Subtitles = new List<KeyValuePair<int, string>>();  // stream numbers and codec names
        public int Attachments, Thumbnails;
        public bool DolbyVision, Untimed;                   // Untimed: old MKV files whose pictures have no display times
        public List<int> Unordered = new List<int>();       // which of Pictures are H.264 without display times, as in AVI files
        public bool Mixed;                                  // ... and stored in another order than they are shown
        public List<int> Unseen = new List<int>();          // stream numbers of video tracks whose size is not known
        public List<int> Unreadable = new List<int>();      // those of them that do hold pictures
        public string[] Probe = { };                        // what ffprobe and ffmpeg must be told to see all tracks of this file
        public double Limit = Usual;                        // recordings: see Survey
        public double Shift, End;                           // recordings: by how much ffmpeg moves the first sound of the track, and when its last sound is due
        public int Jumps;                                   // recordings: how often ffmpeg will put the clock right
        public bool Later;                                  // recordings: more tracks begin in the middle
        public List<int> Astray = new List<int>();          // recordings: stream numbers of tracks that cannot be kept in step, see Survey
        public Dictionary<string, string> Retimed = new Dictionary<string, string>();  // recordings: filters for subtitle tracks, by stream number, see Survey
        int streams;                                        // how many tracks are known at the beginning
        public bool Jumpy;                                  // a kind of file in which ffmpeg expects the clock to jump
        double opening;                                     // when the whole file begins
        readonly Dictionary<int, double> begins = new Dictionary<int, double>();  // when each track that can be kept begins
        readonly List<HashSet<int>> programmes = new List<HashSet<int>>();        // which tracks belong together

        const double Usual = 10, Unsure = 2;
        const double Round = 8589934592 / 90000.0;          // in seconds: the clock of a recording starts anew every 26.5 hours
        const string Onward = "-resync_size", Far = "100000000";  // bytes to search for the next packet when some of a recording is missing. ffprobe gives up earlier than ffmpeg.

        /// <summary>The sound tracks that hold sound. Recordings and Blu-ray files can announce some that never come.</summary>
        public List<AudioTrack> Live { get { return Audio.Where(t => t.Channels > 0).ToList(); } }

        /// <summary>The subtitle tracks that an MKV file can hold.</summary>
        public IEnumerable<int> Texts { get { return Subtitles.Where(s => MkvText.Contains(s.Value)).Select(s => s.Key); } }

        /// <summary>Recordings, discs (.ts, .vob and the like) and older kinds of files. Some programs save recordings under the name of an MP4 file.</summary>
        public bool Recording { get { return Jumpy || !Regex.IsMatch(Path, @"\.(mkv|mka|mp4|m4a|m4v|mov|webm)$", RegexOptions.IgnoreCase); } }

        /// <summary>What ffmpeg must be told to open this file.</summary>
        public string[] Open { get { return Limit > Usual ? Probe.Concat(new[] { "-dts_delta_threshold", Limit.ToString("0", CultureInfo.InvariantCulture) }).ToArray() : Probe; } }

        /// <summary>Tracks of which nothing was seen or heard yet.</summary>
        IEnumerable<int> Unknown { get { return Unseen.Concat(Audio.Where(t => t.Channels == 0).Select(t => t.Stream)); } }

        public static MediaFile Read(string path, CancellationToken stop)
        {
            var file = Read(path, new string[0], stop);
            if (file.Unknown.Any()) file = Read(path, Further(100), stop);  // look further into the file before giving a track up
            if (!file.Unknown.Any()) return file;

            // It may begin later still, unless it never comes. Its first complete packet tells.
            var there = new HashSet<int>();
            double megabytes = 0;
            Tools.Run(Tools.Ffprobe, stop, from =>
            {
                string line;
                for (int n = 0; n < 1000000 && there.Count < file.Unknown.Count() && (line = from.ReadLine()) != null; n++)
                {
                    int stream;
                    double place;
                    var p = line.Trim().Split(',');
                    if (p.Length < 3 || !int.TryParse(p[0], out stream) || !Value(p[1], out place)) continue;
                    if (place > 1e9) break;  // ffmpeg keeps in memory whatever it reads until then
                    if (p[2].StartsWith("K") && file.Unknown.Contains(stream) && there.Add(stream)) megabytes = Math.Max(megabytes, place / 1e6);
                }
                return true;
            }, "-v", "error", "-show_entries", "packet=stream_index,pos,flags", "-of", "csv=p=0", path);
            if (megabytes > 80) file = Read(path, Further(megabytes + 20), stop);
            file.Unreadable = file.Unseen.Where(there.Contains).ToList();
            return file;
        }

        /// <summary>Whether these are options as this class gives them. They come back from a file, and that may hold anything.</summary>
        public static bool Ours(string[] probe)
        {
            return probe != null && probe.Length % 2 == 0 && probe.Select((p, i) => Regex.IsMatch(p ?? "", i % 2 == 0 ? @"^-(probesize|analyzeduration|resync_size)\z" : @"^\d+M?\z")).All(right => right);
        }

        /// <summary>How far to look, by the place in the file only: the clock of a recording may jump on the way there.</summary>
        static string[] Further(double megabytes)
        {
            return new[] { "-probesize", megabytes.ToString("0", CultureInfo.InvariantCulture) + "M", "-analyzeduration", "100000M" };
        }

        static bool Value(string text, out double value) { return double.TryParse(text, NumberStyles.Float, CultureInfo.InvariantCulture, out value); }

        /// <summary>
        /// Reads a recording from end to end and works out how ffmpeg will follow its clock. ffmpeg takes a gap of more than 10 seconds
        /// in one track for a jump of the clock, and moves all tracks by it. If the others went on meanwhile, it was only a pause. Then
        /// ffmpeg moves the tracks to and fro with every packet, and the sound is ruined. So this looks for a longer limit with which
        /// they stay together. Jumps that are shorter than that stay in the new film as they are in the old one: nothing moves for a while.
        /// While the packets of a track are more than 13 hours ahead of the start of the film, ffmpeg takes them for older ones, from
        /// before the clock started anew, and moves them. With the first packet that is not, this ends for good. So a track that begins
        /// after such a jump is moved, but the others are not. Nothing can stop that. These tracks are left out and listed in Astray.
        /// Stations send sound a little later than the picture. So right after a jump, new and old times come side by side, and ffmpeg
        /// moves to and fro for a moment. A subtitle that comes just then ends up far off, and all later ones are pushed behind it.
        /// Retimed has the right times for those.
        /// </summary>
        public void Survey(AudioTrack track, CancellationToken stop)
        {
            if (!Recording) return;
            var moving = Pictures.Concat(Live.Select(t => t.Stream)).ToList();
            var kept = moving.Concat(Texts).Select(n => n.ToString()).ToList();
            int guides = Pictures.Count > 0 ? Pictures.Count : moving.Count;  // the first of these tracks show where a subtitle belongs
            var packets = new List<KeyValuePair<int, double>>();  // track and time, in the order in which they are stored
            var places = new Dictionary<int, long>();             // where the subtitles among them are in the file
            var last = new double[moving.Count];
            bool[] begun = new bool[kept.Count], settled = new bool[kept.Count], older = new bool[kept.Count];
            Tools.Run(Tools.Ffprobe, stop, from =>
            {
                for (string line; (line = from.ReadLine()) != null;)
                {
                    double time;
                    var p = line.Split(',');
                    if (p.Length == 1) { Later = Value(p[0], out time) && time > streams; continue; }  // comes last: the number of tracks
                    int t = kept.IndexOf(p[0]);
                    if (t < 0 || !Value(p[1], out time)) continue;
                    if (!settled[t])
                    {
                        settled[t] = !Jumpy || time <= Start + Round / 2;
                        if (!settled[t]) time -= Round;
                        if (!begun[t])
                        {
                            older[t] = !settled[t];
                            if (older[t] && settled.Contains(true)) Astray.Add(int.Parse(p[0]));
                            begun[t] = true;
                        }
                    }
                    long place;
                    if (t >= moving.Count) places.Add(packets.Count, p.Length > 2 && long.TryParse(p[2], out place) ? place : -1);
                    else
                    {
                        if (time >= last[t] && time < last[t] + 0.02 && last[t] != 0) continue;  // TrueHD has 1200 packets a second
                        last[t] = time;
                    }
                    packets.Add(new KeyValuePair<int, double>(t, time));
                }
                return true;
            }, Probe.Concat(new[] { "-v", "error", "-show_entries", "packet=stream_index,dts_time,pos:format=nb_streams", "-of", "csv=p=0", Path }).ToArray());

            var gone = kept.Select(n => Astray.Contains(int.Parse(n))).ToArray();
            Remove(Astray);

            double[] moved = new double[moving.Count], times = new double[packets.Count];
            for (double gap; (gap = Follow(packets, gone, moved, last, times)) > 0;) Limit = Math.Ceiling(gap) + 1 + Unsure;
            int mine = moving.IndexOf(track.Stream);
            Shift = moved[mine] - (older[mine] ? Round : 0);
            End = last[mine] - Start;

            if (Jumps == 0) return;
            // How long the recording has been running at each packet, whatever the clock shows.
            double[] run = new double[packets.Count], mark = new double[moving.Count], ran = new double[moving.Count];
            double now = 0;
            for (int i = 0; i < run.Length; i++)
            {
                int t = packets[i].Key;
                if (t < moving.Count)
                {
                    double step = packets[i].Value - mark[t];
                    ran[t] = step > 0 && step < 1 && now < ran[t] + 3 ? ran[t] + step : Math.Max(ran[t], now);  // after a pause it is where the others are
                    mark[t] = packets[i].Value;
                    now = Math.Max(now, ran[t]);
                }
                run[i] = t < moving.Count ? ran[t] : now;
            }
            var wrong = places.Where(p => p.Value >= 0 && !gone[packets[p.Key].Key])
                              .Select(p => new { Track = kept[packets[p.Key].Key], Place = p.Value, Moved = times[p.Key], Time = Right(packets, gone, times, run, p.Key, guides, moving.Count) })
                              .Where(p => Math.Abs(p.Time - p.Moved) > 0.5).Take(300);  // a command cannot be longer than 32,000 letters
            foreach (var text in wrong.GroupBy(p => p.Track))
            {
                var terms = text.Select(p => string.Format(CultureInfo.InvariantCulture, "eq(POS\\,{0})*({1:0.###}/TB-DTS)", p.Place, p.Time - Start)).ToList();
                // ffmpeg takes no more than 97 of them in a row, so they go in brackets.
                Retimed[text.Key] = "setts=ts=TS" + string.Concat(Enumerable.Range(0, (terms.Count + 49) / 50).Select(i => "+(" + string.Join("+", terms.Skip(50 * i).Take(50)) + ")"));
            }
        }

        /// <summary>
        /// When a subtitle is due: as long before or after a picture as it was in the recording. After a jump back, the clock shows times
        /// for the second time. So that picture has to be near in the file as well, not only by the clock. If there is none, as in a pause of
        /// the picture, the sound counts as well. guides, moving: how many of the first tracks are pictures, or pictures and sound.
        /// </summary>
        static double Right(List<KeyValuePair<int, double>> packets, bool[] gone, double[] times, double[] run, int text, int guides, int moving)
        {
            int near = text;
            double best = 10;  // seconds; if nothing is as near as that, it is left as it is
            foreach (int count in new[] { guides, moving })
            {
                for (int i = Math.Max(0, text - 2000); i < Math.Min(packets.Count, text + 2000); i++)
                {
                    if (packets[i].Key >= count || gone[packets[i].Key]) continue;
                    double off = Math.Abs(packets[i].Value - packets[text].Value) + Math.Abs(run[i] - run[text]);
                    if (off >= best) continue;
                    best = off;
                    near = i;
                }
                if (best < 2.5) break;
            }
            return packets[text].Value + times[near] - packets[near].Value;
        }

        /// <summary>
        /// Goes through the packets of a recording as ffmpeg does with the present limit. Returns 0 if the tracks stay together, or else
        /// the gap that sets them at odds. gone: tracks to pass over. moved: by how much the first packet of each track is moved.
        /// next: when its last one ends. times: the new time of each packet.
        /// </summary>
        double Follow(List<KeyValuePair<int, double>> packets, bool[] gone, double[] moved, double[] next, double[] times)
        {
            int count = next.Length;
            var known = new bool[count];
            double[] last = new double[count], raw = new double[count], step = new double[count];
            double[] since = new double[count], again = Enumerable.Repeat(double.MinValue, count).ToArray();  // the clock at the first and at the latest of a row of jumps
            double offset = 0, latest = Start;  // a track that begins later, after a jump back, can have an earlier time than the first packet
            Jumps = 0;
            for (int i = 0; i < packets.Count; i++)
            {
                var packet = packets[i];
                int t = packet.Key;
                double time = times[i] = packet.Value + offset;
                if (gone[t] || t >= count) continue;  // subtitles follow the others
                double due = known[t] ? next[t] : latest, gap = time - due;
                if (Jumpy)
                {
                    // Too close to tell what ffmpeg will do, and it may do one thing with the picture and another with the sound.
                    if (Math.Abs(gap - Limit) < Unsure || !known[t] && Math.Abs(gap + Limit) < Unsure) return Math.Abs(gap);
                    if (gap > Limit && known[t])
                    {
                        for (int o = 0; o < count; o++) if (known[o] && last[o] - due > gap / 2) return gap;  // another one has gone on meanwhile: this one has only paused
                        // While the picture is on the new clock and late sound still on the old one, they pull to and fro. That must end soon.
                        if (packet.Value < again[t] || packet.Value > again[t] + 2) since[t] = packet.Value;
                        if (packet.Value > since[t] + 15) return gap;
                        again[t] = packet.Value;
                    }
                    if (gap > Limit || (known[t] ? time < last[t] - 0.1 : gap < -Limit))
                    {
                        offset -= gap;
                        time = due;
                        Jumps++;
                    }
                }
                if (!known[t]) moved[t] = offset;
                else if (packet.Value > raw[t] && packet.Value < raw[t] + 1) step[t] = packet.Value - raw[t];
                known[t] = true;
                raw[t] = packet.Value;
                last[t] = latest = times[i] = time;
                next[t] = time + step[t];
            }
            return 0;
        }

        /// <summary>The tracks that belong together with one, or null. A recording of a whole channel holds several programmes, each with a clock of its own.</summary>
        HashSet<int> Programme(AudioTrack track)
        {
            var mine = programmes.Where(p => p.Contains(track.Stream)).ToList();
            return mine.FirstOrDefault(p => Pictures.Any(p.Contains)) ?? mine.FirstOrDefault();
        }

        /// <summary>Leaves only the programme that a track belongs to. Returns whether there was another one.</summary>
        public bool Keep(AudioTrack track)
        {
            var mine = Programme(track);
            if (mine == null || Pictures.Count > 0 && !Pictures.Any(mine.Contains)) return false;  // a film is not to lose its picture
            var others = new HashSet<int>(programmes.SelectMany(p => p).Where(n => !mine.Contains(n)));
            bool more = Pictures.Concat(Live.Select(t => t.Stream)).Any(others.Contains);
            Remove(others);
            if (more && track.Duration > 0) Duration = track.Duration;
            return more;
        }

        /// <summary>Leaves tracks out, by their stream numbers.</summary>
        public void Remove(ICollection<int> tracks)
        {
            Pictures.RemoveAll(tracks.Contains);
            Unseen.RemoveAll(tracks.Contains);
            Unreadable.RemoveAll(tracks.Contains);
            Audio.RemoveAll(t => tracks.Contains(t.Stream));
            Subtitles.RemoveAll(s => tracks.Contains(s.Key));
            foreach (var track in tracks) begins.Remove(track);
            Begin();
        }

        /// <summary>
        /// Where ffmpeg starts the clock: if it can jump, with the first of the tracks that ffmpeg is asked for, whatever else came before.
        /// But subtitles that begin more than a second before all picture and sound do not count.
        /// </summary>
        void Begin() { if (Jumpy && begins.Count > 0) Start = Math.Max(opening, begins.Values.Min()); }

        /// <summary>probe: how far to look into the file, from an earlier look at it.</summary>
        public static MediaFile Read(string path, string[] probe, CancellationToken stop)
        {
            if (!File.Exists(path)) throw new UserError("The film is not there any more. If it was moved or renamed, put it back and press Try again. Or remove this entry and add the film again; it then starts from the beginning.");
            string text;
            try
            {
                text = Tools.Run(Tools.Ffprobe, stop, new[] { "-v", "error" }.Concat(probe).Concat(new[] { "-show_format", "-show_streams", "-show_programs", "-of", "json", path }).ToArray());
            }
            catch (UserError)
            {
                throw new UserError(Tools.Gone() ?? "This file cannot be read as a film or sound file. If it does not play either, it is damaged.");
            }
            var root = Json.Object(text);
            var format = root.Child("format");
            var file = new MediaFile
            {
                Path = path,
                Probe = format.Text("format_name") == "mpegts" && !probe.Contains(Onward) ? probe.Concat(new[] { Onward, Far }).ToArray() : probe,
                Bytes = new FileInfo(path).Length,
                Start = format.Number("start_time"),
                opening = format.Number("start_time"),
                Duration = format.Number("duration"),
                Jumpy = Regex.IsMatch(format.Text("format_name"), "^(mpegts|mpeg|ogg)$"),
            };
            double tagged = 0;
            foreach (var s in root.List("streams"))
            {
                var tags = Lower(s.Child("tags"));
                var flags = s.Child("disposition");
                int index = (int)s.Number("index");
                file.streams++;
                var length = Regex.Match(tags.Where(t => t.Key.StartsWith("duration")).Select(t => tags.Text(t.Key)).FirstOrDefault() ?? "", @"^(\d+):(\d\d):(\d\d(\.\d+)?)");
                double noted = length.Success ? 3600 * Value(length, 1) + 60 * Value(length, 2) + Value(length, 3) : 0;
                bool kept = true;
                switch (s.Text("codec_type"))
                {
                    case "audio":
                        var title = tags.Text("title").Length > 0 ? tags.Text("title") : tags.Text("handler_name");
                        file.Audio.Add(new AudioTrack
                        {
                            Number = file.Audio.Count,
                            Stream = index,
                            Pid = format.Text("format_name") == "mpegts" && s.Text("id").StartsWith("0x") ? Convert.ToInt32(s.Text("id"), 16) : -1,
                            Codec = s.Text("codec_name"),
                            Profile = s.Text("profile"),
                            Layout = s.Text("channel_layout"),
                            Channels = (int)s.Number("channels"),
                            Rate = (int)s.Number("sample_rate"),
                            Sixteen = s.Text("sample_fmt").StartsWith("s16"),
                            BitRate = s.Number("bit_rate"),
                            Duration = s.Number("duration"),
                            Tagged = noted,
                            Language = Languages.Normal(tags.Text("language")),
                            Label = tags.Text("language"),
                            Title = title,
                            Default = flags.Number("default") > 0,
                            Extra = flags.Number("comment") > 0 || flags.Number("visual_impaired") > 0 || flags.Number("karaoke") > 0 ||
                                    Regex.IsMatch(title, @"(?<!\b(no|without|ohne|sans|sin) )(comment|kommentar|comentario)|audio.?descri|descri(bed|ptive)|visually.?impaired|isolated.?score|music.?only|karaoke|sing.?along", RegexOptions.IgnoreCase),
                        });
                        kept = s.Number("channels") > 0;
                        break;
                    case "video":
                        if (flags.Number("timed_thumbnails") > 0) { file.Thumbnails++; kept = false; }  // small pictures for the chapter menu
                        else if (flags.Number("attached_pic") > 0)
                        {
                            kept = false;
                            file.Covers.Add(index);
                            file.CoverNames.Add(tags.Text("filename").Length > 0 ? tags.Text("filename") : "cover" + (s.Text("codec_name") == "png" ? ".png" : ".jpg"));
                            file.CoverTypes.Add(tags.Text("mimetype").Length > 0 ? tags.Text("mimetype") : s.Text("codec_name") == "png" ? "image/png" : "image/jpeg");
                        }
                        else if (kept = s.Number("width") > 0)
                        {
                            file.Pictures.Add(index);
                            file.DolbyVision |= s.List("side_data_list").Any(d => d.Text("side_data_type").StartsWith("DOVI"));
                            bool old = format.Text("format_name").StartsWith("matroska") && !Regex.IsMatch(s.Text("codec_tag"), "^(0x0+)?$");
                            file.Untimed |= old;
                            if ((old || format.Text("format_name") == "avi") && Regex.IsMatch(s.Text("codec_name"), "^(h264|hevc)$"))
                            {
                                file.Unordered.Add(file.Pictures.Count - 1);
                                file.Mixed |= s.Number("has_b_frames") > 0;
                            }
                        }
                        else file.Unseen.Add(index);
                        break;
                    case "subtitle": file.Subtitles.Add(new KeyValuePair<int, string>(index, s.Text("codec_name"))); kept = MkvText.Contains(s.Text("codec_name")); break;
                    case "attachment": file.Attachments++; kept = false; break;
                    default: kept = false; break;
                }
                if (kept && s.Text("start_time") != "") file.begins[index] = s.Number("start_time");
                if (s.Text("codec_type") != "subtitle") tagged = Math.Max(tagged, noted);
            }
            foreach (var programme in root.List("programs"))
            {
                var mine = new HashSet<int>(programme.List("streams").Select(s => (int)s.Number("index")));
                file.programmes.Add(mine);
                foreach (var track in file.Audio.Where(t => mine.Contains(t.Stream) && t.Station.Length == 0)) track.Station = Lower(programme.Child("tags")).Text("service_name");
            }
            if (file.programmes.Count < 2) foreach (var track in file.Audio) track.Station = "";
            file.Begin();
            // A subtitle that never ends can make a film look weeks long. Then the lengths of picture and sound count.
            if (file.Duration > 86400) file.Duration = tagged > 0 ? tagged : 4 * 3600;
            return file;
        }

        static double Value(Match match, int group) { return double.Parse(match.Groups[group].Value, CultureInfo.InvariantCulture); }

        static Dictionary<string, object> Lower(object tags)
        {
            var all = new Dictionary<string, object>();
            foreach (var pair in tags as IDictionary<string, object> ?? new Dictionary<string, object>()) all[pair.Key.ToLowerInvariant()] = pair.Value;
            return all;
        }

        /// <summary>
        /// The best track to convert, or null with the reason. One track per file: the best one in the user's
        /// language, unless that language already has ceiling sound. dtsx: whether DTS:X counts as that. For a new film it does. A film that
        /// is only played here has to have a track that can be read, and of DTS:X that is its 7.1 sound.
        /// </summary>
        public AudioTrack Choose(string language, bool dtsx, out string reason)
        {
            reason = "";
            if (Live.Count == 0) { reason = Audio.Count == 0 ? "This file has no sound." : "This file has no sound that FFmpeg can read."; return null; }
            var pool = Live.Where(t => Programme(t) == null || Pictures.Any(Programme(t).Contains)).ToList();  // no radio station that comes along
            if (pool.Count == 0) pool = Live;
            if (pool.Any(t => !t.Extra)) pool = pool.Where(t => !t.Extra).ToList();
            var mine = pool.Where(t => t.Language == language).ToList();
            if (mine.Count == 0) mine = pool.Where(t => t.Language == "und").ToList();
            if (mine.Count == 0)
            {
                var first = pool.FirstOrDefault(t => t.Default) ?? pool[0];
                mine = pool.Where(t => t.Language == first.Language).ToList();
            }
            var done = mine.FirstOrDefault(t => t.Atmos) ?? mine.FirstOrDefault(t => dtsx && t.DtsX);
            if (done != null)
            {
                reason = "Already in " + (done.Atmos ? "Atmos" : "DTS:X") + (done.Language == "und" ? "." : " (" + Languages.Name(done.Language) + ").");
                return null;
            }
            return mine.OrderByDescending(t => Math.Min(t.Channels, 8) * 10 + (t.Lossless ? 5 : 0) + (t.Default ? 1 : 0) + Math.Min(t.BitRate, 4e6) / 1e7).First();
        }
    }

    /// <summary>Turns any channel layout into the engine's channels.</summary>
    public class ChannelPlan
    {
        public string Layout;   // what ffmpeg must deliver before the mapping
        public string Have;     // the engine's channel list, for example "L,R,C,LFE,Ls,Rs"
        public string Mapping;  // ffmpeg filter that puts the channels in that order
        public int Channels;
        public string Problem;  // set when the layout cannot be used

        // ffmpeg's own names and channel orders
        static readonly Dictionary<string, string> known = new Dictionary<string, string>
        {
            {"mono", "FC"}, {"stereo", "FL FR"}, {"downmix", "DL DR"}, {"2.1", "FL FR LFE"}, {"3.0", "FL FR FC"}, {"3.0(back)", "FL FR BC"},
            {"4.0", "FL FR FC BC"}, {"quad", "FL FR BL BR"}, {"quad(side)", "FL FR SL SR"}, {"3.1", "FL FR FC LFE"},
            {"5.0", "FL FR FC BL BR"}, {"5.0(side)", "FL FR FC SL SR"}, {"4.1", "FL FR FC LFE BC"}, {"5.1", "FL FR FC LFE BL BR"},
            {"5.1(side)", "FL FR FC LFE SL SR"}, {"6.0", "FL FR FC BC SL SR"}, {"6.0(front)", "FL FR FLC FRC SL SR"},
            {"hexagonal", "FL FR FC BL BR BC"}, {"6.1", "FL FR FC LFE BC SL SR"}, {"6.1(back)", "FL FR FC LFE BL BR BC"},
            {"6.1(front)", "FL FR LFE FLC FRC SL SR"}, {"7.0", "FL FR FC BL BR SL SR"}, {"7.0(front)", "FL FR FC FLC FRC SL SR"},
            {"7.1", "FL FR FC LFE BL BR SL SR"}, {"7.1(wide)", "FL FR FC LFE BL BR FLC FRC"}, {"7.1(wide-side)", "FL FR FC LFE FLC FRC SL SR"},
            {"octagonal", "FL FR FC BL BR BC SL SR"}, {"3.1.2", "FL FR FC LFE TFL TFR"}, {"5.1.2", "FL FR FC LFE BL BR TFL TFR"},
            {"5.1.2(back)", "FL FR FC LFE BL BR TBL TBR"}, {"5.1.4", "FL FR FC LFE BL BR TFL TFR TBL TBR"},
            {"7.1.2", "FL FR FC LFE BL BR SL SR TFL TFR"}, {"7.1.4", "FL FR FC LFE BL BR SL SR TFL TFR TBL TBR"},
        };
        // what ffmpeg assumes when a file does not say
        static readonly string[] assumed = { "", "mono", "stereo", "2.1", "4.0", "5.0", "5.1", "6.1", "7.1" };
        // the engine's channel names and ffmpeg's, in ffmpeg's order
        static readonly string[] slots = { "L", "R", "C", "LFE", "Lb", "Rb", "Ls", "Rs" }, names = { "FL", "FR", "FC", "LFE", "BL", "BR", "SL", "SR" };

        static bool Unnamed(string layout) { return Regex.IsMatch(layout ?? "", @"^(unknown|\d+ channels)?$"); }

        /// <summary>The speakers of a layout, in ffmpeg's order, or null. Without a name in the file, the layout becomes the one that ffmpeg assumes. One that ffmpeg has no name for is written out.</summary>
        static string[] Speakers(ref string layout, int channels)
        {
            string order;
            if (known.TryGetValue(layout ?? "", out order)) return order.Split(' ');
            var custom = Regex.Match(layout ?? "", @"([A-Z]+\d*(\+[A-Z]+\d*)+)");
            if (custom.Success) return (layout = custom.Value).Split('+');
            return Unnamed(layout) && channels > 0 && channels < assumed.Length ? known[layout = assumed[channels]].Split(' ') : null;
        }

        public static ChannelPlan For(string layout, int channels)
        {
            var speakers = Speakers(ref layout, channels);
            if (speakers == null) return Refuse(Unnamed(layout) ? channels + " channels without a layout." : "the channel layout \"" + layout + "\" is not supported.");
            if (speakers.Any(s => s.StartsWith("T") || s.StartsWith("BF")))
                return Refuse("it already has separate height channels, which this app would flatten.");

            bool sides = speakers.Contains("SL") || speakers.Contains("SR"), backs = speakers.Contains("BL") || speakers.Contains("BR");
            var mix = new Dictionary<string, List<string>>();
            Action<string, double, int> add = (slot, gain, from) =>
            {
                if (!mix.ContainsKey(slot)) mix[slot] = new List<string>();
                mix[slot].Add(gain == 1 ? "c" + from : "0.7071*c" + from);
            };
            for (int i = 0; i < speakers.Length; i++)
                switch (speakers[i])
                {
                    case "FL": case "DL": add("L", 1, i); break;
                    case "FR": case "DR": add("R", 1, i); break;
                    case "FC": add("C", 1, i); break;
                    case "LFE": add("LFE", 1, i); break;
                    case "LFE2": add("LFE", .7, i); break;
                    case "SL": add("Ls", 1, i); break;
                    case "SR": add("Rs", 1, i); break;
                    case "BL": add(sides ? "Lb" : "Ls", 1, i); break;  // 5.1 may call its surrounds "back"
                    case "BR": add(sides ? "Rb" : "Rs", 1, i); break;
                    case "BC":  // a single back channel feeds two speakers
                        add(sides || backs ? "Lb" : "Ls", .7, i);
                        add(sides || backs ? "Rb" : "Rs", .7, i);
                        break;
                    case "FLC": case "WL": add("L", .7, i); if (speakers[i] == "FLC") add("C", .7, i); break;
                    case "FRC": case "WR": add("R", .7, i); if (speakers[i] == "FRC") add("C", .7, i); break;
                    default: return Refuse("it has a channel this app does not know (" + speakers[i] + ").");
                }
            var have = slots.Where(mix.ContainsKey).ToList();
            var called = have.Select(s => names[Array.IndexOf(slots, s)]).ToList();
            // Every channel is named, never just counted: ffmpeg takes "3 channels" for 2.1 and then folds the centre away.
            bool plain = have.All(s => mix[s].Count == 1 && mix[s][0][0] == 'c');
            return new ChannelPlan
            {
                Layout = layout,
                Have = string.Join(",", have),
                Channels = have.Count,
                Mapping = plain
                    ? "channelmap=map=" + string.Join("|", have.Select((s, i) => mix[s][0].Substring(1) + "-" + called[i])) + ":channel_layout=" + string.Join("+", called)
                    : "pan=" + string.Join("+", called) + "|" + string.Join("|", have.Select((s, i) => called[i] + "=" + string.Join("+", mix[s]))),
            };
        }

        static string[] Speakers(AudioTrack track)
        {
            var layout = track.Layout;
            return Speakers(ref layout, track.Channels) ?? new string[0];
        }

        /// <summary>
        /// Whether a sound track has a single back channel (6.1, and old films in 4.0) that VLC would leave out on a device
        /// with this many channels. For 5.1 it folds the one of DTS 6.1 into the surrounds by itself.
        /// </summary>
        public static bool OneBack(AudioTrack track, int channels)
        {
            var speakers = Speakers(track);
            bool sides = speakers.Contains("SL"), backs = speakers.Contains("BL");
            return speakers.Contains("BC") && !(sides && backs) && channels >= (sides || backs ? 8 : 6);
        }

        /// <summary>Whether the surrounds beside such a channel are called back left and back right, as in AAC. VLC has two places behind, not three.</summary>
        public static bool SidesAreBacks(AudioTrack track) { return Speakers(track).Contains("BL"); }

        static ChannelPlan Refuse(string why) { return new ChannelPlan { Problem = "This track cannot be converted: " + why + " Choose Other track if the film has one." }; }
    }

    static class Languages
    {
        // Two codes exist for these languages. Keep the one .NET knows.
        static readonly Dictionary<string, string> twins = new Dictionary<string, string>
        {
            {"alb", "sqi"}, {"arm", "hye"}, {"baq", "eus"}, {"bur", "mya"}, {"chi", "zho"}, {"cze", "ces"}, {"dut", "nld"}, {"fre", "fra"},
            {"geo", "kat"}, {"ger", "deu"}, {"gre", "ell"}, {"ice", "isl"}, {"mac", "mkd"}, {"mao", "mri"}, {"may", "msa"}, {"per", "fas"},
            {"rum", "ron"}, {"slo", "slk"}, {"tib", "bod"}, {"wel", "cym"}
        };

        public static string Mine { get { return Normal(CultureInfo.CurrentUICulture.TwoLetterISOLanguageName); } }

        public static string Normal(string code)
        {
            code = (code ?? "").Trim().ToLowerInvariant().Split('-', '_')[0];
            if (twins.ContainsKey(code)) return twins[code];
            if (code.Length == 2)
                try { return new CultureInfo(code).ThreeLetterISOLanguageName; } catch (CultureNotFoundException) { return "und"; }
            return code.Length == 3 && code != "mis" && code != "mul" && code != "zxx" ? code : "und";
        }

        public static string Name(string code)
        {
            if (code == "und" || code == "") return "Unknown language";
            var match = CultureInfo.GetCultures(CultureTypes.NeutralCultures).FirstOrDefault(c => c.ThreeLetterISOLanguageName == code);
            return match != null ? Regex.Replace(match.EnglishName, @" \(.*", "") : code;
        }
    }
}
