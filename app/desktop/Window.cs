// The window: shows what the service serves and hands it the keys. Closing it stops no work.
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Net;
using System.Runtime.InteropServices;
using System.Threading.Tasks;
using System.Web.Script.Serialization;
using System.Windows.Forms;
using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.WinForms;

static class Program {
    [DllImport("shell32.dll")] static extern int SetCurrentProcessExplicitAppUserModelID([MarshalAs(UnmanagedType.LPWStr)] string id);

    [DllImport("user32.dll")] static extern bool AllowSetForegroundWindow(int process);

    [STAThread]
    static void Main(string[] arguments) {
        SetCurrentProcessExplicitAppUserModelID("IliyasNU.NEXUS2");
        Application.EnableVisualStyles();
        Application.SetCompatibleTextRenderingDefault(false);
        var options = new Options(arguments);
        using (var one = new OneWindow(options.Data)) {
            if (!one.First) {
                AllowSetForegroundWindow(-1);  // this process was started by the user, the first one may come to the front
                one.CallFirst();
                return;
            }
            using (var window = new Window(options, one)) Application.Run(window);
        }
    }
}

sealed class Options {
    public readonly string Data = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "NEXUS2");
    public readonly string Service = "";
    public readonly int DebugPort;
    public readonly bool Quiet;
    /// Off the screen and without notifications, for tests on a computer somebody works at.

    public Options(string[] arguments) {  // only tests use them
        for (var i = 0; i + 1 < arguments.Length; i += 2) {
            var value = arguments[i + 1];
            if (arguments[i] == "--debug-port") DebugPort = int.Parse(value);
            else if (arguments[i] == "--quiet") Quiet = true;
            else if (arguments[i] == "--winget") Repairs.Winget = value;
            else {
                if (arguments[i] == "--data") Data = value;
                Service += arguments[i] + " \"" + value + "\" ";
            }
        }
    }
}

sealed class Window : Form {
    const string OwnPage = "about:blank";
    readonly WebView2 web = new WebView2();
    readonly Timer watch = new Timer { Interval = 5000 };
    readonly Options options;
    readonly Tray tray;
    readonly string placeFile;
    Service service;
    int silent;
    bool connecting;
    bool quitting;
    bool toldAboutTray;

    [DllImport("dwmapi.dll")] static extern int DwmSetWindowAttribute(IntPtr window, int attribute, ref int value, int size);
    [DllImport("user32.dll")] static extern bool SetForegroundWindow(IntPtr window);

    public Window(Options options, OneWindow one) {
        this.options = options;
        placeFile = Path.Combine(options.Data, "window.json");
        Text = "NEXUS";
        Icon = Icon.ExtractAssociatedIcon(Application.ExecutablePath);
        BackColor = Color.FromArgb(20, 24, 27);
        AutoScaleMode = AutoScaleMode.Dpi;
        ClientSize = new Size(1180, 760);
        MinimumSize = new Size(480, 480);
        StartPosition = FormStartPosition.CenterScreen;
        web.Dock = DockStyle.Fill;
        web.DefaultBackgroundColor = BackColor;
        Controls.Add(web);
        tray = new Tray(Icon, ShowAgain, Quit, chat => Send(new { type = "open_chat", chat_id = chat }));
        one.WhenCalled(() => BeginInvoke((Action)ShowAgain));
        if (options.Quiet) {
            StartPosition = FormStartPosition.Manual;
            Location = new Point(-20000, -20000);
            ShowInTaskbar = false;
        } else {
            RestorePlace();
        }
        watch.Tick += async delegate { await LookAfterService(); };
        Shown += async delegate { await Open(); };
    }

    protected override void OnHandleCreated(EventArgs e) {
        base.OnHandleCreated(e);
        var dark = 1;
        DwmSetWindowAttribute(Handle, 20, ref dark, sizeof(int));
    }

    /// Closing hides the window. The agents do not notice either, but this way NEXUS can still call the user.
    protected override void OnFormClosing(FormClosingEventArgs e) {
        KeepPlace();
        if (!quitting && e.CloseReason == CloseReason.UserClosing && web.CoreWebView2 != null) {
            e.Cancel = true;
            Hide();
            web.CoreWebView2.MemoryUsageTargetLevel = CoreWebView2MemoryUsageTargetLevel.Low;
            if (!toldAboutTray) tray.Say("NEXUS работает дальше", "Значок у часов: открыть окно или выйти.", null);
            toldAboutTray = true;
        }
        base.OnFormClosing(e);
    }

    void ShowAgain() {
        if (web.CoreWebView2 != null) web.CoreWebView2.MemoryUsageTargetLevel = CoreWebView2MemoryUsageTargetLevel.Normal;
        Show();
        if (WindowState == FormWindowState.Minimized) WindowState = FormWindowState.Normal;
        Activate();
        SetForegroundWindow(Handle);
    }

    /// The service stays while agents work and leaves by itself when nothing is left to do.
    void Quit() {
        quitting = true;
        Close();
    }

    protected override void Dispose(bool disposing) {
        if (disposing) {
            tray.Dispose();
            watch.Dispose();
        }
        base.Dispose(disposing);
    }

    protected override bool ShowWithoutActivation { get { return options.Quiet; } }

    void KeepPlace() {
        if (options.Quiet) return;
        var place = WindowState == FormWindowState.Normal ? Bounds : RestoreBounds;
        try {
            File.WriteAllText(placeFile, new JavaScriptSerializer().Serialize(new {
                x = place.X, y = place.Y, width = place.Width, height = place.Height, maximized = WindowState == FormWindowState.Maximized
            }));
        } catch (IOException) {
        } catch (UnauthorizedAccessException) { }
    }

    void RestorePlace() {
        try {
            var kept = (Dictionary<string, object>)new JavaScriptSerializer().DeserializeObject(File.ReadAllText(placeFile));
            var place = new Rectangle((int)kept["x"], (int)kept["y"], (int)kept["width"], (int)kept["height"]);
            var visible = false;  // the second screen may be gone
            foreach (var screen in Screen.AllScreens) visible |= screen.WorkingArea.Contains(place.X + place.Width / 2, place.Y + 20);
            if (!visible) return;
            StartPosition = FormStartPosition.Manual;
            Bounds = place;
            if ((bool)kept["maximized"]) WindowState = FormWindowState.Maximized;
        } catch (Exception) { }  // no file yet, or not one of ours: the usual place
    }

    async Task Open() {
        var failure = await Prepare();
        if (failure != null) {
            var wanted = MessageBox.Show(this, "Окну NEXUS нужен компонент Microsoft Edge WebView2.\n\nУстановить его? Компонент от Microsoft, " +
                "из каталога winget.\n\n" + failure, "NEXUS", MessageBoxButtons.YesNo, MessageBoxIcon.Warning);
            var problem = wanted == DialogResult.Yes ? await Repairs.Run("webview2") ?? await Prepare() : failure;
            if (problem != null) {
                if (wanted == DialogResult.Yes) MessageBox.Show(this, problem, "NEXUS", MessageBoxButtons.OK, MessageBoxIcon.Error);
                Quit();
                return;
            }
        }
        var core = web.CoreWebView2;
        core.Settings.AreDevToolsEnabled = options.DebugPort != 0;
        core.Settings.AreHostObjectsAllowed = false;
        core.Settings.IsReputationCheckingRequired = false;  // asks a server of Microsoft about every page
        core.Settings.IsStatusBarEnabled = false;
        core.Settings.IsPasswordAutosaveEnabled = false;
        core.Settings.IsGeneralAutofillEnabled = false;
        core.WebMessageReceived += OnMessage;
        core.NavigationStarting += (s, e) => {
            if (Ours(e.Uri) || e.Uri == OwnPage || e.Uri.StartsWith("data:text/html")) return;
            e.Cancel = true;
            if (e.IsUserInitiated) OpenInBrowser(e.Uri);
        };
        core.NewWindowRequested += (s, e) => {
            e.Handled = true;
            if (e.IsUserInitiated) OpenInBrowser(e.Uri);
        };
        core.PermissionRequested += (s, e) => e.State = CoreWebView2PermissionState.Deny;
        core.DownloadStarting += (s, e) => e.Cancel = true;
        core.ProcessFailed += (s, e) => {
            if (e.ProcessFailedKind == CoreWebView2ProcessFailedKind.RenderProcessExited) BeginInvoke((Action)core.Reload);
        };
        await Connect();
        watch.Start();
    }

    async Task<string> Prepare() {
        try {
            var settings = new CoreWebView2EnvironmentOptions();
            // The page needs nothing but our service. So WebView2 finds no other address, whatever it would like to report (Б7).
            settings.AdditionalBrowserArguments = "--host-resolver-rules=\"MAP * ~NOTFOUND, EXCLUDE 127.0.0.1\" " +
                "--disable-background-networking --disable-component-update --no-proxy-server";
            if (options.DebugPort != 0) settings.AdditionalBrowserArguments += " --remote-debugging-port=" + options.DebugPort;
            settings.IsCustomCrashReportingEnabled = true;  // crash reports stay on this computer
            await web.EnsureCoreWebView2Async(
                await CoreWebView2Environment.CreateAsync(null, Path.Combine(options.Data, "WebView2"), settings));
            return null;
        } catch (Exception e) {
            return e.Message;
        }
    }

    async Task Connect() {
        if (connecting) return;
        connecting = true;
        try {
            service = await Service.Connect(options.Service);
            silent = 0;
            web.CoreWebView2.Navigate(service.Home);
        } catch (ServiceError e) {
            service = null;
            ShowProblem(e.Message);
        } finally {
            connecting = false;
        }
    }

    /// The service has crashed or was ended: start it again. It finds its agents by itself.
    async Task LookAfterService() {
        if (service == null || connecting) return;
        var current = service;
        silent = await Task.Run(() => current.Answers()) ? 0 : silent + 1;
        if (silent >= 2) await Connect();
    }

    bool Ours(string address) {
        return service != null && (address + "/").StartsWith(service.Home, StringComparison.Ordinal);
    }

    void OnMessage(object sender, CoreWebView2WebMessageReceivedEventArgs e) {
        var own = e.Source == OwnPage || e.Source.StartsWith("data:text/html");
        if (!own && !Ours(e.Source)) return;
        Dictionary<string, object> message;
        try {
            message = new JavaScriptSerializer().DeserializeObject(e.WebMessageAsJson) as Dictionary<string, object>;
        } catch (ArgumentException) {
            return;
        }
        object type;
        if (message == null || !message.TryGetValue("type", out type)) return;
        if (own) {
            if ((type as string) == "retry") BeginInvoke((Action)(async () => await Connect()));
            return;
        }
        switch (type as string) {
            case "ready":
                Send(new { type = "keys", key = service.Key, user_key = service.UserKey, version = service.Version });
                break;
            case "notify":  // only if the user does not look at NEXUS anyway
                if (!options.Quiet && (ActiveForm == null || !Visible))
                    tray.Say(Word(message, "title"), Word(message, "body"), Word(message, "chat_id"));
                break;
            case "repair":
                BeginInvoke((Action)(async () => await Repair(Word(message, "code"))));
                break;
            case "pick_folder":  // not inside of this event: the dialog would hold up the page
                BeginInvoke((Action)(() => Send(new {
                    type = "folder_picked", path = FolderDialog.Ask(Handle, "Папка проекта") ?? ""
                })));
                break;
        }
    }

    async Task Repair(string code) {
        string problem;
        try {
            problem = await Repairs.Run(code);
        } catch (Exception e) {
            problem = e.Message;
        }
        Send(new { type = "repair_done", code = code, problem = problem });
    }

    static string Word(Dictionary<string, object> message, string name) {
        object value;
        return message.TryGetValue(name, out value) ? value as string ?? "" : "";
    }

    void Send(object message) {
        web.CoreWebView2.PostWebMessageAsJson(new JavaScriptSerializer().Serialize(message));
    }

    void ShowProblem(string text) {
        web.CoreWebView2.NavigateToString(
            "<!doctype html><meta charset=utf-8><title>NEXUS</title><style>body{background:#14181b;color:#e6eaed;" +
            "font:16px 'Segoe UI Variable','Segoe UI';display:grid;place-content:center;height:90vh;text-align:center;gap:16px}" +
            "button{font:inherit;padding:8px 20px;border:0;border-radius:8px;background:#338ced;color:#fff;justify-self:center}" +
            "</style><h1>NEXUS не запустился</h1><div>" + WebUtility.HtmlEncode(text) +
            "</div><div>Ваши чаты на месте.</div><button onclick=\"chrome.webview.postMessage({type:'retry'})\">Повторить</button>");
    }

    static void OpenInBrowser(string address) {
        Uri uri;
        if (Uri.TryCreate(address, UriKind.Absolute, out uri) && (uri.Scheme == "https" || uri.Scheme == "http"))
            Process.Start(new ProcessStartInfo(uri.AbsoluteUri) { UseShellExecute = true });
    }
}
