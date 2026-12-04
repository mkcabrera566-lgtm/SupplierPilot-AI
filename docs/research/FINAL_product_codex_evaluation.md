# SupplierPilot AI 专业评审 · `main@9ee9868`

## 1. 总体结论与四维评分

**适合受控演示和技术面试。涉及真实敏感材料的企业上线验收，当前版本应判不通过。** 仓库最有价值的实现是把文档证据、审计判断、独立审批和报告签发串成一条可追溯链路。最严重的问题也出在这条链路上：真实业务入口撤销证据后，报告仍可能通过授权检查。首页的一键审查则把解析失败和等待超时都当成可以继续启动的条件。

评审基于该提交的跟踪文件与测试源码，采用只读静态检查。文中的测试通过数、耗时和恢复数据来自仓库记录，本次没有重跑测试、浏览器流程、第三方模型请求或灾备演练。

| 维度 | 评分 | 打分依据 |
|---|---:|---|
| 后端架构与安全工程 | **6.0 / 10** | PostgreSQL `FORCE RLS`、认证与业务角色拆分、事务级撤权护栏、任务幂等都有实际实现。报告对已撤权证据的检查失效，文档关联权限和默认容器备份也存在实质缺口。 |
| AI 智能化与业务深度 | **5.0 / 10** | 审计任务具备三路检索、真实模型调用、结构化引文校验和人工复核。默认离线判断依赖词项和极性规则，证据快问只做检索摘要，四套场景缺少按业务结果验收的评测。 |
| 产品易用性与前端体验 | **5.5 / 10** | 双屏核验与 PDF 原文定位直接减少审计员切换窗口的次数。模板跳转丢失选择、一键流程失败后无法续跑、审批与整改交接丢失上下文，影响真实用户从开始走到结束。 |
| 简历与大厂面试竞争力 | **7.5 / 10** | 冻结证据、撤权锁序、签发重放和模型预算账本，足够支撑有深度的系统设计讨论。要支撑生产经验的叙述，还缺真实入口的回归测试、场景效果评测和完整恢复证据。 |

## 2. 真实亮点

1. **审计判断可以追溯到当时使用的证据。** 发起任务时冻结检查项、文档版本、解析 ID、文件哈希与清单摘要。执行时用冻结清单和当前授权取交集。核验器从服务端证据校验引文，审批页还能定位 PDF 原文和 OCR 区域。这个链路直接服务于复核和争议追溯。[运行清单](/D:/AIwork/SupplierPilot-AI/backend/app/modules/audits/run_service.py:281) · [检索范围](/D:/AIwork/SupplierPilot-AI/backend/app/modules/rag/search_service.py:150) · [引文核验](/D:/AIwork/SupplierPilot-AI/backend/app/modules/audits/citation_verifier.py) · [审批页](/D:/AIwork/SupplierPilot-AI/frontend/src/views/ApprovalsView.vue:154)
2. **审批与签发考虑了并发、职责分离和重放。** 审批事务固定锁序，检查实时权限、人员冲突与审批包摘要，再写入恢复任务。签发重新计算冻结审批包摘要，重放时校验报告字节一致性。CAPA 关闭也有行锁以及责任人、提交人不得自审的数据库约束。[审批事务](/D:/AIwork/SupplierPilot-AI/backend/app/modules/approvals/service.py:590) · [撤权锁](/D:/AIwork/SupplierPilot-AI/backend/alembic/versions/0009_m4_authz_guard.py:63) · [签发核验](/D:/AIwork/SupplierPilot-AI/backend/app/worker/audit_pipeline.py:1283) · [CAPA 约束](/D:/AIwork/SupplierPilot-AI/backend/alembic/versions/0010_m4_reports_capa.py:90)
3. **模型网关有真正的成本和出站控制。** 出口校验在请求发送前运行，随后按租户和任务两级预占预算。出站后用量不明时保留 `unknown`，供后续核销。OpenAI 兼容路径使用原生 SDK、固定连接目标并关闭 SDK 隐式重试。集成测试通过本地兼容 HTTP 服务验证了这条调用链。[网关执行](/D:/AIwork/SupplierPilot-AI/backend/app/adapters/llm/gateway.py:420) · [SDK 调用](/D:/AIwork/SupplierPilot-AI/backend/app/adapters/llm/gateway.py:302) · [集成测试](/D:/AIwork/SupplierPilot-AI/backend/tests/integration/test_m4_llm_governance_apikeys.py:215)
4. **输出与集成接口具备可验收的工程约束。** XLSX 显式写字符串单元格，PDF/XLSX 按任务、报告修订和格式收敛到一份逻辑发布记录。API Key 有高熵密钥、哈希存储、恒定时间比较，以及路由、scope、项目三重限制，业务访问面只有运行列表与报告元数据。[导出发布](/D:/AIwork/SupplierPilot-AI/backend/app/modules/reports/service.py:320) · [XLSX 渲染](/D:/AIwork/SupplierPilot-AI/backend/app/modules/reports/renderers.py:77) · [密钥认证](/D:/AIwork/SupplierPilot-AI/backend/app/modules/iam/dependencies.py:19) · [项目范围检查](/D:/AIwork/SupplierPilot-AI/backend/app/modules/audits/run_router.py:79)

## 3. 短板与真实隐患

### P0 · 报告撤权失效，现有测试没有覆盖实际入口

业务撤权把关联状态改成 `revoked`。报告导出和下载共用的 `_assert_evidence_still_authorized()` 只查关联行是否存在，遗漏 `status = 'active'`。因此，仍有项目访问权的用户在证据撤权后，仍可能取得含该证据的报告。测试直接物理删除关联行，所以能得到预期的 `403`，却没有证明 README 和 M4 声称的撤权效果。CAPA 也有同类问题：提交时只检查曾有关联，关闭时只数已提交证据条数，缺少对当前授权状态的复核。[实际撤权](/D:/AIwork/SupplierPilot-AI/backend/app/modules/audits/service.py:716) · [报告校验](/D:/AIwork/SupplierPilot-AI/backend/app/modules/reports/service.py:89) · [测试路径](/D:/AIwork/SupplierPilot-AI/backend/tests/integration/test_m4_reports_capa_recovery.py:549) · [CAPA 提交](/D:/AIwork/SupplierPilot-AI/backend/app/modules/capa/service.py:507) · [CAPA 关闭](/D:/AIwork/SupplierPilot-AI/backend/app/modules/capa/service.py:717)

### P0 · 文档关联权限和快捷建项扩大了同租户的数据可见面

文档详情有独立读权限检查，项目关联接口却只校验目标项目权限及文档属于同租户、已就绪，缺少源文档的授权检查。关联成功后，项目成员可通过活跃关联获得证据访问。快捷建项又默认给租户内所有活动的 `reviewer`、`audit_manager` 和 `tenant_admin` 写入项目成员关系，普通审计员也能走这条路径。部门级保密项目因此缺少明确的共享边界。这里的风险发生在**同租户内跨项目**，与租户间 RLS 隔离是两个问题。[关联接口](/D:/AIwork/SupplierPilot-AI/backend/app/modules/audits/service.py:629) · [文档读权限](/D:/AIwork/SupplierPilot-AI/backend/app/modules/documents/service.py:511) · [快捷建项入口](/D:/AIwork/SupplierPilot-AI/backend/app/modules/audits/router.py:83) · [默认授予成员](/D:/AIwork/SupplierPilot-AI/backend/app/modules/audits/service.py:1010)

### P1 · 一键智能审查会提交证据未就绪的任务，失败后重试会重复建项

首页先创建项目，再逐个上传和关联。随后每份文件按文档 ID 轮询最多返回 100 条的租户文档列表，并检查最新版本。`failed` 被视为等待结束，45 秒超时也直接返回，之后照常创建 run。慢 OCR、解析失败或刷新页面都可能让操作者失去进度。任务清单会冻结当时的解析状态，晚到的解析结果不会补进这次审查。中途任一步失败，已提交的项目或文档会保留。再次点击会重新建项，上传和运行请求又使用新生成的时间戳幂等键。界面还固定提交 `$25` 和 `500,000` tokens 的任务上限，发起前看不到实际口径。[首页编排](/D:/AIwork/SupplierPilot-AI/frontend/src/views/DashboardView.vue:177) · [文档列表上限](/D:/AIwork/SupplierPilot-AI/backend/app/modules/documents/service.py:435) · [清单冻结](/D:/AIwork/SupplierPilot-AI/backend/app/modules/audits/run_service.py:312) · [检索降级](/D:/AIwork/SupplierPilot-AI/backend/app/modules/rag/search_service.py:157)

### P1 · 四套模板是可执行检查表，选择、身份和溯源还不可靠

供应商质量、合同、招投标、EHS/ESG 确实分别写了 **4、5、4、4** 条带权重和严重度的检查项。它们共用审计执行器。跨文档冲突检测实际比较同一编号关联到的日期集合和正负极性，覆盖的是这两类信号，不能据此承诺合同条款、招标资格或 EHS 规则的全面判定。

- **模板入口丢选择。** 模板详情的「使用此模板」只跳首页。首页优先自动选 ISO 或合同，用户从招投标模板跳过去可能看见另一套规则。首页识别到任意一个预设代码就跳过自动补齐，导入接口则以名称和版本冲突即跳过，前端仍提示四套均已同步。[模板目录](/D:/AIwork/SupplierPilot-AI/backend/app/modules/audits/service.py:28) · [冲突检测](/D:/AIwork/SupplierPilot-AI/backend/app/worker/audit_pipeline.py:851) · [模板跳转](/D:/AIwork/SupplierPilot-AI/frontend/src/views/TemplatesView.vue:225) · [首页初始化](/D:/AIwork/SupplierPilot-AI/frontend/src/views/DashboardView.vue:304) · [预设导入](/D:/AIwork/SupplierPilot-AI/backend/app/modules/audits/service.py:840)
- **快捷建项有竞态和隐式回退。** 供应商按精确名称先查后插，数据库没有对应的名称唯一约束，并发可插入重复对象，同名实体也无法可靠区分。显式模板查询未检查 `is_active`。无模板时静默使用首套 QMS 规则。传入自定义检查项和模板 ID 时，检查项采用自定义内容，项目仍可记录该模板 ID，且规则版本固定写 `rules-v1`。这些情况会让审计员难以解释项目当时究竟采用了哪一版规则。[快捷建项](/D:/AIwork/SupplierPilot-AI/backend/app/modules/audits/service.py:912) · [数据库约束](/D:/AIwork/SupplierPilot-AI/backend/alembic/versions/0001_m1_foundation.py:20)

### P1 · 「AI 证据快问」没有调用 LLM，置信措辞超过了能力

`ask_service.py` 把问题交给混合检索，再截取前五个命中，按正则提取日期和编号，以子串查风险词，最后拼出固定格式答复。它没有模型网关调用。问「证书哪天到期」，可能同时得到签发日与到期日，答案没有识别日期字段。原文出现「未过期」也会命中「过期」。两个不同日期就会触发冲突提醒，而且向量候选没有最低相似度过滤，有命中就会写「高度相关」。问答页面也没有像搜索页那样显示 `retrieval_status` 的降级提示。**可点回原文的证据摘要有实际价值，当前代码支撑的能力到此为止。** [问答实现](/D:/AIwork/SupplierPilot-AI/backend/app/modules/rag/ask_service.py:67) · [向量排序](/D:/AIwork/SupplierPilot-AI/backend/app/modules/rag/search_service.py:512) · [工作台结果区](/D:/AIwork/SupplierPilot-AI/frontend/src/views/WorkbenchView.vue:500)

### P1 · 审批、治理和整改的交接还需要操作者补齐

- **审批和任务。** `App.vue` 向所有已登录角色显示审批入口，后端只允许复核员、经理和管理员，普通审计员点进去会收到 `403`。审批提交后只在约 2.2 秒时查一次签发状态。后台稍慢，页面就会停留在「正在签发」。运行页切换项目和工作台切换文档时，异步加载也没有旧响应防护，快速操作可能让当前选择和结果错位。[导航](/D:/AIwork/SupplierPilot-AI/frontend/src/App.vue:35) · [审批角色](/D:/AIwork/SupplierPilot-AI/backend/app/modules/approvals/router.py:26) · [签发状态](/D:/AIwork/SupplierPilot-AI/frontend/src/views/ApprovalsView.vue:224) · [运行详情](/D:/AIwork/SupplierPilot-AI/frontend/src/views/AuditRunsView.vue:285) · [工作台切换](/D:/AIwork/SupplierPilot-AI/frontend/src/views/WorkbenchView.vue:73)
- **CAPA。** 后端派单只验证责任人是租户活跃成员，责任人提交时却必须有项目访问权。非管理员在任务页派单通常还需要输入 UUID。创建成功后只提示去项目页找抽屉，`AssetsHubView.vue` 只保留 tab，无法打开刚创建的整改项。业务结果是派单成功，接单人却可能无权处理，发起人也要重新找单。[CAPA 派单校验](/D:/AIwork/SupplierPilot-AI/backend/app/modules/capa/service.py:315) · [提交权限](/D:/AIwork/SupplierPilot-AI/backend/app/modules/capa/service.py:488) · [派单页面](/D:/AIwork/SupplierPilot-AI/frontend/src/views/AuditRunsView.vue:370) · [资产路由状态](/D:/AIwork/SupplierPilot-AI/frontend/src/views/AssetsHubView.vue:14)
- **模型治理和 API Key。** 治理台能选择 Google、OpenAI 作为默认引擎，可见的凭据输入却只有 OpenAI-Compatible。保存策略也没有先校验默认 provider、allowlist 和端点是否匹配，错误可能到任务执行才暴露。任务固定的是 provider/model，网关执行时仍读取最新端点、凭据和出口策略。API Key 签发没有在业务侧验证目标项目存在，吊销弹窗又吞掉了 API 错误。「即时吊销」适用于吊销提交后的新鉴权，已经通过鉴权的在途读取仍可能完成。[模型表单](/D:/AIwork/SupplierPilot-AI/frontend/src/views/GovernanceView.vue:503) · [策略写入](/D:/AIwork/SupplierPilot-AI/backend/app/modules/governance/router.py:232) · [运行配置](/D:/AIwork/SupplierPilot-AI/backend/app/adapters/llm/gateway.py:420) · [签发入口](/D:/AIwork/SupplierPilot-AI/backend/app/modules/iam/router.py:206) · [密钥鉴权](/D:/AIwork/SupplierPilot-AI/backend/app/modules/iam/dependencies.py:65) · [吊销交互](/D:/AIwork/SupplierPilot-AI/frontend/src/views/GovernanceView.vue:273)

### P0 · 默认容器部署的备份可能成功退出，却没备到业务附件

`backup.sh` 停的是 `worker-parse` 和 `worker-ocr`，Compose 中的实际服务名是 `worker`。停写失败被忽略。Compose 把文件放在 `storage_data` 命名卷，而脚本默认归档宿主机 `./backend/data`，路径不存在就打包空目录。两个条件叠加，脚本可以输出一致性备份成功，实际仍有写入活动且附件不在备份中。可选加密是 AES-CBC 加内部哈希清单，脚本注释宣称的认证加密并未实现。恢复脚本只接受解包目录，验证归档可列出并打印数据库版本、RLS 数量，未核对恢复库里的文档或报告对象能否逐一读到。[备份脚本](/D:/AIwork/SupplierPilot-AI/infra/scripts/backup.sh:18) · [Compose 服务与卷](/D:/AIwork/SupplierPilot-AI/docker-compose.yml:88) · [恢复脚本](/D:/AIwork/SupplierPilot-AI/infra/scripts/restore-verify.sh:27)

**验收文档需要收窄口径。** M4 的 `1.38s` 来自同容器新数据库的 PostgreSQL 恢复演练，样本文件哈希是对临时文件本身复算，测试没有调用两支交付脚本。README 的 `56/56` 是文档记录，产品改版提交没有新增测试文件。当前提交的 OpenAPI 文件有 **58** 条路径，README 仍写 **55**。干净机器照 README 启动还缺依赖准备。`demo.ps1` 依赖已有 `.venv`，调用基础 Compose，宿主机 PG/Redis 端口映射在 `compose.dev.yml`，脚本即使探测不到 API 仍会打印 `Demo Ready`。`/metrics` 已有路由模板、状态类和内网入口限制，当前指标主要反映单进程 HTTP 状态，无法直接回答 OCR 排队多久、审计积压多少、模型调用有多少笔 `unknown`。[M4 数据](/D:/AIwork/SupplierPilot-AI/docs/M4_MILESTONE_REPORT.md:45) · [恢复测试](/D:/AIwork/SupplierPilot-AI/backend/tests/integration/test_m4_observability_backup.py:61) · [README 验收表](/D:/AIwork/SupplierPilot-AI/README.md:125) · [OpenAPI](/D:/AIwork/SupplierPilot-AI/frontend/openapi.json) · [演示脚本](/D:/AIwork/SupplierPilot-AI/infra/scripts/demo.ps1:16) · [开发 Compose](/D:/AIwork/SupplierPilot-AI/compose.dev.yml:1) · [指标实现](/D:/AIwork/SupplierPilot-AI/backend/app/core/metrics.py:51)

## 4. 面试官最可能追问的三个问题

| 问题 | 当前代码能不能扛住 |
|---|---|
| **审批和撤权同时发生，你的线性化点在哪？证据撤权、项目权限和租户角色撤权都受它保护吗？** | **部分能。** 可以讲清 IAM 行锁、审批事务、审批包摘要和恢复任务。要明确护栏覆盖的是已接入的调用。证据状态检查、源文档分享权限和快捷建项仍有缺口。 |
| **一键启动遇到 90 秒 OCR、页面刷新，或启动请求成功但响应丢失，如何保证一次操作只产生一个项目和一个有效审计？** | **扛不住完整流程。** 单独的 run 和签发具备幂等或重放机制。浏览器编排没有可恢复标识，超时后继续，重试会换键。答题应围绕持久化启动状态和输入就绪条件。 |
| **你如何证明系统发现了真实合规缺陷？换文档类型、换模型，或证据冲突时，误报率和覆盖率是多少？** | **可解释过程，效果证据不足。** 能展示冻结输入、真实模型请求链、引文核验和人工兜底。快问规则拼接，场景缺少带标注的评测。虚构引文被拦截只能证明该类核验有效。 |

## 5. 按 ROI 排序的 Top 5 改进

| 优先级 | 改哪个文件、解决什么痛点 | 验收与预期收益 |
|---|---|---|
| **1. 收敛证据授权** | 在 `audits/service.py`、`reports/service.py`、`capa/service.py` 统一活跃证据授权判断。关联时检查源文档分享权限，报告发布和下载检查有效关联，CAPA 明确区分历史留痕与当前可用于关单的佐证。快捷建项改为显式指定复核人。 | 用真实撤权 API 测 JSON/PDF/XLSX 和 CAPA，再覆盖同租户跨项目及撤权并发。直接关闭最严重的数据可见性缺口。 |
| **2. 让一键启动可恢复** | 改 `DashboardView.vue`、`audits/router.py`、`audits/service.py` 和 `run_service.py`。为一次操作保存稳定幂等键、项目、文档版本及 job ID。复用现有 jobs SSE，展示逐文件状态。失败可重试，部分解析须明确确认，run 冻结前由服务端确认版本就绪。 | 慢 OCR、断网、刷新和重复提交均可继续同一次操作。只生成一份预期 run，失败文件清楚可追踪。 |
| **3. 用实际交付脚本完成一次恢复演练** | 改 `backup.sh`、`restore-verify.sh`、`demo.ps1` 和 `README.md`。从实际 Compose 服务和卷解析备份目标，停写失败或存储缺失即失败，恢复先前运行的服务。恢复到隔离卷后按数据库记录抽查对象字节及哈希。加密产物要有对应的认证解密演练。 | 在含已上传附件和签发报告的环境运行脚本，验证恢复后的报告可下载、权限仍生效，再记录 RPO、RTO 和数据规模。 |
| **4. 给证据快问设清楚的证据门槛** | 改 `rag/ask_service.py`、`rag/search_service.py`、`WorkbenchView.vue`。先把当前功能标为「证据检索摘要」，显示覆盖降级，区分有效期、签发日和无法判断。若加入生成式回答，复用 `gateway.py` 的预算与出口控制，并要求逐项引用。 | 用带标注的四场景样本覆盖日期字段、否定语义、同编号冲突和无证据。记录检索召回、引文准确率及拒答表现，再决定上线文案。 |
| **5. 补齐角色和页面间的业务交接** | 改 `TemplatesView.vue`、`DashboardView.vue`、`App.vue`、`ApprovalsView.vue`、`AuditRunsView.vue`、`AssetsHubView.vue` 和 `GovernanceView.vue`。传递模板、项目、run 和 CAPA ID。复核签发复用持续状态订阅，按权限提供责任人选择，治理表单按 provider 展示凭据并报告真实保存与吊销结果。 | 让审计员和复核员从指定模板一路走到签发和整改关闭。无需手抄 UUID、反复找单或依靠刷新判断结果。 |