# pdf-to-epub

将扫描 PDF 转成可重排 Markdown / EPUB。**当前推荐入口统一为 `python -m engine.v050`：MinerU 提供初稿，本地处理整书，外部模型只处理明确的复核任务。** GUI 与 PowerShell 启动器调用同一个入口，默认不创建外部复核客户端。

v0.5.0 已实现，并完成双书原图对照与实际 Markdown/EPUB 检查；此次两书的已知复核项已处理。53 个经原图判断的段界、目录、脚注和来源账检查通过。这些结果不构成新书质量等同或固定节省比例的承诺；合理但未报警的人名、数字及同形字识别错误可能留在初稿中。

**2026-10-23 复验发现结构回退：** 金克木《读书》的“其一”小标题退为普通正文，先前验收未检出。当前版本先保存为[冻结基线](docs/V050_BASELINE.md)，后续修复与比较另行记录；上述已完成检查不能覆盖这一漏检。

## 推荐流程

```text
PDF → MinerU 初稿、块坐标和图片
    → 本地页眉/标题/段落/脚注整理与异常检测
    → 定向复核队列 + 未报警页抽样
    → 可选：在明确预算内调用外部视觉模型
    → 精确修改、Markdown / EPUB 封装与内容/资源检查
```

本地整理保留源块原文，记录布局处理和脚注配对。无法确定的内容保持可见并进入报告。默认不进行整书外部转录或全页双读，也不启动 Ollama 或自动下载本地裁判模型。

## 快速开始

需要 Python 环境中的项目依赖（见 `requirements.txt`）；生成 EPUB 还需要 Pandoc ≥ 3.6.4，路径可用 `PANDOC` 指定。GUI 另需 Gradio。**复用已有解析**不需要重新运行 MinerU；只有 PDF 时，先调用已安装的 `mineru-kit` 本地解析，运行耗时、显存和首次权重下载另计。已有初稿的离线运行时间不包含首轮 OCR。

在仓库根目录执行：

```powershell
# 推荐：复用已有解析。默认 review=offline，不调用外部复核模型。
python -m engine.v050 --input "D:\Books\parsed-book" --outdir "D:\Books\book-v050" --title "书名"

# 只有 PDF：先运行本地 MinerU 生成解析。
python -m engine.v050 --pdf "D:\Books\book.pdf" --outdir "D:\Books\book-v050" --title "书名"

# PowerShell 启动器：相同流程，不自动启动 Ollama。
.\scripts\pdf-to-epub.ps1 -InputFolder "D:\Books\parsed-book" -Title "书名"

# GUI：输入已有解析目录或 PDF，默认只做本地整理。
python gui.py

# 查看全部参数。
python -m engine.v050 --help
```

已有解析目录应包含 `markdown.md`、`middle_json.json` 及其图片资源，也支持它们位于 `extracted` 子目录。原 PDF 可放在该目录或用 `--pdf` 指定。输出目录必须与原始解析目录分开，不能互相包含。PowerShell/GUI 留空输出目录时使用输入旁的同名 `-v050` 目录。

暂不生成 EPUB 时加 `--markdown-only`。没有输入参数运行 PowerShell 启动器会交互询问路径；`-DryRun` 只显示将执行的参数。

## 外部复核需要显式预算

离线运行只登记待复核任务和抽样页。只有明确选择 `--review nous`，并同时设置正数请求次数和输出 token 预算，才创建外部复核客户端：

```powershell
python -m engine.v050 --input "D:\Books\parsed-book" --outdir "D:\Books\book-v050" --title "书名" --review nous --max-calls 4 --output-token-budget 8192 --input-token-estimate-budget 40000
```

| 参数 | 含义 |
|---|---|
| `--max-calls` | 请求次数上限；失败与中断尝试也计入记录 |
| `--output-token-budget` | 输出 token 的总预留预算 |
| `--per-call-output-tokens` | 每次预留上限，默认 2048；总预算不足一次预留时不会发起请求 |
| `--input-token-estimate-budget` | 可选输入估算上限，含图像估算；不是实际费用硬上限 |
| `--sample-pages` / `--seed` | 未报警页抽样数量与可复现种子；默认 3 页 |
| `--review-task` | 按已生成复核计划的任务 ID 限定新请求；可重复指定 |
| `--review-page` | 把指定物理页加入复核计划，从 1 计数；可重复指定 |
| `--review-boundary` | 把第 N 页与 N+1 页之间的正文边界加入计划；可重复指定，已有预算仍生效 |
| `--model` | 外部复核模型标识；默认 `openai/gpt-6.1-sol` |

当前外部适配器使用已配置的 Nous/Hermes 环境；需要时可用 `--hermes-root` 和 `--hermes-python` 指定。旧 `config.local.yaml` 中存在凭证不会让 v0.5.0 自动启用外部复核。请求会发送对应原页图像和定位上下文。

达到预算、模型不确定或发现需要扩大检查的系统性问题时，程序记录待办/扩大复核建议，保留未核准原文。扩大范围需要明确授权及足够预算。使用同一输入、书名、作者和输出目录重跑，可复用兼容的已完成复核单元；输入、协议、模型、人工证据或相关内容变化可能使缓存失效。使用人工决定文件时，恢复仍须提供同一文件。未知 usage 不记为零费用。

扩检可先在离线模式使用 `--review-page 52` 或 `--review-boundary 71` 生成具体任务；后者检查第 71→72 页的相邻正文。新增任务不会提高调用预算，也不删除原有计划；如只允许本次选定任务发起新请求，使用其任务 ID 配合 `--review-task` 限定范围。跨越标题、未配对脚注等结构的边界会被拒绝，须先复核相关页面。

显式页和边界范围按原始输入身份保存在同一复核目录，恢复时累计保留；省略旧参数不会撤回已确认结果。整页请求覆盖完整原图，同目标已有任务会升级图像范围，避免重复请求；旧裁图缓存不会充当整页复核证据。

## 输出与验收状态

主要文件：

- `output/book.md`、`output/book.epub`：阅读文件及图片资源。
- `output/book.sources.json`：来源与消费记录；`output/navigation.json`：导航信息。
- `output/checks.json`：生成 EPUB 时的封装、内容和导航检查。
- `local-plan.json`、`final-plan.json`：本地处理与最终处理计划。
- `review/`：复核任务、请求记录、预算与检查点。
- `job.json`：运行状态、用量、待复核项和输出路径。

`complete_with_review_pending` 表示文件已生成，但仍有复核未完成；`package_verified` 只说明已执行的封装检查通过。它们都不代表全文逐字对照原图完成。离线输出及抽样复核无法保证发现全部 OCR 错误。当前也不把亚马逊服务器转换算作已验证能力。

## 历史入口与基线

新转换统一使用 `engine.v050`。以下代码和材料保留用于历史对照、证据复验及兼容，不再作为默认使用路径：

- `engine.pipeline`：v0.3.x 的侦察、校验与仲裁管线。
- `engine.book_rebuild`：v0.4.0 全页双读及逐差异授权管线。
- [v0.4.0 架构与历史用量](docs/architecture-v0.4.0.html)、[历史验收记录](docs/V040_ACCEPTANCE.md)。
- [v0.5.0 实现约定与验收边界](docs/V050_PLAN.md)、[历史更新记录](CHANGELOG.md)。

本轮详细结果见 [v0.5.0 架构](docs/V050_ARCHITECTURE.md)、[原图对照与质量验收](docs/V050_ACCEPTANCE.md)、[调用与耗时记录](docs/V050_COST.md)。

旧版测试与书籍验收结论只适用于对应版本，不自动迁移为 v0.5.0 的质量证明。历史输入、成品和运行证据保留。

## 版权与许可

仓库不提交书籍内容；转换输入和产物应遵守原书版权。

MIT © 2026 Onemanmountain
