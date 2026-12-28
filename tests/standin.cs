// Takes the place of overhead-core.exe in tests/window.ps1 and test_app.py: pretends to
// have sound devices and to play, and notes in "arguments" how it was started. The
// speaker test ends by itself after 3 s, as the real one does after its round.
// Next to it, a file "gone" makes the output device go away, "garbled" makes it
// say something that is no JSON, "weak" puts it on a processor without AVX2,
// "off" switches the living room off, "dolby"
// gives it Dolby's spatial sound, and "old" makes it a TV that takes no DTS:X.
// "moved" shows it at another connector, and "twin" a second TV there that has
// the same name and takes no DTS:X. Named vlc.exe, it takes the place of VLC: it
// notes in "film" how it was started, and "plays" until a file "over" appears.
using System; using System.IO; using System.Threading;
static class StandIn
{
    static string here = AppDomain.CurrentDomain.BaseDirectory;
    static bool Is(string file) { return File.Exists(Path.Combine(here, file)); }

    static string Device(string id, string name, int channels, string spatial, bool connected, bool software)
    {
        return "{\"id\":\"" + id + "\",\"name\":\"" + name + "\",\"connected\":" + (connected ? "true" : "false") + ",\"software\":" + (software ? "true" : "false") + ",\"channels\":" + channels +
            ",\"rate\":48000,\"spatial\":\"" + spatial + "\",\"dtsx\":\"" + (id == "c" && !Is("old") || id == "g" && !Is("twin") ? "yes" : "no") + "\",\"default\":" + (id == "a" ? "true}" : "false}");
    }

    static int Main(string[] args)
    {
        if (AppDomain.CurrentDomain.FriendlyName == "vlc.exe")
        {
            File.WriteAllLines(Path.Combine(here, "film"), args);
            for (int i = 0; i < 300 && !Is("over"); i++) Thread.Sleep(100);
            return 0;
        }
        if (args[0] == "ready")
        {
            if (Is("weak")) Console.Error.WriteLine("ERROR this processor is too old for Overhead: it does not know AVX2");
            return Is("weak") ? 1 : 0;
        }
        if (args[0] == "devices")
        {
            // Those that are asked for by name are listed even if they are switched off.
            var living = Is("off") ? (Array.IndexOf(args, "c") < 0 ? "" : "," + Device("c", "Living room (High Definition Audio)", 0, "unknown", false, false))
                : "," + Device("c", "Living room (High Definition Audio)", 2, Is("dolby") ? "Dolby Atmos for home theater" : "DTS:X for home theater", true, false);
            Console.WriteLine("[" + Device("a", "Speakers (Realtek)", 2, "off", true, false) + "," + Device("d", "Line 1 (Virtual Audio Cable)", 12, "unsupported", true, true) + "," +
                Device("b", "Speakers (Steam Streaming Speakers)", 8, "unsupported", true, true) + "," + Device("f", "FxSound Speakers (FxSound Audio Enhancer)", 8, "off", true, true) +
                (Is("off") ? "" : "," + Device("e", "Bedroom (High Definition Audio)", 8, "off", true, false)) + living +
                (Is("moved") || Is("twin") ? "," + Device("g", "4 - Living room (High Definition Audio)", 2, "off", true, false) : "") + "]");
            return 0;
        }
        File.WriteAllText(Path.Combine(here, "arguments"), string.Join(" ", args));
        bool plain = Array.IndexOf(args, "e") >= 0, test = Array.IndexOf(args, "test") >= 0;
        bool stop = false;
        new Thread(() => { while (Console.In.Read() >= 0) { } stop = true; }) { IsBackground = true }.Start();
        for (int lines = 0; !stop && !(test && lines == 15); lines++)
        {
            if (Is("gone")) { Console.Error.WriteLine("ERROR the output went away (code 0x88890004)"); return 1; }
            if (Is("garbled")) Console.WriteLine("{\"inDb\":inf}");
            else
            Console.WriteLine("{\"format\":\"" + (plain ? "plain 7.1" : Is("dolby") ? "Dolby Atmos for home theater" : "DTS:X for home theater") + "\",\"spatial\":" + (plain ? "false,\"heights\":false" : "true,\"heights\":true") +
                ",\"speaker\":\"" + (test ? "ceiling, front left" : "") + "\",\"bufferMs\":22.0,\"latencyMs\":45,\"ppm\":3,\"gaps\":0,\"skips\":0,\"centre\":1.00,\"surround\":1.00,\"back\":1.00,\"inDb\":-18,\"heightsDb\":" + (plain ? "-120" : "-29") + "}");
            Console.Out.Flush();
            Thread.Sleep(200);
        }
        return 0;
    }
}
