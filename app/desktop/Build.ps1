# Builds NEXUS2.exe with the compiler that is part of Windows. Needs the WebView2 SDK in `sdk` (see README.md).
param([string]$Sdk = "$PSScriptRoot\sdk", [string]$Output = "$PSScriptRoot\bin", [switch]$Development)
$ErrorActionPreference = 'Stop'
New-Item -ItemType Directory -Force -Path $Output | Out-Null
foreach ($name in 'Microsoft.Web.WebView2.Core.dll', 'Microsoft.Web.WebView2.WinForms.dll', 'WebView2Loader.dll') {
    $signature = Get-AuthenticodeSignature -LiteralPath "$Sdk\$name"
    if ($signature.Status -ne 'Valid' -or $signature.SignerCertificate.Subject -notmatch 'CN=Microsoft Corporation,') {
        throw "Invalid signature: $name"
    }
    Copy-Item -LiteralPath "$Sdk\$name" -Destination $Output
}
Copy-Item -LiteralPath "$Sdk\LICENSE.txt" -Destination "$Output\WebView2-LICENSE.txt"
& "$PSScriptRoot\Icon.ps1" -Target "$Output\NEXUS2.ico"
$references = 'System.dll', 'System.Core.dll', 'System.Drawing.dll', 'System.Web.Extensions.dll', 'System.Windows.Forms.dll',
    "$Output\Microsoft.Web.WebView2.Core.dll", "$Output\Microsoft.Web.WebView2.WinForms.dll" | ForEach-Object { "/reference:$_" }
& "$env:WINDIR\Microsoft.NET\Framework64\v4.0.30319\csc.exe" /nologo /platform:x64 /target:winexe /codepage:65001 /optimize+ `
    /warnaserror "/win32manifest:$PSScriptRoot\Nexus2.manifest" "/win32icon:$Output\NEXUS2.ico" "/out:$Output\NEXUS2.exe" `
    $references "$PSScriptRoot\Window.cs" "$PSScriptRoot\Service.cs" "$PSScriptRoot\FolderDialog.cs"
if ($LASTEXITCODE -ne 0) { throw 'Compilation failed' }
if ($Development) {
    $app = Split-Path $PSScriptRoot
    $lines = "$app\service\.venv\Scripts\python.exe", "-I -m nexus2.core --web `"$app\web\dist`""
    [IO.File]::WriteAllLines("$Output\service.dev", $lines)
}
