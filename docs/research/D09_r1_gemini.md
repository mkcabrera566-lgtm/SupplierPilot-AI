# D09 Round 1 — Gemini Technical Proposal: 多模型 API 接入及成本控制

## 1. 问题背景
SupplierPilot AI 在云端 SaaS 和企业私有化部署中面临截然不同的模型需求：
- 云端 SaaS 需要支持主流商用模型（OpenAI GPT 系列、Google Gemini、Anthropic Claude、Azure OpenAI、DeepSeek/Qwen 兼容接口）以实现按场景成本最优与厂商容灾；
- 企业私有化/内网部署必须支持 **零外网数据出境**，对接企业自建 OpenAI-Compatible 推理服务（vLLM / Ollama / SGLang / Azure Private Endpoint / 内部模型网关）。
同时，审计任务涉及大文档解析、几十项检查清单循环调用和报告综合，若缺乏严格的 Token 计量、分级路由、预算熔断和结构化输出校验，单次大审计可能产生失控账单。

## 2. 候选技术选项
- **选项 A：自建薄封装 `LLMGateway`（基于 OpenAI/Anthropic/Gemini 官方 SDK 或统一 LiteLLM/LangChain Model Adapter）+ 数据库驱动路由/计费/熔断（推荐）**
  - 应用内维护统一的 `ModelGatewayPort`（`generate_structured`, `generate_text`, `embed_batch`）和 `ModelRegistry`（区分 `fast`、`balanced`、`reasoning`、`embedding`、`vision_ocr` 五类逻辑能力槽位）。
  - 业务代码和 LangGraph 节点只请求逻辑能力槽位（如 `tier="balanced"`），严禁在业务代码中硬编码具体模型名称（如 `gpt-4o`）。
- **选项 B：强制部署独立 LiteLLM Proxy 容器作为外部网关服务**
  - 优点：开箱支持上百种模型与代理仪表盘。
  - 缺点：额外增加一个常驻服务（额外内存、额外数据库表或配置同步、多一跳网络故障点），在 16 GB 本地开发和轻量单机私有化中增加运维负担；且与企业自己的租户预算/审计事件强绑定时不够灵活。
- **选项 C：直接散落调用单一厂商 SDK（如仅 OpenAI SDK）**
  - 缺点：无法利用原生 Gemini/Anthropic 特性（Prompt Caching、长上下文、结构化输出差异），无集中成本控制和出境合规闸门。

## 3. Gemini Round 1 提案
采用 **选项 A（应用内薄封装 `ModelGateway` + 逻辑能力分层 + 企业级预算与合规出境闸门）**：
1. **能力槽位与模型分级路由（Model Tiering）**：
   - `embedding`：文档切片与查询向量化（支持 OpenAI `text-embedding-3-small` / 私有 `bge-m3` 等，租户级或实例级锁定维度并记录于 `embedding_profiles`）。
   - `fast`：低成本任务（标题分类、元数据提取、简单引文修正、OCR 文本清洗）。
   - `balanced`：主力审计核查节点（单个 Checklist Item 证据比对与结构化发现生成）。
   - `reasoning`：高复杂跨文档冲突核查、复杂合规条款推理、管理层摘要综合（按需调用，非全量使用）。
   - `vision_ocr`（可选）：极复杂手写/印章/歪斜表格页面视觉解析，仅在显式授权时启用。
2. **统一 Provider 适配策略**：
   - 首版优先内置 4 个高覆盖适配器：`openai_compatible`（覆盖 OpenAI、DeepSeek、Qwen、vLLM、Ollama、企业内部网关）、`anthropic`、`gemini`、`azure_openai`。
   - 统一封装超时、指数退避重试（仅对 429/502/503/504）、Fallback 降级链（仅在配置允许且同数据边界内切换，**私有化 `private_only` 策略严禁回落到公网云 API**）。
3. **成本核算、预算熔断与审计可追溯**：
   - 每次 LLM / Embedding 调用均通过 `ModelGateway` 强制记录一条 `llm_usage_logs`：`tenant_id`, `audit_run_id`, `node_name`, `provider`, `model`, `prompt_tokens`, `completion_tokens`, `cached_tokens`, `estimated_cost_usd`, `latency_ms`, `status`。
   - 价格表（`model_pricing`）配置化，支持 SaaS 按月更新及私有化配置 `0`（仅统计 Token 配额）。
   - **三层预算熔断**：
     1. 租户月度预算软告警（80%）与硬上限（100%，可配置阻断新 Run 但允许完成审批查看）；
     2. 单次 `audit_run` Token/费用硬上限（防止异常循环）；
     3. 单文档最大切片/Embedding 预算护栏。
4. **数据隐私与防出境红线**：
   - 租户级配置 `data_egress_policy`：`allow_cloud_llm` | `approved_providers_only` | `private_network_only`。
   - 请求前可选启用敏感字段脱敏钩子（如银行账号、身份证号正则脱敏），日志严禁在默认级别明文打印完整 Prompt/文档原文（仅在显式开启调试模式且受权限保护时采样）。

## 4. 待 Codex 重点审核的问题
1. 自建 `ModelGateway` 直接调用各家原生 SDK（`openai`, `anthropic`, `google-genai`）vs 使用 `langchain-openai`/`langchain-anthropic`/`langchain-google-genai`（既然 D07 已引入 LangGraph）：哪一种维护成本更低且更利于精确获取 `usage` / `cached_tokens` 和 structured output？
2. 并发执行多个 Checklist Item 时，如何原子扣减租户月度预算与单次 Run 预算，防止并发竞态突破硬上限？
3. 私有化模型（如较小参数的开源 Qwen/Llama）在 JSON Schema 结构化输出稳定性明显弱于旗舰闭源模型时，`ModelGateway` 应如何实现稳健的结构化输出解析与修复？
