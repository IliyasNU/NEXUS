// One window per user and data folder. A second start only brings the first one to the front.
using System;
using System.Security.Cryptography;
using System.Text;
using System.Threading;

sealed class OneWindow : IDisposable {
    readonly Mutex mutex;
    readonly EventWaitHandle show;
    public readonly bool First;

    public OneWindow(string data) {
        string name;
        using (var sha = SHA256.Create())
            name = BitConverter.ToString(sha.ComputeHash(Encoding.UTF8.GetBytes(data.ToLowerInvariant()))).Replace("-", "").Substring(0, 24);
        mutex = new Mutex(true, @"Local\NEXUS2-window-" + name, out First);
        show = new EventWaitHandle(false, EventResetMode.AutoReset, @"Local\NEXUS2-show-" + name);
    }

    public void CallFirst() {
        show.Set();
    }

    public void WhenCalled(Action action) {
        ThreadPool.RegisterWaitForSingleObject(show, delegate { action(); }, null, Timeout.Infinite, false);
    }

    public void Dispose() {
        show.Dispose();
        mutex.Dispose();
    }
}
