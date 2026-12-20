# Local Windows OCR. Only the numbered samples from the current render directory are opened.
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$null = [Windows.Storage.StorageFile,Windows.Storage,ContentType=WindowsRuntime]
$null = [Windows.Graphics.Imaging.BitmapDecoder,Windows.Graphics.Imaging,ContentType=WindowsRuntime]
$null = [Windows.Media.Ocr.OcrEngine,Windows.Foundation,ContentType=WindowsRuntime]
$null = [Windows.Globalization.Language,Windows.Globalization,ContentType=WindowsRuntime]
$bridge = [System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object { $_.Name -eq 'AsTask' -and $_.IsGenericMethod -and $_.GetGenericArguments().Length -eq 1 -and $_.GetParameters().Length -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' } | Select-Object -First 1
function Read-Result($operation,$type) {
    $task = $bridge.MakeGenericMethod($type).Invoke($null,@($operation))
    $task.GetAwaiter().GetResult()
}
$lang = [Windows.Globalization.Language]::new('ko-KR')
$ocr = [Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage($lang)
if ($null -eq $ocr) {exit 2}
$all = @()
foreach ($f in (Get-ChildItem -File 'opening-sample-*.png' | Sort-Object Name)) {
    $file = Read-Result ([Windows.Storage.StorageFile]::GetFileFromPathAsync($f.FullName)) ([Windows.Storage.StorageFile])
    $stream = Read-Result ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
    try {
        $decoder = Read-Result ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
        $bitmap = Read-Result ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
        try {
            $result = Read-Result ($ocr.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])
            if ($env:NEWSFLOW_OCR_BOXES -eq '1') {
                $all += ,@($result.Lines | ForEach-Object {
                    $boxes = @($_.Words | ForEach-Object { $_.BoundingRect })
                    if ($boxes.Count) {
                        [PSCustomObject]@{text=$_.Text
                            x=($boxes.X | Measure-Object -Minimum).Minimum
                            y=($boxes.Y | Measure-Object -Minimum).Minimum
                            right=($boxes | ForEach-Object {$_.X+$_.Width} | Measure-Object -Maximum).Maximum
                            bottom=($boxes | ForEach-Object {$_.Y+$_.Height} | Measure-Object -Maximum).Maximum}
                    }
                })
            } else {
                $all += ,@($result.Lines | ForEach-Object { $_.Text })
            }
        } finally { $bitmap.Dispose() }
    } finally { $stream.Dispose() }
}
ConvertTo-Json -InputObject $all -Compress -Depth 4

