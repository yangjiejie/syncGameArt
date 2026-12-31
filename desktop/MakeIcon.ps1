$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Drawing
$png = [Collections.Generic.List[byte[]]]::new()
foreach ($s in 16,24,32,48,64,128,256) {
    $bmp = [Drawing.Bitmap]::new($s,$s)
    $g = [Drawing.Graphics]::FromImage($bmp)
    $g.SmoothingMode='AntiAlias'
    $g.ScaleTransform($s/64.0,$s/64.0)
    $p = [Drawing.Drawing2D.GraphicsPath]::new()
    $p.AddArc(2,2,26,26,180,90)
    $p.AddArc(36,2,26,26,270,90)
    $p.AddArc(36,36,26,26,0,90)
    $p.AddArc(2,36,26,26,90,90)
    $p.CloseFigure()
    $gradient = [Drawing.Drawing2D.LinearGradientBrush]::new([Drawing.Point]::new(6,5),[Drawing.Point]::new(58,60),[Drawing.Color]::FromArgb(54,137,255),[Drawing.Color]::FromArgb(39,65,205))
    $g.FillPath($gradient,$p)
    foreach ($shape in @(
       @{Color='#FFFFFF';XY= @(32,10,53,21,32,32,11,21)},
       @{Color='#BDE4FF';XY= @(11,25,30,35,30,55,11,45)},
       @{Color='#FFFFFF';XY= @(34,35,53,25,53,45,34,55)}
    )) {
        $brush = [Drawing.SolidBrush]::new([Drawing.ColorTranslator]::FromHtml($shape.Color))
        $points = for ($i=0;$i -lt $shape.XY.Count;$i+=2) { [Drawing.Point]::new($shape.XY[$i],$shape.XY[$i+1]) }
        $g.FillPolygon($brush,[Drawing.Point[]]$points)
        $brush.Dispose()
    }
    $stream = [IO.MemoryStream]::new()
    $bmp.Save($stream,[Drawing.Imaging.ImageFormat]::Png)
    $png.Add($stream.ToArray())
    $stream.Dispose()
    $p.Dispose()
    $gradient.Dispose()
    $g.Dispose()
    $bmp.Dispose()
}
$writer = [IO.BinaryWriter]::new([IO.File]::Create((Join-Path $PSScriptRoot 'mygit.ico')))
try {
    $writer.Write([uint16]0)
    $writer.Write([uint16]1)
    $writer.Write([uint16]$png.Count)
    $pos = 6 + 16 * $png.Count
    $idx = 0
    foreach ($s in 16,24,32,48,64,128,0) {
        $writer.Write([byte[]]($s,$s,0,0,1,0,32,0))
        $writer.Write([uint32]$png[$idx].Length)
        $writer.Write([uint32]$pos)
        $pos += $png[$idx].Length
        $idx++
    }
    foreach ($frame in $png) { $writer.Write([byte[]]$frame) }
} finally { $writer.Dispose() }
