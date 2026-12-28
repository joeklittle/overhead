// Takes the place of ffprobe.exe in tests/test_app.py. It passes everything on to the real one, which the variable
// REAL_FFPROBE names. But while a recording is read from end to end, the film cannot be read at 30 % of its length,
// as if its drive had failed for a moment.
using System; using System.Diagnostics; using System.IO;
static class BadSpot
{
    static int Main(string[] args)
    {
        string line = Environment.CommandLine, rest = line.Substring(line.StartsWith("\"") ? line.IndexOf('"', 1) + 1 : line.IndexOf(' '));
        FileStream film = null;
        if (line.Contains("format=nb_streams"))
        {
            film = new FileStream(args[args.Length - 1], FileMode.Open, FileAccess.Read, FileShare.ReadWrite);
            film.Lock(film.Length * 3 / 10, 4096);
        }
        using (film)
        using (var p = Process.Start(new ProcessStartInfo(Environment.GetEnvironmentVariable("REAL_FFPROBE"), rest) { UseShellExecute = false }))
        {
            p.WaitForExit();
            return p.ExitCode;
        }
    }
}
