$Model = $env:NEWSFLOW_CLOCK_MODEL
$Frames = $env:NEWSFLOW_FRAME_DIR
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Runtime.WindowsRuntime
Add-Type 'public static class FrameScores { public static float[] Copy(object values) { return System.Linq.Enumerable.ToArray((System.Collections.Generic.IEnumerable<float>)values); } }'
$null = [Windows.AI.MachineLearning.LearningModel,Windows.AI.MachineLearning,ContentType=WindowsRuntime]
$null = [Windows.AI.MachineLearning.TensorFloat,Windows.AI.MachineLearning,ContentType=WindowsRuntime]
$net = [Windows.AI.MachineLearning.LearningModel]::LoadFromFilePath($Model)
$session = [Windows.AI.MachineLearning.LearningModelSession]::new($net)
$binding = [Windows.AI.MachineLearning.LearningModelBinding]::new($session)
$results = @()
try {
    foreach ($f in (Get-ChildItem -LiteralPath $Frames -Filter '*.chw' | Sort-Object Name)) {
        $bytes = [IO.File]::ReadAllBytes($f.FullName)
        $inputData = [single[]]::new($bytes.Length)
        [Array]::Copy($bytes,$inputData,$bytes.Length)
        $tensor = [Windows.AI.MachineLearning.TensorFloat]::CreateFromArray([long[]]@(1,3,640,640),$inputData)
        $binding.Bind($net.InputFeatures[0].Name,$tensor)
        $output = [Windows.AI.MachineLearning.TensorFloat]::Create([long[]]@(1,8400,85))
        $binding.Bind($net.OutputFeatures[0].Name,$output)
        $result = $session.Evaluate($binding,'')
        
        [single[]]$values = [FrameScores]::Copy($output.GetAsVectorView())
        if ($values.Length -ne 714000) { throw "Unexpected detection tensor size." }
        $hits = @()
        for ($k=0; $k -lt 8400; $k++) {
            $i=$k*85
            $score=$values[$i+4]*$values[$i+5+74]
            if ($score -ge 0.32) {
                $hits += ,@($k,$score,$values[$i],$values[$i+1],$values[$i+2],$values[$i+3])
            }
        }
        $results += ,@{frame=$f.BaseName; hits=$hits}
        $binding.Clear()
    }
    ConvertTo-Json -InputObject $results -Depth 5 -Compress
} finally { $session.Dispose(); $net.Dispose() }
