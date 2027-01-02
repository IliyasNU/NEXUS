# Puts the whole program together in `out\app`. With -Setup also `out\NEXUS-Setup-NUMBER.exe`, which needs Inno Setup 6.
# -Again only makes another installer from what is in `out\app`, to test an update.
param([switch]$Setup, [int]$Number = 1, [switch]$Again)
$ErrorActionPreference = 'Stop'
$app = Split-Path $PSScriptRoot
$out = "$PSScriptRoot\out"
function Invoke-Step([scriptblock]$Step) {
    & $Step
    if ($LASTEXITCODE -ne 0) { throw "Failed: $Step" }
}

if (-not $Again) {
    if (Test-Path "$out\app") { Remove-Item -Recurse -Force "$out\app" }
    New-Item -ItemType Directory -Force $out | Out-Null
    Push-Location "$app\web"
    Invoke-Step { npm run build }
    Pop-Location
    if (Select-String -Path "$app\web\dist\assets\*.js" -Pattern '__mock__' -Quiet) { throw 'The mock is part of the build' }
    & "$app\desktop\Build.ps1" -Output "$out\window"
    Copy-Item "$out\window\NEXUS2.ico" $out
    Push-Location $PSScriptRoot
    Invoke-Step { uv run --project "$app\service" --group build pyinstaller nexus2.spec --noconfirm --log-level WARN --distpath $out --workpath "$out\work" }
    Pop-Location
    Copy-Item "$out\window\*" "$out\app" -Exclude 'service.dev'
    Copy-Item -Recurse "$app\web\dist" "$out\app\web"
}
$version = (Select-String -Path "$app\service\nexus2\__init__.py" -Pattern '__version__ = "(.+)"').Matches[0].Groups[1].Value
"NEXUS $version, build ${Number}: $([math]::Round((Get-ChildItem -Recurse "$out\app" | Measure-Object Length -Sum).Sum / 1MB)) MB"
if ($Setup) {
    $compiler = "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe"
    Invoke-Step { & $compiler /Q "/DVersion=$version" "/DNumber=$Number" "$PSScriptRoot\nexus2.iss" }
}
