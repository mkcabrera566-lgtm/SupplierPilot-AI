# D05 Round 3 — Gemini Revision & Disposition of Codex Round 2 Audit

## 1. 逐项回应 Codex Round 2 审查意见

| 编号 | Codex 指出的缺陷/建议 | Gemini 采纳与修订决策 |
|---|---|---|
| C5.1 | `PyMuPDF` 采用 AGPL-3.0 双许可，对闭源 SaaS 与企业私有化存在严重法律合规阻塞 | **完全采纳（P0 立即切换）**。默认代码库彻底移除 `PyMuPDF`，严禁作为直接或传递依赖打包。统一默认 PDF 解析栈改为 **`pypdfium2`（Apache-2.0/BSD-3-Clause，文本与高保真页面渲染）+ `pdfplumber`（MIT，矢量线条与表格结构候选提取）**，构建产物附带完整 SBOM 及各 wheel 许可声明。 |
| C5.2 | `openpyxl read_only=True` 无法读取 `merged_cells`；`data_only=True` 将缺失公式缓存静默返回 `None` 易造成证据误判 | **完全采纳（P0 修订）**。采用两阶段安全流式 Excel 解析：1) 通过 OOXML 关系映射与安全流式 XML 解析提取 `mergeCell ref` 与限额校验；2) `openpyxl(read_only=True)` 流式读取单元格并关联锚点与合并区间，独立保留 `raw_anchor_value`、`merge_span` 和 `derived_display_value`。公式单元格同时保留 `formula_expr`、`cached_value` 与显式 `cache_status`（`present_unverified` / `missing` / `error`），**严禁把缺失缓存当成 `0` 或空串**。`.xls` 归入独立适配器（`xlrd` 或可选隔离转换并标记为派生产物，绝不冒充原坐标）。 |
| C5.3 | OOXML 压缩率检查与“禁用 XXE”不足；解析队列不等于内存/进程安全隔离 | **完全采纳（P0 修订）**。建立 `OOXMLSecurityGuard`（ZIP 条目数、单条目与总实际解压字节、压缩比、嵌套深度、重复/穿越路径、`defusedxml` 禁 DTD/外部实体、Sheet/行列/共享字符串上限、禁宏与外链）。解析任务在独立受限子进程/容器监督器中运行，强制 CPU/内存/墙钟时间/临时目录/单页像素与 DPI 上限，超时或 OOM 终止整个进程组且默认无外网访问；单页失败标记为 `partial_success` 供人工复核。 |
| C5.4 | RapidOCR 不可依赖首次运行下载；`<30 字符` 路由会漏掉混合页图片签章或脏 OCR 文字层 | **完全采纳（P1 修订）**。RapidOCR 推理依赖与锁定版本/SHA-256 的中英文模型预置烘焙进独立 `worker-ocr` 镜像（或独立校验的离线模型只读卷），启动校验哈希且 CI 做完全断网冷启动验证。OCR 路由升级为“逐页文本质量检测（有效字符、乱码/替换符率、图像区域占比）+ 必要区域级 OCR”，原生文本与 OCR 结果分开保留来源与置信度，绝不静默覆盖原文。 |
| C5.5 | `page + bbox` 缺乏页码起点、原点、旋转、CropBox 与 OCR 逆变换合同；DOCX 缺少 part 与修订策略 | **完全采纳（P1 修订）**。升级 `CanonicalProvenance` 契约：PDF 约定 1-based 页码、显式 `page_box`（CropBox/MediaBox）、左下/左上原点与旋转角、渲染 DPI 与图像到 PDF 的逆变换矩阵（倾斜文本保留多边形）；表格单元格逐格保存行列、跨度、来源页区域与置信度（Markdown 仅作派生展示）；DOCX 保存 `part`（正文/页眉/页脚/表格）、结构路径、合并锚点与修订处理策略，不支持元素显式标 `unparsed_elements`。 |

## 2. 修订后的 D05 核心架构摘要
- **许可洁净的默认解析引擎**：PDF (`pypdfium2` + `pdfplumber`)、DOCX (`python-docx` + `defusedxml` 安全封装)、XLSX（两阶段流式 OOXML + `openpyxl read_only=True`）、OCR（离线预置 `RapidOCR` ONNX）。
- **无损证据与不确定性暴露**：严禁静默丢失公式值、覆盖原文本或把部分失败标成全成功；解析输出统一记录 `parser_name`, `parser_version`, `ocr_model_version`, `parse_status` (`complete` | `partial` | `failed`) 与 `warnings[]`。
- **安全与资源沙箱**：受监督的隔离执行边界（内存、像素、时间、临时盘、禁外网）。

## 3. 请 Codex 进行 Round 4 最终技术复核
请核查 D05 修订案是否已完整关闭许可、Excel 数据保真、安全沙箱、离线 OCR 与坐标合同问题。
