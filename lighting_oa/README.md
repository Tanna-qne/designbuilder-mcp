# 照明功率限值 + 新风量计算（ASHRAE 90.1 / 62.1）

用房间清单生成照明和新风复核表。默认系数表留空，使用前请依据项目指定版本填写。

## 先看懂：这两件事到底在干嘛

### 1. 照明功率限值（Lighting Power Allowance）
**问题**：这栋楼的灯装得太多了没有？（LEED 和节能规范都要查）

**做法（ASHRAE 90.1 逐空间法，Space-by-Space Method）**：
1. 每个房间判断属于哪一类空间：开放办公、会议室、走廊、卫生间……
2. 查 90.1 **Table 9.6.1**，每一类空间有一个**照明功率密度上限 LPD**（单位 W/ft²）
3. 每个房间的**允许照明功率 = LPD × 面积**
4. 全部房间加起来 = 整栋楼的允许值，跟**设计实际装的灯的总功率**比较。实际 ≤ 允许，就合格

> 工具用关键词建议房间分类，逐房间比较用于复核。项目总量比较仅覆盖已输入范围，不能单独作为合规结论。

### 2. 新风量（Outdoor Air, OA）
**问题**：每个房间要送多少室外新鲜空气，人在里面才不会闷？

**做法（ASHRAE 62.1 通风率法，Ventilation Rate Procedure）**：
1. 同样先判断空间类型
2. 查 62.1 **Table 6.2.2.1**，每类空间有两个数：
   - **Rp**：每个人要多少新风（cfm/人）。人呼出 CO₂、体味
   - **Ra**：每平方英尺要多少新风（cfm/ft²）。家具、装修材料散发的污染物
3. **呼吸区新风量 Vbz = Rp × 人数 + Ra × 面积**
4. **房间新风量 Voz = Vbz ÷ Ez**。Ez 是送风效率：冬天从吊顶送热风，热空气浮在上面，送不太到人呼吸的高度，所以要多送一点（Ez 0.8）；夏天送冷风取 1.0

> 人数不知道时，用表里的**默认人员密度**（人/1000 ft²）× 面积来估。

### 单位换算（工具会自动换）
| | |
|---|---|
| 1 m² | 10.764 ft² |
| 1 W/ft² | 10.764 W/m² |
| 1 cfm | 0.472 L/s |

## 怎么用

**1. 准备房间清单**（Excel 另存为 CSV，UTF-8）：

| name | area_m2 | space_type | people | installed_w |
|---|---|---|---|---|
| Open Office 1F | 420 | | | |
| Meeting Room A | 32 | | 12 | |

- 必填：`name`（房间名）、`area_m2`（面积）
- 选填：`space_type`（自动归类错了就在这里手填，手填的优先）、`people`（设计人数）、`installed_w`（实际照明功率）
- IES VE 可以导出房间清单；也可以直接用 `dxf_import/dxf_rooms.py` 生成的 `rooms.json`

**2. 运行**
```powershell
python lighting_oa.py 房间清单.csv --out 结果.csv
```
只用 Python 标准库，不用装任何东西。全程离线。

**可选的 Excel 输出**

```powershell
python -m pip install XlsxWriter
python lighting_oa.py 房间清单.csv --out 结果.xlsx --strict
```

CSV 版只需要 Python 标准库。Excel 版有 Summary、Lighting、Outdoor Air、Assumptions 和 Review Required 五个工作表，含计算公式和缓存结果。分组、默认人数和复核提示以生成时的数据为准。调整原始输入后请重新运行，避免只修改或单独排序某一张工作表。

| 可选列 | 用途 |
|---|---|
| `oa_type` | 单独指定新风类型，对应新风表的 space_type。留空时沿用照明类型 |
| `ez` | 房间送风效率，正数，留空时用命令行 `--ez`（默认 0.8，按项目核实） |
| `floor`、`system` | Excel 分别按楼层、系统汇总房间数据。Voz 之和不代表系统进风量 |
| `exhaust_rate_cfm`、`exhaust_units` | 每单位排风量乘数量，例如每器具 cfm × 器具数。项目自行核定计量依据，不会从新风参数推算排风 |

**纠错记忆库（人工确认过的房间自动套用）**

```powershell
# 第一次：在房间清单的 space_type 列手填确认结果，加 --remember 记下来
python lighting_oa.py 房间清单.csv --out 结果.xlsx --history 项目A_history.csv --remember --standard "90.1-2019/62.1-2016"
# 之后：同一项目再跑，同名房间自动沿用
python lighting_oa.py 房间清单_v2.csv --out 结果_v2.xlsx --history 项目A_history.csv --standard "90.1-2019/62.1-2016"
```

- 判断顺序：本次手填 `space_type` > 历史记录 > 关键词。按历史归类的房间在 `classified_by` 列显示 `history "原房间名" 确认日期`。
- 名称比对忽略大小写、多余空格和结尾编号：`Focus Room 1`、`Focus Room 2`、`focus room` 视为同一名称。同名多条时以最后一条为准。
- 历史里的类型如果当前 LPD 表没有（例如换了规范版本），该房间标 REVIEW，不会静默套用。
- 历史文件是普通 CSV（name、space_type、oa_type、standard、confirmed_on），可以直接用 Excel 改。建议每个项目一个文件，不同规范版本不要混用。

**排风器具数直接从图纸读**

```powershell
# 1. 从 CAD 统计每间房的洁具（见 dxf_import/README.md）
python ..\dxf_import\dxf_fixtures.py 平面图.dxf --rooms out\rooms.json --out out
# 2. 计算时带上统计结果和每件器具的排风量（按项目核定，例如 62.1 Table 6.5 的依据）
python lighting_oa.py out\rooms.json --out 结果.xlsx --fixtures out\fixtures_by_room.csv --exhaust_rate 50
```

- 默认数马桶和小便器（`--exhaust_fixtures toilet,urinal`，可改成别的类型，逗号分隔）。有同名房间时按名称和原始行号 `source_row` 对应，须使用同一份 `rooms.json`。旧表缺行号且名称重复时转人工核对。
- 输入里已经手填排风的房间以手填为准。`exhaust_from` 列写明来源：`drawing: toilet 2, urinal 1`、`drawing: none` 或 `input`。
- 需要排风的空间类型（例如 WC、卫生间，或系数表备注含 exhaust、排风、排气）在图纸里一件器具都没找到时，标 REVIEW，不会当成 0。图纸里有器具、但对不上输入房间的，会打印警告。
- 没给 `--exhaust_rate` 时，有器具的房间会提示缺 `exhaust_rate_cfm`。

**在 Excel 里直接复核**

```powershell
# 1. 先输出 Excel，打开 Review Required 表
python lighting_oa.py 房间清单.csv --out 结果.xlsx --history 项目A_history.csv
# 2. 在「Confirm space_type」「Confirm OA type」列用下拉框选类型，保存
# 3. 把选择写进记忆库并重算（可以直接覆盖同一个 xlsx）
python lighting_oa.py 房间清单.csv --out 结果.xlsx --history 项目A_history.csv --apply_review 结果.xlsx
```

- 下拉选项来自当前的 LPD 表和新风表（隐藏的 Lists 表），不会选出表里没有的类型。手动输入不存在的类型时，`--apply_review` 会报错退出。
- 「Keyword candidates」列出关键词指向的所有候选类型，「Current type」是导出时的分类。只确认 OA 类型时沿用当前类型。
- 按原始行号应用确认结果。输入或参数变化后须重新导出，旧版工作簿没有校验信息，不能直接回填。同名或有多个同组确认的行仅在本次生效。其他确认可存进 `--history`，仅在 `--standard` 相同且无冲突时复用。每个项目使用独立的历史文件。
- 排风、缺系数这类问题选类型解决不了，仍需改输入或系数表。

**工程合理性检查**

参数都填对了，输入数据本身也可能有错。下面这些情况会标 REVIEW，`review` 列写 `check: ...`。阈值可以按项目调整，设为 0 关闭：

| 参数 | 检查内容 | 默认 |
|---|---|---|
| `--max_density` | 填写的人数 / 面积过大（10 m² 填 50 人） | 1.0 人/m² |
| `--min_density` | 填写的人数 / 面积过小（100 m² 会议室填 1 人），人数为 0 不检查 | 0.02 人/m² |
| `--max_lpd_ratio` | 实装照明功率超过允许值的倍数，多半是单位或录入错误 | 3 |
| `--max_area` | 单个房间面积过大，可能把 ft² 当成 m² | 5000 m² |
| `--area_diff` | DXF 的 `area_m2` 与 `model_area_m2` 相对差 | 15% |

按默认密度估算的人数不参与人员密度检查。

**结果检查**

- 面积支持数字及 m²、m2、m^2、㎡、平方米。缺失、负值、非有限数和无法识别的输入会标为 REVIEW。CSV 的 source_row 从表头后第 2 行起计，JSON 从第 1 个房间起计。
- 某项存在缺失时对应总计留空，其他有效列可独立汇总。可选的装灯功率或排风整列未提供时不做该项比较。部分填写时请核实其余房间，确认为零才填 0。Rp 为 0 时允许仅按面积计算。无效人数不会被默认密度替换。
- `--strict` 仍输出待复核文件，但存在 REVIEW 时返回 1。命令参数或文件结构错误返回 2。CSV 的 TOTAL 行会标 INCOMPLETE。Excel 中检查 Review rows 列和 Review Required 表。
- 输入 DXF 的 rooms.json 时，名称符合 `DECK|PORCH|COVERED|BALCONY|阳台|露台` 的房间默认排除（与 gbXML 导出一致），并逐条打印。用 `--exclude 正则` 修改，`--exclude ""` 关闭；CSV 输入默认不排除。照明表选用 area_m2，不使用 model_area_m2。
- 可用 `python -m pip install XlsxWriter openpyxl` 后执行 `python test_lighting.py -v` 运行全部测试。测试数据为虚拟系数。

**3. 打开 `结果.csv`（Excel 可以直接开）**，每一行都写了：
- 归到哪一类、**根据哪个关键词归的**（方便同事检查）
- LPD、允许照明功率、是否合格
- 人数（给定的还是按默认密度估的）、Rp、Ra、Vbz、Ez、Voz（cfm 和 L/s）
- 最后一行是合计

程序最后会列出：
- **没认出来的房间** → 在 `space_type` 列手填，或者在 `tables/lpd_90_1.csv` 的 `keywords` 里加关键词
- **表里还没填的数值** → 见下一节

## ⚠️ 表里的数值要你自己填

`tables/lpd_90_1.csv` 和 `tables/oa_62_1.csv` 只列了空间类型，**数值是空的**。原因：
- ASHRAE 标准有版权，不能直接放进公开仓库
- **不同版本数值不一样**（LEED v4 一般用 2010 版，v4.1 用 2016 版），一定要用项目指定的版本，不能凭记忆

**去哪查**：ASHRAE 官网有 90.1 和 62.1 的**免费只读版**（Read-only versions of ASHRAE Standards，注册免费账号就能在线看）。公司里一般也有正式版，问同事要。

逐行对照清单见 [tables/FILL_CHECKLIST.md](tables/FILL_CHECKLIST.md)：去标准的哪张表、哪一行、抄哪一列、单位是什么。

填一次以后就能一直用。建议按版本存成不同文件（例如 `lpd_90_1_2010.csv`），运行时用 `--lpd`、`--oa` 指定。

## 限制

- 自动归类靠关键词，**一定要看一眼 `classified_by` 列**，特别是名字含糊的房间。英文关键词按整词匹配（允许复数和紧跟的编号，如 `WC2`），所以 Collaboration 不会被当成 lab；中文关键词按包含匹配
- 卫生间、复印间、厨房在 62.1 里主要算**排风**（Table 6.5），不是新风，表里有备注
- 只做单个房间的 Voz；整个空调系统的新风量（考虑系统通风效率 Ev 的多区计算）没做
- 90.1 的照明功率还可以有「额外允许值」（例如展示照明），没算进去

## 公开参数试算

[运行 7 间办公空间和 12 间待复核样例](demo/README.md)。示例参数仅通过命令行显式选择，默认模板保持空白。
