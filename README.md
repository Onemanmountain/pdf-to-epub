# pdf-to-epub

将扫描 PDF 转成可重排 Markdown / EPUB。**当前日常入口为 `python -m engine`（v0.6.4）。** MinerU 提供初稿，本地规则整理整书，Ollama 上的 `qwen2.5vl:7b` 默认完成定向视觉复核和抽检。GUI、PowerShell 和 `python -m engine.v060` 使用同一流程。外部模型必须手动编辑复核配置后才能启用。

当一小块 OCR 文字把同一短语重复许多遍时，程序会定位原图，交给本地大模型判断。确认是手写影印件后，EPUB 保留手稿的原始图像和图注，同时移除该区域误识别的文字和目录项。普通印刷或无法确定时，保留原文并记录未决疑点。[0.6.4 运行约定](docs/V064_RUNTIME_CONTRACT.md)

安装、默认模型预算和首次运行见下方快速开始。0.6.3 已将印刷页码与正文分离，并结合原图版面校验跨页段界和章内标题。固定两书 39 项逐项对照原图，上一轮正确的 30 项全部保留，9 项修正，两书仍共用 92 次本地大模型调用。适用范围、历史成本及可复现检查见 [0.6.3 验收说明](docs/V063_RELEASE.md)。

## 推荐流程

```text
PDF → MinerU 初稿、块坐标和图片
    → 本地页眉/标题/段落/脚注整理与异常检测
    → 本地 Qwen-VL：定向复核 + 未报警页抽样
    → 精确修改、Markdown / EPUB 封装与内容/资源检查
```

本地整理保留源块原文，记录布局处理和脚注配对。无法确定的内容保持可见并进入报告。默认不进行整书转录或全页双读，不添加文本否决模型，不自动下载模型或回退到外部服务。运行前请启动 Ollama 并确认指定模型已安装。

## 快速开始

需要 Python 环境中的项目依赖（见 `requirements.txt`）；生成 EPUB 还需要 Pandoc ≥ 3.6.4，路径可用 `PANDOC` 指定。GUI 另需 Gradio。**复用已有解析**不需要重新运行 MinerU；只有 PDF 时，先调用已安装的 `mineru-kit` 本地解析，运行耗时、显存和首次权重下载另计。已有初稿的离线运行时间不包含首轮 OCR。

在仓库根目录执行：

```powershell
# 推荐：复用已有解析。默认调用本机 Ollama 视觉模型。
python -m engine --input "D:\Books\parsed-book" --title "书名"

# 只有 PDF：先运行本地 MinerU 生成解析。
python -m engine --pdf "D:\Books\book.pdf" --title "书名"

# PowerShell 启动器：相同流程，不自动启动 Ollama。
.\scripts\pdf-to-epub.ps1 -InputFolder "D:\Books\parsed-book" -Title "书名"

# GUI：输入已有解析目录或 PDF，默认跟随本地复核配置。
python gui.py

# 查看全部参数。
python -m engine --help
```

已有解析目录应包含 `markdown.md`、`middle_json.json` 及其图片资源，也支持它们位于 `extracted` 子目录。原 PDF 可放在该目录或用 `--pdf` 指定。输出目录必须与原始解析目录分开，不能互相包含。CLI/PowerShell/GUI 留空输出目录时使用输入旁的同名 `-v060` 目录；书名可从输入名称取得。不需要书籍专用契约或修复清单。

暂不生成 EPUB 时加 `--markdown-only`。没有输入参数运行 PowerShell 启动器会交互询问路径；`-DryRun` 只显示将执行的参数。

## 本地默认与外部配置

仓库的 `review_config.json` 默认选择 `ollama`，使用本机已安装模型。`--review offline` 可明确关闭视觉模型，仅整理并保留待办。本地大模型按优先级处理尚未解决的候选，并抽检 3 个未报警页。低优先级疑点也进入默认队列，共用每书预算。两书 39 项原图与成品对照见[最终验收](docs/V063_RELEASE.md)。

启用外部复核必须手动编辑配置文件：将 `provider` 改为 `nous`，将 `external.enabled` 改为 `true`，并在文件中设置正数调用和输出预算。可以复制该文件为私有的 `review_config.local.json`，通过 `--review-config` 指定。单独传 `--review nous` 或已有外部凭证都不能绕过配置许可。完整配置见 [0.6.1 使用说明](docs/V061_USAGE.md)。

```powershell
python -m engine --input "D:\Books\parsed-book" --review-config "review_config.local.json"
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
| `--model` | 覆盖当前已许可后端的模型；默认本地 `qwen2.5vl:7b` |
| `--review-config` | 手动编写的复核配置；默认仓库的 `review_config.json` |

当前外部适配器使用已配置的 Nous/Hermes 环境；需要时可用 `--hermes-root` 和 `--hermes-python` 指定。旧 `config.local.yaml` 中存在凭证不会自动启用外部复核。请求会发送对应原页图像和定位上下文；短字修正、家具省略、块内分段、缺源短行共享同一份请求预算。

`job.json.costs` 分列 `local_model_calls`、`external_api_calls` 和模型耗时。本地请求的外部 API 费用为零，但显卡、耗时及审阅成本不视为零。历史字段 `project_api_calls` 保留为所有复核模型请求的累计数，包含本地调用，不再用它判断外部费用。

达到预算、模型不确定或发现需要扩大检查的系统性问题时，程序记录待办/扩大复核建议，保留未核准原文。扩大范围需要明确授权及足够预算。使用同一输入、书名、作者和输出目录重跑，可复用兼容的已完成复核单元；输入、协议、模型、人工证据或相关内容变化可能使缓存失效。使用人工决定文件时，恢复仍须提供同一文件。未知 usage 不记为零费用。

扩检可先在离线模式使用 `--review-page 52` 或 `--review-boundary 71` 生成具体任务；后者检查第 71→72 页的相邻正文。新增任务不会提高调用预算，也不删除原有计划；如只允许本次选定任务发起新请求，使用其任务 ID 配合 `--review-task` 限定范围。跨越标题、未配对脚注等结构的边界会被拒绝，须先复核相关页面。

显式页和边界范围按原始输入身份保存在同一复核目录，恢复时累计保留；省略旧参数不会撤回已确认结果。整页请求覆盖完整原图，同目标已有任务会升级图像范围，避免重复请求；旧裁图缓存不会充当整页复核证据。

## 输出与验收状态

主要文件：

- `job.json.outputs`：本次实际成品路径；GUI 同样从这里显示下载文件。
- `attempts/NNNNNN-artifacts/output/book.md`、`book.epub`：每次尝试独立保存的阅读文件。
- 同一 `output` 下的 `book.sources.json`、`navigation.json`、`checks.json`：来源、导航和成品检查。
- 每次尝试下的 `automatic-plan.json`、`final-plan.json`：本地与最终处理计划。
- `review/`：复核任务、请求记录、预算与检查点。
- `job.json`：运行状态、用量、待复核项和输出路径。

`complete_with_review_pending` 表示文件已生成，但仍有复核未完成；`package_verified` 只说明已执行的封装检查通过。它们都不代表全文逐字对照原图完成。离线输出及抽样复核无法保证发现全部 OCR 错误。当前也不把亚马逊服务器转换算作已验证能力。

## 历史入口与基线

新转换统一使用 `engine.v060`。`python -m engine --engine v050 ...` 或 `python -m engine.v050 ...` 保留旧版显式入口。以下代码和材料用于历史对照、证据复验及兼容：

- `engine.pipeline`：v0.3.x 的侦察、校验与仲裁管线。
- `engine.book_rebuild`：v0.4.0 全页双读及逐差异授权管线。
- [v0.4.0 架构与历史用量](docs/architecture-v0.4.0.html)、[历史验收记录](docs/V040_ACCEPTANCE.md)。
- [v0.5.0 实现约定与验收边界](docs/V050_PLAN.md)、[历史更新记录](CHANGELOG.md)。

历史 v0.5.0 的详细结果见 [架构](docs/V050_ARCHITECTURE.md)、[原图对照与质量验收](docs/V050_ACCEPTANCE.md)、[调用与耗时记录](docs/V050_COST.md)。

旧版测试与书籍验收结论只适用于对应版本，不自动迁移为新版本的质量证明。历史输入、成品和运行证据保留。

## 版权与许可

仓库不提交书籍内容；转换输入和产物应遵守原书版权。

MIT © 2026 Onemanmountain
