<#
.SYNOPSIS
  pdf-to-epub v0.5.0：MinerU 初稿、本地整理、可选的预算内定向复核。
.DESCRIPTION
  推荐入口 engine.v050 的薄启动器。默认 Review=offline，不启动 Ollama，
  不下载裁判模型，不创建外部复核客户端。已有解析可复用；仅 PDF 时先
  运行本地 MinerU，其运行耗时/显存另计。输出可能仍有 review pending。
.PARAMETER InputFolder
  已有 MinerU 解析目录，包含 markdown.md、middle_json.json 与图片资源。
.PARAMETER Pdf
  原始 PDF；新书解析时必填，复用解析时可补充原图路径。
.PARAMETER Review
  offline（默认）或 nous。nous 必须显式设置 MaxCalls 和 OutputTokenBudget。
.PARAMETER MaxCalls
  外部请求次数上限；已记录的失败/中断尝试也占用预算。
.PARAMETER OutputTokenBudget
  输出 token 总预留预算；默认每次预留 2048 token。
.PARAMETER InputTokenEstimateBudget
  可选的输入 token 估算预算；不是实际费用的硬上限。
.PARAMETER OutDir
  独立输出目录，默认输入旁的 <书名或目录名>-v050。
.PARAMETER DryRun
  只打印参数数组，不启动解析或复核，不写转换结果。
.EXAMPLE
  .\scripts\pdf-to-epub.ps1 -InputFolder D:\Books\parsed-book -Title 书名
.EXAMPLE
  .\scripts\pdf-to-epub.ps1 -Pdf D:\Books\book.pdf -Title 书名
.EXAMPLE
  .\scripts\pdf-to-epub.ps1 -InputFolder D:\Books\parsed-book -Title 书名 -Review nous -MaxCalls 4 -OutputTokenBudget 8192
#>
param(
  [switch]$Help,
  [string]$InputFolder,
  [string]$Pdf,
  [string]$OutDir,
  [string]$Title,
  [string]$Author = '',
  [ValidateSet('offline', 'nous')][string]$Review = 'offline',
  [ValidateRange(0, 2147483647)][int]$MaxCalls = 0,
  [ValidateRange(0, 2147483647)][int]$OutputTokenBudget = 0,
  [ValidateRange(0, 2147483647)][int]$InputTokenEstimateBudget = 0,
  [ValidateRange(1, 128000)][int]$PerCallOutputTokens = 2048,
  [ValidateRange(0, 2147483647)][int]$SamplePages = 3,
  [int]$Seed = 0,
  [string[]]$ReviewTask = @(),
  [ValidateRange(1, 2147483647)][int[]]$ReviewPage = @(),
  [ValidateRange(1, 2147483647)][int[]]$ReviewBoundary = @(),
  [switch]$MarkdownOnly,
  [string]$ManualDecisions,
  [string]$EngineDir = '',
  [string]$VenvDir = '',
  [switch]$DryRun
)

if ($Help) { Get-Help $PSCommandPath -Detailed; exit 0 }
$ErrorActionPreference = 'Stop'
if ($Review -eq 'nous' -and ($MaxCalls -le 0 -or $OutputTokenBudget -le 0)) {
  throw '外部复核需要显式设置正数 -MaxCalls 和 -OutputTokenBudget。'
}
if (-not $EngineDir) {
  $EngineDir = if ($env:PDF2EPUB_ENGINE) { $env:PDF2EPUB_ENGINE } else { Split-Path $PSScriptRoot -Parent }
}
$EngineDir = (Resolve-Path -LiteralPath $EngineDir).Path
if (-not (Test-Path -LiteralPath (Join-Path $EngineDir 'engine\v050\__main__.py') -PathType Leaf)) {
  throw "v0.5.0 引擎不存在: $EngineDir"
}
if (-not $VenvDir) {
  $VenvDir = if ($env:MINERU_VENV) { $env:MINERU_VENV } else { Join-Path $env:USERPROFILE 'mineru-venv' }
}
$VenvPy = Join-Path $VenvDir 'Scripts\python.exe'

$interactive = -not $InputFolder -and -not $Pdf
if ($interactive) {
  $InputFolder = (Read-Host '已有解析目录（留空后输入 PDF）').Trim().Trim('"').Trim("'")
  if (-not $InputFolder) { $Pdf = (Read-Host '原始 PDF 路径').Trim().Trim('"').Trim("'") }
}
if (-not $InputFolder -and -not $Pdf) { throw '请提供 -InputFolder 或 -Pdf。' }
if ($InputFolder) {
  $InputFolder = $InputFolder.Trim().Trim('"').Trim("'")
  if (-not (Test-Path -LiteralPath $InputFolder -PathType Container)) { throw "解析目录不存在: $InputFolder" }
  $InputFolder = (Resolve-Path -LiteralPath $InputFolder).Path
}
if ($Pdf) {
  $Pdf = $Pdf.Trim().Trim('"').Trim("'")
  if (-not (Test-Path -LiteralPath $Pdf -PathType Leaf)) { throw "PDF 不存在: $Pdf" }
  $Pdf = (Resolve-Path -LiteralPath $Pdf).Path
}
$sourcePath = if ($InputFolder) { $InputFolder } else { $Pdf }
$sourceName = if ($Pdf) { [IO.Path]::GetFileNameWithoutExtension($Pdf) } else { Split-Path $InputFolder -Leaf }
if (-not $Title) {
  $Title = $sourceName
  if ($interactive) {
    $enteredTitle = Read-Host "书名 [$sourceName]"
    if ($enteredTitle) { $Title = $enteredTitle }
  }
}
if ($interactive -and -not $Author) { $Author = Read-Host '作者（可留空）' }
if (-not $OutDir) {
  $outputName = if ($InputFolder) { Split-Path $InputFolder -Leaf } else { $sourceName }
  $OutDir = Join-Path (Split-Path $sourcePath -Parent) ($outputName + '-v050')
}
if (-not [IO.Path]::IsPathRooted($OutDir)) { $OutDir = Join-Path (Get-Location).Path $OutDir }
$OutDir = [IO.Path]::GetFullPath($OutDir)

$argvList = @('-m', 'engine.v050', '--title', $Title, '--outdir', $OutDir,
              '--review', $Review, '--sample-pages', "$SamplePages", '--seed', "$Seed")
if ($InputFolder) { $argvList += @('--input', $InputFolder) }
if ($Pdf) { $argvList += @('--pdf', $Pdf) }
if ($Author) { $argvList += @('--author', $Author) }
if ($MarkdownOnly) { $argvList += '--markdown-only' }
foreach ($taskId in $ReviewTask) { $argvList += @('--review-task', $taskId) }
foreach ($pageNumber in $ReviewPage) { $argvList += @('--review-page', "$pageNumber") }
foreach ($pageNumber in $ReviewBoundary) { $argvList += @('--review-boundary', "$pageNumber") }
if ($ManualDecisions) { $argvList += @('--manual-decisions', (Resolve-Path -LiteralPath $ManualDecisions).Path) }
if ($Review -eq 'nous') {
  $argvList += @('--max-calls', "$MaxCalls", '--output-token-budget', "$OutputTokenBudget",
                 '--per-call-output-tokens', "$PerCallOutputTokens")
  if ($InputTokenEstimateBudget -gt 0) { $argvList += @('--input-token-estimate-budget', "$InputTokenEstimateBudget") }
}
if ($DryRun) {
  [pscustomobject]@{ executable = $VenvPy; arguments = $argvList; working_directory = $EngineDir } | ConvertTo-Json -Depth 4
  exit 0
}
if (-not (Test-Path -LiteralPath $VenvPy -PathType Leaf)) { throw "Python 不存在: $VenvPy；请用 -VenvDir 指定已安装依赖的环境。" }

$savedPP, $savedEncoding, $savedUnbuffered = $env:PYTHONPATH, $env:PYTHONIOENCODING, $env:PYTHONUNBUFFERED
Remove-Item Env:PYTHONPATH -ErrorAction SilentlyContinue
$env:PYTHONIOENCODING = 'utf-8'
$env:PYTHONUNBUFFERED = '1'
$rc = 1
Push-Location $EngineDir
try {
  & $VenvPy @argvList
  $rc = $LASTEXITCODE
} finally {
  Pop-Location
  $env:PYTHONPATH = $savedPP
  $env:PYTHONIOENCODING = $savedEncoding
  $env:PYTHONUNBUFFERED = $savedUnbuffered
}
if ($rc -eq 0) {
  Write-Host "[done] 输出目录: $OutDir" -ForegroundColor Green
  Write-Host '[i] 请查看 job.json 的 pending_review；生成文件与封装通过不代表全文逐字核验。'
} else {
  Write-Host "[X] 引擎退出码 $rc；请查看日志和 job.json。" -ForegroundColor Red
}
exit $rc
