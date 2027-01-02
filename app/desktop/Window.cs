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

    [STAThread]
    static void Main(string[] arguments) {
        SetCurrentProcessExplicitAppUserModelID("IliyasNU.NEXUS2");
        Application.EnableVisualStyles();
        Application.SetCompatibleTextRenderingDefault(false);
        Application.Run(new Window(arguments));
    }
}

sealed class Window : Form {
    const string OwnPage = "about:blank";
    readonly WebView2 web = new WebView2();
    readonly Timer watch = new Timer { Interval = 5000 };
    readonly string serviceOptions;
    readonly string data;
    readonly int debugPort;
    Service service;
    int silent;
    bool connecting;

    [DllImport("dwmapi.dll")] static extern int DwmSetWindowAttribute(IntPtr window, int attribute, ref int value, int size);

    public Window(string[] arguments) {
        data = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "NEXUS2");
        var options = new List<string>();
        for (var i = 0; i + 1 < arguments.Length; i += 2) {  // for tests: --data, --programs, --debug-port
            if (arguments[i] == "--debug-port") { debugPort = int.Parse(arguments[i + 1]); continue; }
            if (arguments[i] == "--data") data = arguments[i + 1];
            options.Add(arguments[i] + " \"" + arguments[i + 1] + "\"");
        }
        serviceOptions = string.Join(" ", options);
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
        watch.Tick += async delegate { await LookAfterService(); };
        Shown += async delegate { await Open(); };
    }

    protected override void OnHandleCreated(EventArgs e) {
        base.OnHandleCreated(e);
        var dark = 1;
        DwmSetWindowAttribute(Handle, 20, ref dark, sizeof(int));
    }

    async Task Open() {
        try {
            var options = new CoreWebView2EnvironmentOptions();
            if (debugPort != 0) options.AdditionalBrowserArguments = "--remote-debugging-port=" + debugPort;
            var environment = await CoreWebView2Environment.CreateAsync(null, Path.Combine(data, "WebView2"), options);
            await web.EnsureCoreWebView2Async(environment);
        } catch (Exception e) {
            MessageBox.Show(this, "Не удалось открыть окно NEXUS. Нужен компонент Microsoft Edge WebView2.\n\n" + e.Message,
                "NEXUS", MessageBoxButtons.OK, MessageBoxIcon.Error);
            Close();
            return;
        }
        var core = web.CoreWebView2;
        core.Settings.AreDevToolsEnabled = debugPort != 0;
        core.Settings.AreHostObjectsAllowed = false;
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

    async Task Connect() {
        if (connecting) return;
        connecting = true;
        try {
            service = await Service.Connect(serviceOptions);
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
            case "pick_folder":  // not inside of this event: the dialog would hold up the page
                BeginInvoke((Action)(() => Send(new {
                    type = "folder_picked", path = FolderDialog.Ask(Handle, "Папка проекта") ?? ""
                })));
                break;
        }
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
