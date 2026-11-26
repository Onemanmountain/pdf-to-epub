# v0.6.2：自主处理能力与可追溯问题报告

当前本地调度按优先级处理所有待判断疑点，沿用配置中的每书预算。目录疑点按补字后的候选范围复核，同一来源已经确认删除的页眉跳过重复调用。两书的普通入口结果、额外成本和剩余错误见[逐项验收](V062_LOCAL_QUEUE_AUDIT.md)。下文 11 月 15 日的范围描述为此前版本记录。

2026-11-15。日常命令仍为 `python -m engine`，实现包仍为 `engine.v060`。版本号、GUI 和 PowerShell 标识统一为 0.6.2；无需复制整套引擎目录。安装、Ollama/Qwen、预算、原始 PDF/MinerU 和手动外部后端配置继续使用 [配置说明](V061_USAGE.md)。默认本地大模型及调用范围没有改变。

0.6.2 承接 0.6.1 后期已完成的自主发现与修复能力，并补齐提示报告。两书已知18项的18/18是 [此前普通入口的原图验收结果](V061_AUTONOMOUS_ACCEPTANCE.md)，不是本次新增盲测或全文无误承诺。本次报告改造不修改转换内容，不重新请求本地或外部大模型，也不重新 OCR。

## Windows 本地服务启动补充（2026-11-22）

本机 Ollama 0.35.1、CUDA 12 后端、RTX 4060 Ti 的连续图片请求在 CUDA Graphs 加速路径上可重复触发进程崩溃。先退出已有 Ollama 服务，再从仓库根目录执行：

```powershell
.\scripts\start-local-ollama.ps1 -ModelsPath 'D:\OllamaModels'
```

该脚本用 `GGML_CUDA_DISABLE_GRAPHS=1` 启动本地服务，保留 GPU 推理及同一个模型；不缩图、不降低上下文、不调用外部服务。`ModelsPath` 应指向自己的已安装模型目录。默认安装路径和 CUDA 12 库可分别用 `-OllamaExe`、`-CudaLibrary` 指定；其他硬件/版本不能直接继承本机实验结论。

设置只作用于它启动的服务进程，不修改系统永久环境变量。端口已占用时脚本明确退出，不终止已有服务，也不宣称已有服务已经使用此设置。启动日志和设置存入 `runs/local-ollama/`。随后照常使用 `python -m engine`、GUI 或转换 PowerShell 启动器。单独重启常规 Ollama 应用不会自动继承此开关。故障证据、性能和成品对照见 [本轮诊断](V062_CUDA_DIAGNOSIS_20261122.md)。

## 日常报告

转换目录 `job.json` 中：

- `pending_review_raw`：原始提示完整保留，不删账。
- `pending_review`：排除有明确处理证据的旧提示和重复提示后，仍需关注的记录。原任务 ID、状态和原因保留，附加 `finding_id` 和 `category`。
- `review_summary`：原始条数、当前未决数、各状态数量；均不是已确认错误数。
- `review_report`：本次 artifacts 内 `review-findings.md` 与 `review-findings.json` 的路径。前者逐项给出物理页码、原文、原因及关联处理任务；后者供程序读取。

CLI、GUI、PowerShell 共用上述统计。转换阶段中的 `stages.review.pending_units` 保留当时任务队列数量，最终统计看 `review_summary.active_count`；前者不能冒充最终未决数。`complete_with_review_pending` 表示仍有未决提示；即使没有未决提示，`complete` 也不代表全文已按原图逐字验收。

只有同一来源有已接受、已应用的页眉页码删除记录，且最终计划仍保留删除，旧页眉页码提示才归入“已由其他任务处理”。同页抽样成功、同一来源出现过、提示消失，均不足以归档。目录页补入新来源后再次产生的提示可合并为范围完整的一条，完整条目仍为未决。失败或被拒的回答不能借此隐藏。

## 离线整理旧作业

旧作业回执及成品应保留原样。无需重跑整书，也不需要启动 Ollama：

```powershell
python -m engine.v060.reporting --attempt 'D:\Books\book-v061\attempts\000001.json' --outdir 'D:\Books\book-report-v062'
```

输出目录必须独立且为空。工具核对原回执中的文件哈希，输出注明原运行版本与报告工具版本。这个操作只重新整理报告，不把旧作业改标签成 0.6.2 新转换，也不宣称重新验证了模型或内容质量。

两书57项的完整清单和分类见 [提示审计](V062_PENDING_AUDIT.md)。后续真正修复未决内容时，仍应按照通用发现方法、原图证据、有限大模型预算和最终成品验收处理；不直接用这份已知页清单冒充自主发现能力。

跨页段落、本地大模型与版面判据的分歧、嵌入正文的印刷页码及新一轮两书成本，见[39 项原图与 EPUB 逐项核验](V062_PRINTED_LAYOUT_AUDIT.md)。
