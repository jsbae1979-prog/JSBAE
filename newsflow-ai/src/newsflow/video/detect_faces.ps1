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
$faceType = [Windows.Media.FaceAnalysis.FaceDetector,Windows.Media.FaceAnalysis,ContentType=WindowsRuntime]
$detected = [Windows.Media.FaceAnalysis.DetectedFace,Windows.Media.FaceAnalysis,ContentType=WindowsRuntime]
$listType = [System.Collections.Generic.IList`1].MakeGenericType($detected)
$detector = Read-Result ($faceType::CreateAsync()) $faceType
$all = @{}
foreach ($f in (Get-ChildItem -File 'face-*.png')) {
    $file = Read-Result ([Windows.Storage.StorageFile]::GetFileFromPathAsync($f.FullName)) ([Windows.Storage.StorageFile])
    $stream = Read-Result ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
    try {
        $decoder = Read-Result ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
        $color = Read-Result ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
        try { $bitmap = [Windows.Graphics.Imaging.SoftwareBitmap]::Convert($color,[Windows.Graphics.Imaging.BitmapPixelFormat]::Gray8) } finally { $color.Dispose() }
        try {
            $boxes = @()
            foreach ($face in (Read-Result ($detector.DetectFacesAsync($bitmap)) $listType)) {
                $r=$face.FaceBox
                $boxes += ,@($r.X,$r.Y,$r.Width,$r.Height)
            }
            $all[$f.BaseName]=$boxes
        } finally { $bitmap.Dispose() }
    } finally { $stream.Dispose() }
}
ConvertTo-Json -InputObject $all -Depth 4 -Compress

