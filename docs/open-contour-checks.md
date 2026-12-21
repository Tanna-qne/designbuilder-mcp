# 未闭合轮廓排除记录

[Issue #2](https://github.com/Tanna-qne/designbuilder-mcp/issues/2) 在 1fbcfcf 上复现。df13f65 增添 LWPOLYLINE 与 POLYLINE 开闭对照，旧版对两种实体均漏报。

| 最后一间的边界 | 进入项目 | 面积 m² | 排除记录 |
| --- | ---: | ---: | ---: |
| 首尾间距 1 mm，未闭合 | 2 | 24 | 1 |
| 相同坐标，标记闭合 | 3 | 36 | 0 |
| 未标记闭合，首尾点重合 | 3 | 36 | 0 |

在显式房间轮廓路径下，按图纸换算比例计算端点间隙。只用同层外包框内的文字作复核线索，未闭合边界不构面，排除表的面积列留空。原图保持不变。检查 project.json 中的 cad.unclosed、issues、model/excluded.csv 及看板。此检查不推断零散墙线代表的实际房间数，也不能发现完全未绘制的轮廓。

运行 python pipeline/check_offline.py，共 86 项通过。该对照仅使用临时图纸，无需模拟。