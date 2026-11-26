<#
Start a local-only Ollama service with CUDA Graphs disabled.
This is the measured Windows/CUDA workaround, not a model download or conversion.
Existing services are never stopped or silently reconfigured.
#>
param(
    [Parameter(Mandatory=$true)][string]$ModelsPath,
    [string]$OllamaExe = (Join-Path $env:LOCALAPPDATA 'Programs\Ollama\ollama.exe'),
    [string]$CudaLibrary = 'cuda_v12'
)
$ErrorActionPreference = 'Stop'
if (-not (Test-Path -LiteralPath $ModelsPath -PathType Container)) { throw 'Model directory does not exist.' }
if (-not (Test-Path -LiteralPath $OllamaExe -PathType Leaf)) { throw 'Ollama executable does not exist.' }
$taskModels = (Resolve-Path -LiteralPath $ModelsPath).Path
$taskExe = (Resolve-Path -LiteralPath $OllamaExe).Path
if ($CudaLibrary -notmatch '^cuda_v[0-9]+$') { throw 'Expected a bundled CUDA library name.' }
$taskLibrary = Join-Path (Split-Path -Parent $taskExe) "lib\ollama\$CudaLibrary"
if (-not (Test-Path -LiteralPath $taskLibrary -PathType Container)) { throw 'Selected bundled CUDA library is missing.' }

# A listener may belong to another app. Never kill it or assume its settings.
$taskProbe = [System.Net.Sockets.TcpClient]::new()
try {
    $taskConnect = $taskProbe.ConnectAsync('127.0.0.1',11434)
    $taskListening = $taskConnect.Wait(1000) -and $taskProbe.Connected
} catch { $taskListening = $false }
finally { $taskProbe.Dispose() }
if ($taskListening) { throw 'Port 11434 is already in use. Exit the existing Ollama service before using this launcher; it was not changed.' }

$taskRoot = Split-Path -Parent $PSScriptRoot
$taskLogs = Join-Path $taskRoot ('runs\local-ollama\' + (Get-Date -Format 'yyyyMMdd-HHmmss-fff'))
New-Item -ItemType Directory -Path $taskLogs -Force | Out-Null
$taskSettings = @{
    OLLAMA_MODELS=$taskModels; OLLAMA_HOST='127.0.0.1:11434';
    OLLAMA_LLM_LIBRARY=$CudaLibrary; OLLAMA_NUM_PARALLEL='1';
    OLLAMA_NO_CLOUD='1'; GGML_CUDA_DISABLE_GRAPHS='1'
}
$taskSaved = @{}
try {
    foreach ($taskKey in $taskSettings.Keys) {
        $taskSaved[$taskKey] = [Environment]::GetEnvironmentVariable($taskKey,'Process')
        [Environment]::SetEnvironmentVariable($taskKey,$taskSettings[$taskKey],'Process')
    }
    $taskService = Start-Process -FilePath $taskExe -ArgumentList 'serve' -WindowStyle Hidden -PassThru -RedirectStandardOutput (Join-Path $taskLogs 'stdout.log') -RedirectStandardError (Join-Path $taskLogs 'stderr.log')
} finally {
    foreach ($taskKey in $taskSaved.Keys) { [Environment]::SetEnvironmentVariable($taskKey,$taskSaved[$taskKey],'Process') }
}
@{pid=$taskService.Id;executable=$taskExe;environment=$taskSettings;inference_calls=0} | ConvertTo-Json -Depth 3 | Set-Content -Encoding UTF8 (Join-Path $taskLogs 'service.json')
$taskReady=$false
for ($taskIndex=0; $taskIndex -lt 10; $taskIndex++) {
    if ($taskService.HasExited) { throw "Ollama exited; see $taskLogs" }
    try {
        $taskVersion=Invoke-RestMethod -Uri 'http://127.0.0.1:11434/api/version' -TimeoutSec 1
        $taskReady=!!$taskVersion.version
        if ($taskReady) { break }
    } catch { }
    Start-Sleep -Milliseconds 500
}
if (-not $taskReady) { throw "Readiness not confirmed; inspect process $($taskService.Id) and $taskLogs before restarting." }
Write-Output "Local Ollama $($taskVersion.version) ready (PID $($taskService.Id)); CUDA Graphs disabled. Logs: $taskLogs"
