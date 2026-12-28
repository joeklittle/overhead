using System;
using System.Collections.Generic;
using System.Collections.ObjectModel;
using System.ComponentModel;
using System.Diagnostics;
using System.Globalization;
using System.IO;
using System.Linq;
using System.Runtime.InteropServices;
using System.Text.RegularExpressions;
using System.Threading;
using System.Threading.Tasks;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Documents;
using System.Windows.Interop;
using System.Windows.Markup;
using System.Windows.Media;
using System.Windows.Media.Imaging;
using System.Windows.Shell;
using System.Windows.Threading;

namespace Overhead
{
    /// <summary>One line in the list of films.</summary>
    public class Row : INotifyPropertyChanged
    {
        public static Func<string, Brush> Colour;  // looks up the window's colours

        public readonly Job Job;
        string shown = "";

        public Row(Job job) { Job = job; Update(); }

        public event PropertyChangedEventHandler PropertyChanged;
        public string Name { get { return Job.Name; } }
        public string Path { get { return Job.Source; } }
        public string Detail { get; private set; }
        public string Badge { get; private set; }
        public Brush BadgeColour { get; private set; }
        public string Action { get; private set; }
        public double Progress { get { return Job.Progress; } }
        public Visibility ActionShown { get { return Show(Action.Length > 0); } }
        public Visibility ProgressShown { get { return Show(Running); } }
        public Visibility RemoveShown { get { return Show(!Running); } }
        public Visibility TrackShown { get { return Show(Job.Stage == Stage.Waiting || Job.Stage == Stage.Ready || Job.Stage == Stage.Skipped || Job.Stage == Stage.Failed); } }
        bool Running { get { return Job.Stage == Stage.Preparing || Job.Stage == Stage.Encoding || Job.Stage == Stage.Finishing; } }

        public override string ToString() { return Name + ", " + Badge + ". " + Detail; }  // for screen readers

        /// <summary>Makes the lines on the screen those of the list. They stay as they are where nothing has changed.</summary>
        public static void Follow(ObservableCollection<Row> rows, List<Job> jobs)
        {
            var known = new HashSet<Job>(jobs);
            for (int i = rows.Count - 1; i >= 0; i--) if (!known.Contains(rows[i].Job)) rows.RemoveAt(i);
            if (rows.Where((row, i) => row.Job != jobs[i]).Any()) rows.Clear();        // the list of another work folder came in front
            for (int i = rows.Count; i < jobs.Count; i++) rows.Add(new Row(jobs[i]));  // new films only ever join at the end
            foreach (var row in rows) row.Update();
        }

        static Visibility Show(bool yes) { return yes ? Visibility.Visible : Visibility.Collapsed; }

        public void Update()
        {
            string colour = "Dim", now = Job.Note;
            Action = "";
            Action<string> work = what => { Badge = "Working"; colour = "Accent"; Action = "Stop"; now = string.Format("{0}, {1:P0}", what, Job.Progress); };
            switch (Job.Stage)
            {
                case Stage.Preparing: work("step 1 of 3: working out the ceiling sound"); break;
                case Stage.Encoding: work("step 2 of 3: making and checking the DTS:X track"); break;
                case Stage.Finishing: work("step 3 of 3: building and checking the new film"); break;
                case Stage.Waiting: case Stage.Ready: Badge = "Waiting"; break;  // Overhead goes on with it by itself
                case Stage.Done: Badge = "Done"; colour = "Good"; Action = "Show file"; now = now.Replace("Done. ", ""); break;
                case Stage.Skipped: Badge = "Left alone"; break;
                default: Badge = "Problem"; colour = "Bad"; Action = "Try again"; break;
            }
            Detail = string.Join(" · ", new[] { Job.TrackText, now, string.Join(" ", Job.Remarks) }.Where(t => !string.IsNullOrEmpty(t)));
            if (Detail.Length == 0) Detail = System.IO.Path.GetDirectoryName(Job.Source);
            BadgeColour = Colour(colour);
            var all = Badge + Detail + Job.Progress;
            if (all == shown) return;
            shown = all;
            PropertyChanged?.Invoke(this, new PropertyChangedEventArgs(null));
        }
    }

    /// <summary>An entry of a list box.</summary>
    class Choice
    {
        public string Key { get; set; }
        public string Name;
        public override string ToString() { return Name; }
    }

    /// <summary>The window: what the user sees and does. All work happens in Worker and Live.</summary>
    class Main
    {
        public readonly Window Window;
        readonly Settings settings;
        readonly Live live = new Live();
        readonly ObservableCollection<Row> rows = new ObservableCollection<Row>();
        readonly DispatcherTimer timer;
        Store store;
        Worker worker;
        int looking;          // folders being searched right now
        bool filling;         // the lists are being filled by code, not by the user
        bool ending;          // Windows is shutting down
        string deviceTrouble = "";
        Process film;         // VLC, while it plays a film through Overhead
        bool filmOnly;        // live sound was started for that film, so it ends with it
        bool oneBack;         // that film has a single back channel, see ChannelPlan.OneBack
        string format = "";   // what live sound last played through

        public Main(Settings settings)
        {
            this.settings = settings;
            using (var layout = typeof(Main).Assembly.GetManifestResourceStream("Window.xaml")) Window = (Window)XamlReader.Load(layout);
            using (var icon = typeof(Main).Assembly.GetManifestResourceStream("Overhead.ico"))
                Window.Icon = BitmapFrame.Create(icon, BitmapCreateOptions.None, BitmapCacheOption.OnLoad);
            Window.TaskbarItemInfo = new TaskbarItemInfo();
            Window.SourceInitialized += (s, e) =>
            {
                int dark = 1;
                DwmSetWindowAttribute(new WindowInteropHelper(Window).Handle, 20, ref dark, 4);  // dark title bar
            };
            Window.Height = Math.Min(Window.Height, SystemParameters.WorkArea.Height - 24);  // small screens and large text
            Row.Colour = name => (Brush)Window.Resources[name];
            Open();
            Films();
            LiveSound();
            Choices();
            Limits();
            OwnNote();
            Window.Closing += Closing;
            Application.Current.SessionEnding += (s, e) => ending = true;
            timer = new DispatcherTimer { Interval = TimeSpan.FromMilliseconds(400) };
            timer.Tick += (s, e) => Refresh();
            timer.Start();
            Refresh();
            worker.Start();
        }

        T Get<T>(string name) where T : class { return (T)Window.FindName(name); }
        void Click(string button, Action what) { Get<Button>(button).Click += (s, e) => Try(what); }

        /// <summary>Runs something the user asked for and says so when it does not work.</summary>
        void Try(Action what)
        {
            try { what(); }
            catch (Exception e) when (e is UserError || e is Frozen || e is IOException || e is UnauthorizedAccessException || e is Win32Exception) { Tell(e.Message); }
        }
        void Tell(string text) { MessageBox.Show(Window, text, "Overhead"); }

        void Open()
        {
            while (store == null)
                try { store = new Store(settings.WorkFolder); }
                catch (Exception e) when (e is IOException || e is UnauthorizedAccessException || e is ArgumentException || e is NotSupportedException)
                {
                    var usual = Settings.Usual;
                    if (usual == settings.WorkFolder) throw new UserError("The work folder " + usual + " cannot be used: " + e.Message);
                    var choice = MessageBox.Show("The work folder " + settings.WorkFolder + " cannot be used:\n" + e.Message + "\n\nIf its drive is not connected, connect it. Then press OK to try again.\n\n" +
                        "Or press Cancel to work in " + usual + " from now on. The list in the old folder stays there and comes back when you choose that folder in Settings.", "Overhead", MessageBoxButton.OKCancel);
                    if (choice == MessageBoxResult.OK) continue;
                    settings.WorkFolder = usual;
                    Try(settings.Save);
                }
            worker = new Worker(store, settings);
        }

        // ---- films ----------------------------------------------------------

        void Films()
        {
            var list = Get<ListBox>("Films");
            list.ItemsSource = rows;
            list.AddHandler(System.Windows.Controls.Primitives.ButtonBase.ClickEvent, new RoutedEventHandler((s, e) =>
            {
                var button = e.OriginalSource as Button;
                if (button != null && button.DataContext is Row) Try(() => Act((Row)button.DataContext, (string)button.Tag, button));
            }));
            Window.DragOver += (s, e) => { e.Effects = e.Data.GetDataPresent(DataFormats.FileDrop) ? DragDropEffects.Copy : DragDropEffects.None; e.Handled = true; };
            Window.Drop += (s, e) =>
            {
                var paths = e.Data.GetData(DataFormats.FileDrop) as string[];
                if (paths == null) return;
                // Later: until this returns, the program that the files come from waits, also for a message to be read.
                Window.Dispatcher.BeginInvoke(new Action(() =>
                {
                    Window.Activate();
                    if (!Get<TabItem>("PlayPage").IsSelected)
                    {
                        Get<TabItem>("FilesPage").IsSelected = true;
                        Add(paths);
                    }
                    else Try(() =>  // here nothing is converted
                    {
                        if (paths.Length != 1 || !File.Exists(paths[0]))
                            throw new UserError("Drop one film file at a time here, and it plays. To convert several films or whole folders, drop them on the page \"Make film files\".");
                        PlayFilm(paths[0]);
                    });
                }));
            };
            Click("AddFiles", () =>
            {
                var d = AskForFilms("Choose films or episodes", true);
                if (d.ShowDialog(Window) == true) Add(d.FileNames);
            });
            Click("AddFolder", () => { var f = Folder.Choose(Window, "Choose a folder with films or episodes"); if (f != null) Add(new[] { f }); });
            Click("Clear", () => { foreach (var j in store.Jobs.Where(j => j.Stage == Stage.Done || j.Stage == Stage.Skipped)) store.Remove(j); Refresh(); });
            Click("Pause", () => { worker.Paused = !worker.Paused; Refresh(); });
        }

        static Microsoft.Win32.OpenFileDialog AskForFilms(string title, bool several)
        {
            return new Microsoft.Win32.OpenFileDialog { Multiselect = several, Title = title, Filter = "Films and shows|" + string.Join(";", Store.Extensions.Select(x => "*" + x)) + "|All files|*.*" };
        }

        void Add(string[] paths)
        {
            looking++;
            store.Discs = 0;
            Refresh();
            Task.Run(() => paths.Sum(p => store.Add(p))).ContinueWith(t => Window.Dispatcher.Invoke(() =>
            {
                looking--;
                Refresh();
                if (t.IsFaulted) Tell(t.Exception.InnerException.Message);
                else if (store.Discs > 0) Tell((t.Result == 1 ? "1 new film" : t.Result + " new films") + " on the list. Disc folders (BDMV or VIDEO_TS) were left out: " + store.Discs +
                                               ".\n\nOverhead takes a film only as one file, such as an MKV file.");
                else if (t.Result == 0) Tell("Nothing new to add. The films are on the list already, were converted before, or the folder holds none.");
            }));
        }

        void Act(Row row, string what, Button button)
        {
            var job = row.Job;
            if (what == "remove") { if (!worker.Change(job, () => store.Remove(job))) return; }
            else if (what == "track") { ChooseTrack(job, button); return; }
            else if (job.Stage == Stage.Done)
            {
                if (!File.Exists(job.Output)) throw new UserError("The new film is not there any more:\n" + job.Output);
                Launch(Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.Windows), "explorer.exe"), "/select,\"" + job.Output + "\"");
            }
            else if (job.Stage == Stage.Failed) worker.Retry(job);
            else worker.Cancel(job);
            Refresh();
        }

        void ChooseTrack(Job job, Button button)
        {
            button.IsEnabled = false;
            Task.Run(() => MediaFile.Read(job.Source, CancellationToken.None)).ContinueWith(t => Window.Dispatcher.Invoke(() =>
            {
                button.IsEnabled = true;
                if (t.IsFaulted) { Tell(t.Exception.InnerException.Message); return; }
                var menu = new ContextMenu { PlacementTarget = button, Placement = System.Windows.Controls.Primitives.PlacementMode.Bottom, Style = (Style)Window.FindResource(typeof(ContextMenu)) };
                foreach (var track in t.Result.Audio)
                {
                    var item = new MenuItem
                    {
                        Header = new TextBlock { Text = (track.Number == job.Track ? "✓  " : "") + track.Describe() + string.Concat(new[] { track.Title, track.Station }.Where(t => t.Length > 0).Select(t => "  (" + t + ")")) },
                        IsEnabled = !track.Atmos && !track.DtsX && track.Channels > 0, Style = (Style)Window.FindResource(typeof(MenuItem)),
                    };
                    int number = track.Number;
                    item.Click += (s, e) => Try(() =>
                    {
                        if (!worker.Change(job, () => store.Restart(job, number))) throw new UserError("Overhead is working on this film right now. Press Stop first, then choose the track.");
                        Refresh();
                    });
                    menu.Items.Add(item);
                }
                if (menu.Items.Count == 0) Tell("This file has no sound.");
                else menu.IsOpen = true;
            }));
        }

        void Refresh()
        {
            var jobs = store.Jobs;
            Row.Follow(rows, jobs);

            Func<Stage, int> count = stage => jobs.Count(j => j.Stage == stage);
            int waiting = count(Stage.Waiting) + count(Stage.Ready), working = count(Stage.Preparing) + count(Stage.Encoding) + count(Stage.Finishing);
            var parts = new List<string>();
            Action<int, string> say = (n, what) => { if (n > 0) parts.Add(n + " " + what); };
            say(working, "in work"); say(waiting, "waiting"); say(count(Stage.Done), "done"); say(count(Stage.Skipped), "left alone"); say(count(Stage.Failed), "with a problem");
            Say(Get<TextBlock>("Summary"), worker.Waits.Length > 0 && !worker.Paused ? worker.Waits : (looking > 0 ? "Looking for films… " : "") + string.Join(", ", parts) + (worker.Paused ? "  (paused: nothing new starts)" : ""));
            Shown("Empty", jobs.Count == 0);
            Shown("Films", jobs.Count > 0);
            Shown("DropHint", jobs.Count == 0);
            Shown("Clear", count(Stage.Done) + count(Stage.Skipped) > 0);
            Shown("Pause", working + waiting > 0 || worker.Paused);
            Get<Button>("Pause").Content = worker.Paused ? "Go on" : "Pause";

            var busy = worker.Busy;
            Window.TaskbarItemInfo.ProgressState = busy != null ? TaskbarItemProgressState.Normal : TaskbarItemProgressState.None;
            if (busy != null) Window.TaskbarItemInfo.ProgressValue = busy.Progress;
            ShowLive();
        }

        // ---- live sound -----------------------------------------------------

        void LiveSound()
        {
            Get<TabControl>("Tabs").SelectionChanged += (s, e) => { if (e.OriginalSource is TabControl && Get<TabItem>("PlayPage").IsSelected) Devices(); };  // the first page: also at the start
            // Back from Windows' settings, or from Remote Desktop to the PC itself: other devices, or another spatial sound format.
            Window.Activated += (s, e) => { if (Get<TabItem>("PlayPage").IsSelected) Devices(); };
            Microsoft.Win32.SystemEvents.SessionSwitch += (s, e) => Window.Dispatcher.BeginInvoke(new Action(Devices));
            foreach (var name in new[] { "From", "To" })
            {
                Get<ComboBox>(name).SelectionChanged += (s, e) => { if (!filling) { Remember(); Hints(); } };
                Get<ComboBox>(name).DropDownClosed += (s, e) => Devices();  // an open list is left alone, and may be out of date by now
            }
            Click("Refresh", Devices);
            Click("LiveButton", () =>
            {
                filmOnly = false;
                if (live.Now == Live.State.Stopped) Play();
                else live.Stop();
                Refresh();
            });
            Click("PlayFilm", () =>
            {
                var d = AskForFilms("Choose a film to play", false);
                if (d.ShowDialog(Window) == true) PlayFilm(d.FileName);
            });
            Click("TestSpeakers", () =>
            {
                var to = Get<ComboBox>("To").SelectedItem as SoundDevice;
                if (to == null) throw new UserError("Choose a device to play on first.");
                Remember();
                live.Test(to.Id);
                Refresh();
            });
            var delay = Get<TextBox>("FilmDelay");
            delay.Text = settings.FilmDelay.ToString(CultureInfo.InvariantCulture);
            delay.TextChanged += (s, e) =>
            {
                int ms;
                if (!int.TryParse(delay.Text, NumberStyles.Integer, CultureInfo.InvariantCulture, out ms) || Math.Abs(ms) > 5000) return;
                settings.FilmDelay = ms;
                Try(settings.Save);
            };
            delay.LostFocus += (s, e) => delay.Text = settings.FilmDelay.ToString(CultureInfo.InvariantCulture);  // what counts, if it was no number
            Click("OpenStore", () => Launch("ms-windows-store://pdp/?ProductId=9PJ0NKL8MCSJ"));
            Click("OpenSpatial", () => Launch("ms-settings:sound"));
            Click("OpenSound", () => Launch(Path.Combine(Environment.SystemDirectory, "control.exe"), "mmsys.cpl"));  // the one place where every device can be set to 7.1
            Click("OpenMixer", () => Launch("ms-settings:apps-volume"));
        }

        void Play()
        {
            var from = Get<ComboBox>("From").SelectedItem as SoundDevice;
            var to = Get<ComboBox>("To").SelectedItem as SoundDevice;
            if (from == null || to == null) throw new UserError("Choose a device to listen to and one to play on.");
            if (from.Id == to.Id) throw new UserError("Choose two different devices. Listen to is where the film or game sends its sound, Play on is the soundbar, receiver or TV.");
            Remember();
            live.Start(from.Id, to.Id, settings.Strength, oneBack);
        }

        /// <summary>Plays a film in VLC, with its sound going through Overhead.</summary>
        void PlayFilm(string path)
        {
            if (film != null) throw new UserError("A film is playing already. Close VLC first. If you see no VLC, end it in Task Manager.");
            SoundDevice from = Get<ComboBox>("From").SelectedItem as SoundDevice, to = Get<ComboBox>("To").SelectedItem as SoundDevice;
            if (from == null || to == null)
                throw new UserError("First choose a device to listen to and one to play on. If one is missing there, switch it on and press \"Look for devices again\". The steps below say more.");
            Get<Button>("PlayFilm").IsEnabled = false;
            Task.Run(() =>
            {
                var there = SoundDevice.All();
                foreach (var device in new[] { from, to })
                    if (there.All(d => d.Id != device.Id)) throw new UserError("Windows does not offer \"" + device.Name + "\" at the moment. If it is switched off, switch it on, then play the film again.");
                int channels = there.First(d => d.Id == from.Id).Channels;
                if (channels > 8) throw new UserError("VLC cannot play surround sound to a device with " + channels + " channels. Set \"" + from.Name + "\" to 8 channels (7.1), see step 3, or choose another device under Listen to.");
                var media = MediaFile.Read(path, CancellationToken.None);
                string reason;
                var track = media.Choose(settings.Language, false, out reason);  // DTS:X is played: its ceiling sounds are mixed into its 7.1 sound
                if (track == null) throw new UserError(reason + (media.Audio.Any(t => t.Atmos) ? " Play this film the usual way, straight to your soundbar or receiver." : ""));
                return new { Track = track, OneBack = ChannelPlan.OneBack(track, channels) };
            }).ContinueWith(t => Window.Dispatcher.Invoke(() => Try(() =>
            {
                Get<Button>("PlayFilm").IsEnabled = true;
                if (t.IsFaulted) throw new UserError(t.Exception.InnerException.Message);
                if (film != null) return;
                filmOnly = live.Now == Live.State.Stopped || live.Testing;
                oneBack = t.Result.OneBack;
                try
                {
                    if (filmOnly || oneBack) Play();
                    film = Player.Play(path, t.Result.Track, oneBack, from.Id, settings.FilmDelay);
                }
                catch (Exception) { FilmOver(); throw; }
                var playing = film;
                Task.Run(() => playing.WaitForExit()).ContinueWith(over => Window.Dispatcher.BeginInvoke(new Action(() =>
                {
                    playing.Dispose();
                    FilmOver();
                })));
                Refresh();
            })));
        }

        void FilmOver()
        {
            bool again = oneBack && live.Now != Live.State.Stopped && !live.Testing;
            film = null;
            oneBack = false;
            if (filmOnly) live.Stop();
            else if (again) Try(Play);  // what plays next has two back channels again
            filmOnly = false;
            Refresh();
        }

        void Devices()
        {
            // The two that were used last stay in the lists while they are switched off.
            Task.Run(() => SoundDevice.All(settings.LiveFrom, settings.LiveTo)).ContinueWith(t => Window.Dispatcher.Invoke(() =>
            {
                deviceTrouble = t.IsFaulted ? "The sound devices cannot be read: " + t.Exception.InnerException.Message : "";
                if (t.IsFaulted || new[] { "From", "To" }.Any(b => Get<ComboBox>(b).IsDropDownOpen)) return;
                filling = true;
                // Of several virtual devices, one that is set to 7.1 already is the best. VLC cannot use more channels than that.
                Fill("From", t.Result, settings.LiveFrom, t.Result.Where(d => d.Virtual).OrderByDescending(d => d.Channels == 8 ? 100 : d.Channels > 8 ? 0 : d.Channels));
                // A real one with spatial sound for loudspeakers that is not Dolby's is best. Then one that takes DTS:X, one with Dolby's, one that takes 5.1 or 7.1, and headphones with spatial sound.
                Fill("To", t.Result, settings.LiveTo, t.Result.Where(d => !d.Virtual && !d.Software && (d.HasSpatial || d.Channels >= 6 || d.DtsX == "yes"))
                    .OrderByDescending(d => d.HasSpatial && !d.Headphones && !d.Dolby ? 4 : d.DtsX == "yes" ? 3 : d.HasSpatial && !d.Headphones ? 2 : d.Channels >= 6 ? 1 : 0));
                filling = false;
                Hints();
            }));
        }

        void Fill(string name, List<SoundDevice> all, string wanted, IEnumerable<SoundDevice> good)
        {
            var box = Get<ComboBox>(name);
            box.ItemsSource = all;
            var last = all.FirstOrDefault(d => d.Id == wanted);
            // At another connector, Windows takes the same TV for a new device and only changes the number in front of its name. But two TVs of one maker can have one name too.
            var again = last == null || last.Connected || live.Now != Live.State.Stopped ? null : all.FirstOrDefault(d => d.Connected && d.Equipment == last.Equipment && d.DtsX == last.DtsX);
            box.SelectedItem = again ?? last ?? good.FirstOrDefault();
        }

        void Remember()
        {
            settings.LiveFrom = (Get<ComboBox>("From").SelectedItem as SoundDevice)?.Id ?? settings.LiveFrom;
            settings.LiveTo = (Get<ComboBox>("To").SelectedItem as SoundDevice)?.Id ?? settings.LiveTo;
            Try(settings.Save);
        }

        void Hints()
        {
            var from = Get<ComboBox>("From").SelectedItem as SoundDevice;
            var to = Get<ComboBox>("To").SelectedItem as SoundDevice;
            if ((from == null || !from.Connected) && GetSystemMetrics(0x1000) != 0)  // SystemParameters.IsRemoteSession keeps its first answer for good
                Hint("FromHint", "Care", "You are signed in by Remote Desktop, so Windows hides this PC's own sound devices. Open this page at the PC itself.");
            else if (from == null) Hint("FromHint", "Care", "No virtual sound device was found. See step 3 below.");
            else if (!from.Connected) Hint("FromHint", "Care", "Windows does not offer this device at the moment. Choose another one, or see step 3 below.");
            else if (!from.Virtual) Hint("FromHint", "Care", from.Software ? "This device belongs to another program. If that program plays the sound too, you hear it twice." : "This looks like a real device. You may hear the sound twice.");
            else if (from.Channels < 6) Hint("FromHint", "Care", "Set to " + from.Channels + " channels, so games send only stereo there. Set it to 8 channels (7.1), see step 3 below.");
            else if (from.Channels == 6) Hint("FromHint", "Good", "Set to 5.1. Good, 7.1 is better.");
            else if (from.Channels <= 8) Hint("FromHint", "Good", "Set to 7.1. Good.");
            else Hint("FromHint", "Care", "Set to " + from.Channels + " channels. Only sources with ceiling sound of their own need that. For films and games, set it to 8 channels (7.1), see step 3 below.");

            bool never = to != null && to.DtsX == "no";  // then the program from DTS does not help either
            string instead = "If it is a TV, connect the PC straight to your soundbar or receiver instead, see step 1 below.";
            if (to == null) Hint("ToHint", "Care", "Choose the HDMI output with your soundbar, receiver or TV. See steps 1 and 2 below.");
            else if (!to.Connected) Hint("ToHint", "Care", "This device is switched off or not connected.");
            else if (to.Software) Hint("ToHint", "Care", "This device exists only in software. Nothing is heard unless its program plays the sound on.");
            else if (to.Dolby) Hint("ToHint", "Care", to.Spatial + " is on, so a program made by Dolby makes the sound there. " +
                (never ? "Windows does not offer DTS:X for this device. " + instead : "To do without it, choose DTS:X for home theater instead, see step 2 below."));
            else if (to.Headphones) Hint("ToHint", "Good", to.Spatial + " is on. That is made for headphones.");
            else if (to.HasSpatial) Hint("ToHint", "Good", to.Spatial + " is on, so Overhead sends its ceiling sound there.");
            else if (to.Spatial == "unknown") Hint("ToHint", "Care", "Windows does not say whether spatial sound is on. Just try it.");
            else if (to.Channels >= 6) Hint("ToHint", "Care", "Spatial sound is off. Overhead plays plain " + (to.Channels >= 8 ? "7.1" : "5.1") + " there, and the ceiling is left to your soundbar or receiver. " +
                (never ? "Windows does not offer DTS:X for this device." : "For Overhead's ceiling sound, choose DTS:X for home theater, see step 2 below."));
            else Hint("ToHint", "Care", "Spatial sound is off, and Windows sends only stereo there. " +
                (never ? "It does not offer DTS:X for this device. " + instead : "Choose DTS:X for home theater, see step 2 below."));
        }

        void Hint(string name, string colour, string text)
        {
            var t = Get<TextBlock>(name);
            t.Text = text;
            t.Foreground = (Brush)Window.Resources[colour];
        }

        void ShowLive()
        {
            var on = live.Now != Live.State.Stopped;
            var status = live.Status;
            Get<Button>("LiveButton").Content = on ? "Stop" : "Start";
            foreach (var name in new[] { "From", "To", "Refresh", "TestSpeakers" }) Get<Control>(name).IsEnabled = !on;
            Shown("Meters", status != null && !live.Testing);
            var text = Get<TextBlock>("LiveText");
            if (!on)
            {
                text.Text = deviceTrouble.Length > 0 ? deviceTrouble : "Play a film here, or press Start before you play a game. Until then the game cannot be heard.";
                text.Foreground = (Brush)Window.Resources[deviceTrouble.Length > 0 ? "Care" : "Dim"];
                return;
            }
            if (status == null)
            {
                format = "";  // when sound plays again, the devices are read again too: one may have come back
                bool trouble = live.Now == Live.State.Retrying;
                text.Text = trouble ? live.Message + ". Trying again every two seconds." : "Starting…";
                text.Foreground = (Brush)Window.Resources[trouble ? "Care" : "Dim"];
                return;
            }
            text.Foreground = Window.Foreground;
            if (status.Text("format") != format)  // somebody has chosen another one in Windows, and the hints still name the old one
            {
                format = status.Text("format");
                Devices();
            }
            if (live.Testing)
            {
                text.Text = "Speaker test through " + status.Text("format") + ". You should hear noise from here: " + status.Text("speaker") + ".";
                return;
            }
            double level = status.Number("inDb");
            var source = status.Number("top") > .5 ? "7.1.4, and its own ceiling sound is used" : status.Number("back") > .5 ? "7.1" : status.Number("surround") > .5 ? "5.1" : status.Number("centre") > .5 ? "3.0" : "stereo";
            long faults = (long)(status.Number("gaps") + status.Number("skips"));
            text.Text = string.Format("Playing through {0}. {1} Delay in Overhead {2:N0} ms.{3}{4}", status.Text("format"),
                level < -90 ? "Nothing is coming in yet." : "The source is " + source + ".", status.Number("latencyMs"), faults > 0 ? " Dropouts so far: " + faults + "." : "",
                film != null ? " If voices and lips do not match, see Films below." : "");
            bool ceiling = status.Text("heights") != "False";
            Shown("TopText", ceiling);
            Shown("TopMeter", ceiling);
            Get<ProgressBar>("InMeter").Value = Math.Max(0, 1 + level / 60);
            Get<ProgressBar>("TopMeter").Value = Math.Max(0, 1 + status.Number("heightsDb") / 60);
        }

        // ---- settings, limits, closing --------------------------------------

        static readonly double[] strengths = { 0.7, 1, 1.3 };

        void Choices()
        {
            var language = Get<ComboBox>("Language");
            language.ItemsSource = CultureInfo.GetCultures(CultureTypes.NeutralCultures).Where(c => c.ThreeLetterISOLanguageName.Length == 3)
                .GroupBy(c => c.ThreeLetterISOLanguageName).Select(g => new Choice { Key = g.Key, Name = Languages.Name(g.Key) })
                .OrderBy(c => c.Name, StringComparer.CurrentCultureIgnoreCase).ToList();
            language.SelectedValuePath = "Key";
            language.SelectedValue = settings.Language;
            language.SelectionChanged += (s, e) => { if (language.SelectedValue != null) { settings.Language = (string)language.SelectedValue; Try(settings.Save); } };

            var strength = Get<ComboBox>("Strength");
            strength.SelectedIndex = settings.Strength < 0.9 ? 0 : settings.Strength > 1.1 ? 2 : 1;
            strength.SelectionChanged += (s, e) =>
            {
                settings.Strength = strengths[strength.SelectedIndex];
                Try(settings.Save);
                if (live.Now != Live.State.Stopped && !live.Testing) Try(Play);  // starts again with the new value
            };

            Click("ChooseOut", () => { var f = Folder.Choose(Window, "Where to save new films"); if (f != null) SaveTo(f); });
            Click("OutBeside", () => SaveTo(""));
            Click("ChooseWork", () =>
            {
                if (looking > 0) throw new UserError("Overhead is still looking for films in a folder. Wait until that is done, then change the work folder.");
                if (worker.Busy != null) throw new UserError("A film is in work. Press Pause and wait until this step is done, then change the folder.");
                var f = Folder.Choose(Window, "Where to keep large files while a film is in work");
                if (f == null) return;
                if (Directory.EnumerateFileSystemEntries(f).Any() && !Store.Is(f)) f = Path.Combine(f, "Overhead");
                if (f.Equals(settings.WorkFolder, StringComparison.OrdinalIgnoreCase)) return;
                try { Worker.Move(ref store, ref worker, settings, f, settings.Save); }
                finally { Places(); Refresh(); }
            });
            Places();
        }

        void SaveTo(string folder) { settings.OutputFolder = folder; settings.Save(); MeasureAgain(); Places(); }

        /// <summary>Films that wait for free space may need less of it after a change here, or need it on another drive. The worker finds out, and says it.</summary>
        void MeasureAgain()
        {
            foreach (var job in store.Jobs.Where(j => j.Room > 0)) worker.Change(job, () => { job.Room = 0; job.Note = ""; });
        }

        void Places()
        {
            Get<TextBlock>("OutText").Text = string.IsNullOrEmpty(settings.OutputFolder) ? "Next to the original film." : settings.OutputFolder + "\nWhole folders keep their subfolders there.";
            long free = Store.FreeBytes(settings.WorkFolder);
            Get<TextBlock>("WorkText").Text = settings.WorkFolder + "\nWhile a two-hour film is in work, 24 GB have to be free here. If the new film goes to the same drive, it can be more: the size of the film plus 13 GB. Afterwards only Overhead's list of films stays there." +
                (free < long.MaxValue ? string.Format(" {0:N0} GB are free on this drive.", free / 1e9) : "");
        }

        void Limits()
        {
            var page = Get<StackPanel>("Limits");
            using (var reader = new StreamReader(typeof(Main).Assembly.GetManifestResourceStream("Limits.txt")))
                for (string line; (line = reader.ReadLine()) != null;)
                {
                    if (line.Length == 0) continue;
                    bool head = line.StartsWith("# "), point = line.StartsWith("- ");
                    var text = new TextBlock { Style = (Style)Window.Resources[head ? "Head" : "Hint"], Foreground = Window.Foreground };
                    var row = new DockPanel { Margin = new Thickness(0, head && page.Children.Count > 0 ? 18 : 0, 0, 6) };
                    if (point) row.Children.Add(new TextBlock { Text = "•", Width = 18, Style = (Style)Window.Resources["Hint"] });
                    row.Children.Add(text);
                    Say(text, head || point ? line.Substring(2) : line);
                    page.Children.Add(row);
                }
        }

        /// <summary>Shows a text in which web addresses can be clicked. Only for texts of this app's own.</summary>
        void Say(TextBlock where, string text)
        {
            if ((string)where.Tag == text) return;  // a link that is made anew while somebody clicks on it does nothing
            where.Tag = text;
            where.Inlines.Clear();
            foreach (var part in Regex.Split(text, @"(https://\S+)"))
                if (part.StartsWith("https://"))
                {
                    var link = new Hyperlink(new Run(part)) { Foreground = (Brush)Window.Resources["Accent"] };
                    link.Click += (s, e) => Try(() => Launch(part));
                    where.Inlines.Add(link);
                }
                else where.Inlines.Add(new Run(part));
        }

        /// <summary>A warning about one's own equipment, to be read before the live sound is set up. It stands in a file next to this program, if there is one.</summary>
        void OwnNote()
        {
            var file = Path.Combine(AppDomain.CurrentDomain.BaseDirectory, "Overhead note.txt");
            if (!File.Exists(file)) return;
            Try(() => { Get<TextBlock>("OwnNote").Text = File.ReadAllText(file).Trim(); Shown("OwnNote", true); });
        }

        void Closing(object sender, CancelEventArgs e)
        {
            var busy = worker.Busy;
            if (busy != null && !ending && MessageBox.Show(Window, "\"" + busy.Name + "\" is still in work. If you close Overhead now, this step starts over next time.\n\nClose anyway?",
                "Overhead", MessageBoxButton.YesNo) != MessageBoxResult.Yes) { e.Cancel = true; return; }
            if (film != null && !ending && MessageBox.Show(Window, "A film is playing through Overhead. If you close Overhead now, it goes on without sound.\n\nClose anyway?",
                "Overhead", MessageBoxButton.YesNo) != MessageBoxResult.Yes) { e.Cancel = true; return; }
            timer.Stop();
            live.Stop();
            worker.Quit();
            store.Close();
        }

        void Shown(string name, bool yes) { Get<FrameworkElement>(name).Visibility = yes ? Visibility.Visible : Visibility.Collapsed; }
        static void Launch(string what, string with = "") { Process.Start(new ProcessStartInfo(what, with) { UseShellExecute = true })?.Dispose(); }

        [DllImport("dwmapi.dll")] static extern int DwmSetWindowAttribute(IntPtr window, int what, ref int value, int size);
        [DllImport("user32.dll")] static extern int GetSystemMetrics(int what);
    }

    /// <summary>Windows' own "choose a folder" dialog, which the .NET Framework does not offer.</summary>
    static class Folder
    {
        public static string Choose(Window owner, string title)
        {
            var dialog = (IFileDialog)new FileOpenDialog();
            dialog.GetOptions(out uint options);
            dialog.SetOptions(options | 0x20 | 0x40);  // folders only, and only real ones
            dialog.SetTitle(title);
            if (dialog.Show(new WindowInteropHelper(owner).Handle) != 0) return null;
            dialog.GetResult(out IShellItem item);
            item.GetDisplayName(0x80058000, out string path);
            return path;
        }

        [ComImport, Guid("DC1C5A9C-E88A-4DDE-A5A1-60F82A20AEF7")] class FileOpenDialog { }

        [ComImport, Guid("42F85136-DB7E-439C-85F1-E4075D135FC8"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
        interface IFileDialog
        {
            [PreserveSig] int Show(IntPtr owner);
            void SetFileTypes(uint count, IntPtr types);
            void SetFileTypeIndex(uint index);
            void GetFileTypeIndex(out uint index);
            void Advise(IntPtr events, out uint cookie);
            void Unadvise(uint cookie);
            void SetOptions(uint options);
            void GetOptions(out uint options);
            void SetDefaultFolder(IShellItem item);
            void SetFolder(IShellItem item);
            void GetFolder(out IShellItem item);
            void GetCurrentSelection(out IShellItem item);
            void SetFileName([MarshalAs(UnmanagedType.LPWStr)] string name);
            void GetFileName([MarshalAs(UnmanagedType.LPWStr)] out string name);
            void SetTitle([MarshalAs(UnmanagedType.LPWStr)] string title);
            void SetOkButtonLabel([MarshalAs(UnmanagedType.LPWStr)] string text);
            void SetFileNameLabel([MarshalAs(UnmanagedType.LPWStr)] string text);
            void GetResult(out IShellItem item);
        }

        [ComImport, Guid("43826D1E-E718-42EE-BC55-A1E261C37BFE"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
        interface IShellItem
        {
            void BindToHandler(IntPtr context, ref Guid handler, ref Guid id, out IntPtr result);
            void GetParent(out IShellItem parent);
            void GetDisplayName(uint kind, [MarshalAs(UnmanagedType.LPWStr)] out string name);
        }
    }
}
