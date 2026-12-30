# pdf-to-epub

[![License: MITNC-1.1](https://img.shields.io/badge/License-MITNC--1.1-red.svg)](LICENSE)

将扫描版中文 PDF（Portable Document Format，便携式文档格式）转换为结构清晰、适合电子墨水屏与移动端阅读的重排 Markdown 与 EPUB（Electronic Publication，电子出版物）。**当前日常统一入口为 `python -m engine`（v0.6.8）**，命令行、Gradio 图形界面（`gui.py`）与 PowerShell 启动器（`scripts\pdf-to-epub.ps1`）共用同一执行引擎。

系统以“MinerU 初稿 + 确定性版面整理 + 视觉大模型原图核验”为主线，支持**本机 Ollama 零费用后端**与**标准 OpenAI 兼容接口（`openai_compat`）**两种平级后端；所有正文文字修订均须对照原 PDF 图像确认，纯文本大模型仅用于全书目录规划与异常定位筛查，不凭语义猜测直接修改正文文字。

---

## 核心处理流程

```text
PDF -> MinerU 本地解析（初稿文本、坐标与插图）
    -> 确定性规则整理（页眉/页脚/页码与插图后孤立页码过滤、中文正文半角标点规整、脚注配对、跨页续段压缩）
    -> [可选，云端后端开启] 全书目录层级规划（结合印刷目录页与候选标题统一裁定章节树）
    -> 原图局部视觉复核（页边条带裁切页标注、空白页去噪跳过、居中数字小节召回、手写影印件保真留图）
    -> [可选，云端视觉开启] 全书轻量文本异常筛查 + 原图微裁片无先验盲读双核验
    -> Markdown / EPUB 打包与包结构/正文/导航三项校验
```

---

## 三种运行模式与快速开始

### 前置依赖
- Python 虚拟环境及项目依赖（见 `requirements.txt`）；
- Pandoc >= 3.6.4（引擎自动探测本机安装位置，亦可通过环境变量 `PANDOC` 指定）；
- 仅在传入 `--pdf` 从头解析时需要已安装的 `mineru-kit`；已有 MinerU 解析目录可直接复用；
- 图形界面另需安装 `gradio`（可直接运行 `pip install -r requirements-gui.txt`）。

### 1. 本机 Ollama 零费用模式（默认）

仓库自带的 `review_config.json` 默认启用本机 Ollama（`qwen2.5vl:7b`），图像与文本全部留在本机，不触发外部网络请求（运行前需先启动 Ollama 服务并确认目标视觉模型已拉取）：

```powershell
# 复用已有 MinerU 解析目录（包含 markdown.md、middle_json.json 与图片资源，或位于 extracted 子目录）
python -m engine --input "D:\Books\parsed-book" --title "书名"

# 直接从原始 PDF 启动（先调用本地 MinerU 解析）
python -m engine --pdf "D:\Books\book.pdf" --title "书名"

# PowerShell 与 Gradio 图形界面入口（图形界面可直接选择 PDF 并在线填写云端接口与密钥）
.\scripts\pdf-to-epub.ps1 -InputFolder "D:\Books\parsed-book" -Title "书名"
python gui.py
```

### 2. 标准 OpenAI 兼容接口模式（`openai_compat`，推荐质量方案）

在配备视觉大模型与轻量文本大模型的云端 OpenAI 兼容接口上，可一次性启用“全书目录层级规划 + 高并发持久连接视觉复核 + 全书文本异常筛查与原图盲读双核验”：

1. 复制公开模板 [review_config.openai_compat.example.json](review_config.openai_compat.example.json) 为本地私有配置文件 `review_config.local.json`（已被 `.gitignore` 忽略，绝不会提交入库）；
2. 按实际服务商填入 `base_url`、`model`、`text_model` 与鉴权环境变量名（`api_key_env`，例如 `OPENAI_API_KEY`）；
3. 设置好对应环境变量后指定 `--review-config` 运行：

```powershell
$env:OPENAI_API_KEY = "sk-..."
python -m engine --input "D:\Books\parsed-book" --pdf "D:\Books\book.pdf" --title "书名" --review-config "review_config.local.json"
```

也可以通过 PowerShell 启动器使用相同配置：

```powershell
.\scripts\pdf-to-epub.ps1 -InputFolder "D:\Books\parsed-book" -Pdf "D:\Books\book.pdf" -Title "书名" -ReviewConfig "review_config.local.json"
```

详细配置字段、模型分工建议与传输安全机制见 [云端与本地后端配置说明](docs/CLOUD_CONFIG.md)。

### 3. 纯离线确定性模式（不调用任何大模型）

```powershell
python -m engine --input "D:\Books\parsed-book" --title "书名" --review offline
```

该模式仅执行确定性版面整理、标点规整并导出 Markdown / EPUB，全部未决视觉疑点均完整保留在报告中以便后续按需复核。

---

## 常用命令行参数

查看完整参数请运行 `python -m engine --help`。核心参数如下：

| 参数 | 说明 |
|---|---|
| `--input` / `--pdf` | 指定已有 MinerU 解析目录或原始 PDF；复用解析时建议同时提供 `--pdf` 以供视觉裁片对照 |
| `--outdir` | 独立输出目录（默认在输入目录旁创建 `-v060` 同名目录，不可与输入目录互相包含） |
| `--review` | 显式选择后端：`offline`、`ollama`、`openai_compat` 或 `nous`（云端后端须先在配置文件中启用） |
| `--review-config` | 指定复核配置 JSON（Portable JSON 文件；默认仓库 `review_config.json`） |
| `--model` | 覆盖当前已许可后端的视觉模型名称 |
| `--max-workers` | 视觉/筛查并发连接数，范围 1-8（云端默认 3，Ollama 建议 1） |
| `--no-global-toc` | 在云端模式下关闭全书目录层级全局规划 |
| `--no-punctuation-normalize` | 关闭中文正文半角标点规整 |
| `--text-screen` / `--no-text-screen` | 显式开启或关闭全书文本异常筛查（需启用云端视觉后端以完成原图确认） |
| `--screen-provider` / `--screen-model` | 指定文本异常筛查后端（`nous` / `openai_compat` / `ollama`）与模型 |
| `--screen-min-confidence` | 文本筛查送视觉核验的最低置信度：`high`（默认）或 `medium` |
| `--screen-max-candidates` | 触发熔断时的最大送核候选数（默认 200，超过时按全书阅读顺序均匀采样；传 `0` 表示不限制） |
| `--max-calls` / `--output-token-budget` | 复核最大请求数与输出词元总预算（命令行仅可收紧，不可突破配置文件批准上限） |
| `--per-call-output-tokens` | 单次复核预留输出上限（默认 2048，配置内可调整） |
| `--sample-pages` / `--seed` | 未报警页随机抽检页数（默认 3 页）与随机种子 |
| `--review-page` / `--review-boundary` | 追加指定 1 起始物理页或跨页段界进入复核计划，可重复指定 |
| `--review-task` | 按已生成任务编号限定本次仅执行的复核任务 |
| `--markdown-only` | 仅输出 Markdown 与来源账本，跳过 EPUB 打包 |

---

## 输出产物与运行账本

每次执行都会在 `--outdir` 下生成可审计的独立产物与成本记录：

- `job.json`：`outputs` 字段指向实际生效的输出文件路径；`costs` 字段分别统计常规复核、全书目录规划（`global_toc_*`）、文本异常筛查（`text_screen_*`）与微裁片视觉确认（`text_screen_vision_*`）的调用数、总词元与耗时，并区分 `local_model_calls` 与 `external_api_calls`。
- `attempts/NNNNNN-artifacts/output/book.md`、`book.epub`：最终阅读成品。
- `attempts/NNNNNN-artifacts/output/book.sources.json`、`navigation.json`、`checks.json`：文本块来源追溯账本、目录树结构与三项成品校验结果。
- `attempts/NNNNNN-artifacts/toc-plan.json`、`text-screen.json`、`visual-candidates.json`：全书目录裁定、文本异常筛查及盲读双核验回执、栅格版面候选清单元数据。
- `attempts/NNNNNN-artifacts/review-findings.md` / `.json`：未决复核项与扩大检查建议摘要。

> 说明：`package_verified=true` 仅代表生成的 EPUB 包结构、正文单元数量与导航链接通过机械一致性校验；`complete_with_review_pending` 表示成品已封装但存在预算受限或模型判为 `uncertain` 的待复核项，均不代表全书所有字符已逐字对照原图人工验收。

---

## 历史版本、测试与版权规范

- 兼容性：显式传 `--engine v050` 或运行 `python -m engine.v050` 保留早期 v0.5.0 流程；完整更新历史见 [CHANGELOG.md](CHANGELOG.md)，早期阶段资料与运行契约保存在 `docs/`。
- 离线单元测试：在已安装依赖的 Python 环境下运行 `python -B -X utf8 -m unittest discover -s tests -p "test_*.py"`（离线测试集不发起外部收费请求）。
- 版权与隐私约定：仓库配置 `.gitignore` 严格排除任何扫描 PDF、电子书成品、转换运行目录（`runs/`）以及包含私有凭证的配置文件（`review_config.local.json`、`config.local.yaml`）。

[MIT + No Capture License (MITNC-1.1)](LICENSE)（`LicenseRef-MITNC-1.1`，源码可用许可） © 2026 Onemanmountain
