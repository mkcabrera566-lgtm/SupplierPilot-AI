**M1 Milestone Technical Lead 结论：NEEDS_FIXES。** 以下缺陷需要修复后复审；本次未运行测试。

- **P1｜项目与文档越权。** [项目服务](/D:/AIwork/SupplierPilot-AI/backend/app/modules/audits/service.py:331)和[下载服务](/D:/AIwork/SupplierPilot-AI/backend/app/modules/documents/service.py:466)只按租户过滤，未校验调用者的项目授权或有效文档关联。同租户用户可读取其他项目及文档，撤销关联后仍可直接下载，违反 ADR-004/006。
- **P1｜上传幂等存在竞态。** [上传服务](/D:/AIwork/SupplierPilot-AI/backend/app/modules/documents/service.py:122)先查询再插入，而[数据库约束](/D:/AIwork/SupplierPilot-AI/backend/alembic/versions/0001_m1_foundation.py:26)未对租户及幂等键设唯一约束。并发重试可创建多个版本、任务和 Outbox 事件；上传失败后的 `uploading` 记录也缺少租约与恢复机制，违反 ADR-004。
- **P1｜OOXML 安全检查可绕过。** [ooxml_guard.py](/D:/AIwork/SupplierPilot-AI/backend/app/modules/documents/ooxml_guard.py:84)仅扫描每个 XML 的前 4096 字节；较后的 DTD/实体声明及其他编码可绕过检查。须对所有 XML 入口使用禁用 DTD/外部实体的安全解析，并补充对抗测试。
- **P1｜上传大小限制执行过晚。** [上传路由](/D:/AIwork/SupplierPilot-AI/backend/app/modules/documents/router.py:48)接收 `UploadFile` 后才在服务中计数；multipart 请求体已由框架解析并可能写入临时盘，超大请求仍可耗尽磁盘。需要在请求体解析前实施有界接收及并发限制。
- **P1｜就绪探针并发限频失效。** [readiness.py](/D:/AIwork/SupplierPilot-AI/backend/app/core/readiness.py:31)缓存过期时没有合并并发探测，且数据库查询没有明确超时；并发请求可同时冲击依赖，不满足 ADR-012 的限频、超时要求。