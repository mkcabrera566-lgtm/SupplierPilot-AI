# 证书到期日核验评测

目标是回答两个问题。能否从文件中提取正确的证书编号与到期日？同一证书在不同材料中出现多个到期日时，能否发出带证据位置的告警？

[逐例结果](results.json) · [样本生成与断言](../backend/tests/eval/test_document_bench.py) · [生产核验代码](../backend/app/core/certificate_conflicts.py)

## 复现

在仓库根目录执行。Python 3.12、uv，无需数据库或模型密钥。

~~~sh
cd backend
uv run --locked --extra dev python -m pytest tests/eval/test_document_bench.py -q
~~~

测试会在临时目录写入 PDF、XLSX 与 DOCX，依次调用实际解析器、结构分块器、证书提取与冲突函数，与仓库记录逐例比较。需要更新结果时在 backend 运行以下命令，审核两个文件的差异后再采用。

~~~sh
uv run --locked --extra dev python -m pytest tests/eval/test_document_bench.py -q
# PowerShell
$env:PYTHONPATH = "."
uv run --locked --extra dev python tests/eval/test_document_bench.py --write
git diff -- ../bench/results.json ../demo/cases.js
~~~

8 种模板各生成 3 组，轮换编号、日期、空行数及 Excel 日期存储形式。每组 3 份文件，共 72 份。标注在生成器中预先指定，覆盖台账不符、确认函不符、三份一致、异证异期、三方不同、非法日期、替代标签、跨段表达。另有签发日期干扰项。临时文件的容器元数据可能变化，比较对象为解析与规则输出。

| 指标 | 分子 / 分母 | 结果 |
|---|---:|---:|
| PDF 完整字段对 | 24 / 24 | 100% |
| XLSX 完整字段对 | 24 / 24 | 100% |
| DOCX 完整字段对 | 18 / 21 | 85.7% |
| 有效字段对完全匹配 | 66 / 69 | 95.7% |
| 非法日期被接受 | 0 / 3 | 0% |
| 已提取记录位置匹配 | 66 / 66 | 100% |
| 冲突精确率 | 12 / 12 | 100% |
| 冲突召回率 | 12 / 15 | 80% |
| 冲突 F1 | 24 / 27 | 88.9% |

编号和归一化日期必须同时正确。3 份非法日期材料单列。位置按 PDF 页码、Excel 单元格地址、Word 段落路径比较，未评估像素框精度。每组至多一个目标编号，错误编号会直接触发测试失败。组级混淆矩阵为 TP 12、FP 0、TN 9、FN 3。

## 失败分析

第 7、15、23 号样本在 Word 两段分别写编号与到期日。当前规则只接受同一正文段内唯一的编号和有效日期，避免把邻近证书串联。没有提取结果时，静态演示提示人工查看；完整系统的冲突接口只返回识别到的冲突。真实部署需要为材料缺失另设检查项。下一轮可在同一标题范围内尝试跨段配对，并增加多证书交错和版式变化的独立样本。

这是开发过程中可见的合成回归集，重复模板之间存在相关性。没有独立客户数据、扫描件识别率、模型评测或线上准确率结论。另见[四类业务文本测试](../backend/tests/eval/test_four_scenario_eval.py)，两者分开计算。

## 浏览器回归

在根目录使用已安装 Playwright 和 Chromium 的 Node 环境执行 `node bench/browser.cjs`。可在独立临时目录安装 Playwright，将 NODE_PATH 指向其 node_modules。加 `--online` 验证公开的 GitHub Pages 演示。加 `--screenshots` 会更新三张演示图。脚本在 1440 和 390 像素宽度逐项检查提交条件、通过与退回、JSON 下载、重置、页面溢出和浏览器报错。
