# Draws the NEXUS mark at the sizes of the Windows shell.
param([string]$Target)
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Drawing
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
$writer = [IO.BinaryWriter]::new([IO.File]::Create($Target))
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
