# NEXUS Desktop for Windows x64

The Windows host uses the WebView2 Evergreen runtime, .NET Framework 4.8 and
the local NEXUS command in the Ubuntu distribution of WSL2. The supported
listener is http://localhost:8787. The application does not install a second
daemon. It runs the fixed command `nexus start` through a login shell, keeps
the access key in memory and adds it only to local NEXUS API requests.
The web profile and saved drafts are private to this Windows profile and are
independent from the default browser. ORBIT pairing opens in that browser.

Build in Windows PowerShell with the .NET Framework 64-bit compiler and the
Microsoft.Web.WebView2 1.0.4402.50 NuGet package extracted under ../sdk.
SHA-256 of the nupkg: ce932a5fc2e49a050839434eec3d31f8ff0b7cb8e2ffcc79cb541b256f4b1f2b.
Run Build.ps1 with optional -Sdk and -Output directories. Keep the three
signed DLLs and their license beside the executable. No elevation required.

Everything else comes from .NET Framework itself, no further package is needed.
The compiler of the framework stops at C# 5, so newer syntax does not build.

## In the tray

Closing the window hides it in the tray, and the first time a balloon says so.
The icon tells the state: works, paused, N decisions wait, or no connection.
A double click opens the window, and so does starting NEXUS.exe again. Menu:

| Item | What it does |
|---|---|
| Открыть | Shows the window and brings it to the front |
| Пауза, Продолжить | `POST /api/system/pause` and `/api/system/resume` for all of NEXUS |
| Автозапуск при входе | Starts NEXUS in the tray at sign-in |
| Выход | Closes this program. NEXUS and its agents in WSL go on |

`NEXUS.exe --minimized` (or `--tray`) starts in the tray without taking the focus.
It connects to NEXUS, and loads the page only when the window is first opened.
If WSL is not ready, it tries three times, then waits until you open the window.
With an instance already running, this start does nothing.

Autostart is the value `NEXUS` under
`HKCU\Software\Microsoft\Windows\CurrentVersion\Run`. In Ubuntu,
`nexus autostart on` makes a shortcut in the Startup folder instead. It starts
`%LOCALAPPDATA%\NEXUS\Desktop\NEXUS.exe --minimized` if that file exists, the
distribution is `Ubuntu`, the port is 8787, the home is the default `~/.nexus`
and the WSL default user matches the current user. Otherwise it starts `wsl.exe` hidden.
Switching autostart off in either place removes both entries.

## Notifications

Every 10 seconds the program reads `GET /api/state`, also while the window is
hidden, and shows a Windows notification for new requests for a decision. A
click on it opens the page of requests. The page can show one as well:

    chrome.webview.postMessage({type: "notify", title: "…", body: "…", url: "/approvals/"})

Only paths of NEXUS itself are accepted as `url`. Repeated page messages with the same
text are suppressed for one minute. Polling compares request IDs, including
`extra_approvals` beyond the first 100 on updated servers. Older servers
expose only the first 100. The messages `"orbit"` and `"orbit-integrations"` and Ctrl+O
open ORBIT in the default browser as before.

## Smoke test

Never submit a live goal for it. Pausing holds back all new work: resume after.

1. Start the app twice and verify a single window. Open New goal, load the
   two-task example and leave it unsubmitted.
2. Close the window: it goes to the tray with a balloon, and the server still
   responds. Start the app again: the same window comes back, with the draft.
3. Choose Пауза: the icon says so and only Продолжить is available. Choose it.
4. Switch on Автозапуск, sign out and in: the icon appears without a window.
   Switch it off again.
5. While a request waits for a decision, start with `--minimized`: a
   notification appears, and a click on it opens the requests.
6. Press Ctrl+O, and use the ORBIT links of the dashboard: they open in the browser.
7. Choose Выход: the icon disappears, http://localhost:8787 still responds in a browser.

## Update and rollback

Build into a new directory. Choose Выход, keep a copy of the installed directory
without its `WebView2` folder, then copy the new files over it. To go back, choose
Выход and copy the old files back. `WebView2` holds the drafts: leave it in place.
