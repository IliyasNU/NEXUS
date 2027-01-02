// Installs what is missing (W5). The page names a code from this list and nothing else. Everything comes from the catalogue of
// winget, which is part of Windows 11 and checks the sum of every file. Signing in happens in the official program.
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Linq;
using System.Text;
using System.Threading.Tasks;

static class Repairs {
    public static string Winget = "winget.exe";

    static readonly Dictionary<string, string> Packages = new Dictionary<string, string> {
        { "git", "Git.Git" }, { "claude", "Anthropic.ClaudeCode" }, { "codex", "OpenAI.Codex" },
        { "webview2", "Microsoft.EdgeWebView2Runtime" }
    };
    static readonly Dictionary<string, string[]> SignIns = new Dictionary<string, string[]> {
        { "claude_login", new[] { "claude", "auth login" } }, { "codex_login", new[] { "codex", "login" } }
    };

    /// Null if it went well, otherwise what to tell the user.
    public static async Task<string> Run(string code) {
        string package;
        string[] signIn;
        if (Packages.TryGetValue(code, out package)) return await Install(package);
        if (SignIns.TryGetValue(code, out signIn)) return await SignIn(signIn[0], signIn[1]);
        return "NEXUS не знает, как это исправить.";
    }

    static async Task<string> Install(string package) {
        var start = new ProcessStartInfo(Winget, "install --id " + package + " -e --source winget --accept-package-agreements " +
            "--accept-source-agreements --disable-interactivity --silent") {
            UseShellExecute = false, CreateNoWindow = true, RedirectStandardOutput = true, StandardOutputEncoding = Encoding.UTF8
        };
        try {
            using (var process = Process.Start(start)) {
                var output = await process.StandardOutput.ReadToEndAsync();
                await Task.Run(() => process.WaitForExit());
                if (process.ExitCode == 0 || process.ExitCode == unchecked((int)0x8A15002B)) return null;  // already there
                var last = output.Split('\n').Select(x => x.Trim()).LastOrDefault(x => x.Length > 3) ?? "";
                return "Установка не удалась (код 0x" + process.ExitCode.ToString("X8") + "). " + last;
            }
        } catch (System.ComponentModel.Win32Exception) {
            return "В этой Windows нет установщика winget. Обновите «Установщик приложений» в Microsoft Store.";
        }
    }

    /// In a window of its own, because the program asks questions. NEXUS sees neither the answers nor the key.
    static async Task<string> SignIn(string name, string arguments) {
        var program = Find(name);
        if (program == null) return "Программа ещё не установлена.";
        using (var process = Process.Start(new ProcessStartInfo(program, arguments) { UseShellExecute = true })) {
            if (process == null) return "Окно входа не открылось.";
            await Task.Run(() => process.WaitForExit());
            return process.ExitCode == 0 ? null : "Вход не завершён.";
        }
    }

    /// The program itself, never a `.cmd`: the same places as in nexus2/adapters/programs.py.
    static string Find(string name) {
        var file = name + ".exe";
        var home = Environment.GetFolderPath(Environment.SpecialFolder.UserProfile);
        var local = Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
        var modules = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.ApplicationData), "npm", "node_modules");
        var usual = new List<string> { Path.Combine(home, ".local", "bin", file) };
        foreach (var package in new[] { @"@openai\codex", @"@anthropic-ai\claude-code" }) {
            var folder = Path.Combine(modules, package);
            if (name == (package.Contains("codex") ? "codex" : "claude") && Directory.Exists(folder))
                usual.AddRange(Directory.GetFiles(folder, file, SearchOption.AllDirectories));
        }
        usual.Add(Path.Combine(local, "Microsoft", "WinGet", "Links", file));
        var path = (Environment.GetEnvironmentVariable("PATH", EnvironmentVariableTarget.User) ?? "") + ";" +
            (Environment.GetEnvironmentVariable("PATH", EnvironmentVariableTarget.Machine) ?? "");
        usual.AddRange(path.Split(';').Where(x => x.Trim().Length > 3).Select(x => x.Trim().Trim('"').TrimEnd('\\') + "\\" + file));
        return usual.FirstOrDefault(File.Exists);
    }
}
