# SupplierPilot AI

**[在线体验 SupplierPilot AI ↗](https://mkcabrera566-lgtm.github.io/SupplierPilot-AI/)** · 免登录，无需 API Key，使用模拟数据

**核对供应商资质，定位冲突原文，交给独立复核员签批。** 同一张证书，PDF 写着 2027 年到期，Excel 却登记为 2026 年。系统把它们与 Word 确认函按证书编号关联，展示日期和原文位置，保留审批人、材料版本及报告记录。

[一分钟演示](#一分钟演示) · [评测与失败样本](bench/README.md) · [架构与审批恢复](docs/review-architecture.md) · [手机截图](docs/images/mobile.png) · [本地服务](#本地服务)

Python 3.12 · FastAPI · LangGraph · PostgreSQL 16 / pgvector · Redis 7 · Vue 3 · TypeScript

![静态演示中对比证书、台账与确认函的到期日](docs/images/review.png)

## 一分钟演示

打开 [GitHub Pages 演示](https://mkcabrera566-lgtm.github.io/SupplierPilot-AI/)，或下载仓库后双击 `demo/index.html`，无需安装、账号或 API Key。也可在仓库根目录运行 `python -m http.server 8792 --bind 127.0.0.1 --directory demo`，打开 [本机演示](http://127.0.0.1:8792/)。

1. 选择「恒屿精密制造」，查看台账 C5 和 Word 正文第 2 段，对照 PDF 第 1 页。
2. 看完三份原文后填入建议，选择「退回补证」，下载 JSON 复核记录。
3. 切换「澄海工业设备」。确认函把编号和日期分成两段，规则没有成功配对。[查看人工发现漏检的案例](docs/images/manual.png)。

演示从实际解析结果选取四组模拟数据，原文按文本重排，复核动作在浏览器中模拟。刷新即清空。完整服务支持文件上传、权限校验、持久化审批和报告签发。[GitHub Pages 发布流程](.github/workflows/portfolio-demo.yml) 只打包四个静态演示文件。

## 实测表现

用 8 种模板生成 24 组、72 份文件，经过解析、分块、字段配对和冲突检测。[逐例数据](bench/results.json)包含期望值、实际值、定位和冲突标签。

| 核验项 | 本地结果 |
|---|---|
| 编号与到期日同时正确 | 66 / 69，95.7%。另有 3 份非法日期均未被接受 |
| 已提取证据定位 | 66 / 66，按页码、单元格或段落路径核对 |
| 同证书跨文档冲突 | 12 真阳性、0 误报、3 漏检、9 真阴性。召回率 80%，F1 88.9% |
| 后端回归 | 119 项通过，0 失败，0 跳过，1 条依赖预警 |
| 浏览器回归 | Chromium 1440px、390px，分别走完四个案例 |

测试集用于回归，未覆盖真实客户版式和扫描件 OCR 效果。详见[评测方法](bench/README.md)。

## 系统设计

| 业务问题 | 实现 |
|---|---|
| 如何回看材料 | [解析器](backend/app/adapters/parser)输出页码与区域、工作表与单元格、正文路径。Excel 区分缓存和公式，Word 保留段落与表格结构 |
| 如何减少误报 | [证书核验](backend/app/core/certificate_conflicts.py)区分签发日与到期日，要求同编号、不同文档、不同到期日。歧义文本不强行配对 |
| 如何中断和恢复 | [LangGraph](backend/app/modules/audits/workflow/audit_graph_v1.py)按检查项处理，冻结审批包后暂停。恢复任务核对检查点、决策与审批修订 |
| 如何隔离权限 | PostgreSQL 行级安全、项目附件授权、人员职责分离与提交时复核。审查台在展示 Excel 和 Word 前校验解析批次 |
| 如何处理故障 | 事务 Outbox、任务租约与幂等签发。使用临时 PostgreSQL 和 Redis 验证迁移、重试和备份恢复 |

[完整架构](docs/ARCHITECTURE.md) · [数据模型](docs/DATABASE.md) · [API 文档](docs/API_SPEC.md) · [设计决策](docs/adr/)

<details>
<summary>查看完整服务已有界面截图</summary>

| 审查台 | 原文定位 |
|---|---|
| ![批量上传](docs/images/02-dashboard.png) | ![PDF 定位](docs/images/03-workbench.png) |

</details>

## 本地服务

以下命令用于 Windows PowerShell 全新开发环境。准备 Python 3.12、uv、Node.js 20+ 和 Docker Desktop。确认 5432、6379、8000、5173 端口可用。已有实例应沿用配套的数据库凭据及加密密钥，避免对业务库运行演示初始化。

~~~powershell
cd backend
uv sync --locked --extra dev
.\.venv\Scripts\python.exe scripts/init_local.py
cd ../frontend
npm ci
cd ..
powershell -ExecutionPolicy Bypass -File .\infra\scripts\demo.ps1 -PrepareOnly
~~~

初始化工具仅新建根目录 .env，已有文件会被保留。首次创建演示账号时请保存终端生成的密码。分别从仓库根目录在三个终端运行以下命令。

~~~powershell
# 1. API
cd backend
.\.venv\Scripts\python.exe run_dev.py

# 2. 本地调度和 Worker
cd backend
.\.venv\Scripts\python.exe -m app.worker.runner --dispatch-mode=inline --poll-interval=1.5

# 3. 前端
cd frontend
npm run dev
~~~

打开[工作台](http://127.0.0.1:5173)或 [OpenAPI](http://127.0.0.1:8000/docs)。租户为 `demo-corp`，审计员 `auditor@demo.local` 发起任务，复核员 `reviewer@demo.local` 审批，管理员 `admin@demo.local` 查看治理配置。默认使用本地规则，关闭 OCR 和公网模型出口。[样例文件与上传步骤](examples/README.md)

## 验证

~~~powershell
cd backend
uv run --locked --extra dev ruff check app tests
uv run --locked --extra dev lint-imports
uv run --locked --extra dev python scripts/test_isolated.py -rP
cd ../frontend
npm run build
~~~

隔离脚本需要 Docker。它创建随机本机端口、临时凭据和专用容器，运行迁移及全量测试，结束时只清理本次创建的容器。部分测试会写入或清理合成数据，请使用隔离脚本。若只验证解析与评测，执行 `uv run --locked --extra dev python -m pytest tests/unit tests/eval -q`。
