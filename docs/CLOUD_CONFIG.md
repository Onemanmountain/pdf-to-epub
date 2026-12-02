# 云端与本地后端配置说明（v0.6.5）

本指南说明如何在公开版中通过标准 OpenAI 兼容接口（`openai_compat`）配置视觉大模型与文本异常筛查模型，同时保留本机 Ollama 与本地开发期 Nous 接入路径。

---

## 一、配置文件位置与授权门禁

仓库默认加载根目录下的 [review_config.json](../review_config.json)，该文件保持 `provider: "ollama"` 零费用本地默认设置。

启用任何外部云端模型时，推荐复制公开模板 [review_config.openai_compat.example.json](../review_config.openai_compat.example.json) 为 `review_config.local.json`（已被 `.gitignore` 忽略），然后通过命令行 `--review-config review_config.local.json` 指定。仅凭命令行参数（如 `--review openai_compat`）或环境变量中存在 API 密钥，而配置文件未显式设为对应 `provider` 与正数预算时，引擎会拒绝发起外部请求。

---

## 二、`openai_compat` 完整配置示例

```json
{
  "provider": "openai_compat",
  "global_toc": true,
  "openai_compat": {
    "enabled": true,
    "base_url": "https://api.openai.com/v1",
    "api_key_env": "OPENAI_API_KEY",
    "model": "gpt-4o",
    "text_model": "gpt-4o",
    "reasoning_effort": "low",
    "image_max_edge": 1600,
    "timeout": 180,
    "use_compact_protocol": true,
    "max_workers": 3,
    "max_calls": 80,
    "per_call_output_tokens": 3072,
    "output_token_budget": 245760,
    "input_token_estimate_budget": null
  },
  "text_screen": {
    "enabled": true,
    "provider": "openai_compat",
    "model": "gpt-4o-mini",
    "reasoning_effort": "none",
    "min_confidence": "high",
    "max_candidates": 200,
    "chunk_chars": 3000,
    "max_workers": 3
  }
}
```

### 字段说明

#### 顶层与主视觉后端（`openai_compat`）
- `provider`：固定为 `"openai_compat"`（或 `"ollama"` / `"offline"` / 本地开发用的 `"nous"`）。
- `global_toc`：是否在本地整理后调用 `text_model` 进行 1 次全局目录层级与标题清洗（默认随云端后端开启，可通过 `--no-global-toc` 临时关闭）。
- `base_url`：OpenAI 兼容服务端点根地址（末尾无需 `/chat/completions`）。仅允许 HTTPS 地址或本机回环 HTTP 地址（`localhost` / `127.0.0.1` / `::1`），且严禁在 URL 中携带用户名、查询参数或片段。
- `api_key_env` / `api_key`：优先使用 `api_key_env` 从操作系统环境变量读取密钥（推荐）；若使用私有配置文件直接填写 `api_key`，程序保证绝不将其写入 `job.json` 或任何日志产物。
- `model`：承担页面结构复核与微裁片文字核验的主视觉大模型名称。
- `text_model`：承担全书目录规划的文本/多模态模型名称；若留空则复用 `model`。
- `reasoning_effort`：可选 `"none"`、`"low"`、`"medium"`、`"high"` 或 `null`。若某云端推理模型不支持 `"none"`（例如仅允许 `low` 及以上），当 `text_model` 与 `model` 不同且视觉设为 `"none"` 时，程序会自动为 `global_toc` 保持 `"low"` 以避免接口参数报错。
- `image_max_edge`：常规页面视觉复核 PNG 最长边像素上限（默认 1600，页眉/页脚/页码任务自动仅裁取页边条带）。
- `use_compact_protocol`：设为 `true` 时在局部复核中自动发送精简协议提示以压缩输出词元。
- `max_workers`：长连接池并发数，范围 1-8，默认 3；过高的并发易触发服务商 `HTTP 429` 限流。
- `max_calls` / `per_call_output_tokens` / `output_token_budget`：常规视觉复核的调用次数与输出词元硬预算（命令行只能向下收紧，不能超过配置文件所设上限）。

#### 全书文本异常筛查（`text_screen`）
- `enabled`：是否启用全书文本异常筛查。开启时要求主视觉后端为云端后端（`openai_compat` 或 `nous`），以提供后续原图微裁片核验能力。
- `provider`：可独立设为 `"openai_compat"`、`"ollama"`（例如本机 `qwen3:8b`）或 `"nous"`。允许用便宜/快速的文本模型专职做全文扫描，而由 `openai_compat.model`（强视觉模型）负责看原图裁片做最终改字确认。
- `model`：异常筛查专用模型名称。
- `reasoning_effort`：文本异常筛查推荐设为 `"none"`，以保证分块响应不被长推理词元耗尽。
- `min_confidence`：送交视觉核验的最低筛查置信度。默认 `"high"`（`medium` 仍完整保存在 `text-screen.json` 报告中，需要深度精校时可改设为 `"medium"` 或传 `--screen-min-confidence medium`）。
- `max_candidates`：触发防失控熔断的送核上限，默认 `200`；超出时按全书阅读顺序在整本书内均匀分层采样。设为 `null`（或在 CLI 传 `--screen-max-candidates 0`）表示不设上限。
- `chunk_chars`：按章节边界分块时的单块目标字符数，默认 `3000`（范围 500-12000）。
- `max_workers`：文本筛查并发数（云端上限 8、默认 3；Ollama 上限 2、默认 1）。

---

## 三、模型选型与职责分工建议

基于固定三书的多模型、多推理强度横向实测经验：

1. **视觉复核与微裁片文字核验必须使用强视觉模型（推荐配合 `reasoning_effort: "low"`）**：
   - 页眉/页脚/页码裁定、跨页段界与汉字局部细节辨识对精细字形高度敏感；轻量化小模型在局部视觉校对中即使开启二次盲读确认仍会出现较高的形近误改或居中标题漏检。
   - 同时需要注意：部分旗舰视觉模型在上游不支持 `reasoning_effort: "none"`（会返回 `HTTP 400`），设为 `"low"` 兼顾稳定性与响应速度。
2. **全书文本异常筛查适合独立配置高性价比快速文本模型（推荐 `reasoning_effort: "none"`）**：
   - 该阶段只负责按章分块提名可疑错字、专名不一致或乱码位置，**不直接授权修改任何原文**；选用低成本快速模型可将 200-300 页书籍的全书筛查成本压至数美分，耗时控制在 1-2 分钟内。
   - `text_screen` 命中疑似位置后，引擎会先由旗舰视觉模型对照原图微裁片判断修改，再自动发起第二次**不带先验提示词的原图逐字盲读**，仅当盲读结果与修订字形唯一吻合时才允许改字落盘。

---

## 四、传输安全与限流保护

- **连接复用与严格防泄露**：引擎使用原生 HTTP/HTTPS 长连接池，禁用透明代理与 HTTP 重定向（避免授权请求头随重定向转发至第三方域名），`api_key` 与鉴权头均受脱敏保护，不会写入磁盘产物。
- **`HTTP 429` 限流退避与共享冷却**：遇到服务商 `HTTP 429` 时自动解析 `Retry-After`（兼容秒数与 HTTP 日期格式，上限 60 秒）或执行 `6s / 12s / 24s / 48s` 指数退避（额外最多 2 次重试），并通过客户端级共享冷却窗口协调多个并发线程统一退让，避免并发冲击同一限流窗口。
- **本机开发期 `nous` 模式说明**：本地研究或开发测试若复用本机 Hermes 运行时的 Nous 凭证，可在私有配置文件中设 `provider: "nous"` 与 `external.enabled: true`；公开分发版本不应包含私有认证桥路径或密钥。
