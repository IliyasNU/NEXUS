param([string]$Sdk = "$PSScriptRoot\..\sdk", [string]$Output = "$PSScriptRoot\..\bin")
$ErrorActionPreference = 'Stop'
New-Item -ItemType Directory -Force -Path $Output | Out-Null
$files = @("$Sdk\lib\net462\Microsoft.Web.WebView2.Core.dll", "$Sdk\lib\net462\Microsoft.Web.WebView2.WinForms.dll", "$Sdk\runtimes\win-x64\native\WebView2Loader.dll")
foreach($file in $files) {
    $sig = Get-AuthenticodeSignature -LiteralPath $file
    if($sig.Status -ne 'Valid' -or $sig.SignerCertificate.Subject -notmatch 'CN=Microsoft Corporation,'){ throw 'Invalid SDK signature' }
    Copy-Item -LiteralPath $file -Destination $Output
}
Copy-Item -LiteralPath "$Sdk\LICENSE.txt" -Destination $Output
Add-Type -AssemblyName System.Drawing
# Rasterize the existing NEXUS mark at Windows shell sizes.
$sizes = @(16,20,24,32,40,48,64,128,256)
$images = foreach($size in $sizes) {
    $bitmap = [Drawing.Bitmap]::new($size,$size)
    $g = [Drawing.Graphics]::FromImage($bitmap)
    $g.SmoothingMode = 'AntiAlias'
    $g.ScaleTransform(($size/32),($size/32))
    $path = [Drawing.Drawing2D.GraphicsPath]::new()
    $path.AddArc(0,0,14,14,180,90)
    $path.AddArc(18,0,14,14,270,90)
    $path.AddArc(18,18,14,14,0,90)
    $path.AddArc(0,18,14,14,90,90)
    $path.CloseFigure()
    $fill = [Drawing.SolidBrush]::new([Drawing.Color]::FromArgb(20,24,27))
    $g.FillPath($fill,$path)
    $pen = [Drawing.Pen]::new([Drawing.Color]::FromArgb(230,234,237),4)
    $pen.StartCap = 'Round'
    $pen.EndCap = 'Round'
    $g.DrawLine($pen,9,25,9,7)
    $g.DrawLine($pen,23,25,23,7)
    $pen.Color = [Drawing.Color]::FromArgb(51,140,237)
    $g.DrawLine($pen,9,7,23,25)
    $mem = [IO.MemoryStream]::new()
    $bitmap.Save($mem,[Drawing.Imaging.ImageFormat]::Png)
    [PSCustomObject]@{Size=$size; Data=$mem.ToArray()}
    $mem.Dispose()
    $pen.Dispose()
    $fill.Dispose()
    $path.Dispose()
    $g.Dispose()
    $bitmap.Dispose()
}
$writer = [IO.BinaryWriter]::new([IO.File]::Create("$Output\NEXUS.ico"))
try {
    $writer.Write([uint16]0)
    $writer.Write([uint16]1)
    $writer.Write([uint16]$sizes.Count)
    $offset = 6 + 16*$sizes.Count
    foreach($item in $images){
        $writer.Write([byte]($item.Size%256))
        $writer.Write([byte]($item.Size%256))
        $writer.Write([uint16]0)
        $writer.Write([uint16]1)
        $writer.Write([uint16]32)
        $writer.Write([uint32]$item.Data.Length)
        $writer.Write([uint32]$offset)
        $offset += $item.Data.Length
    }
    foreach($item in $images){$writer.Write([byte[]]$item.Data)}
} finally { $writer.Dispose() }
& "$env:WINDIR\Microsoft.NET\Framework64\v4.0.30319\csc.exe" /nologo /platform:x64 /target:winexe /codepage:65001 /optimize+ "/win32manifest:$PSScriptRoot\Nexus.manifest" "/win32icon:$Output\NEXUS.ico" "/out:$Output\NEXUS.exe" "/reference:$Output\Microsoft.Web.WebView2.Core.dll" "/reference:$Output\Microsoft.Web.WebView2.WinForms.dll" /reference:System.dll /reference:System.Drawing.dll /reference:System.Web.Extensions.dll /reference:System.Windows.Forms.dll "$PSScriptRoot\Nexus.cs"
if ($LASTEXITCODE -ne 0) { throw 'Compilation failed' }
