# 建筑能耗工具开发交接｜2026-12-20

先确认分支。当前有两条从同一个提交 `6b02c4e` 分出的开发线，默认分支 main 没有这些完整成果。请保留两边历史，不要强推或覆盖已有工作。

## 从哪里接手

| 任务 | 分支与入口 | 当前边界 |
|---|---|---|
| 办公楼 CAD 到 DesignBuilder 的验证 | [codex/db-validation](https://github.com/Tanna-qne/designbuilder-mcp/tree/codex/db-validation) · [验证记录](https://github.com/Tanna-qne/designbuilder-mcp/blob/ad8b2b87284f50b02ac44ff98708a05f15fa9ae3/docs/office-cad.md) | 已有模型保存后重开与参数回读记录，楼层面积差异待排查 |
| 批处理、建筑模拟前后复核 | 本分支 feature/offline-room-review · [流水线用法](pipeline/README.md) | 运行入口为 pipeline/flow.py，读取本地 DXF、JSON 和约定格式的 CSV |
| 原有工具 | [房间复核](offline_review/README.md) · [模型准备](model_prep/README.md) · [结果分析](results_review/README.md) | 判定规则和回填在各模块维护，流水线没有自动执行房间 Excel 回填或调用模拟软件 |

从仓库根目录执行以下只读检查，核对本地工作区和远端分支后再开发。分支可能已前进，请以当前提交为准。

```sh
git status --short --branch
git fetch origin
git log --oneline --left-right origin/feature/offline-room-review...origin/codex/db-validation
git diff --stat origin/feature/offline-room-review origin/codex/db-validation
```

## 优先接续办公楼验证

12 月 20 日的三个远程检查点都在 codex/db-validation。

- [7aa9667](https://github.com/Tanna-qne/designbuilder-mcp/commit/7aa966780053fc7d7429cf6432b2b36dd32b0412) 新增多塔楼示例、英寸图纸准备和实测窗宽处理。
- [aa644f7](https://github.com/Tanna-qne/designbuilder-mcp/commit/aa644f7b58e37614ea182e1485db4fd2c1d8d342) 新增 cad_zones.py、dxf_import/dwglab_office.py 及办公楼说明。
- [ad8b2b8](https://github.com/Tanna-qne/designbuilder-mcp/commit/ad8b2b87284f50b02ac44ff98708a05f15fa9ae3) 记录原生回读结果及[逐层面积对照](https://github.com/Tanna-qne/designbuilder-mcp/blob/ad8b2b87284f50b02ac44ff98708a05f15fa9ae3/docs/office-readback.csv)。

根据该分支的验证记录，DesignBuilder 2025.1.1 导入接口返回 False，但另存、重开后 170 个热区名称匹配，8,487 项请求的活动和照明参数在既定容差下未发现不一致。几何轮廓约 2,152.02 m²，软件回读热区面积约 1,748.37 m²，相差约 18.76%。这是待查差异。参数回读没有验证有效使用面积、全年能耗或规范符合性。

下一步建议先做可独立复核的面积核算，暂缓改几何或校准能耗。

1. 读取 office-readback.csv，按层算差值和相对差，整体用各列汇总后求比值。只保留展示精度时注意总计舍入。
2. 对比首层、一个典型层和退台顶层，分别核查外轮廓、墙中线、净使用面积、内墙厚度、井道、核心筒和空洞的口径。不要用统一修正系数抹平差值。
3. 用简单矩形房间和带已知墙厚的两间房做最小复现。把导入返回值、存盘、重开、区名匹配、面积和属性持久化分开记录。没有可用的授权环境时，只报告离线结果。
4. 如需把两条开发线一起测试，先从最新验证分支创建独立集成分支，在工作区干净且确认两边差异后再合入离线工具。重点回归 dxf_import、坐标单位和窗面积，保留两个原分支。

## 离线流水线复现

在 feature/offline-room-review 的仓库根目录执行。推荐 Python 3.12。Windows 可用 py -3 替代 python3。演示使用合成数据，纯 CSV 演示只需标准库，DXF 测试另需 ezdxf 和 Shapely 2.1+，GEOS 3.12+。

```sh
python3 pipeline/flow.py --demo
python3 -m unittest discover -s pipeline -p test_flow.py -v
```

- 打开终端输出目录的 dashboard.html。演示预期 8,760 小时、7 间房、6 个候选热区、3 个异常时段。汇总窗墙比为 40 / 108.5 ≈ 36.87%。同时冷峰约 49.273 kW，各房间独立冷峰之和约 58.839 kW。不要把这组练习值当作上面的办公楼实测数据。
- 单项目用 `python3 pipeline/flow.py "/path/to/project"`。批量用 `python3 pipeline/flow.py --batch "/path/to/parent"`。Windows 可用 pipeline 下的 demo.bat、start.bat、batch.bat。默认输出在新目录内，批处理的 index.html 和 index.csv 分别供人阅读和归档。
- flow.py 串联各步骤，facade.py 输出外墙、朝向、窗墙比和热区候选，airloads.py 处理新风，peaks.py 处理同时峰值和持续曲线，dashboard.py 输出静态看板。上游接口依赖 model_prep、results_review 和 dxf_import，保留同级目录结构。
- 从图纸提取的候选墙需人工确认外墙、层高、窗面积、图纸北向和相邻关系。标准化 CSV 中冷、热负荷分表，单位为 kW，逐时用电为 kWh，按本地整点起始时间对齐。模型模拟与结果导出由用户在授权环境完成。

## 已测与未测

交接前，离线工具组合在 Python 3.12 的测试环境跑过 61 项测试。交接时另行重跑了流水线 14 项测试及标准库演示。完整组合的复现命令如下，需要先准备各模块依赖和 pytest。

```sh
python3 -m pytest -q lighting_oa/test_lighting.py lighting_oa/demo/test_demo.py dxf_import/test_dxf.py offline_review/test_review.py results_review/test_results.py model_prep/test_prep.py pipeline/test_flow.py
```

未在 Windows 实机、真实客户项目或 IES VE 原生导入环境实测。后续优先验证中文目录、双击启动、Excel 打开、错列与缺时段提示，并用获准的脱敏样例建立导出字段映射。批处理回归至少保留一好一坏两个项目，验证失败隔离和退出码。

## 数据与交付约束

离线分析路径保持本地运行，不接云端 AI，不上传真实图纸、模型、日志、人员信息、密钥或结果文件。提交可复现的合成样本和测试即可。每次提交记录变更、验证命令、尚未验证的范围和 Git 提交号。保留历史，未经用户要求不合入 main。
