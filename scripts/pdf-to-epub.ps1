<#
.SYNOPSIS
  pdf-to-epub v0.6.6：MinerU 初稿、本地规则、定向视觉复核与可选云端文本筛查。
.DESCRIPTION
  统一入口 engine 的薄启动器，默认按 review_config.json 使用本地 Ollama；EngineVersion=v050 可回退。
  不自动启动服务或下载模型；外部复核（openai_compat 或 nous）须手动启用配置文件。已有解析可复用；仅 PDF 时先
  运行本地 MinerU，其运行耗时/显存另计。输出可能仍有 review pending。
.PARAMETER InputFolder
  已有 MinerU 解析目录，包含 markdown.md、middle_json.json 与图片资源。
.PARAMETER Pdf
  原始 PDF；新书解析时必填，复用解析时可补充原图路径。
.PARAMETER Review
  留空按配置（默认 ollama）；offline 跳过模型。openai_compat / nous 还必须在配置文件中手动启用。
.PARAMETER MaxCalls
  外部请求次数上限；已记录的失败/中断尝试也占用预算。
.PARAMETER OutputTokenBudget
  输出 token 总预留预算；默认每次预留 2048 token。
.PARAMETER InputTokenEstimateBudget
  可选的输入 token 估算预算；不是实际费用的硬上限。
.PARAMETER OutDir
  独立输出目录，默认输入旁的 <书名或目录名>-v060。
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
  [ValidateSet('v060', 'v050')][string]$EngineVersion = 'v060',
  [ValidateSet('', 'offline', 'ollama', 'nous', 'openai_compat')][string]$Review = '',
  [string]$ReviewConfig,
  [string]$Model = '',
  [string]$HermesRoot,
  [string]$HermesPython,
  [ValidateRange(0, 2147483647)][int]$MaxCalls = 0,
  [ValidateRange(0, 2147483647)][int]$OutputTokenBudget = 0,
  [ValidateRange(0, 2147483647)][int]$InputTokenEstimateBudget = 0,
  [ValidateRange(1, 128000)][int]$PerCallOutputTokens = 2048,
  [ValidateRange(0, 2147483647)][int]$SamplePages = 3,
  [int]$Seed = 0,
  [string[]]$ReviewTask = @(),
  [ValidateRange(1, 2147483647)][int[]]$ReviewPage = @(),
  [ValidateRange(1, 2147483647)][int[]]$ReviewBoundary = @(),
  [switch]$TextScreen,
  [switch]$NoTextScreen,
  [ValidateSet('', 'nous', 'openai_compat', 'ollama')][string]$ScreenProvider = '',
  [string]$ScreenModel = '',
  [ValidateRange(0, 1000)][int]$ScreenMaxCandidates = 200,
  [ValidateSet('', 'high', 'medium')][string]$ScreenMinConfidence = '',
  [ValidateRange(1, 8)][int]$MaxWorkers = 3,
  [switch]$NoGlobalToc,
  [switch]$NoPunctuationNormalize,
  [switch]$MarkdownOnly,
  [string]$ManualDecisions,
  [string]$EngineDir = '',
  [string]$VenvDir = '',
  [string]$Python = '',
  [switch]$DryRun
)

if ($Help) { Get-Help $PSCommandPath -Detailed; exit 0 }
$ErrorActionPreference = 'Stop'
if (-not $EngineDir) {
  $EngineDir = if ($env:PDF2EPUB_ENGINE) { $env:PDF2EPUB_ENGINE } else { Split-Path $PSScriptRoot -Parent }
}
$EngineDir = (Resolve-Path -LiteralPath $EngineDir).Path
if (-not (Test-Path -LiteralPath (Join-Path $EngineDir "engine\$EngineVersion\__main__.py") -PathType Leaf)) {
  throw "$EngineVersion 引擎不存在: $EngineDir"
}
if ($EngineVersion -eq 'v050' -and -not $Review) { $Review = 'offline' }
if ($EngineVersion -eq 'v050' -and $Review -ne 'offline') { throw 'v050 兼容入口请使用 -Review offline。' }
if ($TextScreen -and $NoTextScreen) { throw '-TextScreen 与 -NoTextScreen 不能同时指定。' }
$configPath = if ($ReviewConfig) { (Resolve-Path -LiteralPath $ReviewConfig).Path } else { Join-Path $EngineDir 'review_config.json' }
if ($Review -ne 'offline') {
  $reviewSettings = Get-Content -LiteralPath $configPath -Raw -Encoding UTF8 | ConvertFrom-Json
  $selectedReview = if ($Review) { $Review } else { $reviewSettings.provider }
  if ($selectedReview -eq 'nous' -and ($reviewSettings.provider -ne 'nous' -or $reviewSettings.external.enabled -ne $true -or
      $reviewSettings.external.max_calls -le 0 -or $reviewSettings.external.output_token_budget -le 0)) {
    throw '外部复核未启用：请手动在 review_config.json 设置 provider=nous、external.enabled=true 和正数外部预算。'
  }
  if ($selectedReview -eq 'openai_compat' -and ($reviewSettings.provider -ne 'openai_compat' -or $null -eq $reviewSettings.openai_compat -or
      ($reviewSettings.openai_compat.PSObject.Properties.Name -contains 'enabled' -and $reviewSettings.openai_compat.enabled -ne $true) -or
      $reviewSettings.openai_compat.max_calls -le 0 -or $reviewSettings.openai_compat.output_token_budget -le 0)) {
    throw 'OpenAI 兼容复核未启用：请手动在配置文件中设置 provider=openai_compat、有效 openai_compat 节与正数预算。'
  }
  if ($selectedReview -in @('nous', 'openai_compat')) {
    $sectionName = if ($selectedReview -eq 'nous') { 'external' } else { 'openai_compat' }
    foreach ($budgetPair in @(@('MaxCalls', 'max_calls'), @('OutputTokenBudget', 'output_token_budget'), @('PerCallOutputTokens', 'per_call_output_tokens'))) {
      if ($PSBoundParameters.ContainsKey($budgetPair[0]) -and $PSBoundParameters[$budgetPair[0]] -gt $reviewSettings.$sectionName.($budgetPair[1])) {
        throw "$($budgetPair[0]) 超过配置文件中的外部预算；请先手动修改配置文件授权。"
      }
    }
  }
}
if (-not $VenvDir) {
  $projectVenv = Join-Path $EngineDir '.venv'
  $VenvDir = if ($env:MINERU_VENV) { $env:MINERU_VENV } elseif (Test-Path -LiteralPath (Join-Path $projectVenv 'Scripts\python.exe') -PathType Leaf) {
    $projectVenv
  } else { Join-Path $env:USERPROFILE 'mineru-venv' }
}
$VenvPy = if ($Python) { $Python } else { Join-Path $VenvDir 'Scripts\python.exe' }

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
  $OutDir = Join-Path (Split-Path $sourcePath -Parent) ($outputName + '-' + $EngineVersion)
}
if (-not [IO.Path]::IsPathRooted($OutDir)) { $OutDir = Join-Path (Get-Location).Path $OutDir }
$OutDir = [IO.Path]::GetFullPath($OutDir)

$argvList = @('-m', 'engine', '--engine', $EngineVersion, '--title', $Title, '--outdir', $OutDir,
              '--sample-pages', "$SamplePages", '--seed', "$Seed")
if ($Review) { $argvList += @('--review', $Review) }
if ($ReviewConfig -and $EngineVersion -eq 'v060') { $argvList += @('--review-config', $configPath) }
if ($EngineVersion -eq 'v060') {
  if ($TextScreen) { $argvList += '--text-screen' }
  if ($NoTextScreen) { $argvList += '--no-text-screen' }
  if ($ScreenProvider) { $argvList += @('--screen-provider', $ScreenProvider) }
  if ($ScreenModel.Trim()) { $argvList += @('--screen-model', $ScreenModel) }
  if ($PSBoundParameters.ContainsKey('ScreenMaxCandidates')) { $argvList += @('--screen-max-candidates', "$ScreenMaxCandidates") }
  if ($ScreenMinConfidence) { $argvList += @('--screen-min-confidence', $ScreenMinConfidence) }
  if ($PSBoundParameters.ContainsKey('MaxWorkers')) { $argvList += @('--max-workers', "$MaxWorkers") }
  if ($NoGlobalToc) { $argvList += '--no-global-toc' }
  if ($NoPunctuationNormalize) { $argvList += '--no-punctuation-normalize' }
}
if ($InputFolder) { $argvList += @('--input', $InputFolder) }
if ($Pdf) { $argvList += @('--pdf', $Pdf) }
if ($Author) { $argvList += @('--author', $Author) }
if ($MarkdownOnly) { $argvList += '--markdown-only' }
foreach ($taskId in $ReviewTask) { $argvList += @('--review-task', $taskId) }
foreach ($pageNumber in $ReviewPage) { $argvList += @('--review-page', "$pageNumber") }
foreach ($pageNumber in $ReviewBoundary) { $argvList += @('--review-boundary', "$pageNumber") }
if ($ManualDecisions) { $argvList += @('--manual-decisions', (Resolve-Path -LiteralPath $ManualDecisions).Path) }
if ($Review -ne 'offline') {
  if ($PSBoundParameters.ContainsKey('MaxCalls')) { $argvList += @('--max-calls', "$MaxCalls") }
  if ($PSBoundParameters.ContainsKey('OutputTokenBudget')) { $argvList += @('--output-token-budget', "$OutputTokenBudget") }
  if ($PSBoundParameters.ContainsKey('PerCallOutputTokens')) { $argvList += @('--per-call-output-tokens', "$PerCallOutputTokens") }
  if ($Model.Trim()) { $argvList += @('--model', $Model) }
  if ($HermesRoot) { $argvList += @('--hermes-root', $HermesRoot) }
  if ($HermesPython) { $argvList += @('--hermes-python', $HermesPython) }
  if ($InputTokenEstimateBudget -gt 0) { $argvList += @('--input-token-estimate-budget', "$InputTokenEstimateBudget") }
}
if ($DryRun) {
  [pscustomobject]@{ executable = $VenvPy; arguments = $argvList; working_directory = $EngineDir } | ConvertTo-Json -Depth 4
  exit 0
}
if (-not (Test-Path -LiteralPath $VenvPy -PathType Leaf)) { throw "Python 不存在: $VenvPy；请用 -VenvDir 指定已安装依赖的环境。" }

# Existing venv launchers can point at a removed base interpreter.
& $VenvPy --version
if ($LASTEXITCODE -ne 0) { throw "Python 无法运行: $VenvPy；请重建虚拟环境或用 -Python 指定可用解释器。" }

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
  $receiptPath = Join-Path $OutDir 'job.json'
  if (Test-Path -LiteralPath $receiptPath -PathType Leaf) {
    $receipt = Get-Content -LiteralPath $receiptPath -Raw -Encoding UTF8 | ConvertFrom-Json
    $pendingCount = @($receipt.pending_review).Count
    if ($null -ne $receipt.costs.model_calls) {
      Write-Host "[result] status=$($receipt.status); pending=$pendingCount; new_model_calls=$($receipt.costs.new_model_calls); model_calls=$($receipt.costs.model_calls); local_model_calls=$($receipt.costs.local_model_calls); external_api_calls=$($receipt.costs.external_api_calls)"
    } else {
      Write-Host "[result] status=$($receipt.status); pending=$pendingCount; new_api_calls=$($receipt.costs.new_project_api_calls); recorded_api_calls=$($receipt.costs.project_api_calls)"
    }
    Write-Host "[done] Markdown -> $($receipt.outputs.markdown)"
    if ($receipt.outputs.epub) { Write-Host "[done] EPUB -> $($receipt.outputs.epub)" }
    Write-Host "转换报告 -> $receiptPath"
    if ($receipt.review_summary) {
      $findings = $receipt.review_summary
      Write-Host "[提示] 原始=$($findings.raw_count)；当前未决=$($findings.active_count)；已由其他任务处理=$($findings.counts.resolved_elsewhere)；重复提示=$($findings.counts.duplicate_notice)；大模型回答被拒=$($findings.counts.model_rejected)（包含在未决中）。提示数不等于错误数。"
      Write-Host "逐项说明 -> $($receipt.review_report.markdown)"
    }
  }
  Write-Host '[i] 请查看 job.json 的 pending_review；生成文件与封装通过不代表全文逐字核验。'
} else {
  Write-Host "[X] 引擎退出码 $rc；请查看日志和 job.json。" -ForegroundColor Red
}
exit $rc
