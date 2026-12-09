# Read text from part of a screenshot with Windows' built-in OCR (WinRT, Windows PowerShell 5.1 only).
# powershell -NoProfile -File ocr.ps1 -Path shot.png [-Box "x,y,w,h"] [-Scale 3] [-Boxes]
# Prints one recognised line per output line; with -Boxes as "x,y,w,h<TAB>text" (screenshot pixels).
param([Parameter(Mandatory)][string]$Path, [string]$Box = "", [int]$Scale = 3, [switch]$Boxes)
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Drawing, System.Runtime.WindowsRuntime
$null = [Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType = WindowsRuntime]
$null = [Windows.Graphics.Imaging.BitmapDecoder, Windows.Graphics, ContentType = WindowsRuntime]
$null = [Windows.Storage.StorageFile, Windows.Storage, ContentType = WindowsRuntime]
$null = [Windows.Globalization.Language, Windows.Globalization, ContentType = WindowsRuntime]
$asTask = [System.WindowsRuntimeSystemExtensions].GetMethods() |
    ? { $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' } |
    Select -First 1
function Await($op, [Type]$t) { $task = $asTask.MakeGenericMethod($t).Invoke($null, @($op)); $task.Wait(); $task.Result }

# Crop + upscale (small game fonts read much better at 3x), save to a temp png next to the source.
$src = [System.Drawing.Bitmap]::FromFile((Resolve-Path $Path))
$r = if ($Box) { $b = $Box -split ','; New-Object System.Drawing.Rectangle ([int]$b[0]), ([int]$b[1]), ([int]$b[2]), ([int]$b[3]) } else { New-Object System.Drawing.Rectangle 0, 0, $src.Width, $src.Height }
$dst = New-Object System.Drawing.Bitmap ($r.Width * $Scale), ($r.Height * $Scale)
$g = [System.Drawing.Graphics]::FromImage($dst)
$g.InterpolationMode = [System.Drawing.Drawing2D.InterpolationMode]::HighQualityBicubic
$g.DrawImage($src, (New-Object System.Drawing.Rectangle 0, 0, $dst.Width, $dst.Height), $r, [System.Drawing.GraphicsUnit]::Pixel)
$tmp = Join-Path ([IO.Path]::GetDirectoryName((Resolve-Path $Path))) ("ocr-" + [IO.Path]::GetFileName($Path))
$dst.Save($tmp, [System.Drawing.Imaging.ImageFormat]::Png); $g.Dispose(); $dst.Dispose(); $src.Dispose()

try {
    $file = Await ([Windows.Storage.StorageFile]::GetFileFromPathAsync($tmp)) ([Windows.Storage.StorageFile])
    $stream = Await ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
    $decoder = Await ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
    $bitmap = Await ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
    $engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage([Windows.Globalization.Language]::new('en-US'))
    if (-not $engine) { throw "en-US OCR language not installed: in an elevated PowerShell run Add-WindowsCapability -Online -Name 'Language.OCR~~~en-US~0.0.1.0'" }
    $result = Await ($engine.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])
    if ($Boxes) {
        $result.Lines | % {   # the line's box = union of its words' boxes, mapped back from the upscaled crop
            $w = $_.Words | % { $_.BoundingRect }
            $x0 = ($w | % X | Measure -Minimum).Minimum; $y0 = ($w | % Y | Measure -Minimum).Minimum
            $x1 = ($w | % { $_.X + $_.Width } | Measure -Maximum).Maximum; $y1 = ($w | % { $_.Y + $_.Height } | Measure -Maximum).Maximum
            "{0},{1},{2},{3}`t{4}" -f [int]($r.X + $x0 / $Scale), [int]($r.Y + $y0 / $Scale), [int](($x1 - $x0) / $Scale), [int](($y1 - $y0) / $Scale), $_.Text
        }
    } else { $result.Lines | % { $_.Text } }
    $stream.Dispose()
} finally { Remove-Item $tmp -ErrorAction SilentlyContinue }
