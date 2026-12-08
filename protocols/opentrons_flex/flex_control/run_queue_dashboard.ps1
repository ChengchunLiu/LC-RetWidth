param(
    [Parameter(Mandatory = $true)][string]$QueueCsv,
    [Parameter(Mandatory = $true)][string]$RobotHost,
    [Parameter(Mandatory = $true)][string]$ExpectedSerial,
    [int]$Port = 8765,
    [string]$PythonExe = "python"
)

$ErrorActionPreference = "Stop"
$moduleDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$resolvedQueue = (Resolve-Path -LiteralPath $QueueCsv).Path
& $PythonExe (Join-Path $moduleDir "run_queue.py") `
    --queue $resolvedQueue `
    --host $RobotHost `
    --expected-serial $ExpectedSerial `
    --port $Port `
    --open-browser

if ($LASTEXITCODE -ne 0) {
    throw "Queue dashboard stopped with exit code $LASTEXITCODE"
}
