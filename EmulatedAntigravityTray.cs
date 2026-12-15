// Emulated Antigravity tray app: keeps the gemproxy connector running and shows its health.
// OLED black + Purdue old gold. C# 5 only (built with the csc.exe that ships with Windows).
// Unofficial student project; not affiliated with Purdue University or Google.
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.Drawing.Drawing2D;
using System.Drawing.Imaging;
using System.Globalization;
using System.IO;
using System.Net;
using System.Runtime.InteropServices;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading;
using System.Windows.Forms;
using Microsoft.Win32;

static class Theme {
    public static readonly Color Bg = Color.Black;                              // #000000
    public static readonly Color Panel = Color.FromArgb(14, 14, 14);            // #0E0E0E
    public static readonly Color Hover = Color.FromArgb(28, 25, 20);            // #1C1914
    public static readonly Color Pressed = Color.FromArgb(43, 37, 27);          // #2B251B
    public static readonly Color Line = Color.FromArgb(38, 38, 38);             // #262626
    public static readonly Color InputBorder = Color.FromArgb(102, 102, 102);   // #666666
    public static readonly Color Text = Color.FromArgb(235, 235, 235);          // #EBEBEB
    public static readonly Color Muted = Color.FromArgb(160, 160, 160);         // #A0A0A0
    public static readonly Color Dim = Color.FromArgb(140, 140, 140);           // #8C8C8C
    public static readonly Color Foot = Color.FromArgb(133, 133, 133);          // #858585
    public static readonly Color Gold = Color.FromArgb(207, 185, 145);          // #CFB991
    public static readonly Color GoldText = Color.Black;                        // #000000
    public static readonly Color Ok = Color.FromArgb(80, 200, 120);             // #50C878
    public static readonly Color OkBg = Color.FromArgb(14, 34, 22);             // #0E2216
    public static readonly Color Warn = Color.FromArgb(230, 170, 60);           // #E6AA3C
    public static readonly Color WarnBg = Color.FromArgb(38, 28, 11);           // #261C0B
    public static readonly Color Bad = Color.FromArgb(240, 104, 104);           // #F06868
    public static readonly Color BadBg = Color.FromArgb(41, 17, 17);            // #291111
}

static class DpiHelper {
    public const int WM_DPICHANGED = 0x02E0;

    [DllImport("user32.dll")]
    static extern bool SetProcessDpiAwarenessContext(IntPtr dpiContext);

    [DllImport("shcore.dll")]
    static extern int SetProcessDpiAwareness(int awareness);

    [DllImport("user32.dll")]
    static extern bool SetProcessDPIAware();

    public static void EnableDpiAwareness() {
        try { if (SetProcessDpiAwarenessContext((IntPtr)(-4))) return; } catch { } // Per-Monitor V2 (Win10 1703+)
        try { if (SetProcessDpiAwareness(2) == 0) return; } catch { }              // Per-Monitor V1 (Win8.1+)
        try { SetProcessDPIAware(); } catch { }                                     // System DPI (Vista+)
    }

    public static float GetScale(Control c) {
        try {
            using (var g = c.CreateGraphics()) {
                return g.DpiX > 0 ? g.DpiX / 96f : 1f;
            }
        } catch { return 1f; }
    }

    public static int Scale(int px, float dpiScale) {
        return (int)Math.Round(px * dpiScale);
    }

    public static void ApplyDarkChrome(IntPtr hwnd) {
        if (hwnd == IntPtr.Zero) return;
        int on = 1;
        try {
            if (StatusForm.DwmSetWindowAttribute(hwnd, 20, ref on, 4) != 0)
                StatusForm.DwmSetWindowAttribute(hwnd, 19, ref on, 4);
        } catch { }
        int round = 2; // DWMWCP_ROUND on Windows 11
        try { StatusForm.DwmSetWindowAttribute(hwnd, 33, ref round, 4); } catch { }
    }

    public static GraphicsPath CreateRoundRect(Rectangle r, int radius) {
        var path = new GraphicsPath();
        if (r.Width <= 0 || r.Height <= 0) return path;
        int d = Math.Min(radius * 2, Math.Min(r.Width, r.Height));
        if (d <= 1) { path.AddRectangle(r); return path; }
        path.AddArc(r.X, r.Y, d, d, 180, 90);
        path.AddArc(r.Right - d, r.Y, d, d, 270, 90);
        path.AddArc(r.Right - d, r.Bottom - d, d, d, 0, 90);
        path.AddArc(r.X, r.Bottom - d, d, d, 90, 90);
        path.CloseFigure();
        return path;
    }

    public static Color ParentBg(Control c, Color fallback) {
        if (c == null || c.Parent == null) return fallback;
        var bp = c.Parent as BufferedPanel;
        return bp != null ? bp.FillColor : c.Parent.BackColor;
    }
}

class DarkColors : ProfessionalColorTable {
    public override Color ToolStripDropDownBackground { get { return Theme.Panel; } }
    public override Color MenuItemSelected { get { return Theme.Hover; } }
    public override Color MenuItemSelectedGradientBegin { get { return Theme.Hover; } }
    public override Color MenuItemSelectedGradientEnd { get { return Theme.Hover; } }
    public override Color MenuItemPressedGradientBegin { get { return Theme.Pressed; } }
    public override Color MenuItemPressedGradientEnd { get { return Theme.Pressed; } }
    public override Color MenuItemBorder { get { return Theme.Gold; } }
    public override Color MenuBorder { get { return Theme.Line; } }
    public override Color ImageMarginGradientBegin { get { return Theme.Panel; } }
    public override Color ImageMarginGradientMiddle { get { return Theme.Panel; } }
    public override Color ImageMarginGradientEnd { get { return Theme.Panel; } }
    public override Color SeparatorDark { get { return Theme.Line; } }
    public override Color SeparatorLight { get { return Theme.Line; } }
    public override Color CheckBackground { get { return Theme.Hover; } }
    public override Color CheckSelectedBackground { get { return Theme.Pressed; } }
}

class DarkMenuRenderer : ToolStripProfessionalRenderer {
    public DarkMenuRenderer() : base(new DarkColors()) { RoundedEdges = false; }

    protected override void OnRenderItemText(ToolStripItemTextRenderEventArgs e) {
        if (!e.Item.Enabled) {
            TextRenderer.DrawText(e.Graphics, e.Text, e.TextFont, e.TextRectangle, e.Item.ForeColor, e.TextFormat);
            return;
        }
        e.TextColor = e.Item.ForeColor;
        base.OnRenderItemText(e);
    }

    protected override void OnRenderArrow(ToolStripArrowRenderEventArgs e) {
        e.ArrowColor = e.Item != null && e.Item.Selected ? Theme.Gold : Theme.Muted;
        base.OnRenderArrow(e);
    }
}

class BufferedPanel : Panel {
    public int CornerRadius;
    public Color FillColor = Theme.Panel;
    public Color BorderColor = Theme.Line;

    public BufferedPanel() {
        DoubleBuffered = true;
        ResizeRedraw = true;
        SetStyle(ControlStyles.AllPaintingInWmPaint | ControlStyles.UserPaint | ControlStyles.OptimizedDoubleBuffer, true);
    }

    protected override void OnPaint(PaintEventArgs e) {
        var g = e.Graphics;
        g.SmoothingMode = SmoothingMode.AntiAlias;
        g.PixelOffsetMode = PixelOffsetMode.HighQuality;
        using (var bg = new SolidBrush(DpiHelper.ParentBg(this, Theme.Bg)))
            g.FillRectangle(bg, ClientRectangle);
        var r = new Rectangle(0, 0, Width - 1, Height - 1);
        if (r.Width <= 0 || r.Height <= 0) return;
        using (var path = DpiHelper.CreateRoundRect(r, CornerRadius)) {
            using (var fill = new SolidBrush(FillColor)) g.FillPath(fill, path);
            if (BorderColor != Color.Transparent) {
                using (var pen = new Pen(BorderColor, 1f)) g.DrawPath(pen, path);
            }
        }
    }
}

class RoundedPill : Control {
    public Color PillBack = Theme.Panel;
    public Color PillBorder = Theme.Line;
    public Color DotColor = Theme.Dim;
    public int DotSize = 8;

    public RoundedPill() {
        DoubleBuffered = true;
        ResizeRedraw = true;
        SetStyle(ControlStyles.AllPaintingInWmPaint | ControlStyles.UserPaint | ControlStyles.OptimizedDoubleBuffer, true);
        ForeColor = Theme.Text;
    }

    protected override void OnPaint(PaintEventArgs e) {
        var g = e.Graphics;
        g.SmoothingMode = SmoothingMode.AntiAlias;
        g.PixelOffsetMode = PixelOffsetMode.HighQuality;
        using (var bg = new SolidBrush(DpiHelper.ParentBg(this, Theme.Bg)))
            g.FillRectangle(bg, ClientRectangle);
        var r = new Rectangle(0, 0, Width - 1, Height - 1);
        if (r.Width <= 0 || r.Height <= 0) return;
        int radius = Math.Max(4, Height / 2);
        using (var path = DpiHelper.CreateRoundRect(r, radius)) {
            using (var fill = new SolidBrush(PillBack)) g.FillPath(fill, path);
            using (var pen = new Pen(PillBorder, 1f)) g.DrawPath(pen, path);
        }
        int pad = Math.Max(6, Height / 3);
        int dotY = (Height - DotSize) / 2;
        using (var db = new SolidBrush(DotColor)) g.FillEllipse(db, pad, dotY, DotSize, DotSize);
        var textRect = new Rectangle(pad + DotSize + Math.Max(4, DotSize / 2), 0, Math.Max(1, Width - pad * 2 - DotSize - 4), Height);
        TextRenderer.DrawText(g, Text, Font, textRect, ForeColor, TextFormatFlags.VerticalCenter | TextFormatFlags.Left | TextFormatFlags.NoPrefix | TextFormatFlags.EndEllipsis);
    }
}

class RoundedButton : Button {
    public int CornerRadius = 6;
    public Color NormalFill = Theme.Panel;
    public Color HoverFill = Theme.Hover;
    public Color PressedFill = Theme.Pressed;
    public Color NormalBorder = Theme.Line;
    public Color HoverBorder = Theme.Gold;
    public Color NormalText = Theme.Text;
    public Color HoverText = Theme.Text;
    bool hovered, pressed;

    public RoundedButton() {
        DoubleBuffered = true;
        ResizeRedraw = true;
        FlatStyle = FlatStyle.Flat;
        FlatAppearance.BorderSize = 0;
        Cursor = Cursors.Hand;
        SetStyle(ControlStyles.AllPaintingInWmPaint | ControlStyles.UserPaint | ControlStyles.OptimizedDoubleBuffer, true);
    }

    protected override bool ShowFocusCues { get { return false; } }
    protected override void OnMouseEnter(EventArgs e) { hovered = true; Invalidate(); base.OnMouseEnter(e); }
    protected override void OnMouseLeave(EventArgs e) { hovered = false; pressed = false; Invalidate(); base.OnMouseLeave(e); }
    protected override void OnMouseDown(MouseEventArgs e) { if (e.Button == MouseButtons.Left) { pressed = true; Invalidate(); } base.OnMouseDown(e); }
    protected override void OnMouseUp(MouseEventArgs e) { pressed = false; Invalidate(); base.OnMouseUp(e); }
    protected override void OnGotFocus(EventArgs e) { Invalidate(); base.OnGotFocus(e); }
    protected override void OnLostFocus(EventArgs e) { Invalidate(); base.OnLostFocus(e); }

    protected override void OnPaint(PaintEventArgs e) {
        var g = e.Graphics;
        g.SmoothingMode = SmoothingMode.AntiAlias;
        g.PixelOffsetMode = PixelOffsetMode.HighQuality;
        using (var bg = new SolidBrush(DpiHelper.ParentBg(this, Theme.Bg)))
            g.FillRectangle(bg, ClientRectangle);
        var r = new Rectangle(0, 0, Width - 1, Height - 1);
        if (r.Width <= 0 || r.Height <= 0) return;
        Color fill = !Enabled ? Theme.Panel : pressed ? PressedFill : hovered ? HoverFill : NormalFill;
        Color border = !Enabled ? Theme.Line : (hovered || pressed) ? HoverBorder : NormalBorder;
        Color txt = !Enabled ? Theme.Dim : (hovered || pressed) ? HoverText : NormalText;
        using (var path = DpiHelper.CreateRoundRect(r, CornerRadius)) {
            using (var fb = new SolidBrush(fill)) g.FillPath(fb, path);
            if (border != Color.Transparent) {
                using (var pen = new Pen(border, 1f)) g.DrawPath(pen, path);
            }
        }
        if (Focused && Enabled) {
            var fr = new Rectangle(2, 2, Width - 5, Height - 5);
            using (var fpath = DpiHelper.CreateRoundRect(fr, Math.Max(2, CornerRadius - 2)))
            using (var fpen = new Pen(Theme.Gold, 1f)) g.DrawPath(fpen, fpath);
        }
        var tr = new Rectangle(4, 0, Math.Max(1, Width - 8), Height);
        TextRenderer.DrawText(g, Text, Font, tr, txt, TextFormatFlags.HorizontalCenter | TextFormatFlags.VerticalCenter | TextFormatFlags.NoPrefix | TextFormatFlags.EndEllipsis);
    }
}

class DarkSlider : Control {
    int minVal = 1, maxVal = 10, val = 10;
    bool dragging;
    public event EventHandler ValueChanged;

    public DarkSlider() {
        DoubleBuffered = true;
        ResizeRedraw = true;
        Cursor = Cursors.Hand;
        SetStyle(ControlStyles.AllPaintingInWmPaint | ControlStyles.UserPaint | ControlStyles.OptimizedDoubleBuffer | ControlStyles.Selectable, true);
    }

    public int Minimum { get { return minVal; } set { minVal = value; if (val < minVal) Value = minVal; Invalidate(); } }
    public int Maximum { get { return maxVal; } set { maxVal = value; if (val > maxVal) Value = maxVal; Invalidate(); } }
    public int Value {
        get { return val; }
        set {
            int clamped = Math.Max(minVal, Math.Min(maxVal, value));
            if (clamped == val) return;
            val = clamped;
            Invalidate();
            if (ValueChanged != null) ValueChanged(this, EventArgs.Empty);
        }
    }

    void SetFromX(int x) {
        int pad = Math.Max(8, Height / 3);
        int span = Math.Max(1, Width - pad * 2);
        double frac = Math.Max(0.0, Math.Min(1.0, (x - pad) / (double)span));
        Value = minVal + (int)Math.Round(frac * (maxVal - minVal));
    }

    protected override void OnMouseDown(MouseEventArgs e) { if (e.Button == MouseButtons.Left) { Focus(); dragging = true; SetFromX(e.X); } base.OnMouseDown(e); }
    protected override void OnMouseMove(MouseEventArgs e) { if (dragging) SetFromX(e.X); base.OnMouseMove(e); }
    protected override void OnMouseUp(MouseEventArgs e) { dragging = false; base.OnMouseUp(e); }
    protected override bool IsInputKey(Keys keyData) { return keyData == Keys.Left || keyData == Keys.Right || base.IsInputKey(keyData); }
    protected override void OnKeyDown(KeyEventArgs e) {
        if (e.KeyCode == Keys.Left) { Value = val - 1; e.Handled = true; }
        else if (e.KeyCode == Keys.Right) { Value = val + 1; e.Handled = true; }
        base.OnKeyDown(e);
    }
    protected override void OnGotFocus(EventArgs e) { Invalidate(); base.OnGotFocus(e); }
    protected override void OnLostFocus(EventArgs e) { Invalidate(); base.OnLostFocus(e); }

    protected override void OnPaint(PaintEventArgs e) {
        var g = e.Graphics;
        g.SmoothingMode = SmoothingMode.AntiAlias;
        g.PixelOffsetMode = PixelOffsetMode.HighQuality;
        using (var bg = new SolidBrush(DpiHelper.ParentBg(this, Theme.Panel)))
            g.FillRectangle(bg, ClientRectangle);
        int pad = Math.Max(8, Height / 3);
        int trackH = Math.Max(4, Height / 6);
        int trackY = (Height - trackH) / 2;
        int span = Math.Max(1, Width - pad * 2);
        double frac = maxVal > minVal ? (val - minVal) / (double)(maxVal - minVal) : 0.0;
        int thumbX = pad + (int)Math.Round(frac * span);
        using (var tp = DpiHelper.CreateRoundRect(new Rectangle(pad, trackY, span, trackH), trackH / 2))
        using (var tb = new SolidBrush(Theme.Line)) g.FillPath(tb, tp);
        int fillW = Math.Max(trackH, thumbX - pad);
        using (var fp = DpiHelper.CreateRoundRect(new Rectangle(pad, trackY, fillW, trackH), trackH / 2))
        using (var fb = new SolidBrush(Theme.Gold)) g.FillPath(fb, fp);
        int thumbD = Math.Max(12, Height / 2);
        var tr = new Rectangle(thumbX - thumbD / 2, (Height - thumbD) / 2, thumbD, thumbD);
        using (var tb = new SolidBrush(Theme.Gold)) g.FillEllipse(tb, tr);
        using (var tp = new Pen(Focused ? Theme.Text : Theme.Bg, 1.5f)) g.DrawEllipse(tp, tr);
    }
}

class Health {
    public string Status = "offline", Version, Account, LastModel, LastError, GaveUpModel, GaveUpFile;
    public int Requests, Errors, Blocked, Busy, Uptime, GaveUp, WarmSessions;
    public double LastRequest, EstUsd, EstLow, EstHigh;
    public double ProxyMsAvg = -1, ProxyMsP50 = -1, TtftMsP50 = -1, TtftMsAvg = -1, WebExtraMsP50 = -1, ReusePct = -1;

    internal static string UnescapeJson(string s) {
        if (string.IsNullOrEmpty(s) || s.IndexOf('\\') < 0) return s;
        var sb = new StringBuilder(s.Length);
        for (int i = 0; i < s.Length; i++) {
            char c = s[i];
            if (c != '\\' || i + 1 >= s.Length) { sb.Append(c); continue; }
            char n = s[++i];
            switch (n) {
                case '"': sb.Append('"'); break;
                case '\\': sb.Append('\\'); break;
                case '/': sb.Append('/'); break;
                case 'b': sb.Append('\b'); break;
                case 'f': sb.Append('\f'); break;
                case 'n': sb.Append('\n'); break;
                case 'r': sb.Append('\r'); break;
                case 't': sb.Append('\t'); break;
                case 'u':
                    if (i + 4 < s.Length) {
                        int code;
                        if (int.TryParse(s.Substring(i + 1, 4), NumberStyles.HexNumber, CultureInfo.InvariantCulture, out code)) {
                            sb.Append((char)code);
                            i += 4;
                            break;
                        }
                    }
                    sb.Append('\\').Append(n);
                    break;
                default: sb.Append(n); break;
            }
        }
        return sb.ToString();
    }

    static string S(string json, string key) {
        var m = Regex.Match(json, "\"" + key + "\"\\s*:\\s*(null|\"((?:[^\"\\\\]|\\\\.)*)\"|[-+\\d.eE]+)");
        if (!m.Success || m.Groups[1].Value == "null") return null;
        return m.Groups[2].Success ? UnescapeJson(m.Groups[2].Value) : m.Groups[1].Value;
    }
    static int I(string json, string key) {
        double d;
        return double.TryParse(S(json, key), NumberStyles.Float, CultureInfo.InvariantCulture, out d) ? (int)d : 0;
    }
    static double D(string json, string key) {
        double d;
        return double.TryParse(S(json, key), NumberStyles.Float, CultureInfo.InvariantCulture, out d) ? d : 0;
    }
    static double DN(string json, string key) {
        double d;
        var s = S(json, key);
        return s != null && double.TryParse(s, NumberStyles.Float, CultureInfo.InvariantCulture, out d) ? d : -1;
    }
    internal static string FormatMs(double ms, bool alwaysMs) {
        if (!alwaysMs && Math.Round(ms) >= 1000.0)
            return (ms / 1000.0).ToString("0.0", CultureInfo.InvariantCulture) + "s";
        if (ms > 0 && ms < 10.0)
            return ms.ToString("0.#", CultureInfo.InvariantCulture) + " ms";
        return Math.Round(ms).ToString("N0", CultureInfo.InvariantCulture) + " ms";
    }
    internal static string FormatUsd(double v) {
        return "$" + v.ToString(v < 100 ? "N2" : "N0", CultureInfo.InvariantCulture);
    }
    public string ApiCost {
        get { return FormatUsd(EstUsd) + " (" + FormatUsd(EstLow) + " to " + FormatUsd(EstHigh) + ")"; }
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
        h.Busy = I(j, "busy"); h.Uptime = I(j, "uptime"); h.WarmSessions = I(j, "warm_sessions");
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
            var s = Math.Max(0, (int)((DateTime.UtcNow - new DateTime(1970, 1, 1)).TotalSeconds - LastRequest));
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
    public const string HistoryUrl = "https://github.com/" + Repo + "/commits/main";
    public static void OpenHistory() { try { Process.Start(HistoryUrl); } catch { } }
    readonly System.Windows.Forms.Timer updateTimer = new System.Windows.Forms.Timer();
    UpdateForm update;
    ReportForm report;
    int busyAction;
    volatile bool stoppedByUser;
    readonly object proxyLock = new object();
    readonly object configLock = new object();
    StatusForm form;
    ToolStripMenuItem miStatus, miMeta, miStartStop, miStartup;
    ToolStripMenuItem miBrowserChrome, miBrowserEdge, miBrowserFirefox;

    public int Port { get { int p; return int.TryParse(ConfigValue("port"), out p) ? p : 48765; } }
    public Bitmap Logo { get { return logo; } }
    public string CurrentBrowser {
        get {
            var b = (ConfigValue("browser") ?? "firefox").Trim().ToLowerInvariant();
            return (b == "chrome" || b == "msedge" || b == "firefox") ? b : "firefox";
        }
    }
    public static string BrowserDisplayName(string key) {
        if (key == "chrome") return "Chrome";
        if (key == "msedge") return "Edge";
        return "Firefox";
    }

    internal TrayApp(string testDir) {
        dir = testDir;
        var logoPath = Path.Combine(dir, @"assets\icon.png");
        logo = File.Exists(logoPath) ? new Bitmap(new MemoryStream(File.ReadAllBytes(logoPath))) : null;
    }

    static void StyleMenuItems(ToolStripItemCollection items) {
        foreach (ToolStripItem it in items) {
            it.ForeColor = Theme.Text;
            var mi = it as ToolStripMenuItem;
            if (mi != null && mi.HasDropDownItems) {
                mi.DropDown.BackColor = Theme.Panel;
                mi.DropDown.ForeColor = Theme.Text;
                var dd = mi.DropDown as ToolStripDropDownMenu;
                if (dd != null) { dd.ShowImageMargin = false; dd.ShowCheckMargin = true; }
                StyleMenuItems(mi.DropDownItems);
            }
        }
    }

    public TrayApp() {
        if (ui.Handle == IntPtr.Zero) throw new InvalidOperationException("UI handle failed");
        var logoPath = Path.Combine(dir, @"assets\icon.png");
        logo = File.Exists(logoPath) ? new Bitmap(new MemoryStream(File.ReadAllBytes(logoPath))) : null;
        var menu = new ContextMenuStrip { Renderer = new DarkMenuRenderer(), ShowImageMargin = false, ShowCheckMargin = true, BackColor = Theme.Panel, ForeColor = Theme.Text };
        miStatus = new ToolStripMenuItem("Emulated Antigravity \u00b7 Stopped") { Enabled = false };
        miMeta = new ToolStripMenuItem("Browser: " + BrowserDisplayName(CurrentBrowser)) { Enabled = false };
        miStartStop = new ToolStripMenuItem("Stop connector", null, delegate { ToggleProxy(); });
        miStartup = new ToolStripMenuItem("Start with Windows", null, delegate { SetStartup(!StartupEnabled()); }) { CheckOnClick = false };

        miBrowserChrome = new ToolStripMenuItem("Chrome", null, delegate { SwitchBrowser("chrome"); });
        miBrowserEdge = new ToolStripMenuItem("Edge", null, delegate { SwitchBrowser("msedge"); });
        miBrowserFirefox = new ToolStripMenuItem("Firefox", null, delegate { SwitchBrowser("firefox"); });
        var miSwitchBrowser = new ToolStripMenuItem("Switch browser");
        miSwitchBrowser.DropDownItems.AddRange(new ToolStripItem[] { miBrowserChrome, miBrowserEdge, miBrowserFirefox });

        var miAccount = new ToolStripMenuItem("Account && browser");
        miAccount.DropDownItems.AddRange(new ToolStripItem[] {
            new ToolStripMenuItem("Sign in / switch account...", null, delegate { SignIn(false); }),
            miSwitchBrowser,
            new ToolStripSeparator(),
            new ToolStripMenuItem("Sign out", null, delegate { SignOut(); })
        });

        var miTools = new ToolStripMenuItem("Tools");
        miTools.DropDownItems.AddRange(new ToolStripItem[] {
            new ToolStripMenuItem("Open log", null, delegate { OpenFile("proxy.log"); }),
            new ToolStripMenuItem("Open last prompt", null, delegate { OpenFile("last_prompt.txt"); }),
            new ToolStripMenuItem("Open Gemini Enterprise (web)", null, delegate { OpenWeb(); }),
            new ToolStripMenuItem("Add to T3 Code", null, delegate { RunPy("setup-t3", true); })
        });

        menu.Items.AddRange(new ToolStripItem[] {
            miStatus,
            miMeta,
            new ToolStripSeparator(),
            new ToolStripMenuItem("Status && settings...", null, delegate { ShowForm(); }),
            new ToolStripMenuItem("Open Antigravity (terminal)", null, delegate { OpenTerminal(); }),
            miStartStop,
            new ToolStripSeparator(),
            miAccount,
            miTools,
            new ToolStripSeparator(),
            new ToolStripMenuItem("Check for updates...", null, delegate { CheckForUpdate(true); }),
            new ToolStripMenuItem("Version history", null, delegate { OpenHistory(); }),
            miStartup,
            new ToolStripSeparator(),
            new ToolStripMenuItem("Quit (stops connector)", null, delegate { Quit(); })
        });
        StyleMenuItems(menu.Items);
        miStatus.ForeColor = Theme.Gold;
        miMeta.ForeColor = Theme.Muted;
        menu.Opening += delegate {
            miStartup.Checked = StartupEnabled();
            string cur = CurrentBrowser;
            miBrowserChrome.Checked = cur == "chrome";
            miBrowserEdge.Checked = cur == "msedge";
            miBrowserFirefox.Checked = cur == "firefox";
        };
        icon.ContextMenuStrip = menu;
        icon.MouseClick += (s, e) => { if (e.Button == MouseButtons.Left) ShowForm(); };
        icon.BalloonTipClicked += delegate { if (health.Status == "signed_out") SignIn(false); };
        icon.Visible = true;

        StartProxy();
        Refresh();
        timer.Interval = 4000;
        timer.Tick += delegate { Refresh(); };
        timer.Start();
        updateTimer.Interval = 60 * 1000;
        updateTimer.Tick += delegate { updateTimer.Interval = 6 * 3600 * 1000; CheckForUpdate(false); };
        updateTimer.Start();
    }

    // ---------------------------------------------------------------- updates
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
        var sha = Regex.Match(json, "\"sha\"\\s*:\\s*\"([0-9a-f]{40})\"");
        if (!sha.Success) return null;
        var msg = Regex.Match(json, "\"message\"\\s*:\\s*\"((?:[^\"\\\\]|\\\\.)*)\"");
        string line = "";
        try { if (msg.Success) line = Health.UnescapeJson(msg.Groups[1].Value).Split('\n')[0].Trim(); } catch { }
        return new[] { sha.Groups[1].Value, line };
    }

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
            if (string.IsNullOrEmpty(mine) && !manual) {
                try { File.WriteAllText(vf, latest); } catch { }
                return;
            }
            UpdateChecked = true;
            Available = latest == mine ? null : new[] { latest, news };
            if (latest == mine || (!manual && latest == ConfigValue("update_skipped"))) {
                if (manual) form_invoke(delegate { icon.ShowBalloonTip(3000, "Emulated Antigravity", "You're on the newest version.", ToolTipIcon.Info); });
                return;
            }
            form_invoke(delegate {
                if (!manual && health.Busy > 0) return;
                ShowUpdate();
            });
        });
    }

    public string[] Available;
    public bool UpdateChecked;

    public string InstalledVersion {
        get {
            string ver = health != null ? health.Version : null;
            if (string.IsNullOrEmpty(ver)) {
                try {
                    var m = Regex.Match(File.ReadAllText(Path.Combine(dir, "gemproxy.py")),
                                        "^VERSION\\s*=\\s*[\"']([^\"']+)[\"']", RegexOptions.Multiline);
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

    public void Snooze(string version) { SetConfigRaw("update_skipped", version); }

    public bool RunUpdate() {
        if (health != null && health.Busy > 0) {
            MessageBox.Show("The connector is currently running " + health.Busy + " request(s). " +
                "Wait for active agent work to finish before updating.", "Emulated Antigravity", MessageBoxButtons.OK, MessageBoxIcon.Information);
            return false;
        }
        string local = Path.Combine(dir, "install.ps1").Replace("'", "''");
        string script =
            "$ErrorActionPreference = 'Stop'\n" +
            "$ProgressPreference = 'SilentlyContinue'\n" +
            "[Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12\n" +
            "try {\n" +
            "  $s = $null\n" +
            "  try { $s = Invoke-RestMethod 'https://raw.githubusercontent.com/" + Repo + "/main/install.ps1' } catch {}\n" +
            "  if (-not $s -and (Get-Command gh -ErrorAction SilentlyContinue)) { $s = (gh api repos/" + Repo + "/contents/install.ps1 -H 'Accept: application/vnd.github.raw') -join \"`n\" }\n" +
            "  if ($s) { Invoke-Expression $s } else { & '" + local + "' }\n" +
            "  if ($LASTEXITCODE -and $LASTEXITCODE -ne 0) { throw ('Installer exited with code ' + $LASTEXITCODE) }\n" +
            "} catch {\n" +
            "  Write-Host ''\n" +
            "  Write-Host ('Update failed: ' + $_.Exception.Message) -ForegroundColor Red\n" +
            "  Read-Host 'Press Enter to close'\n" +
            "  exit 1\n" +
            "}\n";
        var psi = new ProcessStartInfo("powershell.exe", "-NoProfile -ExecutionPolicy Bypass -EncodedCommand " +
            Convert.ToBase64String(Encoding.Unicode.GetBytes(script))) { UseShellExecute = false };
        psi.EnvironmentVariables["EMULATED_ANTIGRAVITY_UPDATE"] = "1";
        try { Process.Start(psi); return true; } catch { return false; }
    }

    // ---------------------------------------------------------------- config / paths
    public string ConfigValue(string key) {
        try {
            var m = Regex.Match(File.ReadAllText(Path.Combine(dir, "config.json")),
                                "\"" + key + "\"\\s*:\\s*(\"((?:[^\"\\\\]|\\\\.)*)\"|\\w+)");
            if (!m.Success || (!m.Groups[2].Success && m.Groups[1].Value == "null")) return null;
            return m.Groups[2].Success ? Health.UnescapeJson(m.Groups[2].Value) : m.Groups[1].Value;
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
    readonly Control ui = new Control();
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
        miStatus.Text = "Emulated Antigravity \u00b7 " + h.Label;
        string reuseText = h.ReusePct >= 0 ? Math.Round(h.ReusePct).ToString("0", CultureInfo.InvariantCulture) + "% reuse" : "no reuse data";
        miMeta.Text = BrowserDisplayName(CurrentBrowser) + " \u00b7 " + h.WarmSessions + " warm \u00b7 " + reuseText;
        miStartStop.Text = h.Status == "offline" ? "Start connector" : "Stop connector";
        if (h.Status != lastStatus) {
            if (h.Status == "signed_out")
                icon.ShowBalloonTip(5000, "Emulated Antigravity", "Your Gemini Enterprise session expired. Click here to sign in again.", ToolTipIcon.Warning);
            else if (h.Status == "offline" && lastStatus == "ready" && !stoppedByUser && busyAction == 0)
                StartProxy();
            lastStatus = h.Status;
        }
        if (h.Status != "offline") {
            if (lastGaveUp >= 0 && h.GaveUp > lastGaveUp && ConfigValue("report_blocks") != "false"
                && (report == null || report.IsDisposed)) {
                report = new ReportForm(this, h);
                report.Show();
            }
            lastGaveUp = h.GaveUp;
        }
        if (form != null && !form.IsDisposed) form.Show(h);
    }

    readonly Dictionary<Color, Icon> icons = new Dictionary<Color, Icon>();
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
            var req = (HttpWebRequest)WebRequest.Create("http://127.0.0.1:" + Port + "/shutdown?force=1");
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

    public void SwitchBrowser(string target) {
        if (target != "chrome" && target != "msedge" && target != "firefox") return;
        if (target == CurrentBrowser) return;
        if (Interlocked.CompareExchange(ref busyAction, 1, 0) != 0) return;
        if (health != null && health.Busy > 0) {
            Interlocked.Exchange(ref busyAction, 0);
            MessageBox.Show("Wait for active agent requests to finish before switching browsers.", "Emulated Antigravity", MessageBoxButtons.OK, MessageBoxIcon.Information);
            return;
        }
        ThreadPool.QueueUserWorkItem(delegate {
            bool browserOk = false;
            int loginCode = 0;
            bool neededLogin = false;
            try {
                browserOk = RunPySync("browser-check " + target) == 0;
                if (!browserOk) return;
                StopProxy();
                lock (configLock) {
                    RunPySync("set browser " + target);
                    RunPySync("set app_url null");
                }
                try {
                    var sf = Path.Combine(dir, "sessions_state.json");
                    if (File.Exists(sf)) File.Delete(sf);
                } catch { }
                string profDir = Path.Combine(dir, target == "firefox" ? "profile" : "profile-" + target);
                if (!Directory.Exists(profDir)) {
                    neededLogin = true;
                    form_invoke(delegate {
                        icon.ShowBalloonTip(4000, "Emulated Antigravity", "Opening " + BrowserDisplayName(target) + " to sign in with your Purdue account.", ToolTipIcon.Info);
                    });
                    loginCode = RunPySync("login");
                }
                StartProxySync();
            } finally {
                Interlocked.Exchange(ref busyAction, 0);
                form_invoke(delegate {
                    if (!browserOk) {
                        MessageBox.Show(BrowserDisplayName(target) + " could not launch. Keep Smart App Control enabled. " +
                            "Your current browser setting and sign-in were kept unchanged.", "Emulated Antigravity", MessageBoxButtons.OK, MessageBoxIcon.Warning);
                    } else if (neededLogin && loginCode != 0) {
                        icon.ShowBalloonTip(4000, "Emulated Antigravity", "Switched to " + BrowserDisplayName(target) + ", but sign-in did not finish.", ToolTipIcon.Warning);
                    } else {
                        icon.ShowBalloonTip(3500, "Emulated Antigravity", "Switched connector browser to " + BrowserDisplayName(target) + ".", ToolTipIcon.Info);
                    }
                    Refresh();
                });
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
                StopProxy();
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
            try {
                var req = (HttpWebRequest)WebRequest.Create("http://127.0.0.1:" + Port + "/browser");
                req.Method = "POST"; req.ContentType = "application/json"; req.Timeout = 3000;
                var b = Encoding.UTF8.GetBytes(on ? "{\"show\": true}" : "{\"show\": false}");
                req.ContentLength = b.Length;
                using (var st = req.GetRequestStream()) st.Write(b, 0, b.Length);
                req.GetResponse().Close();
            } catch {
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
                    var stdout = new StringBuilder();
                    var stderr = new StringBuilder();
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

    static void SaveFormPng(Form f, string path) {
        f.ShowInTaskbar = false;
        f.TopMost = false;
        f.StartPosition = FormStartPosition.Manual;
        f.Location = new Point(-32000, -32000);
        f.Show();
        f.Refresh();
        Application.DoEvents();
        using (var bmp = new Bitmap(f.Width, f.Height)) {
            f.DrawToBitmap(bmp, new Rectangle(0, 0, f.Width, f.Height));
            bmp.Save(path, ImageFormat.Png);
        }
        f.Hide();
    }

    static void RenderPreview(string outDir) {
        Directory.CreateDirectory(outDir);
        string tempDir = Path.Combine(Path.GetTempPath(), "ea-preview-" + Guid.NewGuid().ToString("N"));
        try {
            string assetsDst = Path.Combine(tempDir, "assets");
            Directory.CreateDirectory(assetsDst);
            string[] searchBases = new[] { AppDomain.CurrentDomain.BaseDirectory, Environment.CurrentDirectory };
            foreach (string asset in new[] { "icon.png", "icon.ico", "flower.png" }) {
                foreach (string b in searchBases) {
                    string src = Path.Combine(Path.Combine(b, "assets"), asset);
                    if (File.Exists(src)) { File.Copy(src, Path.Combine(assetsDst, asset), true); break; }
                }
            }
            File.WriteAllText(Path.Combine(tempDir, "config.json"),
                "{\"browser\":\"chrome\",\"context_tokens\":1000000,\"reuse_idle_minutes\":60," +
                "\"reuse_sessions\":true,\"delete_chats\":true,\"report_blocks\":true,\"hide_routing\":true}", Encoding.UTF8);
            File.WriteAllText(Path.Combine(tempDir, "gemproxy.py"), "VERSION = \"1.0.0\"\n", Encoding.UTF8);
            File.WriteAllText(Path.Combine(tempDir, "version.txt"), "4ec2b978c48d3ecff1ac2c668265c5b24d9f3a98\n", Encoding.ASCII);

            var app = new TrayApp(tempDir);
            app.UpdateChecked = true;
            double nowSec = (DateTime.UtcNow - new DateTime(1970, 1, 1)).TotalSeconds;
            var hReady = new Health {
                Status = "ready", Version = "1.0.0", Account = "student@purdue.edu", LastModel = "gemini-4-carbon",
                Requests = 4200, Errors = 0, Blocked = 4, Busy = 0, Uptime = 7320, WarmSessions = 3,
                LastRequest = nowSec - 12, EstUsd = 1284.6, EstLow = 96.25, EstHigh = 1540.9,
                ProxyMsAvg = 14.4, ProxyMsP50 = 14.0, WebExtraMsP50 = 1420.0, ReusePct = 93.5
            };
            var hWorking = new Health {
                Status = "ready", Version = "1.0.0", Account = "student@purdue.edu", LastModel = "gemini-4-carbon",
                Requests = 4200, Errors = 0, Blocked = 4, Busy = 2, Uptime = 7320, WarmSessions = 3,
                LastRequest = nowSec - 3, EstUsd = 1284.6, EstLow = 96.25, EstHigh = 1540.9,
                ProxyMsAvg = 14.4, ProxyMsP50 = 14.0, WebExtraMsP50 = 1420.0, ReusePct = 93.5
            };
            var hOffline = new Health { Status = "offline", Version = "1.0.0" };
            var hSignedOut = new Health {
                Status = "signed_out", Version = "1.0.0", Account = "student@purdue.edu",
                LastError = "Session expired. Sign in again."
            };

            using (var sf = new StatusForm(app, app.Logo)) {
                sf.Show(hReady); sf.ClearSelection();
                SaveFormPng(sf, Path.Combine(outDir, "status_ready.png"));
                sf.Show(hWorking); sf.ClearSelection();
                SaveFormPng(sf, Path.Combine(outDir, "status_working.png"));
                sf.Show(hOffline); sf.ClearSelection();
                SaveFormPng(sf, Path.Combine(outDir, "status_offline.png"));
                sf.Show(hSignedOut); sf.ClearSelection();
                SaveFormPng(sf, Path.Combine(outDir, "status_signed_out.png"));
                sf.Show(hReady); sf.ToggleDebug(); sf.ClearSelection();
                SaveFormPng(sf, Path.Combine(outDir, "status_debug_expanded.png"));
            }
            using (var uf = new UpdateForm(app, "a1b2c3d4e5f6789012345678901234567890abcd", "v1.0.0 OLED tray revamp with DPI scaling and browser switcher")) {
                SaveFormPng(uf, Path.Combine(outDir, "update_form.png"));
            }
            var hBlock = new Health { Status = "ready", Version = "1.0.0", GaveUp = 1, Blocked = 4, GaveUpModel = "gemini-4-neon" };
            using (var rf = new ReportForm(app, hBlock)) {
                SaveFormPng(rf, Path.Combine(outDir, "report_form.png"));
            }
        } finally {
            try { if (Directory.Exists(tempDir)) Directory.Delete(tempDir, true); } catch { }
        }
    }

    [DllImport("shell32.dll", CharSet = CharSet.Unicode)]
    static extern int SetCurrentProcessExplicitAppUserModelID(string id);

    [STAThread]
    static void Main(string[] args) {
        DpiHelper.EnableDpiAwareness();
        try { SetCurrentProcessExplicitAppUserModelID("EmulatedAntigravity.Tray.2"); } catch { }
        ServicePointManager.SecurityProtocol |= SecurityProtocolType.Tls12;
        int previewIdx = Array.IndexOf(args, "--render-preview");
        if (previewIdx >= 0 && previewIdx + 1 < args.Length) {
            Application.EnableVisualStyles();
            RenderPreview(args[previewIdx + 1]);
            return;
        }
        bool created;
        using (new Mutex(true, "EmulatedAntigravityTray", out created)) {
            if (!created) return;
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
    readonly PictureBox logoBox, flowerBox;
    readonly Label titleLbl, subLbl, acctLbl, acctMeta, alertLbl;
    readonly Label reqTitle, reqVal, reqBadge, reqSub;
    readonly Label sessTitle, sessVal, sessBadge, sessSub;
    readonly Label latTitle, latVal, latSub;
    readonly Label costTitle, costVal, costSub;
    readonly Label browserLbl, contextLabel, kLabel, idleLabel, minLabel, version, toggle, foot, details;
    readonly RoundedPill pill;
    readonly BufferedPanel acctCard, alertBar, cardReq, cardSess, cardLat, cardCost, browserCard, settingsCard, section;
    readonly BufferedPanel contextWrap, idleWrap;
    readonly RoundedButton startStop, alertAction, btnTerminal, btnSignIn, browserBtn, btnApplyBrowser, btnSignOut;
    readonly RoundedButton btnLog, btnPrompt, btnWeb, btnT3;
    readonly ContextMenuStrip browserMenu;
    readonly CheckBox startup, reuse, browser, cleanup, reports, routing;
    readonly DarkSlider context;
    readonly TextBox contextBox, idleBox;
    readonly Panel credit;
    readonly LinkLabel who, history;
    readonly ToolTip detailsTip = new ToolTip();
    readonly ToolTip tips = new ToolTip();
    readonly System.Windows.Forms.Timer saveContext, saveIdle;
    readonly Bitmap flowerSrc;
    float dpiScale = 1f;
    bool syncing, updating, boxClicked, alertVisible, debugExpanded, showReqBadge, showSessBadge;
    string alertMode = "", selectedBrowser = "chrome";

    internal TextBox IdleBox { get { return idleBox; } }
    internal TextBox ContextBox { get { return contextBox; } }
    internal Label DetailsLabel { get { return details; } }
    internal Label ToggleLabel { get { return toggle; } }
    internal Panel DebugSection { get { return section; } }
    internal string DetailsToolTip { get { return detailsTip.GetToolTip(details); } }

    int S(int px) { return DpiHelper.Scale(px, dpiScale); }

    internal static RoundedButton Btn(string text, EventHandler click) {
        var b = new RoundedButton {
            Text = text, Font = new Font("Segoe UI", 8.75f),
            NormalFill = Theme.Panel, HoverFill = Theme.Hover, PressedFill = Theme.Pressed,
            NormalBorder = Theme.Line, HoverBorder = Theme.Gold,
            NormalText = Theme.Text, HoverText = Theme.Text
        };
        b.Click += click;
        return b;
    }

    static RoundedButton PrimaryGoldBtn(string text, EventHandler click) {
        var b = Btn(text, click);
        b.Font = new Font("Segoe UI Semibold", 8.75f);
        b.NormalFill = Theme.Gold;
        b.HoverFill = Color.FromArgb(222, 203, 168);
        b.PressedFill = Color.FromArgb(184, 162, 122);
        b.NormalBorder = Theme.Gold;
        b.HoverBorder = Theme.Gold;
        b.NormalText = Theme.GoldText;
        b.HoverText = Theme.GoldText;
        return b;
    }

    static RoundedButton GhostBtn(string text, EventHandler click) {
        var b = Btn(text, click);
        b.Font = new Font("Segoe UI", 8.25f);
        b.NormalFill = Theme.Bg;
        b.HoverFill = Theme.Hover;
        b.PressedFill = Theme.Pressed;
        b.NormalBorder = Theme.Line;
        b.HoverBorder = Theme.Gold;
        b.NormalText = Theme.Muted;
        b.HoverText = Theme.Text;
        return b;
    }

    public StatusForm(TrayApp app, Bitmap logoImage) {
        this.app = app;
        AutoScaleMode = AutoScaleMode.None;
        DoubleBuffered = true;
        dpiScale = DpiHelper.GetScale(this);
        Text = "Emulated Antigravity";
        BackColor = Theme.Bg; ForeColor = Theme.Text;
        FormBorderStyle = FormBorderStyle.FixedSingle; MaximizeBox = false;
        StartPosition = FormStartPosition.Manual;
        Font = new Font("Segoe UI", 9f);
        try { Icon = new Icon(Path.Combine(app.Dir, @"assets\icon.ico")); }
        catch { try { Icon = Icon.ExtractAssociatedIcon(Application.ExecutablePath); } catch { } }

        // Header
        logoBox = new PictureBox { SizeMode = PictureBoxSizeMode.Zoom, Image = logoImage, BackColor = Theme.Bg };
        titleLbl = new Label { Text = "Emulated Antigravity", AutoSize = true, Font = new Font("Segoe UI Semibold", 12.5f), ForeColor = Theme.Text, BackColor = Theme.Bg };
        subLbl = new Label { Text = "Purdue Gemini Enterprise connector", AutoSize = true, Font = new Font("Segoe UI", 8.5f), ForeColor = Theme.Gold, BackColor = Theme.Bg };
        pill = new RoundedPill { Text = "Stopped", Font = new Font("Segoe UI Semibold", 8.25f) };

        // Account & Primary Control Card
        acctCard = new BufferedPanel { FillColor = Theme.Panel, BorderColor = Theme.Line };
        acctLbl = new Label { Text = "Not signed in", AutoEllipsis = true, Font = new Font("Segoe UI Semibold", 9.5f), ForeColor = Theme.Text, BackColor = Theme.Panel };
        acctMeta = new Label { Text = "Browser: Chrome", AutoEllipsis = true, Font = new Font("Segoe UI", 8.25f), ForeColor = Theme.Muted, BackColor = Theme.Panel };
        startStop = PrimaryGoldBtn("Start", delegate { app.ToggleProxy(); });
        acctCard.Controls.AddRange(new Control[] { acctLbl, acctMeta, startStop });

        // Conditional Alert Strip
        alertBar = new BufferedPanel { FillColor = Theme.BadBg, BorderColor = Theme.Bad, Visible = false };
        alertLbl = new Label { AutoEllipsis = true, TextAlign = ContentAlignment.MiddleLeft, Font = new Font("Segoe UI", 8.25f), ForeColor = Theme.Bad, BackColor = Theme.BadBg };
        alertAction = Btn("Sign in", delegate {
            if (alertMode == "signed_out") app.SignIn(false); else app.OpenFile("proxy.log");
        });
        alertAction.NormalFill = Theme.BadBg; alertAction.NormalBorder = Theme.Bad; alertAction.NormalText = Theme.Text;
        alertBar.Controls.AddRange(new Control[] { alertLbl, alertAction });

        // 2x2 Metric Cards
        cardReq = new BufferedPanel { FillColor = Theme.Panel, BorderColor = Theme.Line };
        reqTitle = new Label { Text = "REQUESTS", AutoSize = true, Font = new Font("Segoe UI Semibold", 7.25f), ForeColor = Theme.Muted, BackColor = Theme.Panel };
        reqVal = new Label { Text = "-", AutoSize = true, Font = new Font("Segoe UI Semibold", 13.5f), ForeColor = Theme.Text, BackColor = Theme.Panel };
        reqBadge = new Label { Text = "", AutoSize = true, Font = new Font("Segoe UI Semibold", 7.75f), ForeColor = Theme.Gold, BackColor = Theme.Hover, Padding = new Padding(4, 1, 4, 1), Visible = false };
        reqSub = new Label { Text = "-", AutoEllipsis = true, Font = new Font("Segoe UI", 8f), ForeColor = Theme.Dim, BackColor = Theme.Panel };
        cardReq.Controls.AddRange(new Control[] { reqTitle, reqVal, reqBadge, reqSub });

        cardSess = new BufferedPanel { FillColor = Theme.Panel, BorderColor = Theme.Line };
        sessTitle = new Label { Text = "WARM SESSIONS", AutoSize = true, Font = new Font("Segoe UI Semibold", 7.25f), ForeColor = Theme.Muted, BackColor = Theme.Panel };
        sessVal = new Label { Text = "-", AutoSize = true, Font = new Font("Segoe UI Semibold", 13.5f), ForeColor = Theme.Text, BackColor = Theme.Panel };
        sessBadge = new Label { Text = "", AutoSize = true, Font = new Font("Segoe UI", 7.75f), ForeColor = Theme.Gold, BackColor = Theme.Hover, Padding = new Padding(4, 1, 4, 1), Visible = false };
        sessSub = new Label { Text = "-", AutoEllipsis = true, Font = new Font("Segoe UI", 8f), ForeColor = Theme.Dim, BackColor = Theme.Panel };
        cardSess.Controls.AddRange(new Control[] { sessTitle, sessVal, sessBadge, sessSub });

        cardLat = new BufferedPanel { FillColor = Theme.Panel, BorderColor = Theme.Line };
        latTitle = new Label { Text = "LATENCY (P50)", AutoSize = true, Font = new Font("Segoe UI Semibold", 7.25f), ForeColor = Theme.Muted, BackColor = Theme.Panel };
        latVal = new Label { Text = "-", AutoSize = true, Font = new Font("Segoe UI Semibold", 13.5f), ForeColor = Theme.Text, BackColor = Theme.Panel };
        latSub = new Label { Text = "-", AutoEllipsis = true, Font = new Font("Segoe UI", 8f), ForeColor = Theme.Dim, BackColor = Theme.Panel };
        cardLat.Controls.AddRange(new Control[] { latTitle, latVal, latSub });

        cardCost = new BufferedPanel { FillColor = Theme.Panel, BorderColor = Theme.Line };
        costTitle = new Label { Text = "API COST EST.", AutoSize = true, Font = new Font("Segoe UI Semibold", 7.25f), ForeColor = Theme.Muted, BackColor = Theme.Panel };
        costVal = new Label { Text = "-", AutoSize = true, Font = new Font("Segoe UI Semibold", 13.5f), ForeColor = Theme.Text, BackColor = Theme.Panel };
        costSub = new Label { Text = "-", AutoEllipsis = true, Font = new Font("Segoe UI", 8f), ForeColor = Theme.Dim, BackColor = Theme.Panel };
        cardCost.Controls.AddRange(new Control[] { costTitle, costVal, costSub });

        // Accessible / probe summary label (0x0 off-card, carries detailsTip)
        details = new Label { Location = new Point(0, 0), Size = new Size(0, 0), Visible = false };
        string latTipText = "Local connector overhead (ms) vs median first-token wait compared to ~1.2s direct Gemini API";
        foreach (Control c in new Control[] { details, cardLat, latTitle, latVal, latSub }) detailsTip.SetToolTip(c, latTipText);

        // Tiered Action Hierarchy
        btnTerminal = Btn("Open Antigravity (terminal)", delegate { app.OpenTerminal(); });
        btnTerminal.Font = new Font("Segoe UI Semibold", 8.75f);
        btnTerminal.NormalFill = Theme.Hover; btnTerminal.NormalBorder = Theme.Gold; btnTerminal.NormalText = Theme.Gold; btnTerminal.HoverText = Theme.Gold;
        btnSignIn = Btn("Sign in / switch account", delegate { app.SignIn(false); });

        browserCard = new BufferedPanel { FillColor = Theme.Panel, BorderColor = Theme.Line };
        browserLbl = new Label { Text = "Browser", AutoSize = true, Font = new Font("Segoe UI", 8.5f), ForeColor = Theme.Muted, BackColor = Theme.Panel };
        browserMenu = new ContextMenuStrip { Renderer = new DarkMenuRenderer(), ShowImageMargin = false };
        browserMenu.ForeColor = Theme.Text;
        string[] bNames = new[] { "Chrome", "Edge", "Firefox" };
        string[] bKeys = new[] { "chrome", "msedge", "firefox" };
        for (int bi = 0; bi < bNames.Length; bi++) {
            string bk = bKeys[bi];
            browserMenu.Items.Add(new ToolStripMenuItem(bNames[bi], null, delegate { SelectBrowserChoice(bk); }) { ForeColor = Theme.Text });
        }
        browserBtn = Btn("Chrome  \u25BE", delegate {
            for (int bi = 0; bi < bKeys.Length; bi++)
                ((ToolStripMenuItem)browserMenu.Items[bi]).Checked = (bKeys[bi] == selectedBrowser);
            browserMenu.Show(browserBtn, new Point(0, browserBtn.Height));
        });
        browserBtn.Font = new Font("Segoe UI", 8.5f);
        browserBtn.NormalFill = Theme.Bg; browserBtn.NormalBorder = Theme.InputBorder; browserBtn.HoverBorder = Theme.Gold;
        btnApplyBrowser = Btn("Apply", delegate { app.SwitchBrowser(SelectedBrowserKey()); });
        btnApplyBrowser.Font = new Font("Segoe UI Semibold", 8.25f);
        btnApplyBrowser.NormalBorder = Theme.Gold; btnApplyBrowser.NormalText = Theme.Gold; btnApplyBrowser.HoverText = Theme.Gold;
        btnApplyBrowser.Enabled = false;
        btnSignOut = GhostBtn("Sign out", delegate { app.SignOut(); });
        btnSignOut.NormalFill = Theme.Panel; btnSignOut.NormalBorder = Color.Transparent;
        btnSignOut.HoverBorder = Theme.Bad; btnSignOut.HoverText = Theme.Bad; btnSignOut.HoverFill = Theme.BadBg;
        browserCard.Controls.AddRange(new Control[] { browserLbl, browserBtn, btnApplyBrowser, btnSignOut });

        btnLog = GhostBtn("Open log", delegate { app.OpenFile("proxy.log"); });
        btnPrompt = GhostBtn("Last prompt", delegate { app.OpenFile("last_prompt.txt"); });
        btnWeb = GhostBtn("Web app", delegate { app.OpenWeb(); });
        btnT3 = GhostBtn("Add to T3 Code", delegate { app.RunPy("setup-t3", true); });

        // Quick Settings Card
        settingsCard = new BufferedPanel { FillColor = Theme.Panel, BorderColor = Theme.Line };
        startup = new CheckBox { Text = "Start with Windows", AutoSize = true, ForeColor = Theme.Text, BackColor = Theme.Panel };
        startup.CheckedChanged += delegate { if (!updating) app.SetStartup(startup.Checked); };
        reuse = new CheckBox { Text = "Reuse web chats (faster)", AutoSize = true, ForeColor = Theme.Text, BackColor = Theme.Panel };
        tips.SetToolTip(reuse, "On: each agent step continues the previous step's Gemini Enterprise chat and sends only\n" +
            "what's new, so long chats stay fast. Off: every step resends the whole conversation. Applies immediately.");
        reuse.CheckedChanged += delegate { if (!updating) app.SetConfig("reuse_sessions", reuse.Checked); };

        contextLabel = new Label { Text = "Compact chats near", AutoSize = true, ForeColor = Theme.Text, BackColor = Theme.Panel };
        context = new DarkSlider { Minimum = 1, Maximum = 10, Value = 10 };
        contextWrap = new BufferedPanel { FillColor = Theme.Bg, BorderColor = Theme.InputBorder };
        contextBox = new TextBox {
            MaxLength = 4, TextAlign = HorizontalAlignment.Right, HideSelection = true,
            BackColor = Theme.Bg, ForeColor = Theme.Text, BorderStyle = BorderStyle.None
        };
        contextWrap.Controls.Add(contextBox);
        kLabel = new Label { Text = "k", AutoSize = true, ForeColor = Theme.Muted, BackColor = Theme.Panel };
        string ctxTip = "Antigravity compacts (summarizes) a chat as it nears this many tokens (in thousands).\n" +
                        "Lower = smaller prompts and faster steps in long chats, but older detail is summarized.\n" +
                        "1000k (1M) is the most context. Drag the slider or type a number. Applies to new chats.";
        foreach (Control c in new Control[] { context, contextBox, contextWrap, contextLabel, kLabel }) tips.SetToolTip(c, ctxTip);

        saveContext = new System.Windows.Forms.Timer { Interval = 600 };
        saveContext.Tick += delegate {
            saveContext.Stop();
            int k;
            if (int.TryParse(contextBox.Text, out k) && k >= 10 && k <= 1000) app.SetConfigRaw("context_tokens", (k * 1000).ToString(CultureInfo.InvariantCulture));
        };
        context.ValueChanged += delegate {
            if (syncing) return;
            syncing = true; contextBox.Text = (context.Value * 100).ToString(CultureInfo.InvariantCulture); contextBox.SelectionLength = 0; syncing = false;
            if (!updating) { saveContext.Stop(); saveContext.Start(); }
        };
        contextBox.TextChanged += delegate {
            int k;
            bool ok = int.TryParse(contextBox.Text, out k) && k >= 10 && k <= 1000;
            contextBox.ForeColor = ok ? Theme.Text : Theme.Bad;
            contextWrap.BorderColor = ok ? Theme.InputBorder : Theme.Bad; contextWrap.Invalidate();
            if (syncing || !ok) return;
            syncing = true; context.Value = Math.Max(1, Math.Min(10, (int)Math.Round(k / 100.0))); syncing = false;
            if (!updating) { saveContext.Stop(); saveContext.Start(); }
        };
        contextBox.KeyPress += (o, e) => { if (!char.IsDigit(e.KeyChar) && !char.IsControl(e.KeyChar)) e.Handled = true; };

        idleLabel = new Label { Text = "Drop idle chats after", AutoSize = true, ForeColor = Theme.Text, BackColor = Theme.Panel };
        idleWrap = new BufferedPanel { FillColor = Theme.Bg, BorderColor = Theme.InputBorder };
        idleBox = new TextBox {
            MaxLength = 4, TextAlign = HorizontalAlignment.Right, HideSelection = true,
            BackColor = Theme.Bg, ForeColor = Theme.Text, BorderStyle = BorderStyle.None
        };
        idleWrap.Controls.Add(idleBox);
        minLabel = new Label { Text = "min", AutoSize = true, ForeColor = Theme.Muted, BackColor = Theme.Panel };
        string idleTip = "With 'Reuse web chats' on, a chat unused for this many minutes (1 to 1440) is dropped and deleted.\n" +
                         "The next step then resends the whole conversation in a fresh chat, which is slower.\n" +
                         "Longer = fewer slow restarts after breaks; the kept chat stays in your web history until dropped.";
        foreach (Control c in new Control[] { idleLabel, idleBox, idleWrap, minLabel }) tips.SetToolTip(c, idleTip);

        saveIdle = new System.Windows.Forms.Timer { Interval = 600 };
        saveIdle.Tick += delegate {
            saveIdle.Stop();
            int m;
            if (int.TryParse(idleBox.Text, out m) && m >= 1 && m <= 1440) app.SetConfigRaw("reuse_idle_minutes", m.ToString(CultureInfo.InvariantCulture));
        };
        idleBox.TextChanged += delegate {
            int m;
            bool ok = int.TryParse(idleBox.Text, out m) && m >= 1 && m <= 1440;
            idleBox.ForeColor = ok ? Theme.Text : Theme.Bad;
            idleWrap.BorderColor = ok ? Theme.InputBorder : Theme.Bad; idleWrap.Invalidate();
            if (ok && !updating && !syncing) { saveIdle.Stop(); saveIdle.Start(); }
        };
        idleBox.KeyPress += (o, e) => { if (!char.IsDigit(e.KeyChar) && !char.IsControl(e.KeyChar)) e.Handled = true; };
        settingsCard.Controls.AddRange(new Control[] {
            startup, reuse, contextLabel, context, contextWrap, kLabel, idleLabel, idleWrap, minLabel
        });

        // Collapsible Debug Settings
        toggle = new Label { Text = "\u25B8  Debug settings", AutoSize = true, ForeColor = Theme.Gold, BackColor = Theme.Bg, Cursor = Cursors.Hand, Font = new Font("Segoe UI Semibold", 8.75f) };
        section = new BufferedPanel { FillColor = Theme.Panel, BorderColor = Theme.Line, Visible = false };
        browser = new CheckBox { Text = "Expose browser window", AutoSize = true, ForeColor = Theme.Text, BackColor = Theme.Panel };
        tips.SetToolTip(browser, "Shows the browser window the connector uses to stay signed in.\nToggling it doesn't interrupt running requests. Leave it off for normal use.");
        browser.CheckedChanged += delegate { if (!updating) app.SetShowBrowser(browser.Checked); };
        cleanup = new CheckBox { Text = "Delete connector chats from web history", AutoSize = true, ForeColor = Theme.Text, BackColor = Theme.Panel };
        tips.SetToolTip(cleanup, "Each agent step uses a temporary Gemini Enterprise chat.\nOn: they're deleted right away so your web Recent list stays clean. Applies immediately.");
        cleanup.CheckedChanged += delegate { if (!updating) app.SetConfig("delete_chats", cleanup.Checked); };
        reports = new CheckBox { Text = "Offer to report blocks I can't get past", AutoSize = true, ForeColor = Theme.Text, BackColor = Theme.Panel };
        tips.SetToolTip(reports, "When a step stays blocked by the content filter after every recovery,\na window offers to open a GitHub issue for Lucas. Nothing is sent unless you submit it.");
        reports.CheckedChanged += delegate { if (!updating) app.SetConfig("report_blocks", reports.Checked); };
        routing = new CheckBox { Text = "Hide Gemini Enterprise's internal handoff notes", AutoSize = true, ForeColor = Theme.Text, BackColor = Theme.Panel };
        tips.SetToolTip(routing, "With images attached, Gemini Enterprise passes a step to its file and coding agent and\nthe reply opens with 'I will transfer ... to the file and coding agent.' On: that note is cut\nfrom replies and history, so the model stops copying it. Applies immediately.");
        routing.CheckedChanged += delegate { if (!updating) app.SetConfig("hide_routing", routing.Checked); };
        version = new Label { AutoSize = true, ForeColor = Theme.Dim, BackColor = Theme.Panel, Font = new Font("Segoe UI", 8.25f) };
        section.Controls.AddRange(new Control[] { browser, cleanup, reports, routing, version });
        toggle.Click += delegate { ToggleDebug(); };

        // Footer & Credits
        foot = new Label {
            Text = "Unofficial student project. Not affiliated with Purdue University or Google.",
            AutoSize = true, ForeColor = Theme.Foot, BackColor = Theme.Bg, Font = new Font("Segoe UI", 8f)
        };
        credit = new Panel { BackColor = Theme.Bg };
        var flowerPath = Path.Combine(app.Dir, @"assets\flower.png");
        if (File.Exists(flowerPath)) {
            try {
                var rawFlower = new Bitmap(new MemoryStream(File.ReadAllBytes(flowerPath)));
                for (int py = 0; py < rawFlower.Height; py++) {
                    for (int px = 0; px < rawFlower.Width; px++) {
                        Color cp = rawFlower.GetPixel(px, py);
                        if (cp.A == 0) continue;
                        int lum = (cp.R * 299 + cp.G * 587 + cp.B * 114) / 1000;
                        if (lum >= 220) {
                            rawFlower.SetPixel(px, py, Color.FromArgb(0, 0, 0, 0));
                        } else {
                            int alpha = Math.Max(0, Math.Min(255, (cp.A * (255 - lum)) / 255));
                            rawFlower.SetPixel(px, py, Color.FromArgb(alpha, Theme.Gold.R, Theme.Gold.G, Theme.Gold.B));
                        }
                    }
                }
                flowerSrc = rawFlower;
            } catch { }
        }
        flowerBox = new PictureBox { BackColor = Theme.Bg, Visible = flowerSrc != null };
        who = new LinkLabel {
            Text = "Made by Lucas", LinkArea = new LinkArea(8, 5), AutoSize = true,
            Font = new Font("Segoe UI", 8.75f), ForeColor = Theme.Dim, BackColor = Theme.Bg,
            LinkColor = Theme.Gold, ActiveLinkColor = Theme.Text, VisitedLinkColor = Theme.Gold, LinkBehavior = LinkBehavior.HoverUnderline
        };
        who.LinkClicked += delegate { try { Process.Start("https://www.lucasflowers.com"); } catch { } };
        history = new LinkLabel {
            Text = "Version history", AutoSize = true, Font = new Font("Segoe UI", 8.75f), BackColor = Theme.Bg,
            LinkColor = Theme.Dim, ActiveLinkColor = Theme.Text, VisitedLinkColor = Theme.Dim, LinkBehavior = LinkBehavior.HoverUnderline
        };
        history.LinkClicked += delegate { if (app.Available != null) app.ShowUpdate(); else TrayApp.OpenHistory(); };
        credit.Controls.AddRange(new Control[] { flowerBox, who, history });

        var ordered = new Control[] {
            logoBox, titleLbl, subLbl, pill, acctCard, alertBar,
            cardReq, cardSess, cardLat, cardCost,
            btnTerminal, btnSignIn, browserCard, btnLog, btnPrompt, btnWeb, btnT3,
            settingsCard, toggle, section, foot, credit, details
        };
        for (int i = 0; i < ordered.Length; i++) ordered[i].TabIndex = i;
        Controls.AddRange(ordered);

        MouseEventHandler onBoxMouseDown = delegate { boxClicked = true; };
        EventHandler onBoxLeave = delegate {
            if (!idleBox.Focused && !contextBox.Focused) {
                boxClicked = false; idleBox.SelectionLength = 0; contextBox.SelectionLength = 0;
            }
        };
        idleBox.MouseDown += onBoxMouseDown; contextBox.MouseDown += onBoxMouseDown;
        idleBox.Leave += onBoxLeave; contextBox.Leave += onBoxLeave;
        MouseEventHandler onBgMouseDown = delegate { if (ActiveControl == idleBox || ActiveControl == contextBox) ClearSelection(); };
        MouseDown += onBgMouseDown; settingsCard.MouseDown += onBgMouseDown; acctCard.MouseDown += onBgMouseDown;
        Shown += delegate { if (!boxClicked && !ClickingBox()) ClearSelection(); };
        Activated += delegate { if (ClickingBox()) boxClicked = true; else if (!boxClicked) ClearSelection(); };
        FormClosing += (s, e) => { if (e.CloseReason == CloseReason.UserClosing) { e.Cancel = true; ClearSelection(); Hide(); } };
        HandleCreated += delegate { DpiHelper.ApplyDarkChrome(Handle); };

        ApplyLayout();
        var wa = Screen.PrimaryScreen.WorkingArea;
        Location = new Point(wa.Right - Width - 12, wa.Bottom - Height - 12);
    }

    void SelectBrowserChoice(string key) {
        selectedBrowser = string.IsNullOrEmpty(key) ? "firefox" : key;
        browserBtn.Text = TrayApp.BrowserDisplayName(selectedBrowser) + "  \u25BE";
        browserBtn.Invalidate();
        if (!updating) btnApplyBrowser.Enabled = selectedBrowser != app.CurrentBrowser;
    }

    string SelectedBrowserKey() { return selectedBrowser; }

    internal void ToggleDebug() {
        int oldH = Height;
        debugExpanded = !debugExpanded;
        section.Visible = debugExpanded;
        toggle.Text = (debugExpanded ? "\u25BE" : "\u25B8") + "  Debug settings";
        ApplyLayout();
        int d = Height - oldH;
        var area = Screen.FromControl(this).WorkingArea;
        if (debugExpanded) {
            Top = Math.Max(area.Top + 8, Top - d);
        } else {
            Top = Math.Max(area.Top + 8, Math.Min(area.Bottom - Height - 12, Top - d));
        }
    }

    void ApplyLayout() {
        SuspendLayout();
        int outerR = S(10), innerR = S(6), inputR = S(4);
        int pad = S(16), w = S(416);
        int y = S(14);

        // Header
        logoBox.Bounds = new Rectangle(pad, y + S(3), S(34), S(34));
        titleLbl.Location = new Point(pad + S(44), y);
        subLbl.Location = new Point(pad + S(45), y + S(23));
        pill.DotSize = S(8);
        int pillW = Math.Max(S(82), Math.Min(S(136), TextRenderer.MeasureText(pill.Text, pill.Font).Width + S(28)));
        pill.Bounds = new Rectangle(pad + w - pillW, y + S(9), pillW, S(24));
        y += S(50);

        // Account Card
        acctCard.CornerRadius = outerR;
        acctCard.Bounds = new Rectangle(pad, y, w, S(58));
        startStop.CornerRadius = innerR;
        startStop.Bounds = new Rectangle(w - S(116), S(13), S(104), S(32));
        acctLbl.Bounds = new Rectangle(S(14), S(10), w - S(136), S(20));
        acctMeta.Bounds = new Rectangle(S(14), S(32), w - S(136), S(18));
        y += S(58);

        // Conditional Alert Bar
        alertBar.Visible = alertVisible;
        if (alertVisible) {
            y += S(8);
            alertBar.CornerRadius = innerR;
            alertBar.Bounds = new Rectangle(pad, y, w, S(34));
            alertAction.CornerRadius = S(4);
            alertAction.Bounds = new Rectangle(w - S(82), S(5), S(74), S(24));
            alertLbl.Bounds = new Rectangle(S(12), S(4), w - S(102), S(26));
            y += S(34);
        }
        y += S(10);

        // 2x2 Metric Cards
        int gap = S(8), cardW = (w - gap) / 2, cardH = S(66);
        LayoutMetricCard(cardReq, reqTitle, reqVal, reqBadge, showReqBadge, reqSub, pad, y, cardW, cardH, outerR);
        LayoutMetricCard(cardSess, sessTitle, sessVal, sessBadge, showSessBadge, sessSub, pad + cardW + gap, y, cardW, cardH, outerR);
        y += cardH + gap;
        LayoutMetricCard(cardLat, latTitle, latVal, null, false, latSub, pad, y, cardW, cardH, outerR);
        LayoutMetricCard(cardCost, costTitle, costVal, null, false, costSub, pad + cardW + gap, y, cardW, cardH, outerR);
        y += cardH + S(10);

        // Primary CTA Row
        int ctaH = S(34), termW = S(244);
        btnTerminal.CornerRadius = innerR; btnTerminal.Bounds = new Rectangle(pad, y, termW, ctaH);
        btnSignIn.CornerRadius = innerR; btnSignIn.Bounds = new Rectangle(pad + termW + gap, y, w - termW - gap, ctaH);
        y += ctaH + S(8);

        // Browser & Account Card
        browserCard.CornerRadius = outerR;
        browserCard.Bounds = new Rectangle(pad, y, w, S(42));
        browserLbl.Location = new Point(S(12), S(13));
        browserBtn.CornerRadius = inputR;
        browserBtn.Bounds = new Rectangle(S(72), S(8), S(132), S(26));
        btnApplyBrowser.CornerRadius = innerR;
        btnApplyBrowser.Bounds = new Rectangle(S(212), S(8), S(68), S(26));
        btnSignOut.CornerRadius = innerR;
        btnSignOut.Bounds = new Rectangle(w - S(82), S(8), S(72), S(26));
        y += S(42) + S(8);

        // Utility Strip (4 buttons)
        int uGap = S(6), uW = (w - uGap * 3) / 4, uH = S(26);
        RoundedButton[] utils = new[] { btnLog, btnPrompt, btnWeb, btnT3 };
        for (int i = 0; i < utils.Length; i++) {
            utils[i].CornerRadius = innerR;
            int bw = (i == 3) ? (w - (uW + uGap) * 3) : uW;
            utils[i].Bounds = new Rectangle(pad + i * (uW + uGap), y, bw, uH);
        }
        y += uH + S(10);

        // Quick Settings Card
        settingsCard.CornerRadius = outerR;
        settingsCard.Bounds = new Rectangle(pad, y, w, S(114));
        startup.Location = new Point(S(12), S(10));
        reuse.Location = new Point(S(204), S(10));
        contextLabel.Location = new Point(S(12), S(44));
        context.Bounds = new Rectangle(S(148), S(39), S(178), S(26));
        contextWrap.CornerRadius = inputR;
        contextWrap.Bounds = new Rectangle(S(334), S(40), S(54), S(24));
        contextBox.Bounds = new Rectangle(S(4), S(4), S(46), S(17));
        kLabel.Location = new Point(S(394), S(44));
        idleLabel.Location = new Point(S(12), S(79));
        idleWrap.CornerRadius = inputR;
        idleWrap.Bounds = new Rectangle(S(148), S(75), S(54), S(24));
        idleBox.Bounds = new Rectangle(S(4), S(4), S(46), S(17));
        minLabel.Location = new Point(S(208), S(79));
        y += S(114) + S(10);

        // Collapsible Debug Settings
        toggle.Location = new Point(pad + S(2), y);
        y += S(22);
        if (debugExpanded) {
            section.CornerRadius = outerR;
            section.Bounds = new Rectangle(pad, y, w, S(138));
            browser.Location = new Point(S(12), S(10));
            cleanup.Location = new Point(S(12), S(35));
            reports.Location = new Point(S(12), S(60));
            routing.Location = new Point(S(12), S(85));
            version.Location = new Point(S(14), S(112));
            y += S(138) + S(10);
        } else {
            section.Bounds = new Rectangle(pad, y, 0, 0);
        }

        // Footer
        foot.Location = new Point(pad + S(2), y);
        y += S(20);
        credit.Bounds = new Rectangle(pad, y, w, S(24));
        if (flowerSrc != null) {
            int fw = Math.Max(12, S(12)), fh = Math.Max(16, S(16));
            var scaled = new Bitmap(fw, fh, PixelFormat.Format32bppArgb);
            using (var g = Graphics.FromImage(scaled)) {
                g.Clear(Theme.Bg);
                g.InterpolationMode = InterpolationMode.NearestNeighbor;
                g.PixelOffsetMode = PixelOffsetMode.Half;
                g.DrawImage(flowerSrc, new Rectangle(0, 0, fw, fh));
            }
            var oldImg = flowerBox.Image;
            flowerBox.Image = scaled;
            if (oldImg != null) oldImg.Dispose();
            flowerBox.Bounds = new Rectangle(S(2), S(4), fw, fh);
            who.Location = new Point(fw + S(7), S(3));
        } else {
            who.Location = new Point(S(2), S(3));
        }
        history.Location = new Point(Math.Max(who.Right + S(8), credit.Width - history.PreferredWidth - S(2)), S(3));
        y += S(30);

        ClientSize = new Size(S(448), y);
        ResumeLayout(true);
    }

    void PositionBadge(Label badge, bool shown, int cardW) {
        if (badge == null || !shown) return;
        int bw = TextRenderer.MeasureText(badge.Text, badge.Font).Width + S(10);
        int bh = S(17);
        badge.AutoSize = false;
        badge.TextAlign = ContentAlignment.MiddleCenter;
        badge.Bounds = new Rectangle(cardW - bw - S(10), S(7), bw, bh);
    }

    void LayoutMetricCard(BufferedPanel card, Label title, Label val, Label badge, bool showBadge, Label sub, int x, int y, int w, int h, int radius) {
        card.CornerRadius = radius;
        card.Bounds = new Rectangle(x, y, w, h);
        title.Location = new Point(S(12), S(8));
        val.Location = new Point(S(11), S(23));
        PositionBadge(badge, showBadge, w);
        sub.Bounds = new Rectangle(S(12), S(46), w - S(24), S(16));
    }

    protected override void WndProc(ref Message m) {
        base.WndProc(ref m);
        if (m.Msg == DpiHelper.WM_DPICHANGED) {
            int newDpi = (int)m.WParam & 0xFFFF;
            if (newDpi > 0) {
                dpiScale = newDpi / 96f;
                ApplyLayout();
            }
        }
    }

    bool ClickingBox() {
        if (MouseButtons == MouseButtons.None || !IsHandleCreated) return false;
        var p = Cursor.Position;
        return idleBox.RectangleToScreen(idleBox.ClientRectangle).Contains(p) ||
               contextBox.RectangleToScreen(contextBox.ClientRectangle).Contains(p);
    }

    public void ClearSelection() {
        boxClicked = false;
        ActiveControl = null;
        idleBox.SelectionLength = 0;
        contextBox.SelectionLength = 0;
    }

    protected override void Dispose(bool disposing) {
        if (disposing) {
            tips.Dispose(); detailsTip.Dispose(); saveContext.Dispose(); saveIdle.Dispose();
            if (browserMenu != null) browserMenu.Dispose();
            if (flowerSrc != null) flowerSrc.Dispose();
            if (flowerBox.Image != null) flowerBox.Image.Dispose();
        }
        base.Dispose(disposing);
    }

    [DllImport("dwmapi.dll")]
    internal static extern int DwmSetWindowAttribute(IntPtr hwnd, int attr, ref int value, int size);

    public void Show(Health h) {
        updating = true;
        bool offline = h.Status == "offline";
        string pillText = (h.Status == "ready" && h.Busy > 0) ? "Working (" + h.Busy + ")" : h.Label;
        pill.Text = pillText;
        pill.DotColor = h.Dot;
        if (h.Status == "ready" && h.Busy > 0) {
            pill.PillBack = Theme.Hover; pill.PillBorder = Theme.Gold; pill.ForeColor = Theme.Gold;
        } else if (h.Status == "ready") {
            pill.PillBack = Theme.OkBg; pill.PillBorder = Theme.Ok; pill.ForeColor = Theme.Ok;
        } else if (h.Status == "starting") {
            pill.PillBack = Theme.WarnBg; pill.PillBorder = Theme.Warn; pill.ForeColor = Theme.Warn;
        } else if (offline) {
            pill.PillBack = Theme.Panel; pill.PillBorder = Theme.Line; pill.ForeColor = Theme.Muted;
        } else {
            pill.PillBack = Theme.BadBg; pill.PillBorder = Theme.Bad; pill.ForeColor = Theme.Bad;
        }
        pill.Invalidate();

        string up = h.Uptime >= 3600 ? (h.Uptime / 3600) + "h " + (h.Uptime % 3600 / 60).ToString("00", CultureInfo.InvariantCulture) + "m"
                                     : (h.Uptime / 60) + "m " + (h.Uptime % 60).ToString("00", CultureInfo.InvariantCulture) + "s";
        string browserName = TrayApp.BrowserDisplayName(app.CurrentBrowser);
        if (offline) {
            acctLbl.Text = "Connector stopped";
            acctMeta.Text = "Click Start, or open T3 Code / terminal to auto-start.";
        } else {
            string shortModel = ShortModel(h.LastModel);
            acctLbl.Text = !string.IsNullOrEmpty(h.Account) ? h.Account : (h.Status == "signed_out" ? "Session expired" : "Not signed in");
            acctMeta.Text = browserName + "  \u00b7  Up " + up + (!string.IsNullOrEmpty(shortModel) ? "  \u00b7  " + shortModel : "");
        }

        // Primary Start / Stop button styling
        if (offline) {
            startStop.Text = "Start";
            startStop.NormalFill = Theme.Gold; startStop.HoverFill = Color.FromArgb(222, 203, 168); startStop.PressedFill = Color.FromArgb(184, 162, 122);
            startStop.NormalBorder = Theme.Gold; startStop.HoverBorder = Theme.Gold;
            startStop.NormalText = Theme.GoldText; startStop.HoverText = Theme.GoldText;
        } else {
            startStop.Text = "Stop";
            startStop.NormalFill = Color.FromArgb(23, 23, 23); startStop.HoverFill = Theme.Hover; startStop.PressedFill = Theme.Pressed;
            startStop.NormalBorder = Theme.Gold; startStop.HoverBorder = Theme.Gold;
            startStop.NormalText = Theme.Text; startStop.HoverText = Theme.Gold;
        }
        startStop.Invalidate();

        // Alert Strip
        bool wantAlert = !offline && (h.Status == "signed_out" || h.Status == "error" || !string.IsNullOrEmpty(h.LastError));
        if (wantAlert) {
            if (h.Status == "signed_out") {
                alertMode = "signed_out";
                alertLbl.Text = "Session expired. Sign in again to keep serving.";
                alertAction.Text = "Sign in";
            } else {
                alertMode = "error";
                alertLbl.Text = !string.IsNullOrEmpty(h.LastError) ? h.LastError : "Connector reported an error.";
                alertAction.Text = "Open log";
            }
        }
        bool alertChanged = wantAlert != alertVisible;
        alertVisible = wantAlert;

        // Metric Cards
        int idleMin; if (!int.TryParse(app.ConfigValue("reuse_idle_minutes"), out idleMin)) idleMin = 60;
        if (offline) {
            showReqBadge = false; showSessBadge = false;
            reqVal.Text = "-"; reqVal.ForeColor = Theme.Dim; reqBadge.Visible = false; reqSub.Text = "Connector offline"; reqSub.ForeColor = Theme.Dim;
            sessVal.Text = "-"; sessVal.ForeColor = Theme.Dim; sessBadge.Visible = false; sessSub.Text = "Drop after " + idleMin + "m idle";
            latVal.Text = "-"; latVal.ForeColor = Theme.Dim; latSub.Text = "No active telemetry";
            costVal.Text = "-"; costVal.ForeColor = Theme.Dim; costSub.Text = "$0.00 to $0.00";
        } else {
            showReqBadge = h.Busy > 0; showSessBadge = true;
            reqVal.Text = h.Requests.ToString("N0", CultureInfo.InvariantCulture); reqVal.ForeColor = Theme.Text;
            reqBadge.Text = h.Busy + " busy"; reqBadge.Visible = showReqBadge;
            reqSub.Text = h.Errors + " err \u00b7 " + h.Blocked + " blocked \u00b7 " + h.Ago;
            reqSub.ForeColor = h.Errors > 0 ? Theme.Bad : Theme.Dim;

            sessVal.Text = h.ReusePct >= 0 ? h.ReusePct.ToString("0.0", CultureInfo.InvariantCulture) + "%" : "-";
            sessVal.ForeColor = Theme.Text;
            sessBadge.Text = h.WarmSessions + " warm"; sessBadge.Visible = true;
            sessSub.Text = "Drop after " + idleMin + "m idle";

            double latMs = h.ProxyMsP50 >= 0 ? h.ProxyMsP50 : h.ProxyMsAvg;
            latVal.Text = latMs >= 0 ? Health.FormatMs(latMs, true) : "-";
            latVal.ForeColor = Theme.Text;
            latSub.Text = h.WebExtraMsP50 >= 0 ? "+" + Health.FormatMs(h.WebExtraMsP50, false) + " vs API" : "Local connector overhead";

            costVal.Text = Health.FormatUsd(h.EstUsd); costVal.ForeColor = Theme.Text;
            costSub.Text = Health.FormatUsd(h.EstLow) + " to " + Health.FormatUsd(h.EstHigh);
        }

        details.Text = offline ? "The connector isn't running."
            : "Account " + (h.Account ?? "-") + " | Uptime " + up + " | Requests " + h.Requests +
              " | Warm " + h.WarmSessions + " | API cost " + h.ApiCost + " | Avg delay " + h.AvgDelay;

        if (!browserMenu.Visible) {
            SelectBrowserChoice(app.CurrentBrowser);
            btnApplyBrowser.Enabled = false;
        }

        version.Text = "Version " + app.InstalledVersion + (app.Available != null ? "  \u2022  update available" : app.UpdateChecked ? "  \u2022  up to date" : "");
        history.Text = app.Available != null ? "\u2191 Update available" : "Version history";
        history.LinkColor = history.VisitedLinkColor = app.Available != null ? Theme.Gold : Theme.Dim;

        startup.Checked = app.StartupEnabled();
        browser.Checked = app.ShowBrowser;
        cleanup.Checked = app.ConfigValue("delete_chats") != "false";
        reuse.Checked = app.ConfigValue("reuse_sessions") != "false";
        reports.Checked = app.ConfigValue("report_blocks") != "false";
        routing.Checked = app.ConfigValue("hide_routing") != "false";
        if (!idleBox.Focused) {
            syncing = true; idleBox.Text = idleMin.ToString(CultureInfo.InvariantCulture); idleBox.SelectionLength = 0; syncing = false;
        }
        if (!context.Focused && !contextBox.Focused) {
            int tokens; if (!int.TryParse(app.ConfigValue("context_tokens"), out tokens)) tokens = 1000000;
            syncing = true;
            int k = Math.Max(10, Math.Min(1000, tokens / 1000));
            contextBox.Text = k.ToString(CultureInfo.InvariantCulture);
            contextBox.SelectionLength = 0;
            context.Value = Math.Max(1, Math.Min(10, (int)Math.Round(k / 100.0)));
            syncing = false;
        }

        if (alertChanged) ApplyLayout();
        else {
            int pillW = Math.Max(S(82), Math.Min(S(136), TextRenderer.MeasureText(pill.Text, pill.Font).Width + S(28)));
            pill.Bounds = new Rectangle(S(16) + S(416) - pillW, S(14) + S(9), pillW, S(24));
            int cardW = (S(416) - S(8)) / 2;
            PositionBadge(reqBadge, showReqBadge, cardW);
            PositionBadge(sessBadge, showSessBadge, cardW);
            history.Left = Math.Max(who.Right + S(8), credit.Width - history.PreferredWidth - S(2));
        }
        updating = false;
    }

    static string ShortModel(string m) {
        if (string.IsNullOrEmpty(m)) return "";
        if (m.StartsWith("gemini-4-", StringComparison.OrdinalIgnoreCase) && m.Length > 9) {
            string tail = m.Substring(9);
            return char.ToUpperInvariant(tail[0]) + tail.Substring(1);
        }
        return m;
    }
}

// Shown when a step stays blocked after retries, the fallback model and withholding the newest tool output.
// Opens a prefilled GitHub issue; nothing leaves the machine unless the user submits it there.
class ReportForm : Form {
    const string Repo = "https://github.com/lflowers01/emulated-antigravity";
    readonly Label head, body;
    readonly BufferedPanel card;
    readonly CheckBox never;
    readonly RoundedButton send, later;
    float dpiScale = 1f;

    int S(int px) { return DpiHelper.Scale(px, dpiScale); }

    public ReportForm(TrayApp app, Health h) {
        AutoScaleMode = AutoScaleMode.None;
        DoubleBuffered = true;
        dpiScale = DpiHelper.GetScale(this);
        Text = "Emulated Antigravity";
        BackColor = Theme.Bg; ForeColor = Theme.Text; Font = new Font("Segoe UI", 9f);
        FormBorderStyle = FormBorderStyle.FixedSingle; MaximizeBox = false; MinimizeBox = false;
        StartPosition = FormStartPosition.CenterScreen; TopMost = true; ShowInTaskbar = true;
        try { Icon = new Icon(Path.Combine(app.Dir, @"assets\icon.ico")); } catch { }
        HandleCreated += delegate { DpiHelper.ApplyDarkChrome(Handle); };

        head = new Label {
            Text = "A step couldn't get past the content filter", AutoSize = true,
            Font = new Font("Segoe UI Semibold", 11.5f), ForeColor = Theme.Gold, BackColor = Theme.Bg
        };
        card = new BufferedPanel { FillColor = Theme.Panel, BorderColor = Theme.Line };
        body = new Label {
            ForeColor = Theme.Text, BackColor = Theme.Panel, Font = new Font("Segoe UI", 9f),
            Text = "Gemini Enterprise blocked " + (h.GaveUpModel ?? "the model") + " every time, even after " +
                   (h.GaveUpModel == "gemini-4-carbon" ? "" : "switching to Gemini 4 Carbon and ") +
                   "hiding the newest tool output.\n\nSend a report to Lucas? This opens a GitHub issue " +
                   "you can read and edit before submitting. Your prompt isn't included; its folder opens so you can " +
                   "attach it yourself if you want."
        };
        card.Controls.Add(body);

        never = new CheckBox { Text = "Don't ask again", AutoSize = true, ForeColor = Theme.Muted, BackColor = Theme.Bg };
        send = StatusForm.Btn("Send report", delegate {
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
        send.Font = new Font("Segoe UI Semibold", 8.75f);
        send.NormalFill = Theme.Gold; send.HoverFill = Color.FromArgb(222, 203, 168); send.PressedFill = Color.FromArgb(184, 162, 122);
        send.NormalBorder = Theme.Gold; send.HoverBorder = Theme.Gold;
        send.NormalText = Theme.GoldText; send.HoverText = Theme.GoldText;

        later = StatusForm.Btn("Not now", delegate { Close(); });
        FormClosed += delegate { if (never.Checked) app.SetConfig("report_blocks", false); };
        Controls.AddRange(new Control[] { head, card, never, later, send });
        AcceptButton = send; CancelButton = later;
        ApplyLayout();
    }

    void ApplyLayout() {
        SuspendLayout();
        int pad = S(16), w = S(400);
        head.Location = new Point(pad, S(14));
        card.CornerRadius = S(10);
        card.Bounds = new Rectangle(pad, S(46), w, S(136));
        body.Bounds = new Rectangle(S(14), S(12), w - S(28), S(114));
        int footY = S(196);
        never.Location = new Point(pad, footY + S(6));
        send.CornerRadius = S(6); send.Bounds = new Rectangle(pad + w - S(116), footY, S(116), S(32));
        later.CornerRadius = S(6); later.Bounds = new Rectangle(send.Left - S(98), footY, S(90), S(32));
        ClientSize = new Size(S(432), S(244));
        ResumeLayout(true);
    }

    protected override void WndProc(ref Message m) {
        base.WndProc(ref m);
        if (m.Msg == DpiHelper.WM_DPICHANGED) {
            int newDpi = (int)m.WParam & 0xFFFF;
            if (newDpi > 0) { dpiScale = newDpi / 96f; ApplyLayout(); }
        }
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
    readonly Label head, verRow, what, body;
    readonly BufferedPanel card;
    readonly LinkLabel history;
    readonly RoundedButton yes, later;
    float dpiScale = 1f;

    int S(int px) { return DpiHelper.Scale(px, dpiScale); }

    public UpdateForm(TrayApp app, string version, string news) {
        AutoScaleMode = AutoScaleMode.None;
        DoubleBuffered = true;
        dpiScale = DpiHelper.GetScale(this);
        Text = "Emulated Antigravity";
        BackColor = Theme.Bg; ForeColor = Theme.Text; Font = new Font("Segoe UI", 9f);
        FormBorderStyle = FormBorderStyle.FixedSingle; MaximizeBox = false; MinimizeBox = false;
        StartPosition = FormStartPosition.CenterScreen; TopMost = true; ShowInTaskbar = true;
        try { Icon = new Icon(Path.Combine(app.Dir, @"assets\icon.ico")); } catch { }
        HandleCreated += delegate { DpiHelper.ApplyDarkChrome(Handle); };

        head = new Label {
            Text = "A new version is available", AutoSize = true,
            Font = new Font("Segoe UI Semibold", 11.5f), ForeColor = Theme.Gold, BackColor = Theme.Bg
        };
        card = new BufferedPanel { FillColor = Theme.Panel, BorderColor = Theme.Line };
        string incoming = !string.IsNullOrEmpty(version) ? version.Substring(0, Math.Min(7, version.Length)) : "latest";
        verRow = new Label {
            Text = "Installed: " + app.InstalledVersion + "  \u2192  Available: " + incoming,
            AutoEllipsis = true, Font = new Font("Segoe UI Semibold", 8.25f), ForeColor = Theme.Gold, BackColor = Theme.Panel
        };
        what = new Label {
            ForeColor = Theme.Text, BackColor = Theme.Panel, AutoEllipsis = true, Font = new Font("Segoe UI", 9f),
            Text = "New: " + (string.IsNullOrEmpty(news) ? "see the GitHub page" : news)
        };
        tips.SetToolTip(what, news ?? "");
        body = new Label {
            ForeColor = Theme.Muted, BackColor = Theme.Panel, Font = new Font("Segoe UI", 8.25f),
            Text = "Updating restarts the connector for about a minute and keeps your sign-in and settings. " +
                   "Finish any agent work first. You can also update later from the tray menu."
        };
        card.Controls.AddRange(new Control[] { verRow, what, body });

        bool chose = false;
        yes = StatusForm.Btn("Update & restart", delegate {
            if (app.RunUpdate()) { chose = true; Close(); }
        });
        yes.Font = new Font("Segoe UI Semibold", 8.75f);
        yes.NormalFill = Theme.Gold; yes.HoverFill = Color.FromArgb(222, 203, 168); yes.PressedFill = Color.FromArgb(184, 162, 122);
        yes.NormalBorder = Theme.Gold; yes.HoverBorder = Theme.Gold;
        yes.NormalText = Theme.GoldText; yes.HoverText = Theme.GoldText;

        later = StatusForm.Btn("Not now", delegate { Close(); });
        history = new LinkLabel {
            Text = "See update details", AutoSize = true, BackColor = Theme.Bg,
            LinkColor = Theme.Gold, ActiveLinkColor = Theme.Text, VisitedLinkColor = Theme.Gold, LinkBehavior = LinkBehavior.HoverUnderline
        };
        history.LinkClicked += delegate {
            string url = !string.IsNullOrEmpty(version) && Regex.IsMatch(version, "^[0-9a-fA-F]{7,40}$")
                ? "https://github.com/" + Repo + "/commit/" + version
                : "https://github.com/" + Repo + "/commits/main";
            try { Process.Start(url); } catch { }
        };
        FormClosed += delegate { tips.Dispose(); if (!chose) app.Snooze(version); };
        Controls.AddRange(new Control[] { head, card, history, later, yes });
        AcceptButton = yes; CancelButton = later;
        ApplyLayout();
    }

    void ApplyLayout() {
        SuspendLayout();
        int pad = S(16), w = S(400);
        head.Location = new Point(pad, S(14));
        card.CornerRadius = S(10);
        card.Bounds = new Rectangle(pad, S(46), w, S(130));
        verRow.Bounds = new Rectangle(S(14), S(10), w - S(28), S(18));
        what.Bounds = new Rectangle(S(14), S(32), w - S(28), S(36));
        body.Bounds = new Rectangle(S(14), S(74), w - S(28), S(46));
        int footY = S(190);
        history.Location = new Point(pad, footY + S(8));
        yes.CornerRadius = S(6); yes.Bounds = new Rectangle(pad + w - S(136), footY, S(136), S(32));
        later.CornerRadius = S(6); later.Bounds = new Rectangle(yes.Left - S(94), footY, S(86), S(32));
        ClientSize = new Size(S(432), S(238));
        ResumeLayout(true);
    }

    protected override void WndProc(ref Message m) {
        base.WndProc(ref m);
        if (m.Msg == DpiHelper.WM_DPICHANGED) {
            int newDpi = (int)m.WParam & 0xFFFF;
            if (newDpi > 0) { dpiScale = newDpi / 96f; ApplyLayout(); }
        }
    }

    protected override void Dispose(bool disposing) {
        if (disposing) tips.Dispose();
        base.Dispose(disposing);
    }
}
