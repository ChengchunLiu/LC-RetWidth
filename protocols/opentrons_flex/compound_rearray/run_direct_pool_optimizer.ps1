param(
    [Parameter(Mandatory = $true)][string]$InputXlsx,
    [Parameter(Mandatory = $true)][string]$OutputDir,
    [Parameter(Mandatory = $true)][int]$PlateStart,
    [Parameter(Mandatory = $true)][int]$PlateEnd,
    [double]$GapDa = 2.0,
    [int]$PoolSize = 10,
    [int]$SourcePlatesPerBatch = 10,
    [int]$MaxSourcePlatesPerLoad = 5,
    [int]$MaxTargetPlatesPerLoad = 1,
    [int]$MaxTipRacksPerLoad = 5,
    [string]$ChildPrefix = "DIRECTPOOL",
    [int]$ChildPlateStart = 1,
    [double]$TransferVolumeUl = 50.0,
    [double]$FlowRateMultiplier = 0.8,
    [int]$Seed = 20260826,
    [double]$TimeLimitMinutes = 20,
    [string]$OverrideCsv = "",
    [string]$PythonExe = "",
    [string]$NodeExe = "node",
    [string]$NodeModules = ""
)

$ErrorActionPreference = "Stop"
$moduleDir = Split-Path -Parent $MyInvocation.MyCommand.Path
if (-not $PythonExe) {
    $localPython = Join-Path $moduleDir ".venv\Scripts\python.exe"
    $PythonExe = if (Test-Path -LiteralPath $localPython) { $localPython } else { "python" }
}
$resolvedInput = (Resolve-Path -LiteralPath $InputXlsx).Path
$resolvedOutput = [System.IO.Path]::GetFullPath($OutputDir)
New-Item -ItemType Directory -Force -Path $resolvedOutput | Out-Null

$moduleNodeModules = Join-Path $moduleDir "node_modules"
if ($NodeModules -and -not (Test-Path -LiteralPath $moduleNodeModules)) {
    New-Item -ItemType Junction -Path $moduleNodeModules -Target $NodeModules | Out-Null
}

$normalizedJson = Join-Path $resolvedOutput ".normalized_input.json"
$prepareArgs = @(
    (Join-Path $moduleDir "prepare_input.mjs"),
    "--input", $resolvedInput,
    "--output", $normalizedJson
)
if ($OverrideCsv) {
    $prepareArgs += @("--override", (Resolve-Path -LiteralPath $OverrideCsv).Path)
}
& $NodeExe @prepareArgs
if ($LASTEXITCODE -ne 0) { throw "Input preparation failed with exit code $LASTEXITCODE" }

$optimizerArgs = @(
    (Join-Path $moduleDir "direct_pool_optimizer.py"),
    "--input-json", $normalizedJson,
    "--output-dir", $resolvedOutput,
    "--plate-start", $PlateStart,
    "--plate-end", $PlateEnd,
    "--gap-da", $GapDa,
    "--pool-size", $PoolSize,
    "--source-plates-per-batch", $SourcePlatesPerBatch,
    "--max-source-plates-per-load", $MaxSourcePlatesPerLoad,
    "--max-target-plates-per-load", $MaxTargetPlatesPerLoad,
    "--max-tip-racks-per-load", $MaxTipRacksPerLoad,
    "--child-prefix", $ChildPrefix,
    "--child-plate-start", $ChildPlateStart,
    "--transfer-volume-ul", $TransferVolumeUl,
    "--flow-rate-multiplier", $FlowRateMultiplier,
    "--seed", $Seed,
    "--time-limit-seconds", ($TimeLimitMinutes * 60)
)
& $PythonExe @optimizerArgs
if ($LASTEXITCODE -ne 0) { throw "Direct-pooling optimizer failed with exit code $LASTEXITCODE" }

& $PythonExe (Join-Path $moduleDir "validate_direct_pooling.py") $resolvedOutput
if ($LASTEXITCODE -ne 0) { throw "Independent output validation failed with exit code $LASTEXITCODE" }

Write-Host "Completed: $resolvedOutput"
