# NEXUS 2 (shown to the user as NEXUS)

One chat with Claude Code and Codex on Windows. What it has to do: [requirements](../docs/nexus-2/requirements.md), how the
parts talk: [contract](../docs/nexus-2/contract.md), where the work stands: [progress](../docs/nexus-2/progress.md).

Build for development, once (Python 3.12 with `uv`, Node 22):

```powershell
cd app/service; uv sync
cd ../web; npm ci; npm run build
powershell -ExecutionPolicy Bypass -File ../desktop/Build.ps1 -Development
```

`app/desktop/sdk` needs four files from the NuGet package `Microsoft.Web.WebView2`: `Microsoft.Web.WebView2.Core.dll` and
`Microsoft.Web.WebView2.WinForms.dll` (`lib/net462`), `WebView2Loader.dll` (`runtimes/win-x64/native`), `LICENSE.txt`. The build
checks the signature of Microsoft.

Then start `app/desktop/bin/NEXUS2.exe`. Chats are in `%LOCALAPPDATA%\NEXUS2`.

The program and its installer: `app/installer/Build.ps1`, with `-Setup` if Inno Setup 6 is there. CI builds both on every
push and keeps the installer as `NEXUS-Setup` with the run.

Tests: `uv run pytest` in `app/service` (6 minutes), `npm run verify` in `app/web`. Nothing in them uses an account. The
installed Claude Code and Codex are tested with a stand-in for the model and a closed network.
