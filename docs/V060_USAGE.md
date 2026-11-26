# v0.6.0 使用说明

> 本文保留 0.6.0 历史行为。当前 0.6.1 默认使用本地 Ollama，外部调用须手动修改配置；请使用 [0.6.1 使用说明](V061_USAGE.md)。

日常入口为 `python -m engine`（默认 v060）；`python -m engine.v060`、GUI 和 PowerShell 启动器使用同一流程。保留 `MinerU 初稿 → 本地整理与异常检测 → 定向复核及抽检 → 精确修改 → EPUB 检查` 主线，复用 v050 的输入、预算、恢复及导出能力。三个已验证的本地处理项默认启用，日常运行不要求用户提供验收契约或手写修复清单。

质量范围和剩余边界见 [独立验收](V060_ACCEPTANCE.md)，各阶段为何保留或拒绝见 [决策记录](V060_DECISIONS.md)。纯本地结果、程序运行时模型结果、会话 AI 介入后的结果分别记录。此前“人工修复”指会话代理看图后制作证据，不是用户动手修书，也不是已经接入日常程序的自动能力。版本号、任务清零和包检查通过均不代表全文核验。

## 使用已有 MinerU 初稿

以下为本机 PowerShell 示例；在项目根目录执行，选择一个新的输出目录。它不启动新 OCR 或外部复核：

```powershell
& 'C:\Users\29698\mineru-venv\Scripts\python.exe' -B -m engine `
  --input 'D:\Documents\pdf-to-epub\runs\v040-20261014\original-inputs\读书的方法与艺术' `
  --outdir 'D:\Documents\pdf-to-epub\runs\v060-local-demo-art' `
  --title '读书的方法与艺术' `
  --review offline --sample-pages 3 --seed 5019
```

省略书名时从输入文件/目录取名；省略输出目录时使用输入旁的同名 `-v060` 目录。只有 PDF 时用 `--pdf 'D:\Books\book.pdf'`，程序先接入 MinerU。GUI 用 `python gui.py` 启动；PowerShell 用 `.\scripts\pdf-to-epub.ps1 -InputFolder 'D:\Books\parsed-book'`。显式 `python -m engine --engine v050 ...` 可运行旧流程。

默认 `--passes ordinal_headings,sparse_furniture,printed_toc`，分别处理同族小标题、稀疏页家具和印刷目录。`--passes none` 保留实验基线；`--contract` 仍可指定固定实验判据，日常省略时使用仓库自带的 [运行约定](V060_RUNTIME_CONTRACT.md)。`--sample-pages` 默认 3，在离线模式建立抽检待办，不会自行调用模型。固定两书样本的验收结论不自动适用于其他书。

最终路径读取输出目录的 `job.json.outputs`。每次尝试的计划、来源台账和成品保留在 `attempts/NNNNNN-artifacts`，旧尝试不会被新成品覆盖。`complete_with_review_pending` 表示仍有复核待办；`complete` 也只表示此工作流队列完成，不能替代原图质量判断。

## 运行时定向复核

外部复核默认关闭。需要它时显式选择服务并给预算，例如：

```powershell
python -m engine --input 'D:\Books\parsed-book' --outdir 'D:\Books\book-v060-reviewed' `
  --review nous --max-calls 3 --per-call-output-tokens 4096 `
  --output-token-budget 12288 --input-token-estimate-budget 60000
```

此命令是使用示例，不是本会话的新调用授权。程序按告警和抽检队列在预算内复核，模型可以返回短字修正、家具省略、来源块内部的段界和缺源短行。它引用已发送原图与原文字面锚，程序计算位置、验证冲突及证据，再生成实际 EPUB；所有操作共用同一份预算。缺源观察仅限本次图像范围内有限行，不启动整页重新转录。运行时证据由程序保存，用户无需先写 `--layout-decisions` 或 `--augmentation` 文件。

`--review-page 207` 可明确提出一个 PDF 物理页；`--review-boundary 207` 提出 207→208 页正文边界。先离线生成计划，再用重复的 `--review-task TASK_ID` 限定允许的新请求。显式指定页面与程序自己发现问题分别记账；低置信候选、预算不足、无有效锚或模型不确定时保留待办。未报警页抽检发现系统性问题只提出扩大范围建议，不自动扩页。

实际修复与调用记录在 `job.json` 的 `runtime_evidence_summary`、`runtime_artifacts`、`stages.review` 和 `costs`。`runtime_model` 指程序实际收到的模型判断；模拟传输的验收单独标为 synthetic，不计真实模型质量。模型肯定确认已提名来源为页眉/页脚时，v060 默认将其移出阅读正文，并记录 `derived_policy`；模型明确返回 `omitted=false` 时尊重保留。这个政策不赋予普通正文、标题或目录删除权限。

## 兼容已有会话 AI 证据

- `--manual-decisions` 消费当前任务的明确决定。
- 复用历史 v050 原图证据须同时提供 `--legacy-dir`、`--legacy-manual` 和原 `--legacy-seed`。本次两书分别使用 `runs/v050-20261019/offline-closure-long` / `offline-closure-art`，映射为 `runs/v050-20261019/closure/final-long-manual.json` / `final-art-manual.json`，原 seed 均为 `5019`。它先按原输入和旧任务验证，再对新结果精确应用；过期、冲突或未决逐项登记。
- 已核漏行使用 `--augmentation` 和 `--augmentation-sha256` 成对提供。清单绑定原 PDF、父输入、图像证据、文字、插入双锚和续行关系。它生成独立派生来源，保持原始 MinerU 文件不变。新遗漏仍须独立发现并取得证据，程序不会凭语义补写。
- 已核块内分段使用 `--layout-decisions` 和 `--layout-decisions-sha256` 成对提供。清单绑定原 PDF、父输入、原 source ID/文字摘要/位置及原换行两侧的精确文字锚；只增加段落空白，不改原文字或拆来源。目标文字经复核改动、证据过期或位置不匹配时拒绝应用。它在脚注替换及重算后仍校验，效果属于 H/F，不是自动发现段界。

本次《革命》的四行清单为 `runs/v060-20261106/acceptance/manual-augmentation-four-lines.json`，SHA-256 为 `b02bf1f4dde0adf298875d1f3f6d9b3730942ec3dc6fec0eac510ce221a6ccff`。它仅适用于绑定的原输入，不能直接套用于其他书。

收尾使用的 p207 清单为 `runs/v060-20261106/closure/p207-layout-decisions.json`，SHA-256 为 `bdb25e07871aa68df0227acd2c1db0cadbb02d17b34b2f1dd35e05d5850a995b`。它把问答分段，保留提问脚注及下一页回答续文。p9 两处省略通过现有 `--manual-decisions runs/v060-20261106/closure/p9-manual-decisions.json` 消费，不在本地规则里硬编码书名、页码或文字。

`sparse_furniture` 现在会把证据不足的稀疏页家具候选列为 low 待审，不扩大自动删除或自动请求范围。`printed_toc` 不再将边缘家具候选“目录”当作真正目录标题。仅打开对应 pass 才启用其变化；`none` 保留原对照语义。

加入旧证据或补入清单后，请另选输出目录。纯本地结果 A、会话 AI 介入记录 H、含证据结果 F 分开保留。旧证据任务数、实际修改操作数和新增来源数含义不同；`current_review_origins`（兼容字段 `review_origins`）只统计当前复核阶段，整体介入情况应同时查看 `manual_evidence_summary` 中的历史证据与补入。以上参数用于旧结果复现或明确证据输入，普通新书流程不需要它们。

## 解析、费用及恢复边界

已有 `--input` 时复用初稿；省略它并明确提供 `--pdf` 时才进入 MinerU 接入。新解析及失败记录在独立调用回执中，未知资源用量保持未知。本轮验证使用已有输入，未实际重跑 MinerU。

启用 `--review nous` 必须同时给出正数 `--max-calls` 和 `--output-token-budget`；还可限定 `--review-task`、`--review-page`、`--review-boundary` 和输入 token 估算预算。页码为从 1 开始的 PDF 物理页。请求之前预留预算；失败、中断和未知用量保留在账本，不释放输出预留换取额外请求，没有隐藏重试。工程模拟验证与真实服务小试分别列在验收记录中。

相同输入、配置、实现及传输身份下可以恢复并复用已验证缓存。改变处理项、预算、证据或实现会改变身份，应使用独立目录；不要删除失败账本来规避预算。预算硬限制属于同作业账本，不是跨目录的账户总费用上限；新目录也必须把已有失败与中断开销计入整体成本。已有预算不自动授权追加请求，扩范围仍遵守项目约定。

如果只是升级本地实现，需要用已有模型观察重新生成成品，可在**原命令**末尾追加 `--resume-implementation-update`。此模式要求已有 `--input`；原输出目录、输入、契约、预算、模型及传输配置全部照旧。它只容许限定的 v050/v060 项目 Python 源码摘要变化，先保存旧 job、旧缓存和旧请求快照，再重验原始响应。它在请求前强制关闭模型回调，缓存缺失也只留下待办，不能重跑 OCR 或追加请求。旧成品和物理调用账本保留，`job.json.implementation_update_replay` 中的 `migration.path` 指向本地消费政策及实现变更回执。普通恢复仍使用严格身份校验；此开关不允许换输入、提高预算或伪装旧提示为新请求。

rc1 候选与失败产物位于 `runs/v060-20261106/experiments`，原 F4 保留。0.6.0 收尾成品由 `runs/v060-20261106/closure/round1/<书名>/final/job.json.outputs` 定位；同目录保留自动 A 及逐项介入阶段。完整成本记录分别列本地执行、失败返工、项目 API/OCR、历史解析和会话审阅；未知不计成零。该次调用的抽样参数为 3，区别于 F4 的 1，额外生成的范围外抽检仍待审，不作为新的已核样本。
