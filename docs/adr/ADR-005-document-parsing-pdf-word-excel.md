# ADR-005：PDF、Word、Excel 文档解析

- **ADR 编号**：ADR-005
- **关联问题**：D05 — PDF、Word、Excel 文档解析
- **状态**：`Approved`（Codex Round 4 复核结论：`APPROVED_WITH_RESIDUAL_RISKS`；上线以文末验收测试通过为准）
- **决策日期**：2026-12-03
- **参与角色**：Gemini（Project Commander）、Codex（Technical Implementation Lead）
- **实际讨论轮次**：5 轮（Round 1 → Round 2 → Round 3 → Round 4 → Round 5）
- **关联 ADR**：ADR-004、ADR-006、ADR-008、ADR-011、ADR-012

---

## 1. 问题背景
SupplierPilot AI 处理企业供应商提交的复杂多格式原始文件（数字与扫描 PDF、含合并表格与修订的 Word `.docx`、含多 Sheet/合并格/公式的 Excel `.xlsx`/`.xls`）。解析必须做到开源许可合规、支持私有化离线运行、安全抵御恶意文档攻击，并输出可精确回溯高亮的坐标与结构化证据。

## 2. 技术选项
- **选项 A：许可洁净的专用开源解析栈（`pypdfium2` + `pdfplumber` + `python-docx` + 两阶段流式 `openpyxl` + 离线预置 `RapidOCR`）+ 可插拔外部解析/OCR 端口**
- **选项 B：强依赖外部商业解析 SaaS（LlamaParse / Unstructured API / Textract）**
- **选项 C：默认捆绑重型深度学习 GPU 管线（全量 Docling / MinerU + PyTorch）**

## 3. Gemini 提案（Round 1）
建议选项 A，初期提议使用 `PyMuPDF` + `pdfplumber` + `RapidOCR` + `python-docx` + `openpyxl(read_only=True, data_only=True)`，并提出了 `PyMuPDF` AGPL 许可与 `openpyxl` 只读合并单元格风险供 Codex 重点审计。

## 4. Codex 审核（Round 2 & Round 4）
Codex 在 Round 2 精准拦截三大 P0 阻塞并在 Round 4 给出 **`APPROVED_WITH_RESIDUAL_RISKS`**：
1. **许可合规 P0**：彻底移除未获商业授权的 `PyMuPDF`（AGPL-3.0），切换为 `pypdfium2`（Apache-2.0/BSD-3-Clause）+ `pdfplumber`（MIT），按平台生成完整 SBOM 与许可 notices。
2. **Excel 证据保真 P0**：采用 OOXML 关系映射 + 流式 XML 合并区解析 + `openpyxl read_only=True` 两阶段解析；公式同时保留公式串、缓存值与 `cache_status`（`present_unverified` | `missing` | `error`），绝不把未知/缺失缓存当成 `0` 或空串；`.xls` 走独立适配器且不冒充原坐标。
3. **安全隔离 P0**：队列不等于安全边界，必须运行在受监督的受限子进程/容器中（限制内存、CPU、墙钟时间、临时盘、进程数、页面像素与 DPI，默认无外网，超限终止整个进程组）；全面防御 OOXML ZIP Bomb、实体扩展与畸形 XML。
4. **离线 OCR 与坐标合同 P1**：模型/字典/哈希预置进独立 `worker-ocr` 镜像或只读离线包并断网实测；OCR 采用逐页质量检测 + 区域级路由，原生文本与 OCR 分开保留；**明确唯一无歧义的 PDF 坐标系合同**（供 ADR-011 前端 `PageViewport` 映射）。

## 5. 讨论记录
- **Round 1（Gemini）**：提出统一中间表示 `ParsedDocument` 与轻量化开源解析栈（[D05_r1_gemini.md](../research/D05_r1_gemini.md)）。
- **Round 2（Codex）**：指出 PyMuPDF AGPL 风险、Excel 合并/公式静默失真、OOXML/进程隔离不足、OCR 离线与路由盲区及坐标合同缺口（[D05_r2_codex.md](../research/D05_r2_codex.md)）。
- **Round 3（Gemini）**：全盘采纳并修订为许可洁净栈、两阶段 Excel、受监督隔离执行与离线预置 RapidOCR（[D05_r3_gemini.md](../research/D05_r3_gemini.md)）。
- **Round 4（Codex）**：复核通过（`APPROVED_WITH_RESIDUAL_RISKS`），要求在 ADR-005 锁定无歧义 PDF 坐标原点/单位合同与 6 项上线测试（[D05_r4_codex.md](../research/D05_r4_codex.md)）。
- **Round 5（Gemini 最终决策）**：固化唯一 PDF/表格/Excel/Word 坐标契约与全部残余风险验收项，正式批准 ADR-005。

## 6. 最终决策
正式批准 **选项 A（许可洁净解析栈 + 离线预置 RapidOCR + 受监督隔离解析边界 + 强版本化 Provenance 契约）**：
1. **默认解析引擎矩阵（零 AGPL 污染）**：
   - **PDF**：`pypdfium2`（文本提取与页面光栅渲染）+ `pdfplumber`（线条与表格结构候选提取）。严禁将未获商业授权的 `PyMuPDF`/`MuPDF` 引入直接或传递依赖，CI 生成 SBOM 自动检查。
   - **OCR**：默认离线 `RapidOCR`（ONNX Runtime CPU，锁定推理库、检测/方向/识别模型、字典版本与 SHA-256），烘焙入独立 `worker-ocr` 镜像（或版本化只读离线卷）；启动校验哈希。云端/VLM OCR 仅作显式授权的可插拔适配器（`OCRPort`），默认关闭。
   - **Excel (`.xlsx`)**：两阶段安全流式解析——先经 OOXML 关系映射与受限流式 XML 解析提取 `mergeCell ref`（校验无越界/冲突），再以 `openpyxl(read_only=True)` 流式读值并关联锚点；独立保存 `raw_anchor_value`、`merge_span`、`derived_display_value`、`formula_expr`、`cached_value` 与 `cache_status`（`present_unverified` | `missing` | `error`），缺失缓存显式标 `missing` 绝不转 `0`/空串。遗留 `.xls` 走独立受限适配器（`xlrd` 或隔离转换并显式标 `derived_from_conversion`）。
   - **Word (`.docx`)**：`python-docx` + 安全 XML 防护，遍历正文、页眉页脚与表格，保留 `part`、`structure_path`、表格行列与合并锚点；无法稳定定位元素显式记录 `unparsed_elements`，**明确不承诺 DOCX 固定页码**。
2. **唯一无歧义 `CanonicalProvenance` v1 契约（与 ADR-011 共享）**：
   - **顶层元数据**：`contract_version: "1.0"`, `document_sha256`, `parser_name`, `parser_version`, `ocr_model_version`, `parse_status` (`complete` | `partial` | `failed`), `warnings[]`。
   - **PDF 坐标标准**：
     - `page`: **1-based** 整数；
     - `coord_unit`: 固定 **`pdf_points` (1/72 inch)**；
     - `coord_origin`: 固定 **`bottom_left`**（相对指定 `reference_box`）；
     - `reference_box`: 固定为 **`crop_box`**（并同时记录 `crop_box` 与 `media_box` 原始 `[x0, y0, x1, y1]` 及 `rotation_deg ∈ {0,90,180,270}`）；
     - `regions`: 支持单个或多个区域（跨行/跨页表格），每个区域含 `bbox: [x0, y0, x1, y1]` 及可选 `polygon`（倾斜/透视 OCR 文本）；
     - OCR 像素框必须经记录的 `render_dpi` 与 `image_to_pdf_matrix` 逆变换回上述标准 PDF 坐标，并保留 `ocr_confidence` 与 `source_type` (`native_text` | `ocr` | `table_cell`)。
   - **表格**：每单元格保存 `row`, `col`, `row_span`, `col_span`, `text`, `source_regions[]`, `extraction_method`, `confidence`；Markdown 仅为派生展示。
3. **OCR 路由与无损共存**：
   - 采用逐页文本质量评估（有效字符、乱码/替换符率、图像区域占比）+ 必要区域级 OCR；原生文本与 OCR 结果分开保留来源、置信度与冲突标记，低置信度/分歧标 `needs_visual_review`，绝不覆盖原文本。
4. **安全与故障隔离**：
   - `OOXMLSecurityGuard` 强制限制 ZIP 压缩大小、条目数、单条目/总实际解压字节、压缩比、嵌套深度、路径穿越、DTD/外部实体/实体扩展（验证全部 XML 入口，不仅依赖单一库）、Sheet/行列/共享字符串上限、禁宏与外链。
   - 每个解析任务运行在独立受限子进程/容器监督器内，强制内存、CPU、墙钟时间、临时目录、单页最大像素/DPI 与并发上限，默认无外网访问；超限由外部监督者终止整个进程组；单页失败记录部分结果并置 `parse_status = 'partial'`，绝不伪造完整成功。

## 7. 放弃方案
- **放弃默认 `PyMuPDF`**：AGPL-3.0 许可对闭源 SaaS 与企业私有化存在法律阻塞风险。
- **放弃强依赖外部商业解析 API（选项 B）**：违反私有化离线与企业数据不出境红线。
- **放弃默认重型 PyTorch GPU 解析镜像（选项 C）**：镜像体积与 CPU 内存占用超出 16 GB 本地开发及中小企业私有化承载范围。

## 8. 风险与未解决项
- **残余风险 1（复杂无框线/扫描表格精度）**：`pdfplumber` 依赖启发式线条/布局，复杂扫描表需通过标注金样本实测校准，并在低置信度时引导人工复核。
- **残余风险 2（手写体与印章）**：RapidOCR 默认不承诺手写签名与印章识别，关键证照盖章页需在审核工作台直接呈现原页裁剪供人工核验。
- **残余风险 3（目标环境 RSS 与吞吐待实测）**：OCR 并发数、每进程 RSS 与超时阈值须在目标 Linux 与 Windows 环境实测标定。

## 9. 实施方式
- `backend/app/modules/documents/ports/parser.py` 定义 `DocumentParserPort`、`OCRPort` 与 `CanonicalProvenance` v1 Pydantic Schema。
- `backend/app/adapters/parser/` 分别实现 `pdf_parser.py`、`docx_parser.py`、`xlsx_parser.py`、`ooxml_guard.py` 与 `rapidocr_adapter.py`。
- 独立子进程监督封装 `subprocess_runner.py` 执行隔离解析。

## 10. 测试方法
构建涵盖中英文扫描件、混合页、旋转/裁剪页、跨页表格、大 Excel 合并与缺缓存公式、`.xls`、ZIP Bomb/XXE/畸形文件与完全断网环境的自动化金样本测试集。

## 11. 验收标准
1. 全平台镜像与离线包 SBOM 审核通过，零未授权 `PyMuPDF`/`MuPDF` 依赖。
2. Excel 金样本验证原坐标、合并锚点、公式与 `cache_status` 准确无误，缺失缓存绝不转 `0`/空串。
3. ZIP Bomb、伪造大小、路径穿越、实体扩展、超大 XML/图片与超时样本均被准确拦截且宿主进程存活、无外联。
4. 完全断网冷启动完成中英文扫描件 OCR；模型缺失或哈希不符明确失败；标注集产出 OCR 触发漏检/误触发与识别率基线。
5. 0/90/180/270° 旋转、非零 CropBox、多栏与跨页表格的坐标叠加回放误差达标，无法定位节点显式标不可精确定位。
6. 在 Local / SaaS / Private 目标环境完成峰值 RSS、冷启动、吞吐与并发实测并锁定限额。
