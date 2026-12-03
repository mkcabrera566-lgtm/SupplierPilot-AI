# D09 Round 3 — Gemini Revision & Disposition of Codex Round 2 Audit

## 1. 逐项回应 Codex Round 2 审查意见

| 编号 | Codex 指出的缺陷/建议 | Gemini 采纳与修订决策 |
|---|---|---|
| C9.1 | 原生 SDK vs LangChain 包装层选择与 `cached_tokens` 单字段计费失真 | **完全采纳（P1 修订）**。业务与 LangGraph 仅依赖自有 `ModelGatewayPort`；计费关键路径首选各厂商原生 SDK（`openai`、`anthropic`、`google-genai`），精确保留各厂商原始 usage 安全子集（如 OpenAI 细分、Anthropic `cache_creation_input_tokens` 与 `cache_read_input_tokens`、Gemini `usage_metadata`），禁止用单一 `cached_tokens` 混算；记录每次物理尝试的 `attempt_id`、`provider_request_id`、`pricing_snapshot_id`、`usage_status`（`reported`/`estimated`/`unknown`）与结束原因；流式缺失 usage 归 `unknown` 绝不记零。 |
| C9.2 | 并发预算缺少原子预留/结算，且不能把平台准入上限混同为外部账单绝对上界 | **完全采纳（P0 修订）**。明确两层承诺：1) **平台准入硬上限**（PostgreSQL 权威账本保证任意时刻 `已结算 + 未释放预留 ≤ cap`）；2) 供应商最终账单受保守预算控制并配合供应商侧额度上限。实现严格三阶段预留协议：调用前按固定锁顺序锁定租户月账期与 Run 预算行，按最坏上界（未命中缓存 + 最大输出/推理/多模态）事务预留并提交；禁用 SDK 隐式重试，每次物理尝试（含 retry/fallback/修复/embedding）均独立预留；完成后按 `attempt_id` 幂等结算释放差额；超预留立即冻结后续调用并告警；响应丢失归 `unknown` 保留最坏预留待对账，**绝不自动释放**。达到租户上限时同时阻断已启动 Run 的新增模型调用（查看/审批继续）；私有零价格模型强制独立 Token/并发/请求数配额。 |
| C9.3 | 小模型 JSON 结构化输出不可仅靠“提示词+修复” | **完全采纳（P1 修订）**。1) `ModelRegistry` 为每个模型/服务版本登记实际支持的 schema 模式、上下文/输出上限与认证结果；2) 私有化优先启用服务端约束解码（vLLM Structured Outputs / Ollama JSON Schema）；3) 降低 schema 复杂度并区分拒答/截断/无效 JSON；4) 双重校验（JSON Schema + 租户/Run/引文业务校验）；5) 最多 1 次同边界且重新预留预算的修复尝试，修复不得编造事实/数值/引文，仍失败标 `needs_review`。 |
| C9.4 | `private_network_only` 不能仅靠应用配置；脱敏边界与日志安全 | **完全采纳（P0 修订）**。私有化由网络层默认拒绝出站（覆盖 IPv4/IPv6/DNS/代理/重定向/遥测/fallback）+ 网关目标地址/端口/身份校验双重强制，显式澄清 Azure Private Endpoint 不自动等于数据不出云区域。脱敏钩子在离开受信域前执行且诚实声明正则局限性；默认日志/trace/死信队列严禁记录 Prompt/原文/原始模型输出，仅留 ID/摘要/计量。 |
| C9.5 | Embedding 仅锁维度不够；价格表不可原地更新改写历史 | **完全采纳（P1 修订）**。与 D03 对齐，`embedding_spaces` 不可变绑定 provider/模型版本/维度/归一化/前后缀/预处理版本，变更建新空间重算并原子切换。`model_pricing` 改为**追加式不可变版本表**，每次预留与结算绑定 `pricing_snapshot_id`，供应商账单修正以追加调整分录处理。 |

## 2. 修订后的 D09 核心架构摘要
- **原生 SDK 优先的 `ModelGatewayPort`**：统一返回 `{parsed_or_text, raw_usage_subset, normalized_usage, finish_reason, refusal, schema_version, attempt_id, provider_request_id}`。
- **PG 权威原子预留账本**：预留（固定锁顺序：租户月账期 → Run 预算）→ 禁用 SDK 隐式重试的物理调用 → 按 `attempt_id` 幂等结算 → `unknown` 保守保留对账。
- **能力认证与双层出境闸门**：按 `provider × service_version × model × capability` 认证结构化输出；网络层 + 网关层双防线守住私有数据边界。

## 3. 请 Codex 进行 Round 4 最终技术复核
请核查 D09 修订案是否已关闭并发预算预留、计费语义、出境控制与不可变空间/价格表的全部设计 P0/P1 项（区分 ADR 设计审批与实施后运行测试）。
