# D12 Round 2 独立技术审计

**结论：Round 1 的统一镜像、非 root、独立迁移和可选监控方向可以保留，但目前不能作为私有化交付或生产升级方案批准。** 备份无法证明跨存储一致，PITR 方案不成立，离线依赖和回滚兼容窗口也未定义。以下为设计审计；仓库目前主要是研究文档，尚未发现可供验证的 Compose、Dockerfile 或运维脚本，因此不能声称这些问题已在实现中复现或修复。

优先级：**P0** 为交付或数据安全阻断项；**P1** 为上线前必须关闭；**P2** 为需要验证的工程约束。

## 1. Windows、WSL2 与容器权限

### P1：固定 UID 不能解决 bind mount 权限

Round 1 规定 `uid=10001`，但这只规定容器内进程身份，**不会自动让宿主目录可写**。Linux 文件系统上的 bind mount 遵守宿主 UID/GID 和目录权限；WSL 的 Windows 挂载盘还受 DrvFs、Windows ACL、挂载选项及 Docker Desktop 映射影响，不能假设 `chown` 能统一修复。

建议冻结以下规则：

- Windows 开发优先将仓库放在 WSL Linux 文件系统，例如 `~/projects/SupplierPilot-AI`，从 WSL 执行 Compose；避免从 `/mnt/c`、`/mnt/d` 挂载热重载源码。Docker 文档指出 Linux 文件系统挂载的性能更好，且 Linux 容器的文件变更通知依赖原文件位于 Linux 文件系统。当前仓库位于 `D:`，若直接通过 Windows 文件系统挂载，必须单独验证热重载。 [Docker WSL 最佳实践](https://docs.docker.com/desktop/features/wsl/best-practices/)
- PostgreSQL、Redis、上传文件及应用缓存默认使用 **named volume**；源码只读 bind mount，开发时产生的缓存、虚拟环境和 `node_modules` 放独立卷，避免覆盖镜像内依赖。
- Dockerfile 使用 `COPY --chown=10001:10001` 管理镜像内文件；对新建数据卷，通过受控初始化步骤设置属主后再以非 root 运行。已有卷、rootless Docker 和 user namespace 映射需单独测试；不要递归 `chown` 客户任意宿主路径，也不要用 `chmod 777`。
- 确需可写 bind mount 时，在目标环境预检实际 UID/GID、目录创建与写入；WSL Linux 源码目录可配置开发 UID/GID 与宿主匹配，但生产镜像保持固定身份。Windows 盘不承诺 POSIX 权限语义。

### P1：CRLF 和可执行位需要仓库、构建、运行三层约束

`#!/bin/sh\r` 会导致解释器路径带 `\r`，出现 `not found`；仅在 Dockerfile 里修复复制品，无法修复直接从宿主 bind mount 运行的脚本。

- 在 `.gitattributes` 对 `*.sh`、Dockerfile 和相关配置强制 LF；CI 检查已跟踪文件是否包含 CRLF，并检查 shell 脚本可执行位。
- 镜像构建使用 `COPY --chmod=755` 或等效方式；生产运行镜像内脚本，不从 Windows bind mount 覆盖入口脚本。
- 为 Windows 用户提供明确入口：PowerShell 包装器或文档化的 WSL 调用；不要暗示 PowerShell 能原生执行 `.sh`。
- 在 Windows Git 默认换行设置、WSL Linux 目录、Windows 挂载盘各做一次冷启动及脚本测试。LF 和权限约束可防止已知故障，不能声称对所有 Windows ACL 配置“根治”。

## 2. 迁移、开发体验与回滚

### P0：一次性容器只解决启动顺序，不解决发布协调

`service_completed_successfully` 可以让 Compose 在依赖服务成功退出后启动 API/worker；数据库还应使用 `service_healthy`。但它不是分布式发布锁，也不能证明每次升级都执行了**目标镜像对应的迁移**。 [Docker Compose 启动顺序](https://docs.docker.com/compose/how-tos/startup-order/)

建议基础模型：

```yaml
services:
  migrate:
    image: ${BACKEND_IMAGE:?set immutable image reference}
    command: ["alembic", "upgrade", "head"]
    restart: "no"
    depends_on:
      db:
        condition: service_healthy

  api:
    image: ${BACKEND_IMAGE:?set immutable image reference}
    command: ["api"]
    depends_on:
      migrate:
        condition: service_completed_successfully

  worker:
    image: ${BACKEND_IMAGE:?set immutable image reference}
    command: ["worker"]
    depends_on:
      migrate:
        condition: service_completed_successfully
```

这是**服务模型示意**，不是完整升级脚本。发布工具必须显式选择目标 digest、受控重建并等待迁移服务，检查其退出状态与数据库实际 revision，然后才更新应用；不能仅凭上一次退出为 0 的容器判断当前版本安全。迁移使用数据库级 advisory lock、有限等待和明确失败退出，防止两个部署者同时迁移。失败或部分完成时停止发布，检查事务性和实际 schema 后按迁移专属 runbook 处理，不能盲目重试。

本地提供两条明确入口：

1. **基础设施模式**：只启动 PostgreSQL/Redis；开发者在宿主环境执行迁移与应用，避免为了写代码启动全栈。
2. **全栈模式**：Compose 运行迁移后启动应用；修改迁移文件时有显式重跑命令，测试失败、修复及重启路径。避免 `--abort-on-container-exit` 因迁移正常退出而终止全栈。

Compose 默认会自动读取同名 override 文件。生产若误带开发覆盖，可能暴露端口或挂载源码；建议开发文件命名为显式 `compose.dev.yaml`，所有环境固定使用 `-f` 列表，并在交付前检查 `docker compose config` 的最终结果。 [Docker Compose 文件合并](https://docs.docker.com/compose/how-tos/multiple-compose-files/merge/)

### P0：Expand-Contract 不等于“未删列即可回滚”

新增非空约束、修改语义、枚举、默认值、数据格式、任务 payload，或新版本写入旧版本无法识别的数据，都可能使旧镜像无法运行，即使没有删除列。

发布合同应明确：

- **Expand**：先增加旧版本可容忍的结构；旧、新 API 和 worker 都能读写；必要时双写，后台回填可重试、可观察。
- **切换**：完成回填及一致性校验，部署新读路径，并验证旧版本仍能处理新写入的数据和队列消息。
- **Contract**：只有旧版本、旧 worker 和旧消息均退出支持窗口，回滚期限结束后，才在后续独立发布删除旧结构。Contract 后禁止承诺简单镜像回退。
- 建立 `应用版本 × schema revision × 消息格式` 兼容矩阵。`/health/ready` 检查**兼容区间**，不能机械要求数据库 revision 等于应用的 `head`，否则新 schema 上的旧实例会在滚动发布时失去就绪状态。
- Compose 单机 `up` 不自动等价于具备零停机保证的滚动发布。要么实现并演练多实例、流量切换与 worker 排空，要么明确维护窗口及停机预期。
- 恢复升级前快照意味着丢弃快照后的写入；恢复前必须停写、停止 worker、确定 RPO 和恢复决策，不能把数据恢复称为无损回滚。

## 3. 完全离线交付：镜像之外的依赖闭包

### P0：`docker save/load` 不是离线验收

交付物可以将资源烘焙进镜像，也可以通过**版本化、校验过的离线资源包**交付并配置本地路径；关键是运行时不依赖公网，且资源版本与应用绑定。以下清单至少覆盖 Round 1 的盲区：

| 依赖 | 审计要求 |
|---|---|
| PostgreSQL + pgvector | 固定 PostgreSQL 主版本、pgvector 版本、目标架构及镜像 digest；离线包包含实际使用的 pgvector 镜像，而非只包含普通 PostgreSQL。验证 `CREATE EXTENSION vector`、备份恢复与扩展兼容性。`save/load` 后确认本地引用能匹配 Compose；不得假设所有环境的 registry digest 引用均自动可用。 |
| RapidOCR | 固定库、ONNX Runtime、检测/方向分类/识别模型、语言、字典及配置；显式指定本地路径并校验哈希。是否随 wheel 附带模型取决于版本和所选模型，不可一概假设都会下载或都已内置；对所有支持语言做冷缓存实测。 [RapidOCR 安装说明](https://github.com/RapidAI/RapidOCRDocs/blob/main/docs/install_usage/rapidocr/install.en.md) |
| CJK 字体 | 后端 PDF 生成/渲染镜像安装并配置授权允许分发的中日韩字体及 fontconfig；前端所需字体本地托管。检查字形、换行、导出及授权。 |
| tiktoken | 固定实际使用的全部 encoding 及对应缓存文件、哈希；设置只读可信缓存目录，按固定版本初始化。冷缓存时其加载逻辑可能请求远程资源，不能只安装 Python 包。 [tiktoken 加载实现](https://github.com/openai/tiktoken/blob/main/tiktoken/load.py) |
| PDF.js | 同版本打包 worker、CMaps、standard fonts、所需 WASM，并配置为同源本地 URL；用包含 CJK、缺字字体和相关编码的 PDF 验证预览与定位。 |
| Google Fonts/CDN | 清除 `fonts.googleapis.com`、`fonts.gstatic.com`、CDN 脚本、远程 CSS、图片及 source map 等运行时引用；字体和静态资源本地托管。 |
| 其他运行依赖 | 交付实际启用的数据库、Redis、对象存储、反向代理、监控与运维工具镜像；盘点模型/embedding 服务、许可证验证、DNS、时间同步、证书链、更新检查、遥测及外部身份服务。依赖企业内部服务时写入前置条件，不称为自包含。 |

离线包还应包含镜像/资源清单、版本、架构、SHA-256、许可证、签名或可信校验信息、Compose 文件和导入说明；镜像 digest 固定供应链身份，**仅有哈希不能证明来源可信**。构建阶段所需基础镜像、Python/npm 包和 OS 包若也要求在客户环境构建，还需提供对应离线仓库；更简单的交付是联网构建、断网运行。

**验收门槛：**在全新机器上导入包，阻断公网 DNS 和出站连接、清空所有模型及浏览器缓存，仅保留文档列出的内部依赖；完成启动、中文扫描件 OCR、PDF 预览与引用定位、token 计算、报告导出、备份恢复。收集容器和浏览器网络请求，任何非预期外联或运行时下载均失败。

## 4. 备份与恢复

### P0：Round 1 的 PITR 表述不成立

`pg_dump -Fc` 是逻辑备份；**不能将其作为 WAL 重放的物理基备份**。PITR 必须有匹配的物理 base backup、从基备份起连续可用的 WAL、时间线历史和经过测试的恢复流程；还需监控归档中断与容量。 [PostgreSQL 连续归档文档](https://www.postgresql.org/docs/13/continuous-archiving.html)

逻辑备份仍可作为独立恢复手段，但应额外处理角色、权限、扩展和版本兼容。SaaS 若使用托管数据库，应说明由供应商负责的基备份、PITR、保留期和恢复权限，不能默认应用脚本覆盖这些职责。

### P0：数据库快照与对象增量同步没有共同恢复点

`pg_dump` 自身一致，不代表其引用的文件在另一次 `rsync` 或对象存储复制中也一致。备份期间的上传、覆盖、删除可能造成数据库有记录但文件缺失，或文件与记录版本不匹配。

**首版建议采用可证明的停写方案**：

1. 暂停入口写入、排空 API 写请求和 worker，并暂停删除/生命周期任务；确认无在途上传与后台写入。
2. 记录备份 ID、数据库快照时间及应用/schema/扩展版本；备份数据库和对象存储，生成对象 key、版本 ID、大小、校验值清单。
3. 校验数据库引用的对象均存在且版本匹配，备份成功后才恢复写入；失败则告警并保持明确状态。
4. 如需在线备份，必须先设计不可变对象版本、数据库引用版本、删除保留与按恢复点重建对象集合的协议，并用并发上传/删除故障注入证明；单独开启对象版本控制或跨区复制不自动建立一致性。

PITR 恢复到任意时间点时，同样要能重建该时间点数据库所引用的对象版本；否则只能承诺数据库 PITR，而非整个平台 PITR。明确各部署模式的 RPO、RTO、保留期、备份失败告警及不可变/异地副本；跨区复制可能传播误删或损坏，不能单独视为备份。

### P0：密钥分离不等于可恢复

- 分别管理应用数据加密密钥、备份加密密钥及其密钥加密密钥；与备份数据分离权限、位置和管理主体。禁止把密钥与备份一起写入清单或日志。
- 记录密钥标识、版本、轮换与历史密钥保留策略；私有离线环境需要离线密钥托管和授权恢复流程。密钥丢失时，加密备份即使校验通过也无法恢复。
- 使用认证加密、可信签名或 MAC 保护备份及清单；SHA-256 可检测意外损坏，但若清单和数据被一并篡改，不能证明真实性。

### P1：临时库导入不构成完整恢复演练

定期在**隔离环境**恢复数据库、匹配的对象版本、配置和所需历史密钥，阻断真实邮件、外部回调及生产任务消费；然后验证扩展与 schema、应用启动、租户隔离、对象引用与哈希、解密、OCR/预览等关键业务流程。记录恢复点、数据损失范围、耗时与 RTO/RPO 是否达标，并演练损坏备份、缺失对象、缺失 WAL 和不可用密钥。成功的 `pg_restore` 只能证明部分恢复链路。

## 5. `/metrics` 安全与其他工程风险

### P1：内网或令牌需要落实为可验证的边界

“内网/监控令牌”过于模糊。默认不经公网反向代理暴露 `/metrics`；优先独立监听地址/端口并用网络策略限制采集器。跨主机采集使用 TLS/mTLS，或经 TLS 的专用代理验证可轮换的最小权限令牌；不得把令牌放 URL、镜像或日志。配置 Prometheus 安全保存凭据，并测试未授权请求和公网路径均被拒绝。

指标标签禁止 `tenant_id`、`user_id`、文档名、请求 ID 等高基数字段及敏感内容；成本或租户数据需要聚合和授权。日志中的租户/用户标识也需按访问控制、保留期和脱敏策略处理。

### P1–P2：Round 1 另外三处未经证明的承诺

- **就绪探针**：每次 readiness 都实际写对象存储会引入副作用、成本和放大故障；改为限频、带超时的依赖探测及缓存状态，并区分关键依赖和可降级能力。`live` 保持无外部依赖。
- **Worker 停机**：60 秒无法保证长 OCR/LLM 任务完成；需要任务超时、幂等、重试、确认机制及 worker 排空策略，故障注入验证重复执行和中断恢复。
- **资源与镜像**：`<2.5 GB` 是待基准测试的目标，非已证明事实；OCR 模型、并发 worker、构建峰值和 WSL VM 都会改变结果。相同 backend digest 也不能保证配置、挂载、密钥和数据库状态“零漂移”。Nginx 非 root、Brotli 模块可用性及 SSE 超时亦需实际构建验证。

## 发布准入条件

至少关闭以下阻断项后，才能把 D12 标记为可交付：

1. 在 Windows/WSL2 和目标 Linux 环境完成权限、LF、冷启动与热重载验收。
2. 完成迁移锁、失败处理、版本兼容矩阵，以及新旧 API/worker 混跑和回滚演练。
3. 用全新、断外网环境完成离线包验收，证明所有声明功能无隐式外联。
4. 实现并演练数据库与对象的共同恢复点、密钥恢复及完整业务验证；PITR 使用物理基备份和连续 WAL。
5. 验证 `/metrics` 默认访问边界、凭据保护及标签基数控制。

当前环境为只读，未写入已有的空文件 [D12_r2_codex.md](/D:/AIwork/SupplierPilot-AI/docs/research/D12_r2_codex.md)；以上为完整审计结果。