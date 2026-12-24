# NEXUS on a real Windows: installed as a user does it, started, left alone, opened, started with Windows, removed.
# Only for machines that are thrown away, such as those of CI: it shuts WSL down again and again.
# It needs the distribution Ubuntu-24.04 and the files of a release in dist.
$ErrorActionPreference = 'Stop'
$PSNativeCommandUseErrorActionPreference = $true
[Console]::OutputEncoding = [Text.Encoding]::UTF8
$env:WSL_UTF8 = 1
$link = Join-Path ([Environment]::GetFolderPath('Startup')) 'NEXUS.lnk'

# Every call is a window of Ubuntu that is closed again.
function Ubuntu($command) { wsl.exe -d Ubuntu-24.04 --exec bash -lc $command }

function Page {
    try { (Invoke-WebRequest http://localhost:8787/ -TimeoutSec 5).Content -match '<title>NEXUS' } catch { $false }
}

function Running {
    $PSNativeCommandUseErrorActionPreference = $false # it calls "none" an error
    [bool]((wsl.exe --list --running --quiet) -match 'Ubuntu-24.04')
}

function Check($what, [scriptblock]$condition) {
    foreach ($second in 1..90) {
        if (& $condition) { return "✓ $what" }
        Start-Sleep 1
    }
    throw "✗ $what"
}

Ubuntu 'NEXUS_RELEASE_FILES=$PWD/dist bash -s -- --yes < dist/setup.sh'
$state = Ubuntu 'nexus doctor'
$state
Check 'agents are isolated' { $state -match '✓ Изоляция агентов' }
Ubuntu 'nexus demo'

Ubuntu 'setsid sleep 600 > /dev/null 2>&1 &'
Check 'without NEXUS, Windows ends WSL although something still runs in it' { -not (Running) }

Ubuntu 'nexus start'
Start-Sleep 90 # Windows waits 15 seconds before it ends a distribution, and a minute before it ends all of WSL
Check 'with NEXUS, it stays, and a browser of Windows reaches the dashboard' { Page }
Ubuntu 'nexus restart; nexus open'
Check 'the browser of Windows has opened it' {
    Get-CimInstance Win32_Process | Where-Object CommandLine -Like '*http://localhost:8787/*'
}
Ubuntu 'nexus stop'
Check 'nothing is left behind' { -not (Running) -and -not (Get-Process wsl -ErrorAction Ignore) }

Ubuntu 'nexus autostart on'
wsl.exe --shutdown
Check 'it is off' { -not (Page) }
Invoke-Item $link # what Windows does when somebody signs in
Check 'NEXUS starts together with Windows' { Page }
Ubuntu 'nexus autostart off; nexus stop; uv tool uninstall nexus-orchestrator'
Check 'it can be removed' { -not (Test-Path $link) -and -not (Page) }
