# D05 Round 1 — Gemini Technical Proposal: PDF、Word、Excel 文档解析

## 1. 问题背景
SupplierPilot AI 的核心价值在于“可审计的证据链”而非简单聊天。企业供应商审计输入文档高度复杂：
- **PDF**：数字原生 PDF（多栏排版、跨页表格、页眉页脚干扰）、扫描件/图片型 PDF（盖章营业执照、ISO 认证证书、检测报告、手写签字整改单）。
- **Word (`.docx`)**：质量管理手册、SOP、审核报告、包含复杂合并单元格表格与修订记录。
- **Excel (`.xlsx` / `.xls`)**：BOM 表、来料检验记录、CAPA 整改跟踪表、供应商评分表（多 Sheet、合并单元格、公式结果、隐藏行/列、日期/数字格式）。
所有解析结果必须保留**精确可回溯坐标（Provenance）**，使前端可高亮定位到原始 PDF 页码/区域、Word 章节/表格行列、Excel Sheet 名与单元格区间。

## 2. 候选技术选项
- **选项 A：自研标准化解析管线 + 分格式专用开源引擎 + 可插拔 OCR 策略（推荐）**
  - **数字 PDF**：`PyMuPDF (fitz)` 提取文本块 + 坐标 `bbox`（速度快、内存低、C 扩展稳定）+ `pdfplumber`（或 `PyMuPDF.find_tables`）精准提取表格结构转 Markdown/JSON。
  - **扫描/图片 PDF（低文本密度自动触发）**：按部署模式可配置 OCR 适配器：
    - 默认内置轻量方案：`RapidOCR`（ONNX Runtime 版 PaddleOCR，纯 CPU 可跑、离线可用、支持中英文、无 PyTorch GPU 重型依赖）作为离线/私有化默认引擎；
    - 可选高精度云端/多模态增强：在允许外联或私有化部署了 VLM 时，支持配置 `OCR_BACKEND=vlm|rapidocr|tesseract|external_http`（如企业已有 PaddleOCR/Docling/Azure Doc Intelligence 微服务）。
  - **Word (`.docx`)**：`python-docx` 按文档流顺序（遍历 `body` 子元素）保留标题层级、段落索引与表格二维结构（识别跨列/跨行合并单元格），拒绝丢失表格语义。
  - **Excel (`.xlsx`)**：`openpyxl`（`data_only=True, read_only=True` 防内存爆炸）解析多 Sheet、表头推断、单元格坐标（如 `Sheet1!B4:F12`）、合并单元格展开；对遗留 `.xls` 通过 `xlrd` 或可选 LibreOffice 无头转换。
- **选项 B：强依赖外部商业解析 SaaS（LlamaParse / Unstructured API / Textract）**
  - 优点：复杂版面开箱效果好。
  - 缺点：违反私有化离线可用原则；企业审计机密文件无法强制外发第三方云 API；按页计费成本不可控。
- **选项 C：单一大一统深度学习版面模型（如全量 Docling / MinerU + PyTorch GPU）**
  - 优点：复杂科研论文/多栏表格识别精度高。
  - 缺点：镜像体积 4GB–10GB+、无 GPU 时 CPU 极慢且内存占用数 GB，在 16 GB Windows 本地开发机和中小企业 CPU 私有化服务器上极易 OOM。

## 3. Gemini Round 1 提案
采用 **选项 A（统一中间表示 `ParsedDocument` + 轻量化本地默认引擎 + 可插拔外部高精度解析/OCR Adapter）**：
1. **统一结构化中间表示（Canonical Document AST）**：
   - 每个解析成功的文档生成规范化 `ParsedDocument` JSON（存入存储中间产物前缀）并结构化切片入库：
   - 节点类型：`heading` | `paragraph` | `table` | `kv_pair` | `image_ocr`
   - 统一 Provenance Schema：
     - PDF: `{ "type": "pdf", "page": 3, "bbox": [x0, y0, x1, y1], "page_width": 595, "page_height": 842, "ocr": false }`
     - DOCX: `{ "type": "docx", "section_path": ["3. 质量体系", "3.2 来料检验"], "paragraph_index": 42, "table_index": 2, "row_range": [1, 5] }`
     - XLSX: `{ "type": "xlsx", "sheet": "CAPA_Log", "cell_range": "A5:H18", "header_row": 1 }`
2. **解析路由与降级机制**：
   - PDF 逐页检测文本字符数与图像覆盖率：文本页走 `PyMuPDF` 原生解析，低文本密度页（如 `< 30` 有效字符且含大图）逐页降级触发 OCR，避免整份 100 页报告因为 2 页盖章页而全部跑 OCR。
   - 表格保留双表示：既生成人类可读/LLM 友好的 Markdown Table，又保留结构化 `headers + rows` JSON（便于后续精确数值比对）。
   - 解析防护：压缩率检查（防 `.docx`/`.xlsx` Zip Bomb）、页数上限（默认 300 页可配）、单任务解析超时与内存隔离（在独立 Celery `parsing` 队列执行，禁用危险 XML 外部实体 XXE）。
3. **可插拔外部解析器接口（`DocumentParserPort`）**：
   - 允许高预算企业私有化或 SaaS 高级版配置 `PARSER_PDF_ENGINE=local_hybrid|docling_service|azure_docint`，业务层与下游 RAG 完全无感知。

## 4. 待 Codex 重点审核的问题
1. `PyMuPDF (fitz)` 采用 **AGPL-3.0** 许可证！对于闭源商业 SaaS 与企业私有化软件产品，AGPL 是否存在严重合规法律风险？是否必须替换为 Apache/MIT/BSD 友好许可的 `pypdfium2` + `pdfplumber`（基于 `pdfminer.six`，MIT）？
2. `openpyxl` 在 `read_only=True` 模式下**无法读取合并单元格信息 (`merged_cells`)**！在保留大表格低内存的前提下应如何正确处理合并单元格与公式未缓存值（`data_only=True` 返回 `None` 的情况）？
3. `RapidOCR`（ONNX 模型文件 ~15–20MB）是打进 Worker 镜像还是首次按需下载？离线私有化环境如何保证开箱可用？
