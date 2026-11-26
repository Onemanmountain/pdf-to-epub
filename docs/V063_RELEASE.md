# 0.6.3 发布与验收

`python -m engine`、GUI 和 PowerShell 共用 `engine.v060`。版本号由作业回执的 `version` 字段给出。仓库根目录的 `review_config.json` 默认指向本机 Ollama 的 `qwen2.5vl:7b`，每书最多 64 次本地请求、至多抽检 3 个未报警页。原始 PDF 通过本地 MinerU 生成初稿，已有初稿可以直接复用。[运行约定](V063_RUNTIME_CONTRACT.md)

## 从干净检出开始

以下命令在 Windows 仓库根目录运行。准备 Python 3.11 或 3.12、Pandoc 3.6.4 或更高版本、本地 Ollama 及模型。只有原始 PDF 时还需要 MinerU。首次下载模型可能较大，可先运行 `ollama list` 查看。

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\python -m pip install -r requirements.txt
pandoc --version
ollama list
# 首次配置且缺少该模型时执行
ollama pull qwen2.5vl:7b
.\.venv\Scripts\python -m engine --help
```

新 PDF 使用提供 `mineru-kit parse` 的 MinerU 环境。本机验收环境为 MinerU 4.0.10，解析器从 PATH 查找，Windows 也可用 `MINERU_VENV` 指向已安装解析器的虚拟环境；默认备选路径是用户目录下的 `mineru-venv\Scripts\mineru-kit.exe`。按本机硬件配置 MinerU 及其模型后运行下面第一条命令。复用已有解析时用第二条。可用 `PANDOC` 指定 Pandoc 可执行文件，GUI 另需 Gradio。

```powershell
.\.venv\Scripts\python -m engine --pdf "D:\Books\新书.pdf" --outdir "D:\Books\新书-v063"
.\.venv\Scripts\python -m engine --input "D:\Books\新书解析" --pdf "D:\Books\新书.pdf" --outdir "D:\Books\新书-v063"
```

两条命令是可选的两种输入方式。CLI 会打印本次 EPUB、Markdown、复核报告与作业回执的实际路径。复查新书时先看 `job.json` 的版本、封装检查、本地模型调用数和未决数，再打开实际 EPUB 对照原图。本文中的双书数字只适用于固定样本。

## 两书验收依据

发布沿用 0.6.2 末次修正后的转换实现。历史运行在版本号更新前完成，原始回执标记为 0.6.2。使用相同 PDF、相同 MinerU 初稿、相同本地模型和预算，由普通入口自主生成成品。两书合计 39 项中有 35 个跨页段界和 4 个标题、页眉或书末清单任务。

| 固定比较项 | 原实现 | 加入版面与页码核验 | 再核验引文题名与对白 |
|---|---:|---:|---:|
| 成品对照原图正确 | 30/39 | 37/39 | 39/39 |
| 本地请求 | 92 | 92 | 92 |
| 两书完整耗时 | 358.563 秒 | 393.547 秒 | 343.015 秒 |
| 新增 OCR / 外部模型请求 | 0 / 0 | 0 / 0 | 0 / 0 |

修正涉及 5 处漏合段、1 处误合段、1 处正文混入印刷页码、2 处章节导航误收章内材料。原先正确的 30 项全部保留。逐项核对针对最终 EPUB 中的实际段落、文字和导航。已知清单用于独立验收，生产运行没有传入书籍专用页码或修复答案。历史原图裁切、两书 EPUB、机器回执及计时日志保存在验收机器的 `runs/`，不会随克隆分发。[逐项验收说明](V062_PRINTED_LAYOUT_AUDIT.md)

| 历史成品 | 本地调用 | 归档 EPUB 的 SHA-256 |
|---|---:|---|
| 漫长的革命 | 64 | `edb075d6bf2349e97af5688b3223d320ab4ab63f5fd919504e1d1028d1193f2d` |
| 读书的方法与艺术 | 28 | `44dab5b7203dcbb862258c737a177287b9da65a6ffcbd50c83a7da3051de69b3` |

## 复跑发布回归

从检出目录运行以下命令。测试使用合成输入，覆盖普通入口、配置许可、本地模型协议、断点恢复、印刷版面判断和实际 EPUB 封装。真实转换还需在本机启动对应服务。

```powershell
.\.venv\Scripts\python -m unittest discover -s tests
```
