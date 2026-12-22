param(
    [Parameter(Mandatory=$true)]
    [string]$ImagePath,
    [switch]$Json,
    [ValidateSet("auto", "off", "strong")]
    [string]$Contrast = "auto"
)

$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Runtime.WindowsRuntime
Add-Type -AssemblyName System.Drawing

$asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
})[0]

function Await($WinRtTask, $ResultType) {
    $asTask = $asTaskGeneric.MakeGenericMethod($ResultType)
    $netTask = $asTask.Invoke($null, @($WinRtTask))
    return $netTask.GetAwaiter().GetResult()
}

[Windows.Graphics.Imaging.BitmapDecoder, Windows.Graphics.Imaging, ContentType=WindowsRuntime] | Out-Null
[Windows.Graphics.Imaging.SoftwareBitmap, Windows.Graphics.Imaging, ContentType=WindowsRuntime] | Out-Null
[Windows.Graphics.Imaging.BitmapPixelFormat, Windows.Graphics.Imaging, ContentType=WindowsRuntime] | Out-Null
[Windows.Graphics.Imaging.BitmapAlphaMode, Windows.Graphics.Imaging, ContentType=WindowsRuntime] | Out-Null
[Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType=WindowsRuntime] | Out-Null

$engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
if (-not $engine) {
    throw "No Windows OCR language pack available."
}

function Save-TempPng([System.Drawing.Bitmap]$bmp) {
    $p = [System.IO.Path]::Combine([System.IO.Path]::GetTempPath(), "cm_ocr_" + [Guid]::NewGuid().ToString("N") + ".png")
    $bmp.Save($p, [System.Drawing.Imaging.ImageFormat]::Png)
    return $p
}

function New-UpscaledBitmap([string]$srcPath, [bool]$boostContrast, [double]$rotateDeg) {
    $src = [System.Drawing.Image]::FromFile($srcPath)
    try {
        $scale = 1.0
        if ($src.Width -lt 1600) {
            $scale = [Math]::Min(2.5, 1800.0 / [Math]::Max(1, $src.Width))
        }
        $nw = [int][Math]::Round($src.Width * $scale)
        $nh = [int][Math]::Round($src.Height * $scale)

        $pad = 0
        if ([Math]::Abs($rotateDeg) -ge 0.4) {
            $pad = [int]([Math]::Max($nw, $nh) * 0.12)
        }
        $cw = $nw + $pad * 2
        $ch = $nh + $pad * 2

        $dst = New-Object System.Drawing.Bitmap($cw, $ch)
        $g = [System.Drawing.Graphics]::FromImage($dst)
        $g.InterpolationMode = [System.Drawing.Drawing2D.InterpolationMode]::HighQualityBicubic
        $g.SmoothingMode = [System.Drawing.Drawing2D.SmoothingMode]::HighQuality
        $g.PixelOffsetMode = [System.Drawing.Drawing2D.PixelOffsetMode]::HighQuality
        $g.Clear([System.Drawing.Color]::White)

        if ([Math]::Abs($rotateDeg) -ge 0.4) {
            $g.TranslateTransform($cw / 2.0, $ch / 2.0)
            $g.RotateTransform([float]$rotateDeg)
            $g.TranslateTransform(-$nw / 2.0, -$nh / 2.0)
        } else {
            $g.TranslateTransform($pad, $pad)
        }

        if ($boostContrast) {
            # Grayscale + crisp contrast stretch for shadowed / faint phone photos
            $attrs = New-Object System.Drawing.Imaging.ImageAttributes
            $c = 1.45
            $t = 0.5 * (1.0 - $c) + 0.04
            $matrix = New-Object System.Drawing.Imaging.ColorMatrix(,(
                @(0.299 * $c, 0.299 * $c, 0.299 * $c, 0, 0),
                @(0.587 * $c, 0.587 * $c, 0.587 * $c, 0, 0),
                @(0.114 * $c, 0.114 * $c, 0.114 * $c, 0, 0),
                @(0,          0,          0,          1, 0),
                @($t,         $t,         $t,         0, 1)
            ))
            $attrs.SetColorMatrix($matrix)
            $rect = New-Object System.Drawing.Rectangle(0, 0, $nw, $nh)
            $g.DrawImage($src, $rect, 0, 0, $src.Width, $src.Height, [System.Drawing.GraphicsUnit]::Pixel, $attrs)
            $attrs.Dispose()
        } else {
            $g.DrawImage($src, 0, 0, $nw, $nh)
        }
        $g.Dispose()
        return $dst
    } finally {
        $src.Dispose()
    }
}

function Invoke-WinOcr([string]$pngPath, [string]$variant) {
    $fs = [System.IO.File]::OpenRead($pngPath)
    try {
        $ras = [System.IO.WindowsRuntimeStreamExtensions]::AsRandomAccessStream($fs)
        $decoder = Await ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($ras)) ([Windows.Graphics.Imaging.BitmapDecoder])
        $rawBitmap = Await ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
        $bitmap = [Windows.Graphics.Imaging.SoftwareBitmap]::Convert(
            $rawBitmap,
            [Windows.Graphics.Imaging.BitmapPixelFormat]::Bgra8,
            [Windows.Graphics.Imaging.BitmapAlphaMode]::Premultiplied
        )
        $res = Await ($engine.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])
        $words = @()
        $rawLines = @()
        $lid = 0
        foreach ($line in $res.Lines) {
            $rawLines += $line.Text
            $wid = 0
            foreach ($w in $line.Words) {
                $r = $w.BoundingRect
                $words += [PSCustomObject]@{
                    text    = $w.Text
                    x       = [Math]::Round([double]$r.X, 1)
                    y       = [Math]::Round([double]$r.Y, 1)
                    w       = [Math]::Round([double]$r.Width, 1)
                    h       = [Math]::Round([double]$r.Height, 1)
                    line_id = $lid
                    word_id = $wid
                }
                $wid++
            }
            $lid++
        }
        $angle = $null
        if ($null -ne $res.TextAngle) {
            $angle = [Math]::Round([double]$res.TextAngle, 2)
        }
        return [PSCustomObject]@{
            variant    = $variant
            width      = [int]$rawBitmap.PixelWidth
            height     = [int]$rawBitmap.PixelHeight
            text_angle = $angle
            word_count = $words.Count
            raw_lines  = $rawLines
            words      = $words
        }
    } finally {
        $fs.Dispose()
    }
}

$fullPath = [System.IO.Path]::GetFullPath($ImagePath)
$tmpFiles = @()
try {
    $useStrong = ($Contrast -eq "strong")
    $b1 = New-UpscaledBitmap $fullPath $useStrong 0.0
    $p1 = Save-TempPng $b1
    $b1.Dispose()
    $tmpFiles += $p1
    $best = Invoke-WinOcr $p1 ($(if ($useStrong) { "contrast" } else { "upscaled" }))

    # Pass 2: If page is tilted (>= 1.5 deg), physically deskew bitmap and re-OCR for cleaner word boxes!
    if ($null -ne $best.text_angle -and [Math]::Abs($best.text_angle) -ge 1.5 -and [Math]::Abs($best.text_angle) -le 25.0) {
        try {
            $bDesk = New-UpscaledBitmap $fullPath $useStrong (-$best.text_angle)
            $pDesk = Save-TempPng $bDesk
            $bDesk.Dispose()
            $tmpFiles += $pDesk
            $deskRes = Invoke-WinOcr $pDesk "deskewed"
            if ($deskRes.word_count -ge [int]($best.word_count * 0.92)) {
                $best = $deskRes
            }
        } catch { }
    }

    # Pass 3: In auto mode, if few words were detected, try high-contrast grayscale retry!
    if ($Contrast -eq "auto" -and $best.word_count -lt 10) {
        try {
            $bC = New-UpscaledBitmap $fullPath $true 0.0
            $pC = Save-TempPng $bC
            $bC.Dispose()
            $tmpFiles += $pC
            $cRes = Invoke-WinOcr $pC "contrast"
            if ($cRes.word_count -gt $best.word_count) {
                $best = $cRes
            }
        } catch { }
    }

    [Console]::OutputEncoding = [System.Text.Encoding]::UTF8
    if ($Json) {
        Write-Output ($best | ConvertTo-Json -Depth 6 -Compress)
    } else {
        # Fallback plain-text row-sorted output
        $sorted = $best.words | Sort-Object { $_.y + $_.h / 2.0 }, x
        $rows = @()
        foreach ($w in $sorted) {
            $cy = $w.y + $w.h / 2.0
            $placed = $false
            foreach ($row in $rows) {
                if ([Math]::Abs($cy - $row.AvgCy) -le [Math]::Max(8.0, [Math]::Min($row.AvgH, $w.h) * 0.55)) {
                    $row.Words += $w
                    $n = $row.Words.Count
                    $row.AvgCy = (($row.AvgCy * ($n - 1)) + $cy) / $n
                    $row.AvgH  = (($row.AvgH * ($n - 1)) + $w.h) / $n
                    $placed = $true
                    break
                }
            }
            if (-not $placed) {
                $rows += [PSCustomObject]@{ AvgCy = $cy; AvgH = $w.h; Words = @($w) }
            }
        }
        $lines = @()
        foreach ($row in ($rows | Sort-Object AvgCy)) {
            $lines += (($row.Words | Sort-Object x | ForEach-Object { $_.text }) -join ' ')
        }
        Write-Output ($lines -join "`n")
    }
} finally {
    foreach ($tf in $tmpFiles) {
        if ($tf -and (Test-Path $tf)) {
            Remove-Item $tf -Force -ErrorAction SilentlyContinue
        }
    }
}
