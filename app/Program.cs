using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Threading;

namespace Overhead
{
#if CLI
    /// <summary>
    /// The converter without a window, used by the tests and handy for scripts.
    ///   overhead-cli tracks FILE
    ///   overhead-cli run [--work DIR] [--out DIR] [--lang eng] [--strength 1] [--track N] [--patience 120] [FILE or FOLDER ...]
    /// "run" adds what is named, makes all the films on the list that can be made now, and prints one line per film. Exit code 1: a film failed or still waits.
    /// patience: seconds without a sign of life after which a helper program counts as frozen.
    /// </summary>
    static class Program
    {
        static int Main(string[] args)
        {
            Console.OutputEncoding = new System.Text.UTF8Encoding(false);
            var missing = Tools.Locate();
            if (missing != null) { Console.Error.WriteLine(missing); return 2; }
            var options = new Dictionary<string, string>();
            var rest = new List<string>();
            for (int i = 1; i < args.Length; i++)
                if (args[i].StartsWith("--") && i + 1 < args.Length) options[args[i].Substring(2)] = args[++i];
                else rest.Add(args[i]);
            Func<string, string, string> option = (key, otherwise) => options.ContainsKey(key) ? options[key] : otherwise;
            try
            {
                var unknown = options.Keys.Except(new[] { "work", "out", "lang", "strength", "track", "patience" }).FirstOrDefault();
                if (unknown != null) throw new UserError("There is no option --" + unknown + ".");
                var settings = Settings.Load();
                settings.Language = Languages.Normal(option("lang", settings.Language));
                settings.WorkFolder = Path.GetFullPath(option("work", settings.WorkFolder));
                if (option("out", "") != "") settings.OutputFolder = Path.GetFullPath(option("out", ""));
                double strength = settings.Strength;
                if (options.ContainsKey("strength") && !(double.TryParse(options["strength"], System.Globalization.NumberStyles.Float, System.Globalization.CultureInfo.InvariantCulture, out strength) && strength >= 0 && strength <= 1.5))
                    throw new UserError("--strength takes a number from 0 to 1.5, for example 0.7.");
                settings.Strength = strength;
                Watch.Patience = int.Parse(option("patience", Watch.Patience.ToString()));
                switch (args.Length > 0 ? args[0] : "")
                {
                    case "tracks":
                        var media = MediaFile.Read(rest[0], CancellationToken.None);
                        string reason;
                        var best = media.Choose(settings.Language, true, out reason);
                        foreach (var t in media.Audio)
                            Console.WriteLine("{0} {1}: {2}{3}", t == best ? "*" : " ", t.Number, t.Describe(), t.Title.Length > 0 ? " (" + t.Title + ")" : "");
                        if (best == null) Console.WriteLine(reason);
                        return 0;
                    case "run":
                        var store = new Store(settings.WorkFolder);
                        foreach (var path in rest) store.Add(Path.GetFullPath(path), int.Parse(option("track", "-1")));
                        var worker = new Worker(store, settings);
                        while (worker.Step()) { }
                        foreach (var job in store.Jobs) Console.WriteLine(Json.Write(job));
                        store.Close();
                        if (worker.Waits.Length > 0) Console.Error.WriteLine(worker.Waits);  // what holds up all of them
                        return store.Jobs.All(j => j.Stage == Stage.Done || j.Stage == Stage.Skipped) ? 0 : 1;
                    default:
                        Console.Error.WriteLine("overhead-cli tracks FILE | run [--work DIR] [--out DIR] [--lang eng] [--strength 1] [--track N] [--patience 120] [FILE or FOLDER ...]");
                        return 2;
                }
            }
            catch (Exception e) when (e is UserError || e is Frozen || e is IOException || e is UnauthorizedAccessException || e is NotSupportedException || e is ArgumentException || e is FormatException)
            {
                Console.Error.WriteLine(e.Message);  // the last three: a path or a number that is none
                return 1;
            }
        }
    }
#else
    static class Program
    {
        [STAThread]
        static int Main()
        {
            var app = new System.Windows.Application { ShutdownMode = System.Windows.ShutdownMode.OnMainWindowClose };
            app.DispatcherUnhandledException += (s, e) =>
            {
                e.Handled = true;
                System.Windows.MessageBox.Show("Something went wrong: " + e.Exception.Message + "\n\nWork that is finished is safe. If this keeps happening, close Overhead and start it again.", "Overhead");
            };
            var missing = Tools.Locate();
            if (missing != null) { System.Windows.MessageBox.Show(missing, "Overhead"); return 2; }
            try
            {
                return app.Run(new Main(Settings.Load()).Window);
            }
            catch (UserError e) { System.Windows.MessageBox.Show(e.Message, "Overhead"); return 1; }
        }
    }
#endif
}
