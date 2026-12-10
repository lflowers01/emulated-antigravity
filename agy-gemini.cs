// bin\agy.exe: runs the real Antigravity CLI (agy) against the local gemproxy.
//  - T3 Code uses it as the Antigravity "Binary path" (it calls: agy.exe acp ...).
//    T3 only accepts a custom binary literally named agy.exe, hence the name; bin\ is not on PATH.
//  - Run it with no arguments for Antigravity's own terminal UI.
// It starts the proxy when needed. C# 5 only (built with the csc.exe that ships with Windows).
using System;
using System.Diagnostics;
using System.IO;
using System.Linq;
using System.Net.Sockets;
using System.Text.RegularExpressions;
using System.Threading;

static class Cfg {
    // install root (holds gemproxy.py/config.json); the exe lives in <root>\bin
    public static readonly string Dir = File.Exists(Path.Combine(AppDomain.CurrentDomain.BaseDirectory, "gemproxy.py"))
        ? AppDomain.CurrentDomain.BaseDirectory
        : Path.GetFullPath(Path.Combine(AppDomain.CurrentDomain.BaseDirectory, ".."));

    static string Read(string key) {
        try {
            var m = Regex.Match(File.ReadAllText(Path.Combine(Dir, "config.json")),
                                "\"" + key + "\"\\s*:\\s*(\"((?:[^\"\\\\]|\\\\.)*)\"|\\w+)");
            if (!m.Success) return null;
            return m.Groups[2].Success ? Regex.Unescape(m.Groups[2].Value) : m.Groups[1].Value;
        } catch { return null; }
    }

    public static bool FullAccess { get { return Read("full_access") != "false"; } }

    public static int Port { get { int p; return int.TryParse(Read("port"), out p) ? p : 48765; } }

    // T3 probes the binary with a stripped environment, so never rely on PATH/LOCALAPPDATA alone.
    public static string Python {
        get {
            var p = Read("python");
            if (p != null && File.Exists(p)) return p;
            return "python.exe";
        }
    }
    public static string Pythonw {
        get {
            var w = Path.Combine(Path.GetDirectoryName(Python) ?? "", "pythonw.exe");
            return File.Exists(w) ? w : "pythonw.exe";
        }
    }
    public static string Agy {
        get {
            var a = Read("agy");
            if (a != null && File.Exists(a)) return a;
            return Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), @"agy\bin\agy.exe");
        }
    }

    public static bool Up() {
        try { using (var c = new TcpClient()) { return c.ConnectAsync("127.0.0.1", Port).Wait(500) && c.Connected; } }
        catch { return false; }
    }

    public static void EnsureProxy() {
        if (Up()) return;
        Process.Start(new ProcessStartInfo(Pythonw, Quote(Path.Combine(Dir, "gemproxy.py")) + " serve") {
            UseShellExecute = false, CreateNoWindow = true, WorkingDirectory = Dir });
        for (int i = 0; i < 60 && !Up(); i++) Thread.Sleep(500);  // the HTTP port opens right away
    }

    public static string Quote(string a) {
        if (a.Length > 0 && a.IndexOfAny(new[] { ' ', '\t', '"' }) < 0) return a;
        return "\"" + a.Replace("\\\"", "\\\\\"").Replace("\"", "\\\"") + "\"";
    }
}

class AgyGemini {
    static int Main(string[] args) {
        Environment.SetEnvironmentVariable("GOOGLE_GEMINI_BASE_URL", "http://127.0.0.1:" + Cfg.Port);
        if (string.IsNullOrEmpty(Environment.GetEnvironmentVariable("GEMINI_API_KEY")))
            Environment.SetEnvironmentVariable("GEMINI_API_KEY", "local-proxy");

        bool probe = args.Contains("--version") || args.Contains("--help") || args.Contains("-h");
        bool acp = args.Length > 0 && args[0] == "acp";
        if (!probe) Cfg.EnsureProxy();

        var argv = args.ToList();
        if (!acp && !probe && !argv.Contains("--settings")) {
            // terminal use: tell agy to use the Gemini API backend instead of Google sign-in
            argv.Insert(0, Cfg.Quote(Path.Combine(Cfg.Dir, "agy-settings.json")));
            argv.Insert(0, "--settings");
        }
        // full access (default; config "full_access": false turns it off): no approval prompts in the terminal.
        // Only for chat sessions, not subcommands like "agy mcp list". agy still blocks its own command denylist.
        bool chat = args.Length == 0 || args[0].StartsWith("-");
        if (!acp && !probe && chat && Cfg.FullAccess && !argv.Contains("--dangerously-skip-permissions"))
            argv.Insert(0, "--dangerously-skip-permissions");
        string argline = string.Join(" ", argv.Select(a => a.StartsWith("\"") ? a : Cfg.Quote(a)));
        var psi = (acp && !probe)  // T3 sessions go through the model-list shim in gemproxy.py
            ? new ProcessStartInfo(Cfg.Python, Cfg.Quote(Path.Combine(Cfg.Dir, "gemproxy.py")) + " shim " + Cfg.Quote(Cfg.Agy) + " " + argline)
            : new ProcessStartInfo(Cfg.Agy, argline);
        psi.UseShellExecute = false;  // no CreateNoWindow: it breaks stdio handle inheritance
        try {
            var p = Process.Start(psi);
            p.WaitForExit();
            return p.ExitCode;
        } catch (Exception e) {
            Console.Error.WriteLine("agy-gemini: could not start " + psi.FileName + ": " + e.Message);
            return 1;
        }
    }
}
