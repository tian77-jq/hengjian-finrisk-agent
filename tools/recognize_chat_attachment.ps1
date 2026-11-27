#Requires -Version 5.1
param([Parameter(Mandatory=$true)][string]$Path)
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$null = [Windows.Storage.StorageFile, Windows.Storage, ContentType=WindowsRuntime]
$null = [Windows.Storage.Streams.IRandomAccessStream, Windows.Storage.Streams, ContentType=WindowsRuntime]
$null = [Windows.Storage.Streams.InMemoryRandomAccessStream, Windows.Storage.Streams, ContentType=WindowsRuntime]
$null = [Windows.Graphics.Imaging.BitmapDecoder, Windows.Graphics.Imaging, ContentType=WindowsRuntime]
$null = [Windows.Graphics.Imaging.SoftwareBitmap, Windows.Graphics.Imaging, ContentType=WindowsRuntime]
$null = [Windows.Media.Ocr.OcrEngine, Windows.Media.Ocr, ContentType=WindowsRuntime]
$null = [Windows.Media.Ocr.OcrResult, Windows.Media.Ocr, ContentType=WindowsRuntime]
$null = [Windows.Data.Pdf.PdfDocument, Windows.Data.Pdf, ContentType=WindowsRuntime]
$null = [Windows.Data.Pdf.PdfPageRenderOptions, Windows.Data.Pdf, ContentType=WindowsRuntime]
$resultMethod = [System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.IsGenericMethodDefinition -and
    $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
} | Select-Object -First 1
$actionMethod = [System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and -not $_.IsGenericMethodDefinition -and
    $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncAction'
} | Select-Object -First 1
function Wait-Result($operation, [type]$resultType) {
    $task = $resultMethod.MakeGenericMethod($resultType).Invoke($null, @($operation))
    return $task.GetAwaiter().GetResult()
}
function Read-Image($stream, [int]$page) {
    $decoder = Wait-Result ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
    $limit = [Math]::Min(4096, [Windows.Media.Ocr.OcrEngine]::MaxImageDimension)
    if ($decoder.PixelWidth -gt $limit -or $decoder.PixelHeight -gt $limit) { throw 'image_dimensions' }
    $bitmap = Wait-Result ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
    try {
        $recognized = Wait-Result ($engine.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])
        $lines = foreach ($line in $recognized.Lines) {
            $words = foreach ($word in $line.Words) {
                $r = $word.BoundingRect
                @{ text=$word.Text; x=$r.X; y=$r.Y; width=$r.Width; height=$r.Height }
            }
            @{text=$line.Text; words=@($words)}
        }
        return @{page=$page; text=$recognized.Text; lines=@($lines)}
    } finally { $bitmap.Dispose() }
}

$engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
if ($null -eq $engine) { throw 'ocr_language_unavailable' }
$file = Wait-Result ([Windows.Storage.StorageFile]::GetFileFromPathAsync([IO.Path]::GetFullPath($Path))) ([Windows.Storage.StorageFile])
if ([IO.Path]::GetExtension($Path).ToLowerInvariant() -eq '.pdf') {
    $pdf = Wait-Result ([Windows.Data.Pdf.PdfDocument]::LoadFromFileAsync($file)) ([Windows.Data.Pdf.PdfDocument])
    $pages = for ($i=0; $i -lt [Math]::Min(8, $pdf.PageCount); $i++) {
        $page = $pdf.GetPage($i)
        $stream = [Windows.Storage.Streams.InMemoryRandomAccessStream]::new()
        try {
            $options = [Windows.Data.Pdf.PdfPageRenderOptions]::new()
            $options.DestinationWidth = [uint32]([Math]::Min(1800, [Math]::Floor(2800 * $page.Size.Width / [Math]::Max(1, $page.Size.Height))))
            if ($options.DestinationWidth -lt 1) { throw 'page_dimensions' }
            $operation = $page.RenderToStreamAsync($stream, $options)
            $task = $actionMethod.Invoke($null, @($operation))
            [void]$task.GetAwaiter().GetResult()
            $stream.Seek(0)
            Read-Image $stream ($i+1)
        } finally { $stream.Dispose(); $page.Dispose() }
    }
    $total = $pdf.PageCount
} else {
    $stream = Wait-Result ($file.OpenAsync(0)) ([Windows.Storage.Streams.IRandomAccessStream])
    try { $pages = @(Read-Image $stream 1) } finally { $stream.Dispose() }
    $total = 1
}
@{ engine='windows_ocr'; language=$engine.RecognizerLanguage.LanguageTag; total=$total; pages=@($pages) } | ConvertTo-Json -Depth 8 -Compress
