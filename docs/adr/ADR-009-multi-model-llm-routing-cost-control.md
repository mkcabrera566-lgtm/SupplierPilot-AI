# ADR-009：多模型 API 接入及成本控制

- **ADR 编号**：ADR-009
- **关联问题**：D09 — 多模型 API 接入及成本控制
- **状态**：`Approved`（设计已完整闭合 Codex Round 2 & Round 4 全部 P0 账本与出境不变量；上线以并发压测与网络负测通过为准）
- **决策日期**：2026-12-03
- **参与角色**：Gemini（Project Commander）、Codex（Technical Implementation Lead）
- **实际讨论轮次**：5 轮（Round 1 → Round 2 → Round 3 → Round 4 → Round 5）
- **关联 ADR**：ADR-001、ADR-003、ADR-006、ADR-007、ADR-010、ADR-012

---

## 1. 问题背景
SupplierPilot AI 须以统一业务逻辑同时对接云端 SaaS 多模型（OpenAI / Anthropic / Gemini / Azure OpenAI / 兼容网关）与企业私有化内网推理（vLLM / Ollama / SGLang），并在高并发审计检查项评估与批量 Embedding 场景下防止并发竞态击穿预算、防止非授权数据出境，并确保私有开源小模型结构化输出可控。

## 2. 技术选项
- **选项 A：应用内薄封装 `ModelGatewayPort`（计费关键路径首选原生 SDK + 逻辑能力分层 + PG 权威原子预留账本）**
- **选项 B：强制部署独立 LiteLLM Proxy 常驻网关容器**
- **选项 C：业务代码散落直连单一厂商 SDK**

## 3. Gemini 提案（Round 1）
采用选项 A，定义 `fast`/`balanced`/`reasoning`/`embedding`/`vision_ocr` 五类逻辑能力槽位，单次调用后记录 `llm_usage_logs`，达到租户上限后阻断新 Run，并提供 `data_egress_policy` 开关。

## 4. Codex 审核（Round 2 & Round 4）
Codex 在 Round 2 指出 3 项 P0 缺陷，并在 Round 4 进一步收紧了 2 项严格模式与账本不变量条款：
1. **原子预算预留 P0**：事后记账会在多 Checklist 并发时击穿上限；须采用 PostgreSQL 权威预留账本，按固定锁顺序（租户月账期 → Run 预算）事务预留最坏上界，每次物理尝试（含 retry/fallback/修复/embedding）均独立预留，响应丢失归 `unknown` 保留最坏预留绝不自动释放。
2. **严格模式准入与不变量精确化 P0（Round 4 补齐）**：
   - 严格模式必须逐项覆盖全部可计费项及适用不可变价格快照；**无法证明单次费用上界或适用价格未知时，直接拒绝该请求进入严格模式**；明确供应商最终账单为“保守预算控制”，不承诺绝对不超供应商账单。
   - 修正账本不等式表述：`已结算 + 未释放预留 ≤ cap` 是**正常新请求准入条件**（而非绝对永恒不变式，因实际费用超预留或管理员下调 `cap` 时可出现超额）；发生超额时必须如实记录、绝不掩盖既有承诺、立即冻结后续新增调用并触发告警对账。
3. **私有出境网络兜底 P0**：`private_network_only` 必须由网络层默认拒绝出站（覆盖 IPv4/IPv6/DNS/代理/重定向/遥测/OCR/fallback）+ 网关目标验证双层强制；澄清 Azure Private Endpoint 不自动等于数据驻留客户机房。
4. **计费语义、小模型约束解码与不可变资产 P1**：保留厂商原生 usage 安全子集（拒绝用单一 `cached_tokens` 混算 Anthropic/OpenAI/Gemini）；私有小模型优先服务端约束解码（vLLM/Ollama）+ 双重校验 + 最多 1 次预留修复，失败标 `needs_review`；`embedding_spaces` 与追加式 `model_pricing` 均不可变。

## 5. 讨论记录
- **Round 1（Gemini）**：提出应用内 `ModelGateway` + 分级路由 + 成本与出境控制提案（[D09_r1_gemini.md](../research/D09_r1_gemini.md)）。
- **Round 2（Codex）**：指出并发预算竞态、`cached_tokens` 计费失真、小模型 JSON 可靠性、网络出境盲区与不可变价格/空间要求（[D09_r2_codex.md](../research/D09_r2_codex.md)）。
- **Round 3（Gemini）**：采纳原生 SDK、三阶段原子预留账本、服务端约束解码、双层出境闸门与追加式价格表（[D09_r3_gemini.md](../research/D09_r3_gemini.md)）。
- **Round 4（Codex）**：指出需精确化“严格模式无价格/无上界拒入”及“超额/降 cap 时账本不等式的准确表述”（[D09_r4_codex.md](../research/D09_r4_codex.md)）。
- **Round 5（Gemini 最终决策）**：完整闭合上述两项精确契约，正式定稿批准 ADR-009。

## 6. 最终决策
正式批准 **选项 A（应用内原生 SDK `ModelGatewayPort` + PG 原子预算预留账本 + 双层出境隔离）**：
1. **统一网关与原生 SDK 计量**：
   - 业务与 LangGraph 仅调用 `ModelGatewayPort`（`generate_structured`, `generate_text`, `embed_batch`）与逻辑槽位（`fast`/`balanced`/`reasoning`/`embedding`/`vision_ocr`），严禁业务层硬编码厂商模型名。
   - 计费关键路径采用各厂商原生 SDK（`openai`、`anthropic`、`google-genai`，`openai_compatible` 适配 vLLM/Ollama/Azure），禁用 SDK 隐式自动重试，全部重试/降级由网关显式管理。
   - 每次物理尝试记录：`attempt_id`、`tenant_id`、`run_id`、`provider_request_id`、`pricing_snapshot_id`、各厂商原始 usage 安全子集（如 OpenAI 输入缓存细分、Anthropic `cache_creation_input_tokens` 与 `cache_read_input_tokens`、Gemini `usage_metadata`）、`usage_status`（`reported`/`estimated`/`unknown`）与 `finish_reason`/`refusal`；流式中断无终态 usage 标 `unknown` 绝不记零。
2. **PostgreSQL 权威预算预留与严格准入契约**：
   - **正常准入条件**：新物理请求获准发出的必要条件是在租户月账期与 Run 预算两层均满足 `settled + reserved + request_upper_bound <= cap`（以及对应 Token/并发上限）。
   - **严格模式准入铁律**：预留前必须绑定不可变 `pricing_snapshot_id` 并构造覆盖全部可计费项（输入、未命中缓存、最大输出/推理、多模态、缓存写入）的可证明最坏上界；**若适用价格未知或模型无法提供可证明费用上界，严格模式直接拒绝发起该请求**。
   - **原子预留与幂等结算**：事务内按固定锁顺序先锁 `tenant_budgets` 再锁 `audit_runs` 预算行写入 `llm_budget_reservations(attempt_id)` 并提交后再发起网络请求（绝不持锁跨网络调用）；每次 retry、fallback、JSON 修复和 embedding batch 均独立预留；响应返回后按 `attempt_id` 幂等结算释放差额。
   - **超额与降 Cap 处理**：若实际费用超过预留或管理员下调 `cap` 导致 `settled + reserved > cap`，系统如实记录超额、**绝不覆盖或抹除既有承诺**、置 `overage_frozen = true` 立即阻断所有新增模型调用（包含已启动 Run 的后续调用；查看与审批照常可用）并触发高优先级告警与对账。
   - **未知结果与私有配额**：响应丢失/超时归 `unknown`，**永久保留最坏预留直至供应商账单/状态核对或人工核销，严禁因超时或 TTL 自动释放**；私有化零单价模型强制配置独立 Token/请求数/并发配额。
   - **诚实边界声明**：平台保证准入账本严格一致，供应商最终外部账单采用“保守预算控制 + 建议配合供应商侧额度上限”，不虚标绝对不可能超外部账单。
3. **小模型结构化输出可靠性**：
   - `ModelRegistry` 按 `provider × service_version × model × capability` 登记支持的 schema 子集、上下文/输出上限与认证结果；不支持则显式拒绝或转人工。
   - 私有化（vLLM/Ollama）优先启用服务端约束解码，简化 schema 嵌套，执行“JSON/Schema 校验 + 租户/Run/引文业务校验”双重验证；最多允许 1 次同数据边界且重新预留预算的修复（严禁编造事实/数值/引文），仍失败标 `needs_review`。
4. **双层数据出境与隐私边界**：
   - `private_network_only` 由部署网络层默认拒绝出站（覆盖 IPv4/IPv6/DNS/代理/重定向/遥测/OCR/fallback）+ 网关目标地址/端口/身份校验共同执行；明确标注 Azure Private Endpoint 仅属私网连接而非本地机房驻留。
   - 敏感脱敏钩子在离开受信处理域前执行（明确声明正则脱敏不能覆盖全部 PII 或图像）；默认日志、Trace、异常与死信队列严禁保存 Prompt、原文或模型原始输出。
5. **不可变 `embedding_spaces` 与追加式 `model_pricing`**：
   - 与 ADR-003 对齐，`embedding_spaces` 不可变绑定完整向量空间身份；`model_pricing` 仅追加新版本，供应商账单修正以追加调整分录留痕。

## 7. 放弃方案
- **放弃强制独立 LiteLLM Proxy 容器（选项 B）**：增加常驻内存、网络故障点与账本耦合维护成本；企业已有内部模型网关时可直接作为 `openai_compatible` 端点接入。
- **放弃散落调用单厂商 SDK（选项 C）**：无法集中实施预算预留、计费版本化与出境合规闸门。

## 8. 风险与未解决项
- **残余风险 1（外部供应商隐藏计费/未知请求）**：响应丢失或供应商计费规则调整仍可能导致实际账单轻微偏离估算，需配合供应商侧硬限额与月度对账。
- **残余风险 2（私有模型能力漂移）**：不同量化版本开源模型的结构化输出与引文遵守率差异显著，须在客户目标模型上线前跑评测集设准入门槛。

## 9. 实施方式
- `backend/app/modules/governance/ports/llm.py` 定义 `ModelGatewayPort` 与结构化响应契约。
- `backend/app/adapters/llm/` 实现 `openai_adapter.py`、`anthropic_adapter.py`、`gemini_adapter.py`、`openai_compatible_adapter.py`。
- `backend/app/modules/governance/budget_ledger.py` 实现三阶段原子预留与幂等结算。

## 10. 测试方法
多 Worker 并发抢预算压测（覆盖回滚、重复结算、崩溃、响应丢失、跨月、降 Cap、超预留）、各厂商 usage 账单核对测试、私有网络全链路出站负测与小模型结构化评测。

## 11. 验收标准
1. 并发预算压测下无双批准击穿正常准入，未知结果不自动释放，超预留与降 Cap 准确冻结新增调用并留痕告警。
2. 每个启用 Provider/Model 的缓存命中/未命中、断流、拒答、多模态 usage 均与供应商账单规则一致；retry/fallback/修复/embedding 均独立预留。
3. 私有化网络负测覆盖 IPv4/IPv6、DNS 重绑定、代理、重定向、遥测、OCR、重试与 fallback，配置错误默认 fail-closed。
4. 批准的私有模型完成中英文/表格/冲突/注入评测并达标；默认日志/Trace/死信零 Prompt 与原文泄露。
5. 切换 Embedding 空间无混检；更新价格不改写历史费用，账单修正具备审计分录。
