// Emulated Antigravity tray app: keeps the gemproxy connector running and shows its health.
// OLED black + Purdue old gold. C# 5 only (built with the csc.exe that ships with Windows).
// Unofficial student project; not affiliated with Purdue University or Google.
using System;
using System.Diagnostics;
using System.Drawing;
using System.Drawing.Drawing2D;
using System.Globalization;
using System.IO;
using System.Net;
using System.Text.RegularExpressions;
using System.Threading;
using System.Windows.Forms;
using Microsoft.Win32;

static class Theme {
    public static readonly Color Bg = Color.Black;
    public static readonly Color Panel = Color.FromArgb(14, 14, 14);
    public static readonly Color Line = Color.FromArgb(38, 38, 38);
    public static readonly Color Text = Color.FromArgb(235, 235, 235);
    public static readonly Color Dim = Color.FromArgb(140, 140, 140);
    public static readonly Color Gold = Color.FromArgb(207, 185, 145);  // Purdue old gold #CFB991
    public static readonly Color Ok = Color.FromArgb(80, 200, 120);
    public static readonly Color Warn = Color.FromArgb(230, 170, 60);
    public static readonly Color Bad = Color.FromArgb(230, 80, 80);
}

class DarkColors : ProfessionalColorTable {
    public override Color ToolStripDropDownBackground { get { return Theme.Panel; } }
    public override Color MenuItemSelected { get { return Color.FromArgb(40, 36, 28); } }
    public override Color MenuItemBorder { get { return Theme.Gold; } }
    public override Color MenuBorder { get { return Theme.Line; } }
    public override Color ImageMarginGradientBegin { get { return Theme.Panel; } }
    public override Color ImageMarginGradientMiddle { get { return Theme.Panel; } }
    public override Color ImageMarginGradientEnd { get { return Theme.Panel; } }
    public override Color SeparatorDark { get { return Theme.Line; } }
    public override Color SeparatorLight { get { return Theme.Line; } }
    public override Color CheckBackground { get { return Color.FromArgb(40, 36, 28); } }
    public override Color CheckSelectedBackground { get { return Color.FromArgb(60, 52, 36); } }
}

class Health {
    public string Status = "offline", Version, Account, LastModel, LastError, GaveUpModel, GaveUpFile;
    public int Requests, Errors, Blocked, Busy, Uptime, GaveUp;
    public double LastRequest, EstUsd, EstLow, EstHigh;
    public double ProxyMsAvg = -1, ProxyMsP50 = -1, TtftMsP50 = -1, TtftMsAvg = -1, WebExtraMsP50 = -1, ReusePct = -1;

    static string S(string json, string key) {
        var m = Regex.Match(json, "\"" + key + "\"\\s*:\\s*(null|\"((?:[^\"\\\\]|\\\\.)*)\"|[-+\\d.eE]+)");
        if (!m.Success || m.Groups[1].Value == "null") return null;
        return m.Groups[2].Success ? Regex.Unescape(m.Groups[2].Value) : m.Groups[1].Value;
    }
    static int I(string json, string key) { double d; return double.TryParse(S(json, key), out d) ? (int)d : 0; }
    static double D(string json, string key) {
        double d;
        return double.TryParse(S(json, key), NumberStyles.Float, CultureInfo.InvariantCulture, out d) ? d : 0;
    }
    static double DN(string json, string key) {
        double d;
        var s = S(json, key);
        return s != null && double.TryParse(s, NumberStyles.Float, CultureInfo.InvariantCulture, out d) ? d : -1;
    }
    static string FormatMs(double ms, bool alwaysMs) {
        if (!alwaysMs && Math.Round(ms) >= 1000.0)
            return (ms / 1000.0).ToString("0.0", CultureInfo.InvariantCulture) + "s";
        if (ms > 0 && ms < 10.0)
            return ms.ToString("0.#", CultureInfo.InvariantCulture) + " ms";
        return Math.Round(ms).ToString("N0", CultureInfo.InvariantCulture) + " ms";
    }
    // What this uptime's requests would have cost on the paid Gemini API (connector's estimate, with its range).
    public string ApiCost {
        get {
            Func<double, string> f = v => "$" + v.ToString(v < 100 ? "N2" : "N0", CultureInfo.InvariantCulture);
            return f(EstUsd) + " (" + f(EstLow) + " to " + f(EstHigh) + ")";
        }
    }
    public string AvgDelay {
        get {
            if (ProxyMsAvg < 0) return "-";
            string s = FormatMs(ProxyMsAvg, true) + " proxy";
            if (WebExtraMsP50 >= 0) s += "  (+" + FormatMs(WebExtraMsP50, false) + " vs API)";
            return s;
        }
    }

    public static Health Parse(string j) {
        var h = new Health();
        if (string.IsNullOrEmpty(j)) return h;
        h.Status = S(j, "status") ?? "unknown"; h.Version = S(j, "version"); h.Account = S(j, "account");
        h.LastModel = S(j, "last_model"); h.LastError = S(j, "last_error");
        h.Requests = I(j, "requests"); h.Errors = I(j, "errors"); h.Blocked = I(j, "blocked");
        h.Busy = I(j, "busy"); h.Uptime = I(j, "uptime");
        h.GaveUp = I(j, "gave_up"); h.GaveUpModel = S(j, "gave_up_model"); h.GaveUpFile = S(j, "gave_up_file");
        h.LastRequest = D(j, "last_request");
        h.EstUsd = D(j, "est_usd"); h.EstLow = D(j, "est_low"); h.EstHigh = D(j, "est_high");
        h.ProxyMsAvg = DN(j, "proxy_ms_avg"); h.ProxyMsP50 = DN(j, "proxy_ms_p50");
        h.TtftMsP50 = DN(j, "ttft_ms_p50"); h.TtftMsAvg = DN(j, "ttft_ms_avg");
        h.WebExtraMsP50 = DN(j, "web_extra_ms_p50"); h.ReusePct = DN(j, "reuse_pct");
        return h;
    }

    public static Health Fetch(int port) {
        try {
            var req = (HttpWebRequest)WebRequest.Create("http://127.0.0.1:" + port + "/health");
            req.Timeout = 2000;
            using (var r = req.GetResponse())
            using (var sr = new StreamReader(r.GetResponseStream()))
                return Parse(sr.ReadToEnd());
        } catch { return new Health(); }
    }

    public string Label {
        get {
            if (Status == "ready" && Busy > 0) return "Working";
            switch (Status) {
                case "ready": return "Ready";
                case "starting": return "Starting";
                case "signed_out": return "Signed out";
                case "error": return "Error";
                case "offline": return "Stopped";
                default: return Status;
            }
        }
    }
    public Color Dot {
        get {
            if (Status == "ready") return Busy > 0 ? Theme.Gold : Theme.Ok;
            if (Status == "starting") return Theme.Warn;
            if (Status == "offline") return Theme.Dim;
            return Theme.Bad;
        }
    }
    public string Ago {
        get {
            if (LastRequest <= 0) return "never";
            var s = (int)((DateTime.UtcNow - new DateTime(1970, 1, 1)).TotalSeconds - LastRequest);
            return s < 60 ? s + "s ago" : s < 3600 ? (s / 60) + "m ago" : (s / 3600) + "h ago";
        }
    }
}

class TrayApp : ApplicationContext {
    const string RunKey = @"Software\Microsoft\Windows\CurrentVersion\Run", RunName = "EmulatedAntigravity";
    readonly string dir = AppDomain.CurrentDomain.BaseDirectory;
    public string Dir { get { return dir; } }
    readonly NotifyIcon icon = new NotifyIcon();
    readonly System.Windows.Forms.Timer timer = new System.Windows.Forms.Timer();
    readonly Bitmap logo;
    Health health = new Health();
    string lastStatus = "";
    int lastGaveUp = -1;
    public const string Repo = "lflowers01/emulated-antigravity";
    // every update is a commit on main, so this lists each one with the same title the update pop-up shows
    public const string HistoryUrl = "https://github.com/" + Repo + "/commits/main";
    public static void OpenHistory() { try { Process.Start(HistoryUrl); } catch { } }
    readonly System.Windows.Forms.Timer updateTimer = new System.Windows.Forms.Timer();
    UpdateForm update;  // -1 until the first reading, so blocks from before the tray started don't pop up
    ReportForm report;
    int busyAction;
    volatile bool stoppedByUser;
    readonly object proxyLock = new object();
    readonly object configLock = new object();
    StatusForm form;
    ToolStripMenuItem miStatus, miStartStop, miStartup;

    public int Port { get { int p; return int.TryParse(ConfigValue("port"), out p) ? p : 48765; } }

    public Bitmap Logo { get { return logo; } }

    internal TrayApp(string testDir) {
        dir = testDir;
        var logoPath = Path.Combine(dir, @"assets\icon.png");
        logo = File.Exists(logoPath) ? new Bitmap(new MemoryStream(File.ReadAllBytes(logoPath))) : null;
    }

    public TrayApp() {
        var forceHandle = ui.Handle;
        var logoPath = Path.Combine(dir, @"assets\icon.png");  // load from bytes so updates can replace the file
        logo = File.Exists(logoPath) ? new Bitmap(new MemoryStream(File.ReadAllBytes(logoPath))) : null;
        var menu = new ContextMenuStrip { Renderer = new ToolStripProfessionalRenderer(new DarkColors()), ShowImageMargin = false };
        menu.ForeColor = Theme.Text;
        miStatus = new ToolStripMenuItem("Emulated Antigravity") { Enabled = false };
        miStartStop = new ToolStripMenuItem("Stop connector", null, delegate { ToggleProxy(); });
        miStartup = new ToolStripMenuItem("Start with Windows", null, delegate { SetStartup(!StartupEnabled()); }) { CheckOnClick = false };
        menu.Items.AddRange(new ToolStripItem[] {
            miStatus,
            new ToolStripSeparator(),
            new ToolStripMenuItem("Status && settings...", null, delegate { ShowForm(); }),
            new ToolStripMenuItem("Open Antigravity (terminal)", null, delegate { OpenTerminal(); }),
            new ToolStripSeparator(),
            miStartStop,
            new ToolStripMenuItem("Sign in / switch account...", null, delegate { SignIn(false); }),
            new ToolStripMenuItem("Sign out", null, delegate { SignOut(); }),
            new ToolStripSeparator(),
            new ToolStripMenuItem("Open log", null, delegate { OpenFile("proxy.log"); }),
            new ToolStripMenuItem("Open last prompt", null, delegate { OpenFile("last_prompt.txt"); }),
            new ToolStripMenuItem("Open Gemini Enterprise (web)", null, delegate { OpenWeb(); }),
            new ToolStripMenuItem("Add to T3 Code", null, delegate { RunPy("setup-t3", true); }),
            new ToolStripMenuItem("Check for updates...", null, delegate { CheckForUpdate(true); }),
            new ToolStripMenuItem("Version history", null, delegate { OpenHistory(); }),
            miStartup,
            new ToolStripSeparator(),
            new ToolStripMenuItem("Quit (stops connector)", null, delegate { Quit(); }),
        });
        foreach (ToolStripItem it in menu.Items) it.ForeColor = Theme.Text;
        miStatus.ForeColor = Theme.Gold;
        menu.Opening += delegate { miStartup.Checked = StartupEnabled(); };
        icon.ContextMenuStrip = menu;
        icon.MouseClick += (s, e) => { if (e.Button == MouseButtons.Left) ShowForm(); };
        icon.BalloonTipClicked += delegate { if (health.Status == "signed_out") SignIn(false); };
        icon.Visible = true;

        StartProxy();
        Refresh();
        timer.Interval = 4000;
        timer.Tick += delegate { Refresh(); };
        timer.Start();
        updateTimer.Interval = 60 * 1000;  // first check a minute after start, then every 6 hours
        updateTimer.Tick += delegate { updateTimer.Interval = 6 * 3600 * 1000; CheckForUpdate(false); };
        updateTimer.Start();
    }

    // ---------------------------------------------------------------- updates
    // Newest commit on main as {sha, first line of its message}: anonymous GitHub API if the repo is public,
    // else the GitHub CLI's sign-in. null if neither works.
    static string[] LatestVersion() {
        string json = null;
        try {
            var req = (HttpWebRequest)WebRequest.Create("https://api.github.com/repos/" + Repo + "/commits/main");
            req.UserAgent = "EmulatedAntigravity"; req.Accept = "application/vnd.github+json"; req.Timeout = 10000;
            using (var r = req.GetResponse()) using (var sr = new StreamReader(r.GetResponseStream())) json = sr.ReadToEnd();
        } catch { }
        if (json == null) try {
            using (var p = Process.Start(new ProcessStartInfo("gh", "api repos/" + Repo + "/commits/main") {
                UseShellExecute = false, CreateNoWindow = true, RedirectStandardOutput = true, RedirectStandardError = true })) {
                p.BeginErrorReadLine();
                json = p.StandardOutput.ReadToEnd();
                p.WaitForExit(15000);
            }
        } catch { }
        if (json == null) return null;
        var sha = Regex.Match(json, "\"sha\"\\s*:\\s*\"([0-9a-f]{40})\"");  // the first sha is the commit's own
        if (!sha.Success) return null;
        var msg = Regex.Match(json, "\"message\"\\s*:\\s*\"((?:[^\"\\\\]|\\\\.)*)\"");  // the first message is commit.message
        string line = "";
        try { if (msg.Success) line = Regex.Unescape(msg.Groups[1].Value).Split('\n')[0].Trim(); } catch { }
        return new[] { sha.Groups[1].Value, line };
    }

    // manual = the tray menu's "Check for updates...": ignores "Not now" and always answers
    void CheckForUpdate(bool manual) {
        ThreadPool.QueueUserWorkItem(delegate {
            var info = LatestVersion();
            if (info == null) {
                if (manual) form_invoke(delegate { icon.ShowBalloonTip(4000, "Emulated Antigravity",
                    "Couldn't reach GitHub to check for updates. Check your internet connection and try again later.", ToolTipIcon.Warning); });
                return;
            }
            string latest = info[0], news = info[1];
            var vf = Path.Combine(dir, "version.txt");
            string mine = null;
            try { mine = File.ReadAllText(vf).Trim(); } catch { }
            if (string.IsNullOrEmpty(mine) && !manual) {  // installed before version tracking: count the current code as this version
                try { File.WriteAllText(vf, latest); } catch { }
                return;
            }
            UpdateChecked = true;
            Available = latest == mine ? null : new[] { latest, news };  // the status window shows "Update available" even if skipped
            if (latest == mine || (!manual && latest == ConfigValue("update_skipped"))) {
                if (manual) form_invoke(delegate { icon.ShowBalloonTip(3000, "Emulated Antigravity", "You're on the newest version.", ToolTipIcon.Info); });
                return;
            }
            form_invoke(delegate {
                if (!manual && health.Busy > 0) return;  // don't pop up over a running agent step; the next check asks again
                ShowUpdate();
            });
        });
    }

    public string[] Available;  // {sha, title} of a newer version on GitHub, or null
    public bool UpdateChecked;  // GitHub answered at least once since the tray started

    // installed version: semver from /health or gemproxy.py + short commit id and install date from version.txt
    public string InstalledVersion {
        get {
            string ver = health != null ? health.Version : null;
            if (string.IsNullOrEmpty(ver)) {
                try {
                    var m = Regex.Match(File.ReadAllText(Path.Combine(dir, "gemproxy.py")),
                                        "^VERSION\\s*=\\s*\"([^\"]+)\"", RegexOptions.Multiline);
                    if (m.Success) ver = m.Groups[1].Value;
                } catch { }
            }
            if (!string.IsNullOrEmpty(ver) && !ver.StartsWith("v", StringComparison.OrdinalIgnoreCase))
                ver = "v" + ver;
            string sha7 = null, date = null;
            try {
                var vf = Path.Combine(dir, "version.txt");
                if (File.Exists(vf)) {
                    var raw = File.ReadAllText(vf).Trim();
                    if (raw.Length > 0) sha7 = raw.Substring(0, Math.Min(7, raw.Length));
                    date = File.GetLastWriteTime(vf).ToString("MMM d", CultureInfo.InvariantCulture);
                }
            } catch { }
            if (!string.IsNullOrEmpty(ver) && !string.IsNullOrEmpty(sha7))
                return ver + " (" + sha7 + ", " + date + ")";
            if (!string.IsNullOrEmpty(sha7))
                return sha7 + " (" + date + ")";
            if (!string.IsNullOrEmpty(ver))
                return ver;
            return "unknown";
        }
    }

    public void ShowUpdate() {
        if (Available == null) { CheckForUpdate(true); return; }
        if (update != null && !update.IsDisposed) { update.Activate(); return; }
        update = new UpdateForm(this, Available[0], Available[1]);
        update.Show();
    }

    public void Snooze(string version) { SetConfigRaw("update_skipped", version); }  // "Not now": skip this version

    // Runs the NEWEST install.ps1 from GitHub (not the copy in the install folder), so a fixed installer
    // takes effect on the first click. Private repo: fetched through the GitHub CLI's sign-in. Falls back to the local copy.
    public void RunUpdate() {
        string local = Path.Combine(dir, "install.ps1").Replace("'", "''");
        string script =
            "$ProgressPreference = 'SilentlyContinue'\n" +
            "[Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12\n" +
            "$s = $null\n" +
            "try { $s = Invoke-RestMethod 'https://raw.githubusercontent.com/" + Repo + "/main/install.ps1' } catch {}\n" +
            "if (-not $s -and (Get-Command gh -ErrorAction SilentlyContinue)) { $s = (gh api repos/" + Repo + "/contents/install.ps1 -H 'Accept: application/vnd.github.raw') -join \"`n\" }\n" +
            "if ($s) { Invoke-Expression $s } else { & '" + local + "' }\n";
        var psi = new ProcessStartInfo("powershell.exe", "-NoProfile -NoExit -ExecutionPolicy Bypass -EncodedCommand " +
            Convert.ToBase64String(System.Text.Encoding.Unicode.GetBytes(script))) { UseShellExecute = false };
        psi.EnvironmentVariables["EMULATED_ANTIGRAVITY_UPDATE"] = "1";  // the local fallback downloads the new code too
        try { Process.Start(psi); } catch { }
    }

    // ---------------------------------------------------------------- config / paths
    public string ConfigValue(string key) {
        try {
            var m = Regex.Match(File.ReadAllText(Path.Combine(dir, "config.json")),
                                "\"" + key + "\"\\s*:\\s*(\"((?:[^\"\\\\]|\\\\.)*)\"|\\w+)");
            if (!m.Success || (!m.Groups[2].Success && m.Groups[1].Value == "null")) return null;
            return m.Groups[2].Success ? Regex.Unescape(m.Groups[2].Value) : m.Groups[1].Value;
        } catch { return null; }
    }
    string Python { get { var p = ConfigValue("python"); return p != null && File.Exists(p) ? p : "python.exe"; } }
    string Pythonw { get { var w = Path.Combine(Path.GetDirectoryName(Python) ?? "", "pythonw.exe"); return File.Exists(w) ? w : "pythonw.exe"; } }
    static string Q(string s) { return "\"" + s + "\""; }

    // ---------------------------------------------------------------- health / icon
    void Refresh() {
        ThreadPool.QueueUserWorkItem(delegate {
            var h = Health.Fetch(Port);
            try { form_invoke(delegate { Apply(h); }); } catch { }
        });
    }
    readonly Control ui = new Control();  // handle forced in ctor; marshals background work to the UI thread
    void form_invoke(Action a) {
        if (ui.InvokeRequired) ui.BeginInvoke(a); else a();
    }

    void Apply(Health h) {
        health = h;
        string acct = h.Account != null ? h.Account.Split('@')[0] : "";
        string tip = "Emulated Antigravity: " + h.Label;
        if (h.Status == "ready") tip += "\n" + h.Requests + " req, " + h.Errors + " err" + (acct != "" ? ", " + acct : "");
        else if (h.Status == "signed_out") tip += "\nClick to sign in";
        icon.Text = tip.Length > 63 ? tip.Substring(0, 63) : tip;
        icon.Icon = MakeIcon(h.Dot);
        miStatus.Text = "Emulated Antigravity: " + h.Label;
        miStartStop.Text = h.Status == "offline" ? "Start connector" : "Stop connector";
        if (h.Status != lastStatus) {
            if (h.Status == "signed_out")
                icon.ShowBalloonTip(5000, "Emulated Antigravity", "Your Gemini Enterprise session expired. Click here to sign in again.", ToolTipIcon.Warning);
            else if (h.Status == "offline" && lastStatus == "ready" && !stoppedByUser && busyAction == 0)
                StartProxy();  // crashed: bring it back
            lastStatus = h.Status;
        }
        if (h.Status != "offline") {
            if (lastGaveUp >= 0 && h.GaveUp > lastGaveUp && ConfigValue("report_blocks") != "false"
                && (report == null || report.IsDisposed)) {
                report = new ReportForm(this, h);
                report.Show();
            }
            lastGaveUp = h.GaveUp;  // also resets when the connector restarts (counter back to 0)
        }
        if (form != null && !form.IsDisposed) form.Show(h);
    }

    readonly System.Collections.Generic.Dictionary<Color, Icon> icons = new System.Collections.Generic.Dictionary<Color, Icon>();  // Apply runs every poll: build each dot's icon once, or GDI handles run out after hours
    Icon MakeIcon(Color dot) {
        Icon cached;
        if (icons.TryGetValue(dot, out cached)) return cached;
        using (var bmp = new Bitmap(32, 32)) {
            using (var g = Graphics.FromImage(bmp)) {
                g.Clear(Color.Transparent);
                g.InterpolationMode = InterpolationMode.HighQualityBicubic;
                if (logo != null) g.DrawImage(logo, new Rectangle(0, 0, 30, 30));
                g.SmoothingMode = SmoothingMode.AntiAlias;
                using (var b = new SolidBrush(dot)) g.FillEllipse(b, 19, 19, 12, 12);
                using (var p = new Pen(Color.Black, 2)) g.DrawEllipse(p, 19, 19, 12, 12);
            }
            var hIcon = bmp.GetHicon();
            return icons[dot] = Icon.FromHandle(hIcon);
        }
    }

    // ---------------------------------------------------------------- actions
    void StartProxySync() {
        lock (proxyLock) {
            stoppedByUser = false;
            if (Health.Fetch(Port).Status != "offline") return;
            try {
                using (Process.Start(new ProcessStartInfo(Pythonw, Q(Path.Combine(dir, "gemproxy.py")) + " serve") {
                    UseShellExecute = false, CreateNoWindow = true, WorkingDirectory = dir })) { }
            } catch { }
        }
    }

    public void StartProxy() {
        stoppedByUser = false;
        ThreadPool.QueueUserWorkItem(delegate {
            StartProxySync();
            form_invoke(Refresh);
        });
    }

    public void StopProxy() {
        stoppedByUser = true;
        try {
            var req = (HttpWebRequest)WebRequest.Create("http://127.0.0.1:" + Port + "/shutdown");
            req.Method = "POST"; req.ContentLength = 0; req.Timeout = 3000;
            req.GetResponse().Close();
        } catch { }
        for (int i = 0; i < 20 && Health.Fetch(Port).Status != "offline"; i++) Thread.Sleep(250);
    }

    public void ToggleProxy() {
        if (Interlocked.CompareExchange(ref busyAction, 1, 0) != 0) return;
        bool start = health.Status == "offline";
        ThreadPool.QueueUserWorkItem(delegate {
            try {
                if (start) StartProxySync(); else StopProxy();
            } finally {
                Interlocked.Exchange(ref busyAction, 0);
                form_invoke(Refresh);
            }
        });
    }

    public void SignIn(bool fresh) {
        if (Interlocked.CompareExchange(ref busyAction, 1, 0) != 0) return;
        icon.ShowBalloonTip(4000, "Emulated Antigravity", "A browser window will open. Sign in with your Purdue account.", ToolTipIcon.Info);
        ThreadPool.QueueUserWorkItem(delegate {
            bool browserOk = false;
            int code = -1;
            try {
                browserOk = RunPySync("browser-check") == 0;
                if (!browserOk) return;
                StopProxy();  // the browser profile can only be open once
                if (fresh) RunPySync("logout");
                code = RunPySync("login");
                StartProxySync();
            } finally {
                Interlocked.Exchange(ref busyAction, 0);
                form_invoke(delegate {
                    if (!browserOk) {
                        MessageBox.Show("The connector browser could not start. Keep Smart App Control enabled. " +
                            "Check the Windows Code Integrity log and update with an approved browser (see README). " +
                            "Your saved sign-in has been kept.", "Emulated Antigravity");
                    } else {
                        icon.ShowBalloonTip(4000, "Emulated Antigravity", code == 0 ? "Signed in. Connector restarting." : "Sign-in did not finish.",
                                            code == 0 ? ToolTipIcon.Info : ToolTipIcon.Warning);
                    }
                    Refresh();
                });
            }
        });
    }

    public void SignOut() {
        if (busyAction != 0) return;
        if (MessageBox.Show("Sign out of Gemini Enterprise on this PC?\n\nThis deletes the active connector browser profile. Other browser profiles are kept. You'll need to sign in again to use the connector.",
                            "Emulated Antigravity", MessageBoxButtons.OKCancel, MessageBoxIcon.Question) != DialogResult.OK) return;
        if (Interlocked.CompareExchange(ref busyAction, 1, 0) != 0) return;
        ThreadPool.QueueUserWorkItem(delegate {
            try {
                StopProxy();
                RunPySync("logout");
                StartProxySync();
            } finally {
                Interlocked.Exchange(ref busyAction, 0);
                form_invoke(Refresh);
            }
        });
    }

    public bool ShowBrowser { get { return ConfigValue("show_browser") == "true"; } }

    public void SetShowBrowser(bool on) {
        ThreadPool.QueueUserWorkItem(delegate {
            try {  // running: the connector swaps its browser in place, no restart
                var req = (HttpWebRequest)WebRequest.Create("http://127.0.0.1:" + Port + "/browser");
                req.Method = "POST"; req.ContentType = "application/json"; req.Timeout = 3000;
                var b = System.Text.Encoding.UTF8.GetBytes(on ? "{\"show\": true}" : "{\"show\": false}");
                req.ContentLength = b.Length;
                using (var st = req.GetRequestStream()) st.Write(b, 0, b.Length);
                req.GetResponse().Close();
            } catch {  // not running: just save the setting for next start
                lock (configLock) RunPySync("set show_browser " + (on ? "true" : "false"));
            }
            form_invoke(Refresh);
        });
    }

    public void SetConfigRaw(string key, string json) {
        ThreadPool.QueueUserWorkItem(delegate {
            lock (configLock) RunPySync("set " + key + " " + json);
        });
    }

    public void SetConfig(string key, bool on) {
        ThreadPool.QueueUserWorkItem(delegate {
            lock (configLock) RunPySync("set " + key + " " + (on ? "true" : "false"));
            form_invoke(Refresh);
        });
    }

    int RunPySync(string args) {
        try {
            using (var p = Process.Start(new ProcessStartInfo(Python, Q(Path.Combine(dir, "gemproxy.py")) + " " + args) {
                UseShellExecute = false, CreateNoWindow = true, WorkingDirectory = dir })) {
                p.WaitForExit();
                return p.ExitCode;
            }
        } catch { return -1; }
    }

    public void RunPy(string args, bool report) {
        ThreadPool.QueueUserWorkItem(delegate {
            try {
                using (var p = Process.Start(new ProcessStartInfo(Python, Q(Path.Combine(dir, "gemproxy.py")) + " " + args) {
                    UseShellExecute = false, CreateNoWindow = true, RedirectStandardOutput = true, RedirectStandardError = true, WorkingDirectory = dir })) {
                    var stdout = new System.Text.StringBuilder();
                    var stderr = new System.Text.StringBuilder();
                    using (var outDone = new ManualResetEvent(false))
                    using (var errDone = new ManualResetEvent(false)) {
                        p.OutputDataReceived += (s, e) => { if (e.Data == null) outDone.Set(); else lock (stdout) stdout.AppendLine(e.Data); };
                        p.ErrorDataReceived += (s, e) => { if (e.Data == null) errDone.Set(); else lock (stderr) stderr.AppendLine(e.Data); };
                        p.BeginOutputReadLine();
                        p.BeginErrorReadLine();
                        p.WaitForExit();
                        outDone.WaitOne(5000);
                        errDone.WaitOne(5000);
                    }
                    string output = stdout.ToString() + stderr.ToString();
                    if (report) form_invoke(delegate { MessageBox.Show(output.Trim(), "Emulated Antigravity"); });
                }
            } catch (Exception e) { form_invoke(delegate { MessageBox.Show(e.Message, "Emulated Antigravity"); }); }
        });
    }

    public void OpenTerminal() {
        string agy = Path.Combine(dir, @"bin\agy.cmd");
        string home = Environment.GetFolderPath(Environment.SpecialFolder.UserProfile);
        try { Process.Start(new ProcessStartInfo("wt.exe", "-d " + Q(home) + " " + Q(agy)) { UseShellExecute = true }); }
        catch { Process.Start(new ProcessStartInfo("cmd.exe", "/k " + Q(agy)) { WorkingDirectory = home, UseShellExecute = true }); }
    }

    public void OpenFile(string name) {
        var f = Path.Combine(dir, name);
        if (!File.Exists(f)) { MessageBox.Show(name + " doesn't exist yet.", "Emulated Antigravity"); return; }
        Process.Start(new ProcessStartInfo("notepad.exe", Q(f)) { UseShellExecute = true });
    }

    public void OpenWeb() {
        try {
            Process.Start(new ProcessStartInfo(ConfigValue("app_url") ?? "https://vertexaisearch.cloud.google.com/") { UseShellExecute = true });
        } catch { }
    }

    public bool StartupEnabled() {
        using (var k = Registry.CurrentUser.OpenSubKey(RunKey)) return k != null && k.GetValue(RunName) != null;
    }

    public void SetStartup(bool on) {
        using (var k = Registry.CurrentUser.CreateSubKey(RunKey)) {
            if (on) k.SetValue(RunName, Q(Application.ExecutablePath)); else k.DeleteValue(RunName, false);
        }
        if (form != null && !form.IsDisposed) form.Show(health);
    }

    void ShowForm() {
        if (form == null || form.IsDisposed) form = new StatusForm(this, logo);
        form.Show(health);
        form.Show();
        form.Activate();
        form.ClearSelection();
    }

    void Quit() {
        timer.Stop();
        StopProxy();
        icon.Visible = false;
        Application.Exit();
    }

    [System.Runtime.InteropServices.DllImport("shell32.dll", CharSet = System.Runtime.InteropServices.CharSet.Unicode)]
    static extern int SetCurrentProcessExplicitAppUserModelID(string id);

    [STAThread]
    static void Main(string[] args) {
        try { SetCurrentProcessExplicitAppUserModelID("EmulatedAntigravity.Tray.2"); } catch { }  // own taskbar identity, so Windows uses the window's icon, not a stale cached one
        // .NET 4 apps built with csc default to SSL3/TLS 1.0, which GitHub refuses: without this the update check fails
        ServicePointManager.SecurityProtocol |= SecurityProtocolType.Tls12;
        bool created;
        using (new Mutex(true, "EmulatedAntigravityTray", out created)) {
            if (!created) return;  // already running
            Application.EnableVisualStyles();
            var app = new TrayApp();
            if (Array.IndexOf(args, "--show") >= 0) app.ShowFormPublic();
            Application.Run(app);
        }
    }

    public void ShowFormPublic() { ShowForm(); }
}

class StatusForm : Form {
    readonly TrayApp app;
    readonly Label status, details;
    readonly Panel dot;
    readonly Button startStop;
    readonly CheckBox startup, reuse, browser, cleanup, reports, routing;
    readonly TrackBar context;
    readonly TextBox contextBox, idleBox;
    readonly Label contextLabel;
    readonly LinkLabel history;
    readonly Label version, toggle;
    readonly Panel section;
    readonly ToolTip detailsTip = new ToolTip();
    readonly ToolTip tips = new ToolTip();
    bool syncing;
    bool updating;
    bool boxClicked;

    internal TextBox IdleBox { get { return idleBox; } }
    internal TextBox ContextBox { get { return contextBox; } }
    internal Label DetailsLabel { get { return details; } }
    internal Label ToggleLabel { get { return toggle; } }
    internal Panel DebugSection { get { return section; } }
    internal string DetailsToolTip { get { return detailsTip.GetToolTip(details); } }

    internal static Button Btn(string text, EventHandler click) {
        var b = new Button { Text = text, FlatStyle = FlatStyle.Flat, BackColor = Theme.Panel, ForeColor = Theme.Text,
                             Height = 30, Width = 196, Margin = new Padding(4), Cursor = Cursors.Hand, Font = new Font("Segoe UI", 9f) };
        b.FlatAppearance.BorderColor = Theme.Line;
        b.FlatAppearance.MouseOverBackColor = Color.FromArgb(40, 36, 28);
        b.FlatAppearance.MouseDownBackColor = Color.FromArgb(60, 52, 36);
        b.Click += click;
        return b;
    }

    public StatusForm(TrayApp app, Bitmap logoImage) {
        this.app = app;
        Text = "Emulated Antigravity";
        BackColor = Theme.Bg; ForeColor = Theme.Text;
        FormBorderStyle = FormBorderStyle.FixedSingle; MaximizeBox = false;
        StartPosition = FormStartPosition.Manual;
        ClientSize = new Size(440, 652);
        var wa = Screen.PrimaryScreen.WorkingArea;
        Location = new Point(wa.Right - Width - 12, wa.Bottom - Height - 12);
        Font = new Font("Segoe UI", 9.5f);
        try { Icon = new Icon(Path.Combine(app.Dir, @"assets\icon.ico")); }  // every size, so the taskbar gets a crisp big icon
        catch { try { Icon = Icon.ExtractAssociatedIcon(Application.ExecutablePath); } catch { } }

        var logo = new PictureBox { Location = new Point(20, 18), Size = new Size(44, 44), SizeMode = PictureBoxSizeMode.Zoom, Image = logoImage };
        var title = new Label { Text = "Emulated Antigravity", Location = new Point(70, 16), AutoSize = true,
                                Font = new Font("Segoe UI Semibold", 15f), ForeColor = Theme.Text };
        var sub = new Label { Text = "Gemini Enterprise models in Antigravity  ·  for Purdue students", Location = new Point(72, 46),
                              AutoSize = true, ForeColor = Theme.Gold, Font = new Font("Segoe UI", 8.5f) };
        var rule = new Panel { Location = new Point(20, 78), Size = new Size(400, 2), BackColor = Theme.Gold };

        dot = new Panel { Location = new Point(22, 98), Size = new Size(12, 12) };
        dot.Paint += (s, e) => {
            e.Graphics.SmoothingMode = SmoothingMode.AntiAlias;
            using (var b = new SolidBrush((Color)dot.Tag)) e.Graphics.FillEllipse(b, 0, 0, 11, 11);
        };
        dot.Tag = Theme.Dim;
        status = new Label { Location = new Point(42, 92), AutoSize = true, Font = new Font("Segoe UI Semibold", 12f) };
        details = new Label { Location = new Point(22, 124), Size = new Size(400, 172), ForeColor = Theme.Dim, Font = new Font("Consolas", 9f) };
        detailsTip.SetToolTip(details, "Local connector overhead (ms) vs median first-token wait compared to ~1.2s direct Gemini API");

        var flow = new FlowLayoutPanel { Location = new Point(16, 296), Size = new Size(412, 160), BackColor = Theme.Bg };
        startStop = Btn("Stop connector", delegate { app.ToggleProxy(); });
        flow.Controls.AddRange(new Control[] {
            startStop,
            Btn("Open Antigravity (terminal)", delegate { app.OpenTerminal(); }),
            Btn("Sign in / switch account", delegate { app.SignIn(false); }),
            Btn("Sign out", delegate { app.SignOut(); }),
            Btn("Open log", delegate { app.OpenFile("proxy.log"); }),
            Btn("Open last prompt", delegate { app.OpenFile("last_prompt.txt"); }),
            Btn("Open Gemini Enterprise (web)", delegate { app.OpenWeb(); }),
            Btn("Add to T3 Code", delegate { app.RunPy("setup-t3", true); }),
        });
        // collapsible "Debug settings" section under the buttons
        toggle = new Label { Text = "\u25B8  Debug settings", Location = new Point(22, 558), AutoSize = true,
                             ForeColor = Theme.Gold, Cursor = Cursors.Hand, Font = new Font("Segoe UI", 9f) };
        section = new Panel { Location = new Point(16, 582), Size = new Size(412, 132), BackColor = Theme.Bg, Visible = false };
        startup = new CheckBox { Text = "Start with Windows", Location = new Point(22, 464), AutoSize = true, ForeColor = Theme.Text };
        startup.CheckedChanged += delegate { if (!updating) app.SetStartup(startup.Checked); };
        reuse = new CheckBox { Text = "Reuse web chats (faster)", Location = new Point(220, 464), AutoSize = true, ForeColor = Theme.Text };
        tips.SetToolTip(reuse, "On: each agent step continues the previous step's Gemini Enterprise chat and sends only\n" +
            "what's new, so long chats stay fast. Off: every step resends the whole conversation. Applies immediately.");
        reuse.CheckedChanged += delegate { if (!updating) app.SetConfig("reuse_sessions", reuse.Checked); };
        // compaction: the context window the connector reports. Antigravity summarizes a chat as it nears it.
        contextLabel = new Label { Text = "Compact chats near", Location = new Point(22, 496), AutoSize = true, ForeColor = Theme.Text };
        context = new TrackBar { Location = new Point(160, 490), Size = new Size(176, 30), AutoSize = false, Minimum = 1, Maximum = 10,
                                 TickStyle = TickStyle.None, LargeChange = 1, BackColor = Theme.Bg };
        contextBox = new TextBox { Location = new Point(344, 493), Size = new Size(54, 22), MaxLength = 4, TextAlign = HorizontalAlignment.Right,
                                   HideSelection = true, BackColor = Theme.Panel, ForeColor = Theme.Text, BorderStyle = BorderStyle.FixedSingle };
        var kLabel = new Label { Text = "k", Location = new Point(405, 496), AutoSize = true, ForeColor = Theme.Dim };
        var tip = "Antigravity compacts (summarizes) a chat as it nears this many tokens (in thousands).\n" +
                  "Lower = smaller prompts and faster steps in long chats, but older detail is summarized.\n" +
                  "1000k (1M) is the most context. Drag the slider or type a number. Applies to new chats.";
        foreach (Control c in new Control[] { context, contextBox, contextLabel, kLabel }) tips.SetToolTip(c, tip);
        var save = new System.Windows.Forms.Timer { Interval = 600 };  // save once the value settles, not on every tick
        save.Tick += delegate {
            save.Stop();
            int k;
            if (int.TryParse(contextBox.Text, out k) && k >= 10 && k <= 1000) app.SetConfigRaw("context_tokens", (k * 1000).ToString());
        };
        context.ValueChanged += delegate {  // slider: 100k steps
            if (syncing) return;
            syncing = true; contextBox.Text = (context.Value * 100).ToString(); contextBox.SelectionLength = 0; syncing = false;
            if (!updating) { save.Stop(); save.Start(); }
        };
        contextBox.TextChanged += delegate {  // box: any whole number from 10 to 1000 (thousands of tokens)
            int k;
            bool ok = int.TryParse(contextBox.Text, out k) && k >= 10 && k <= 1000;
            contextBox.ForeColor = ok ? Theme.Text : Theme.Bad;
            if (syncing || !ok) return;
            syncing = true; context.Value = Math.Max(1, Math.Min(10, (int)Math.Round(k / 100.0))); syncing = false;
            if (!updating) { save.Stop(); save.Start(); }
        };
        contextBox.KeyPress += (o, e) => { if (!char.IsDigit(e.KeyChar) && !char.IsControl(e.KeyChar)) e.Handled = true; };
        // how long a reused web chat may sit unused before it's dropped (the next step then starts a fresh chat)
        var idleLabel = new Label { Text = "Drop idle chats after", Location = new Point(22, 528), AutoSize = true, ForeColor = Theme.Text };
        idleBox = new TextBox { Location = new Point(160, 525), Size = new Size(44, 22), MaxLength = 4, TextAlign = HorizontalAlignment.Right,
                                HideSelection = true, BackColor = Theme.Panel, ForeColor = Theme.Text, BorderStyle = BorderStyle.FixedSingle };
        var minLabel = new Label { Text = "min", Location = new Point(208, 528), AutoSize = true, ForeColor = Theme.Dim };
        var idleTip = "With 'Reuse web chats' on, a chat unused for this many minutes (1 to 1440) is dropped and deleted.\n" +
                      "The next step then resends the whole conversation in a fresh chat, which is slower.\n" +
                      "Longer = fewer slow restarts after breaks; the kept chat stays in your web history until dropped.";
        foreach (Control c in new Control[] { idleLabel, idleBox, minLabel }) tips.SetToolTip(c, idleTip);
        var saveIdle = new System.Windows.Forms.Timer { Interval = 600 };
        saveIdle.Tick += delegate {
            saveIdle.Stop();
            int m;
            if (int.TryParse(idleBox.Text, out m) && m >= 1 && m <= 1440) app.SetConfigRaw("reuse_idle_minutes", m.ToString());
        };
        idleBox.TextChanged += delegate {
            int m;
            bool ok = int.TryParse(idleBox.Text, out m) && m >= 1 && m <= 1440;
            idleBox.ForeColor = ok ? Theme.Text : Theme.Bad;
            if (ok && !updating && !syncing) { saveIdle.Stop(); saveIdle.Start(); }
        };
        idleBox.KeyPress += (o, e) => { if (!char.IsDigit(e.KeyChar) && !char.IsControl(e.KeyChar)) e.Handled = true; };
        browser = new CheckBox { Text = "Expose browser window", Location = new Point(10, 2), AutoSize = true, ForeColor = Theme.Text };
        tips.SetToolTip(browser, "Shows the browser window the connector uses to stay signed in.\n" +
            "Toggling it doesn't interrupt running requests. Leave it off for normal use.");
        browser.CheckedChanged += delegate { if (!updating) app.SetShowBrowser(browser.Checked); };
        cleanup = new CheckBox { Text = "Delete connector chats from web history", Location = new Point(10, 28), AutoSize = true, ForeColor = Theme.Text };
        tips.SetToolTip(cleanup, "Each agent step uses a temporary Gemini Enterprise chat.\n" +
            "On: they're deleted right away so your web Recent list stays clean. Applies immediately.");
        cleanup.CheckedChanged += delegate { if (!updating) app.SetConfig("delete_chats", cleanup.Checked); };
        reports = new CheckBox { Text = "Offer to report blocks I can't get past", Location = new Point(10, 54), AutoSize = true, ForeColor = Theme.Text };
        tips.SetToolTip(reports, "When a step stays blocked by the content filter after every recovery,\n" +
            "a window offers to open a GitHub issue for Lucas. Nothing is sent unless you submit it.");
        reports.CheckedChanged += delegate { if (!updating) app.SetConfig("report_blocks", reports.Checked); };
        routing = new CheckBox { Text = "Hide Gemini Enterprise's internal handoff notes", Location = new Point(10, 80), AutoSize = true, ForeColor = Theme.Text };
        tips.SetToolTip(routing, "With images attached, Gemini Enterprise passes a step to its file and coding agent and\n" +
            "the reply opens with 'I will transfer ... to the file and coding agent.' On: that note is cut\n" +
            "from replies and history, so the model stops copying it. Applies immediately.");
        routing.CheckedChanged += delegate { if (!updating) app.SetConfig("hide_routing", routing.Checked); };
        version = new Label { Location = new Point(13, 108), AutoSize = true, ForeColor = Theme.Dim };
        section.Controls.AddRange(new Control[] { browser, cleanup, reports, routing, version });
        var foot = new Label { Text = "Unofficial student project. Not affiliated with Purdue University or Google.",
                               Location = new Point(22, 590), AutoSize = true, ForeColor = Color.FromArgb(90, 90, 90), Font = new Font("Segoe UI", 8f) };
        // credits: the author's flower, "Made by Lucas" linking to lucasflowers.com
        var credit = new Panel { Location = new Point(20, 614), Size = new Size(400, 26), BackColor = Theme.Bg };
        var flowerPath = Path.Combine(app.Dir, @"assets\flower.png");
        if (File.Exists(flowerPath)) {
            var small = new Bitmap(12, 16);  // nearest-neighbour keeps the pixel art crisp
            using (var ms = new MemoryStream(File.ReadAllBytes(flowerPath)))
            using (var src = new Bitmap(ms))
            using (var g = Graphics.FromImage(small)) {
                g.InterpolationMode = InterpolationMode.NearestNeighbor; g.PixelOffsetMode = PixelOffsetMode.Half;
                g.DrawImage(src, new Rectangle(0, 0, 12, 16));
            }
            credit.Controls.Add(new PictureBox { Location = new Point(2, 5), Size = new Size(12, 16), Image = small });
        }
        var who = new LinkLabel { Text = "Made by Lucas", LinkArea = new LinkArea(8, 5), Location = new Point(18, 4), AutoSize = true,
                                  Font = new Font("Segoe UI", 9f), ForeColor = Theme.Dim,  // one control: "Made by" plain, "Lucas" the link
                                  LinkColor = Theme.Gold, ActiveLinkColor = Theme.Text, VisitedLinkColor = Theme.Gold, LinkBehavior = LinkBehavior.HoverUnderline };
        who.LinkClicked += delegate { try { Process.Start("https://www.lucasflowers.com"); } catch { } };
        credit.Controls.Add(who);
        // bottom right: "Version history", or a gold "Update available" that opens the update window
        history = new LinkLabel { Text = "Version history", AutoSize = true, Font = new Font("Segoe UI", 9f),
                                  ActiveLinkColor = Theme.Text, LinkBehavior = LinkBehavior.HoverUnderline };
        history.LinkClicked += delegate { if (app.Available != null) app.ShowUpdate(); else TrayApp.OpenHistory(); };
        credit.Controls.Add(history);
        toggle.Click += delegate {  // grow or shrink upward so the window stays anchored above the taskbar
            int d = section.Visible ? -section.Height : section.Height;
            section.Visible = !section.Visible;
            toggle.Text = (section.Visible ? "\u25BE" : "\u25B8") + "  Debug settings";
            foot.Top += d; credit.Top += d;
            ClientSize = new Size(ClientSize.Width, ClientSize.Height + d);
            if (section.Visible) {
                Top = Math.Max(Screen.FromControl(this).WorkingArea.Top + 8, Top - d);
            } else {
                var area = Screen.FromControl(this).WorkingArea;
                Top = Math.Max(area.Top + 8, Math.Min(area.Bottom - Height - 12, Top - d));
            }
        };

        var ordered = new Control[] {
            logo, title, sub, rule, dot, status, details, flow,
            startup, reuse, contextLabel, context, contextBox, kLabel,
            idleLabel, idleBox, minLabel, toggle, section, foot, credit
        };
        for (int i = 0; i < ordered.Length; i++) ordered[i].TabIndex = i;
        Controls.AddRange(ordered);
        MouseEventHandler onBoxMouseDown = delegate { boxClicked = true; };
        EventHandler onBoxLeave = delegate {
            if (!idleBox.Focused && !contextBox.Focused) {
                boxClicked = false;
                idleBox.SelectionLength = 0;
                contextBox.SelectionLength = 0;
            }
        };
        idleBox.MouseDown += onBoxMouseDown;
        contextBox.MouseDown += onBoxMouseDown;
        idleBox.Leave += onBoxLeave;
        contextBox.Leave += onBoxLeave;
        MouseEventHandler onBgMouseDown = delegate {
            if (ActiveControl == idleBox || ActiveControl == contextBox) ClearSelection();
        };
        MouseDown += onBgMouseDown;
        details.MouseDown += onBgMouseDown;
        Shown += delegate { if (!boxClicked && !ClickingBox()) ClearSelection(); };
        Activated += delegate {
            if (ClickingBox()) boxClicked = true;
            else if (!boxClicked) ClearSelection();
        };
        FormClosing += (s, e) => { if (e.CloseReason == CloseReason.UserClosing) { e.Cancel = true; ClearSelection(); Hide(); } };
        FormClosed += delegate { tips.Dispose(); detailsTip.Dispose(); save.Dispose(); saveIdle.Dispose(); };
        HandleCreated += delegate {  // dark title bar (Windows 10 2004+ / 11)
            int on = 1;
            try { DwmSetWindowAttribute(Handle, 20, ref on, 4); } catch { }
        };
    }

    bool ClickingBox() {
        if (MouseButtons == MouseButtons.None || !IsHandleCreated) return false;
        var p = PointToClient(Cursor.Position);
        return idleBox.Bounds.Contains(p) || contextBox.Bounds.Contains(p);
    }

    public void ClearSelection() {
        boxClicked = false;
        ActiveControl = null;
        idleBox.SelectionLength = 0;
        contextBox.SelectionLength = 0;
    }

    protected override void Dispose(bool disposing) {
        if (disposing) { tips.Dispose(); detailsTip.Dispose(); }
        base.Dispose(disposing);
    }

    [System.Runtime.InteropServices.DllImport("dwmapi.dll")]
    internal static extern int DwmSetWindowAttribute(IntPtr hwnd, int attr, ref int value, int size);

    public void Show(Health h) {
        updating = true;
        dot.Tag = h.Dot; dot.Invalidate();
        status.Text = h.Label; status.ForeColor = h.Dot == Theme.Dim ? Theme.Text : h.Dot;
        string up = h.Uptime >= 3600 ? (h.Uptime / 3600) + "h " + (h.Uptime % 3600 / 60) + "m" : (h.Uptime / 60) + "m " + (h.Uptime % 60) + "s";
        details.Text = h.Status == "offline" ? "The connector isn't running.\nUse Start connector, or it starts by itself when T3 Code\nor the terminal agent needs it."
            : "Account       " + (h.Account ?? "-") + "\n" +
              "Uptime        " + up + "\n" +
              "Requests      " + h.Requests + (h.Busy > 0 ? "  (" + h.Busy + " running)" : "") + "\n" +
              "Errors        " + h.Errors + "\n" +
              "Policy blocks " + h.Blocked + "  (retried automatically)\n" +
              "Last model    " + (h.LastModel ?? "-") + "\n" +
              "Last request  " + h.Ago + "\n" +
              "API cost est. " + h.ApiCost + "\n" +
              "Avg delay     " + h.AvgDelay + "\n" +
              (h.LastError != null ? "Last error    " + (h.LastError.Length > 44 ? h.LastError.Substring(0, 44) + "..." : h.LastError) : "") +
              (h.Status == "signed_out" ? "\nSession expired: click 'Sign in / switch account'." : "");
        startStop.Text = h.Status == "offline" ? "Start connector" : "Stop connector";
        version.Text = "Version " + app.InstalledVersion + (app.Available != null ? "  \u2022  update available" : app.UpdateChecked ? "  \u2022  up to date" : "");
        history.Text = app.Available != null ? "\u2191 Update available" : "Version history";
        history.LinkColor = history.VisitedLinkColor = app.Available != null ? Theme.Gold : Theme.Dim;
        history.Left = 398 - history.PreferredWidth;  // keep it right-aligned as the text changes
        startup.Checked = app.StartupEnabled();
        browser.Checked = app.ShowBrowser;
        cleanup.Checked = app.ConfigValue("delete_chats") != "false";
        reuse.Checked = app.ConfigValue("reuse_sessions") != "false";
        reports.Checked = app.ConfigValue("report_blocks") != "false";
        routing.Checked = app.ConfigValue("hide_routing") != "false";
        if (!idleBox.Focused) {
            int m; if (!int.TryParse(app.ConfigValue("reuse_idle_minutes"), out m)) m = 60;
            syncing = true; idleBox.Text = m.ToString(); idleBox.SelectionLength = 0; syncing = false;
        }
        if (!context.Focused && !contextBox.Focused) {  // don't fight the user's drag or typing
            int tokens; if (!int.TryParse(app.ConfigValue("context_tokens"), out tokens)) tokens = 1000000;
            syncing = true;
            int k = Math.Max(10, Math.Min(1000, tokens / 1000));
            contextBox.Text = k.ToString();
            contextBox.SelectionLength = 0;
            context.Value = Math.Max(1, Math.Min(10, (int)Math.Round(k / 100.0)));
            syncing = false;
        }
        updating = false;
    }
}

// Shown when a step stays blocked after retries, the fallback model and withholding the newest tool output.
// Opens a prefilled GitHub issue; nothing leaves the machine unless the user submits it there.
class ReportForm : Form {
    const string Repo = "https://github.com/lflowers01/emulated-antigravity";

    public ReportForm(TrayApp app, Health h) {
        Text = "Emulated Antigravity";
        BackColor = Theme.Bg; ForeColor = Theme.Text; Font = new Font("Segoe UI", 9.5f);
        FormBorderStyle = FormBorderStyle.FixedSingle; MaximizeBox = false; MinimizeBox = false;
        StartPosition = FormStartPosition.CenterScreen; TopMost = true; ShowInTaskbar = true;
        ClientSize = new Size(420, 236);
        try { Icon = new Icon(Path.Combine(app.Dir, @"assets\icon.ico")); } catch { }
        HandleCreated += delegate { int on = 1; try { StatusForm.DwmSetWindowAttribute(Handle, 20, ref on, 4); } catch { } };

        var head = new Label { Text = "A step couldn't get past the content filter", Location = new Point(18, 14), AutoSize = true,
                               Font = new Font("Segoe UI Semibold", 11.5f), ForeColor = Theme.Gold };
        var body = new Label { Location = new Point(18, 44), Size = new Size(386, 110), ForeColor = Theme.Text,
            Text = "Gemini Enterprise blocked " + (h.GaveUpModel ?? "the model") + " every time, even after " +
                   (h.GaveUpModel == "gemini-4-carbon" ? "" : "switching to Gemini 4 Carbon and ") +
                   "hiding the newest tool output.\n\nSend a report to Lucas? This opens a GitHub issue " +
                   "you can read and edit before submitting. Your prompt isn't included; its folder opens so you can " +
                   "attach it yourself if you want." };
        var never = new CheckBox { Text = "Don't ask again", Location = new Point(18, 196), AutoSize = true, ForeColor = Theme.Dim };
        var send = StatusForm.Btn("Send report", delegate {
            OpenIssue(app, h);
            if (!string.IsNullOrEmpty(h.GaveUpFile)) {
                try {
                    string fullFile = Path.GetFullPath(h.GaveUpFile);
                    string blockedRoot = Path.GetFullPath(Path.Combine(app.Dir, "blocked")).TrimEnd(Path.DirectorySeparatorChar, Path.AltDirectorySeparatorChar) + Path.DirectorySeparatorChar;
                    if (fullFile.StartsWith(blockedRoot, StringComparison.OrdinalIgnoreCase) && File.Exists(fullFile))
                        Process.Start("explorer.exe", "/select,\"" + fullFile + "\"");
                } catch { }
            }
            Close();
        });
        send.Width = 120; send.Location = new Point(166, 160); send.ForeColor = Theme.Gold; send.FlatAppearance.BorderColor = Theme.Gold;
        var later = StatusForm.Btn("Not now", delegate { Close(); });
        later.Width = 110; later.Location = new Point(294, 160);
        FormClosed += delegate { if (never.Checked) app.SetConfig("report_blocks", false); };
        Controls.AddRange(new Control[] { head, body, send, later, never });
        AcceptButton = send; CancelButton = later;
    }

    static string WindowsBuild() {
        try {
            using (var k = Registry.LocalMachine.OpenSubKey(@"SOFTWARE\Microsoft\Windows NT\CurrentVersion")) {
                var v = k != null ? (k.GetValue("CurrentBuildNumber") ?? k.GetValue("CurrentBuild")) : null;
                var s = v != null ? v.ToString().Trim() : null;
                if (!string.IsNullOrEmpty(s)) return "Windows build " + s;
            }
        } catch { }
        return Environment.OSVersion.Version.ToString();
    }

    static void OpenIssue(TrayApp app, Health h) {
        string title = "Unrecoverable content-filter block (" + (h.GaveUpModel ?? "unknown model") + ")";
        string body =
            "**What happened:** a step stayed blocked after the retries, the Gemini 4 Carbon fallback, and withholding the newest tool output.\n\n" +
            "- Model: " + (h.GaveUpModel ?? "unknown") + "\n" +
            "- Time: " + DateTime.Now.ToString("yyyy-MM-dd HH:mm") + "\n" +
            "- Connector version: " + app.InstalledVersion + "\n" +
            "- Blocks since the connector started: " + h.Blocked + "\n" +
            "- Windows: " + WindowsBuild() + "\n\n" +
            "**What I was asking for:**\n\n\n" +
            "<!-- Optional: drag the blocked prompt file (the folder that just opened) into this box. " +
            "It can contain your code and files, so look through it first. -->\n";
        try { Process.Start(Repo + "/issues/new?title=" + Uri.EscapeDataString(title) + "&body=" + Uri.EscapeDataString(body)); } catch { }
    }
}

// "New version available": Update runs the installer (keeps the sign-in). Not now skips this version; the next one asks again.
class UpdateForm : Form {
    const string Repo = TrayApp.Repo;
    readonly ToolTip tips = new ToolTip();

    public UpdateForm(TrayApp app, string version, string news) {
        Text = "Emulated Antigravity";
        BackColor = Theme.Bg; ForeColor = Theme.Text; Font = new Font("Segoe UI", 9.5f);
        FormBorderStyle = FormBorderStyle.FixedSingle; MaximizeBox = false; MinimizeBox = false;
        StartPosition = FormStartPosition.CenterScreen; TopMost = true; ShowInTaskbar = true;
        ClientSize = new Size(420, 222);
        try { Icon = new Icon(Path.Combine(app.Dir, @"assets\icon.ico")); } catch { }
        HandleCreated += delegate { int on = 1; try { StatusForm.DwmSetWindowAttribute(Handle, 20, ref on, 4); } catch { } };

        var head = new Label { Text = "A new version is available", Location = new Point(18, 14), AutoSize = true,
                               Font = new Font("Segoe UI Semibold", 11.5f), ForeColor = Theme.Gold };
        var what = new Label { Location = new Point(18, 42), Size = new Size(386, 20), ForeColor = Theme.Text, AutoEllipsis = true,
                               Text = "New: " + (string.IsNullOrEmpty(news) ? "see the GitHub page" : news) };
        tips.SetToolTip(what, news ?? "");
        var body = new Label { Location = new Point(18, 70), Size = new Size(386, 66), ForeColor = Theme.Dim,
            Text = "Updating restarts the connector for about a minute and keeps your sign-in and settings. " +
                   "Finish any agent work first. You can also update later: right-click the tray icon \u2192 Check for updates." };
        bool chose = false;
        var yes = StatusForm.Btn("Update and restart connector", delegate { chose = true; app.RunUpdate(); Close(); });
        yes.Width = 200; yes.Location = new Point(18, 140); yes.ForeColor = Theme.Gold; yes.FlatAppearance.BorderColor = Theme.Gold;
        var later = StatusForm.Btn("Not now", delegate { Close(); });
        later.Width = 110; later.Location = new Point(226, 140);
        var history = new LinkLabel { Text = "See update details", Location = new Point(18, 182), AutoSize = true,
                                      LinkColor = Theme.Gold, ActiveLinkColor = Theme.Text, VisitedLinkColor = Theme.Gold, LinkBehavior = LinkBehavior.HoverUnderline };
        history.LinkClicked += delegate {  // this version's change page on GitHub
            string url = !string.IsNullOrEmpty(version) && Regex.IsMatch(version, "^[0-9a-fA-F]{7,40}$")
                ? "https://github.com/" + Repo + "/commit/" + version
                : "https://github.com/" + Repo + "/commits/main";
            try { Process.Start(url); } catch { } };
        FormClosed += delegate { tips.Dispose(); if (!chose) app.Snooze(version); };
        Controls.AddRange(new Control[] { head, what, body, yes, later, history });
        AcceptButton = yes; CancelButton = later;
    }

    protected override void Dispose(bool disposing) {
        if (disposing) tips.Dispose();
        base.Dispose(disposing);
    }
}
