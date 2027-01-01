using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Net;
using System.Runtime.InteropServices;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading;
using System.Threading.Tasks;
using System.Web.Script.Serialization;
using System.Windows.Forms;
using Microsoft.Win32;
using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.WinForms;

[assembly: System.Reflection.AssemblyTitle("NEXUS")]
[assembly: System.Reflection.AssemblyProduct("NEXUS Desktop")]
[assembly: System.Reflection.AssemblyVersion("1.1.0.0")]
[assembly: System.Reflection.AssemblyFileVersion("1.1.0.0")]

static class Program {
    const int AnyProcess = -1;
    [DllImport("user32.dll")] static extern bool AllowSetForegroundWindow(int process);
    [DllImport("shell32.dll")] static extern int SetCurrentProcessExplicitAppUserModelID(string id);

    [STAThread]
    static void Main(string[] args) {
        bool tray = Array.Exists(args, a => a.Equals("--minimized", StringComparison.OrdinalIgnoreCase)
            || a.Equals("--tray", StringComparison.OrdinalIgnoreCase));
        bool owner;
        // The event comes before the mutex: whoever owns the mutex already holds the event, so no signal is lost.
        using (var wake = new EventWaitHandle(false, EventResetMode.AutoReset, @"Local\NexusDesktop.Wake.1"))
        using (var mutex = new Mutex(true, @"Local\NexusDesktop.Orbit.1", out owner)) {
            if (!owner) {
                if (tray) return; // a second autostart entry must not bring up the window
                AllowSetForegroundWindow(AnyProcess); // Windows lets only the program just started pass the focus on
                wake.Set();
                return;
            }
            SetCurrentProcessExplicitAppUserModelID("IliyasNU.Nexus.Desktop");
            Application.EnableVisualStyles();
            Application.SetCompatibleTextRenderingDefault(false);
            Application.Run(new Window(tray, wake));
        }
    }
}

sealed class Window : Form {
    const string Origin = "http://localhost:8787";
    const string Home = Origin + "/";
    const string RunKey = @"Software\Microsoft\Windows\CurrentVersion\Run";
    const int Attempts = 3;
    readonly WebView2 web = new WebView2();
    readonly Label state = new Label();
    readonly Button again = new Button();
    readonly Panel splash = new Panel();
    readonly string local = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "NEXUS", "Desktop");
    readonly NotifyIcon tray = new NotifyIcon();
    readonly ToolStripMenuItem pause = new ToolStripMenuItem("Пауза");
    readonly ToolStripMenuItem resume = new ToolStripMenuItem("Продолжить");
    readonly ToolStripMenuItem autostart = new ToolStripMenuItem("Автозапуск при входе");
    readonly System.Windows.Forms.Timer timer = new System.Windows.Forms.Timer { Interval = 10000 };
    readonly EventWaitHandle wake;
    readonly bool quiet;
    RegisteredWaitHandle waiting;
    CoreWebView2 core;
    string key;
    bool starting;
    bool exiting;
    bool hinted;
    bool polling;
    bool online;
    bool paused;
    int changes;             // counts pauses and resumes, so that an older answer cannot undo them on screen
    int failures;
    DateTime retryAt;
    HashSet<string> pending;    // approvals seen by the last poll, null before the first one
    string landing;          // local path to open once the page exists
    string balloonTarget;
    string balloonText;
    DateTime balloonAt;
    [DllImport("user32.dll")] static extern bool SetForegroundWindow(IntPtr hwnd);
    [DllImport("dwmapi.dll")] static extern int DwmSetWindowAttribute(IntPtr hwnd, int attribute, ref int value, int length);

    public Window(bool quiet, EventWaitHandle wake) {
        this.quiet = quiet;
        this.wake = wake;
        Text = "NEXUS";
        Icon = Icon.ExtractAssociatedIcon(Application.ExecutablePath);
        BackColor = Color.FromArgb(15, 18, 20);
        ForeColor = Color.FromArgb(230, 234, 237);
        Font = new Font("Segoe UI", 10);
        StartPosition = FormStartPosition.CenterScreen;
        MinimumSize = new Size(680, 520);
        var bounds = Screen.PrimaryScreen.WorkingArea;
        Size = new Size(Math.Min(1360, bounds.Width - 72), Math.Min(900, bounds.Height - 66));
        web.Dock = DockStyle.Fill;
        web.DefaultBackgroundColor = BackColor;
        Controls.Add(web);
        splash.Dock = DockStyle.Fill;
        var mark = new PictureBox { Image = Icon.ToBitmap(), Size = new Size(48,48), SizeMode = PictureBoxSizeMode.Zoom };
        state.TextAlign = ContentAlignment.MiddleCenter;
        again.Text = "Повторить";
        again.Size = new Size(142, 38);
        again.BackColor = Color.FromArgb(35,112,205);
        again.FlatStyle = FlatStyle.Flat;
        again.FlatAppearance.BorderSize = 0;
        again.Click += async (s,e) => await Start(true);
        splash.Controls.AddRange(new Control[] {mark, state, again});
        splash.Resize += (s,e) => {
            mark.Location = new Point((splash.Width - mark.Width) / 2, splash.Height / 2 - 94);
            state.SetBounds(30, splash.Height / 2 - 32, splash.Width - 60, 68);
            again.Location = new Point((splash.Width - again.Width) / 2, splash.Height / 2 + 48);
        };
        Controls.Add(splash);
        splash.BringToFront();
        BuildTray();
        Shown += async (s,e) => { if (!quiet) await Start(true); };
        FormClosing += (s,e) => {
            if (e.CloseReason != CloseReason.UserClosing || exiting) return;
            e.Cancel = true;
            Hide();
            if (hinted) return;
            hinted = true;
            Balloon("NEXUS", "NEXUS продолжает работу в трее. Чтобы закрыть приложение, выберите «Выход» в меню значка.", null);
        };
        FormClosed += (s,e) => Release();
    }

    // Started for the tray, the window gets a handle but stays invisible until somebody opens it.
    protected override void SetVisibleCore(bool value) {
        if (quiet && !IsHandleCreated) {
            CreateHandle();
            base.SetVisibleCore(false);
            BeginInvoke(new Action(async () => await Start(true)));
            return;
        }
        base.SetVisibleCore(value);
    }

    protected override void OnHandleCreated(EventArgs e) {
        base.OnHandleCreated(e);
        int enabled = 1;
        DwmSetWindowAttribute(Handle,20,ref enabled,4);
        if (waiting == null)
            waiting = ThreadPool.RegisterWaitForSingleObject(wake, (o,late) => {
                try { BeginInvoke(new Action(() => OpenWindow(null))); }
                catch (InvalidOperationException) { } // the window is gone
            }, null, Timeout.Infinite, false);
    }

    void BuildTray() {
        var open = new ToolStripMenuItem("Открыть");
        open.Font = new Font(open.Font, FontStyle.Bold);
        open.Click += (s,e) => OpenWindow(null);
        pause.Click += async (s,e) => await SetPaused(true);
        resume.Click += async (s,e) => await SetPaused(false);
        autostart.Click += (s,e) => SetAutostart(!autostart.Checked);
        var exit = new ToolStripMenuItem("Выход");
        exit.Click += (s,e) => Exit();
        var menu = new ContextMenuStrip();
        menu.Items.AddRange(new ToolStripItem[] {
            open, pause, resume, new ToolStripSeparator(), autostart, new ToolStripSeparator(), exit });
        menu.Opening += (s,e) => autostart.Checked = HasAutostart();
        tray.Icon = Icon;
        tray.ContextMenuStrip = menu;
        tray.MouseDoubleClick += (s,e) => { if (e.Button == MouseButtons.Left) OpenWindow(null); };
        tray.BalloonTipClicked += (s,e) => OpenWindow(balloonTarget);
        Describe();
        tray.Visible = true;
        timer.Tick += async (s,e) => await Poll();
        timer.Start();
    }

    void OpenWindow(string path) {
        if (exiting || IsDisposed) return;
        Show();
        if (WindowState == FormWindowState.Minimized) WindowState = FormWindowState.Normal;
        Activate();
        SetForegroundWindow(Handle);
        if (path != null) landing = path;
        if (starting) return; // it opens the page when it is done
        if (core == null) { var opening = Start(key == null); }
        else if (path != null) Land();
    }

    void Land() {
        string path = landing;
        landing = null;
        core.Navigate(path == null ? Home : Origin + path);
    }

    // Agents and the server in WSL go on without this window.
    void Exit() {
        exiting = true;
        Release();
        Close();
    }

    void Release() {
        exiting = true;
        timer.Stop();
        timer.Dispose();
        if (waiting != null) waiting.Unregister(null);
        tray.Visible = false;
        tray.Dispose();
    }

    void Describe() {
        string text = starting && !online ? "запускается…" : !online ? "нет связи" : paused ? "на паузе"
            : pending != null && pending.Count > 0 ? "ждут решений: " + pending.Count : "работает";
        tray.Text = Clip("NEXUS — " + text, 63);
        pause.Enabled = online && !paused;
        resume.Enabled = online && paused;
    }

    static string Clip(string text, int length) {
        return text.Length <= length ? text : text.Substring(0, length - 1) + "…";
    }

    void Balloon(string title, string body, string target) {
        if (exiting) return;
        balloonTarget = target;
        tray.ShowBalloonTip(10000, Clip(title, 63), body.Length == 0 ? "Откройте NEXUS" : Clip(body, 255), ToolTipIcon.Info);
    }

    // Only page messages lack IDs. Never suppress distinct polled requests with identical text.
    void Notify(string title, string body, string target, bool fromPage = false) {
        string text = title + "\n" + body;
        if (fromPage && text == balloonText && DateTime.UtcNow - balloonAt < TimeSpan.FromMinutes(1)) return;
        balloonText = text;
        balloonAt = DateTime.UtcNow;
        Balloon(title, body, target);
    }

    static object Parse(string json) {
        return new JavaScriptSerializer { MaxJsonLength = 64 * 1024 * 1024 }.DeserializeObject(json);
    }

    static object Field(object from, string name) {
        var fields = from as Dictionary<string, object>;
        object value;
        return fields != null && fields.TryGetValue(name, out value) ? value : null;
    }

    static string Words(object from, string name) {
        return ((Field(from, name) as string) ?? "").Trim();
    }

    static bool IsLocal(string path) {
        return path.StartsWith("/", StringComparison.Ordinal) && !path.StartsWith("//", StringComparison.Ordinal)
            && path.IndexOf('\\') < 0 && Uri.IsWellFormedUriString(path, UriKind.Relative);
    }

    void FromPage(string json) {
        object message;
        try { message = Parse(json); }
        catch (ArgumentException) { return; }
        catch (InvalidOperationException) { return; }
        if (Words(message, "type") != "notify") return;
        string title = Words(message, "title"), url = Words(message, "url");
        if (!IsLocal(url)) return;
        Notify(title.Length == 0 ? "NEXUS" : title, Words(message, "body"), url, true);
    }

    // The only request of this program itself. The key goes into a header and to this fixed address, past any proxy.
    static string Call(string method, string path, string key) {
        var request = (HttpWebRequest)WebRequest.Create(Home + "api/" + path);
        request.Method = method;
        request.Proxy = null;
        request.AllowAutoRedirect = false;
        request.Timeout = request.ReadWriteTimeout = 8000;
        request.Headers[HttpRequestHeader.Authorization] = "Bearer " + key;
        if (method == "POST") {
            request.ContentType = "application/json";
            request.ContentLength = 0;
        }
        try {
            using (var response = (HttpWebResponse)request.GetResponse())
            using (var reader = new StreamReader(response.GetResponseStream(), Encoding.UTF8)) {
                if (response.StatusCode != HttpStatusCode.OK) throw new WebException("Unexpected answer");
                return reader.ReadToEnd();
            }
        } catch (WebException e) {
            if (e.Response != null) e.Response.Dispose();
            throw;
        }
    }

    async Task Poll() {
        if (polling || starting || exiting) return;
        if (key == null) {
            // WSL can be slow right after signing in. A few attempts, then it is up to the user.
            if (!Visible && failures < Attempts && DateTime.UtcNow >= retryAt) await Start(true);
            return;
        }
        polling = true;
        int before = changes;
        string secret = key;
        try {
            object found = await Task.Run(() => Parse(Call("GET", "state", secret)));
            if (exiting) return;
            object system = Field(found, "system");
            var approvals = Field(found, "approvals") as object[];
            if (system == null || approvals == null) throw new InvalidOperationException("Unexpected answer");
            online = true;
            if (before == changes) paused = true.Equals(Field(system, "paused"));
            var requests = new List<object>(approvals);
            var extra = Field(found, "extra_approvals") as object[];
            if (extra != null) requests.AddRange(extra);
            Announce(requests);
        } catch (Exception) { online = false; }
        finally { polling = false; }
        if (!exiting) Describe();
    }

    void Announce(IEnumerable<object> approvals) {
        var ids = new HashSet<string>();
        var fresh = new List<object>();
        foreach (object approval in approvals) {
            string id = Words(approval, "id");
            ids.Add(id);
            // In a window that has just opened the page shows what waits. In the tray nobody would see it.
            if (pending == null ? !Visible : !pending.Contains(id)) fresh.Add(approval);
        }
        pending = ids;
        if (fresh.Count == 0) return;
        if (fresh.Count > 1) {
            Notify("NEXUS", "Новых запросов на решение: " + fresh.Count, "/approvals/");
            return;
        }
        string goal = Words(fresh[0], "objective_title"), task = Words(fresh[0], "task_key");
        Notify(Kind(Words(fresh[0], "kind")), goal + (goal.Length > 0 && task.Length > 0 ? ", " : "") + task, "/approvals/");
    }

    // The same words as in src/nexus/messages.ru.json.
    static string Kind(string kind) {
        switch (kind) {
            case "plan": return "Согласовать план";
            case "review": return "Проверить задачу";
            case "accept": return "Принять результат";
            case "spend": return "Разрешить платный запуск";
            case "blocked": return "Нужна помощь";
            default: return "Нужно ваше решение";
        }
    }

    async Task SetPaused(bool wanted) {
        if (key == null) return;
        string secret = key;
        pause.Enabled = resume.Enabled = false;
        changes++;
        try {
            await Task.Run(() => Call("POST", wanted ? "system/pause" : "system/resume", secret));
            paused = wanted;
        } catch (Exception) {
            Balloon("NEXUS", wanted ? "Не удалось поставить NEXUS на паузу." : "Не удалось продолжить работу NEXUS.", null);
        }
        changes++;
        if (!exiting) Describe();
    }

    static string Shortcut() { // the one that `nexus autostart on` makes
        return Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.Startup), "NEXUS.lnk");
    }

    static string AutostartCommand() { return "\"" + Application.ExecutablePath + "\" --minimized"; }

    static bool HasAutostart() {
        try {
            using (var run = Registry.CurrentUser.OpenSubKey(RunKey))
                if (run != null && AutostartCommand().Equals(run.GetValue("NEXUS") as string, StringComparison.OrdinalIgnoreCase))
                    return true;
            return File.Exists(Shortcut());
        } catch (Exception) { return false; }
    }

    void SetAutostart(bool on) {
        try {
            using (var run = Registry.CurrentUser.CreateSubKey(RunKey)) {
                if (on) run.SetValue("NEXUS", AutostartCommand(), RegistryValueKind.String);
                else run.DeleteValue("NEXUS", false);
            }
            if (!on) File.Delete(Shortcut());
        } catch (Exception) { Balloon("NEXUS", "Windows не дал изменить автозапуск.", null); }
        autostart.Checked = HasAutostart();
    }

    // The command and server are fixed. Its private output never enters process arguments, URLs or logs.
    static string Bootstrap() {
        var info = new ProcessStartInfo(Path.Combine(Environment.SystemDirectory, "wsl.exe"),
            "-d Ubuntu --cd ~ --exec bash -lc \"nexus start\"") {
            CreateNoWindow = true, UseShellExecute = false, RedirectStandardOutput = true,
            RedirectStandardError = true, StandardOutputEncoding = Encoding.UTF8, StandardErrorEncoding = Encoding.UTF8
        };
        using (var wsl = Process.Start(info)) {
            var output = wsl.StandardOutput.ReadToEndAsync();
            var error = wsl.StandardError.ReadToEndAsync();
            if (!wsl.WaitForExit(75000)) {
                try { wsl.Kill(); } catch (Exception) { }
                throw new TimeoutException("Ubuntu не ответила за 75 секунд. Проверьте WSL и повторите запуск.");
            }
            if (wsl.ExitCode != 0)
                throw new InvalidOperationException("Запуск NEXUS не удался (код " + wsl.ExitCode + "). Выполните nexus doctor в Ubuntu.");
            if (!output.Wait(5000)) throw new TimeoutException("Не дождались ответа NEXUS.");
            var m = Regex.Match(output.Result, @"http://localhost:8787/#token=([a-zA-Z0-9_-]{32,128})(?:\s|$)");
            if (!m.Success) throw new InvalidOperationException("Не удалось подключиться к NEXUS на порту 8787. Проверьте настройки сервера в Ubuntu.");
            return m.Groups[1].Value;
        }
    }

    // Connect to NEXUS and show its page. In the tray the browser part waits until the window is opened.
    async Task Start(bool connect) {
        if (starting || exiting) return;
        starting = true;
        again.Visible = false;
        state.Text = "Запускаю NEXUS в Ubuntu…";
        splash.Show();
        splash.BringToFront();
        Describe();
        try {
            if (connect) {
                key = await Task.Run(() => Bootstrap());
                failures = 0;
            }
            if (exiting || IsDisposed) return;
            if (core == null && Visible) {
                Directory.CreateDirectory(local);
                var env = await CoreWebView2Environment.CreateAsync(null, Path.Combine(local, "WebView2"));
                if (IsDisposed) return;
                await web.EnsureCoreWebView2Async(env);
                if (IsDisposed) return;
                core = web.CoreWebView2;
                Wire();
            }
            if (core != null) Land();
        } catch (Exception e) {
            if (exiting || IsDisposed) return;
            Fail(e is TimeoutException || e is InvalidOperationException ? e.Message :
                "Не удалось открыть NEXUS. Проверьте WSL и Microsoft Edge WebView2. Код 0x" + e.HResult.ToString("X8"));
            retryAt = DateTime.UtcNow.AddMinutes(1);
            if (++failures == Attempts && !Visible) Balloon("NEXUS не запустился", state.Text, null);
        } finally {
            starting = false;
            if (!exiting) Describe();
        }
        await Poll();
    }

    void Fail(string reason) {
        state.Text = reason;
        again.Visible = true;
        splash.Show();
        splash.BringToFront();
    }

    void Wire() {
        core.Settings.AreDevToolsEnabled = false;
        core.Settings.IsStatusBarEnabled = false;
        core.Settings.AreHostObjectsAllowed = false;
        core.Settings.IsGeneralAutofillEnabled = false;
        core.Settings.IsPasswordAutosaveEnabled = false;
        core.Settings.IsBuiltInErrorPageEnabled = false;
        core.NavigationStarting += (s,e) => {
            if (!e.Uri.StartsWith(Home, StringComparison.Ordinal)) e.Cancel = true;
        };
        core.NewWindowRequested += (s,e) => {
            e.Handled = true;
            if (!e.IsUserInitiated) return;
            if (e.Uri.StartsWith(Home, StringComparison.Ordinal)) core.Navigate(e.Uri);
        };
        core.WebMessageReceived += (s,e) => {
            if (!e.Source.StartsWith(Home, StringComparison.Ordinal)) return;
            switch (e.WebMessageAsJson) {
                case "\"orbit-integrations\"": OpenBrowser(Home + "integrations/"); break;
                case "\"orbit\"": OpenBrowser("http://localhost:8000/"); break;
                default: FromPage(e.WebMessageAsJson); break;
            }
        };
        core.AddWebResourceRequestedFilter(Home + "api/*", CoreWebView2WebResourceContext.All);
        core.WebResourceRequested += (s,e) => {
            if (e.Request.Uri.StartsWith(Home + "api/", StringComparison.Ordinal))
                e.Request.Headers.SetHeader("Authorization", "Bearer " + key);
        };
        core.NavigationCompleted += (s,e) => {
            if (!e.IsSuccess) {
                if (e.WebErrorStatus != CoreWebView2WebErrorStatus.OperationCanceled)
                    Fail("Нет связи с NEXUS. Ошибка WebView2: " + e.WebErrorStatus + ".");
                return;
            }
            splash.Hide();
            web.Focus();
        };
        core.ProcessFailed += (s,e) => {
            if (e.ProcessFailedKind == CoreWebView2ProcessFailedKind.RenderProcessExited)
                Fail("Окно перестало отвечать. Повторите подключение.");
        };
        web.KeyDown += (s,e) => {
            if (e.Alt && e.KeyCode == Keys.Left && web.CanGoBack) {
                e.Handled = true; BeginInvoke(new Action(() => web.GoBack()));
            } else if (e.Alt && e.KeyCode == Keys.Right && web.CanGoForward) {
                e.Handled = true; BeginInvoke(new Action(() => web.GoForward()));
            } else if (e.Control && e.KeyCode == Keys.N) {
                e.Handled = true; BeginInvoke(new Action(() => core.Navigate(Home + "new/")));
            } else if (e.Control && e.KeyCode == Keys.O) {
                e.Handled = true; BeginInvoke(new Action(() => OpenBrowser("http://localhost:8000/")));
            }
        };
    }

    void OpenBrowser(string address) {
        try { Process.Start(new ProcessStartInfo(address) { UseShellExecute = true }); }
        catch (Exception) { MessageBox.Show(this, "Не удалось открыть браузер.", "NEXUS"); }
    }
}
