// The icon near the clock. With it, closing the window only hides it, and NEXUS can say that an agent waits.
using System;
using System.Drawing;
using System.Windows.Forms;

sealed class Tray : IDisposable {
    readonly NotifyIcon icon;
    string chat;

    public Tray(Icon picture, Action open, Action quit, Action<string> openChat) {
        var menu = new ContextMenuStrip();
        menu.Items.Add("Открыть NEXUS", null, delegate { open(); }).Font = new Font(menu.Font, FontStyle.Bold);
        menu.Items.Add("Выйти", null, delegate { quit(); });
        icon = new NotifyIcon { Icon = picture, Text = "NEXUS", ContextMenuStrip = menu, Visible = true };
        icon.MouseClick += (s, e) => { if (e.Button == MouseButtons.Left) open(); };
        icon.BalloonTipClicked += delegate {
            open();
            if (!string.IsNullOrEmpty(chat)) openChat(chat);
        };
    }

    public void Say(string title, string text, string about) {
        chat = about;
        icon.ShowBalloonTip(8000, Cut(title, 60), string.IsNullOrEmpty(text) ? " " : Cut(text, 240), ToolTipIcon.None);
    }

    static string Cut(string text, int length) {
        return text.Length <= length ? text : text.Substring(0, length - 1) + "…";
    }

    public void Dispose() {
        icon.Visible = false;
        icon.Dispose();
    }
}
