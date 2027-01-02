// Starts the service or finds the one that runs, and keeps both keys in memory. They are never written anywhere.
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Net;
using System.Text;
using System.Threading.Tasks;
using System.Web.Script.Serialization;

class ServiceError : Exception {
    public ServiceError(string text) : base(text) { }
}

sealed class Service {
    public int Port { get; private set; }
    public string Key { get; private set; }
    public string UserKey { get; private set; }
    public string Version { get; private set; }

    public string Home { get { return "http://127.0.0.1:" + Port + "/"; } }

    /// The service prints one line. If another one runs already, the line comes from that one.
    public static async Task<Service> Connect(string extra) {
        var start = Command(extra);
        start.UseShellExecute = false;
        start.CreateNoWindow = true;
        start.RedirectStandardOutput = true;
        start.StandardOutputEncoding = Encoding.UTF8;
        start.WorkingDirectory = AppDomain.CurrentDomain.BaseDirectory;
        Process process;
        try {
            process = Process.Start(start);
        } catch (Exception e) {
            throw new ServiceError("Служба NEXUS не запустилась: " + e.Message);
        }
        var read = process.StandardOutput.ReadLineAsync();
        if (await Task.WhenAny(read, Task.Delay(45000)) != read)
            throw new ServiceError("Служба NEXUS не ответила за 45 секунд.");
        var line = await read;
        if (string.IsNullOrEmpty(line))
            throw new ServiceError("Служба NEXUS закрылась сразу после запуска.");
        var answer = (Dictionary<string, object>)new JavaScriptSerializer().DeserializeObject(line);
        if (answer.ContainsKey("error"))
            throw new ServiceError((string)((Dictionary<string, object>)answer["error"])["message"]);
        return new Service {
            Port = Convert.ToInt32(answer["port"]), Key = (string)answer["key"],
            UserKey = (string)answer["user_key"], Version = (string)answer["version"]
        };
    }

    static ProcessStartInfo Command(string extra) {
        var here = AppDomain.CurrentDomain.BaseDirectory;
        var program = Path.Combine(here, "nexus2-service.exe");
        var arguments = "--parent-window";
        var development = Path.Combine(here, "service.dev");  // written by Build.ps1, not part of an installation
        if (!File.Exists(program) && File.Exists(development)) {
            var lines = File.ReadAllLines(development, Encoding.UTF8);
            program = lines[0];
            arguments = lines[1] + " " + arguments;
        }
        return new ProcessStartInfo(program, arguments + " " + extra);
    }

    public bool Answers() {
        try {
            var request = (HttpWebRequest)WebRequest.Create(Home);
            request.Proxy = null;
            request.Timeout = 4000;
            using (request.GetResponse()) return true;
        } catch (WebException e) {
            return e.Response != null;
        }
    }
}
