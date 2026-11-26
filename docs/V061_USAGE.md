# v0.6.1：默认本地视觉复核

> 当前发布为 [0.6.3](V063_RELEASE.md)。下述配置示例源自 0.6.1；当前调度与预算见[日常运行约定](V063_RUNTIME_CONTRACT.md)。

入口仍为 `python -m engine`，实现包仍叫 `engine.v060`，报告版本是 `0.6.1`。这是现有管线的局部修正：补回本地视觉后端，并让程序自行发现块内段落疑点与识别区域外的疑似漏行，没有复制整套引擎或恢复旧多级裁判链。

## 最小准备

使用可用的 Python 3.11/3.12 环境安装 `requirements.txt`，安装 Pandoc ≥3.6.4。GUI 另外需要 `gradio`。只有原始 PDF 时还需独立配置本地 MinerU；已有解析目录直接复用，不重复 OCR。

启动 Ollama，确认 `ollama list` 中有 `qwen2.5vl:7b`。首次下载模型由用户显式执行 `ollama pull qwen2.5vl:7b`；程序不会自动下载、启动其他模型或在本地失败时切到云端。默认服务地址 `http://127.0.0.1:11434`，只允许本机回环地址以及本地模型。

```powershell
python -m engine --input 'D:\Books\parsed-book' --pdf 'D:\Books\book.pdf' --title '书名'
# 原始 PDF 尚未解析：
python -m engine --pdf 'D:\Books\book.pdf' --title '书名'
# PowerShell 共用同一配置，必要时明确指定有效解释器：
.\scripts\pdf-to-epub.ps1 -InputFolder 'D:\Books\parsed-book' -Python '.\.venv\Scripts\python.exe'
# 关闭模型，保留待办：
python -m engine --input 'D:\Books\parsed-book' --review offline
```

原始解析目录与输出目录不能互相包含。默认输出后缀保留 `-v060` 以兼容入口；比较版本时建议显式给新目录 `--outdir 'D:\Books\book-v061'`。旧版本作业不能当作新配置的兼容缓存。

## 本地配置

仓库 `review_config.json` 默认 `provider=ollama`。`ollama` 对象指定模型、地址、上下文、超时和驻留时间；`local_budget` 限制请求及输出。默认每书最多64次、每次2048输出 tokens、总预留131072，并非强制发满64次。

默认仅复核中、高优先级疑点及3个未报警抽样页（种子0），低优先级提示仍在报告中。局部任务发送定位图，抽样或无解析页发送完整页图。输出有效才应用精确修改；无效、不确定、超时和中断保留待办，无隐藏重试。

日常入口会先用本地像素运算对照原图与 MinerU 块坐标，登记三类具体候选：原文换行附近有明显缩进、已识别区域外有疑似文字行、已有页边疑点且页面包含实质内容。候选清单保存为作业 artifacts 中的 `visual-candidates.json`。它不是第二次整书 OCR，也不调用大模型重读所有页面；只把候选交给预算内的大模型复核。没有候选不等于原图全部正确。

本地模型每次只判断一个候选：是否分段、裁图里是什么文字、或指定文字是否为页眉页码。来源编号、位置、原文锚点由程序填写并校验。索引中未完的数字列表/范围及悬挂缩进可触发程序的续接规则，原始模型回答和规则依据分别保留，不把程序判断伪装成模型意见。对有相邻页眉版式与分隔横线证据的候选，模型只确认横线上下位置。

这些小任务的实际上下文至多4096、输出至多512 tokens（仍受更小的用户上限限制），预算账本按原预留上限保守计数。通用抽样/复杂任务保留原配置。收到本地服务错误或空响应后，本次运行停止剩余未缓存模型请求并保留待办；不会自动重启、重试或换外部服务。

`ollama.image_max_edge` 默认1600：长边超过此值时按比例缩小。新增候选裁图会从原 PDF 以适合局部阅读的倍率渲染（最高8倍，目标长边约768），再受1600上限限制；普通任务保留原渲染方式。原始 PDF 不改动，账本保存实际发送的 PNG、尺寸和原页坐标。它限制视觉编码开销，不保证所有小字可读；需要更高分辨率时手动调高，并使用独立输出目录重新评估成本与质量。模型无法确定时应保留待办。

CLI 的 `--max-calls`、`--per-call-output-tokens`、`--output-token-budget` 可调整本地上限。`--sample-pages`、`--seed` 控制抽样；`--review-task` 限定任务，`--review-page` / `--review-boundary` 显式增补范围。发现系统性问题只生成扩检建议，不自动扩大范围。

## 手动启用外部模型

复制 `review_config.json` 为私有的 `review_config.local.json`，手动修改以下字段，其余字段保留：

```json
{
  "provider": "nous",
  "external": {
    "enabled": true,
    "model": "openai/gpt-6.1-sol",
    "max_calls": 3,
    "per_call_output_tokens": 2048,
    "output_token_budget": 6144,
    "input_token_estimate_budget": 40000,
    "hermes_root": null,
    "hermes_python": null
  }
}
```

随后通过 `--review-config review_config.local.json` 运行，或在GUI/PowerShell指定此文件。此处数字只展示配置格式，不代表本次开发获得外部调用授权。需要已配置的 Nous/Hermes 身份；配置中不写密钥。文件中 `external.enabled=true`、`provider=nous` 和正数预算缺一不可。单独 `--review nous`、旧凭证、本地错误均不能启用外部请求；外部CLI预算只能缩小文件上限。

这是选择后端，不会在本地作业中自动追加外部二次判断。更换后端需独立输出目录，旧本地结论不能冒充外部模型观察。

## 结果、恢复与成本

实际 EPUB/Markdown 路径以 `job.json.outputs` 为准。每次尝试保存在独立 `attempts/` 目录，原始模型请求和回答、异常、来源修改及待审范围可追溯。模型身份包含权重摘要、Ollama版本和生成参数；权重变化会拒绝继续复用。

同输入、配置和实现重跑会复验并复用已完成任务。既往失败或结果不明的尝试不自动重发。`--resume-implementation-update` 是受限的旧响应重放，禁止新增推理，不能扩大预算或改变原图、模型和提示合同。

- `model_calls` / `local_model_calls` / `external_api_calls` 分列模型请求总数、本地模型和外部请求；`new_*` 是本次新增量。
- `known_tokens`、`unknown_usage_calls`、`request_duration_seconds` 保留失败消耗；未知不等于零。
- 历史字段 `project_api_calls` 含本地请求；判断外部调用应使用 `external_api_calls`。
- 本地外部API费用为0，硬件、耗电及会话审阅成本仍另记。

`complete_with_review_pending` 是已输出、仍有待办；`package_verified` 仅表示机械封装检查通过。新默认自动结果、历史无模型规则结果、会话 AI 修好的历史成品分别评价。原图抽查和两书结果不会成为其他书的全文正确承诺。

## 本机验证环境与已知限制

本次使用项目 `.venv` 的 Python 3.12.14、PyMuPDF 1.28.2、Pillow 12.3.0、markdown-it-py 4.2.0、Pandoc 3.6.4；Ollama 0.35.1，RTX 4060 Ti 8GB，`qwen2.5vl:7b` Q4_K_M。旧 `mineru-venv` 的解释器路径已失效，本次复用解析输入，不证明新 OCR 环境可用。新电脑须另行验证 MinerU；GUI 的 Gradio 也是额外依赖。

本机首次 CUDA 13 模型加载失败，保留了未知用量尝试。使用安装包自带 CUDA 12 后端启动后成功；本次没有改全局环境或下载模型。若本机再次遇到同一错误，可退出旧 Ollama 服务后，在单独 PowerShell 中运行下列命令（路径按实际安装修改）：

```powershell
$env:OLLAMA_NO_CLOUD = '1'
$env:OLLAMA_MODELS = 'D:\OllamaModels'
$env:OLLAMA_HOST = '127.0.0.1:11434'
$env:OLLAMA_LLM_LIBRARY = 'cuda_v12'
& "$env:LOCALAPPDATA\Programs\Ollama\ollama.exe" serve
```

这只是本机已验证的启动方法，并非所有显卡都必须指定 CUDA 12。预检时服务未启动或模型不可用，项目报错退出；运行中服务异常则保留已完成工作和待办，均不切换外部后端。最新两书效果及完整失败成本见 [自主能力验收](V061_AUTONOMOUS_ACCEPTANCE.md)，后端迁移首轮记录见 [历史验收](V061_ACCEPTANCE.md)。
