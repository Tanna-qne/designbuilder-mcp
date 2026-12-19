# DXF 平面图 → gbXML（原型）

把建筑师的 CAD 平面图（DWG 先转成 DXF）自动变成能耗模型，导出 gbXML，可以导进 IES VE 或 DesignBuilder，省掉一间一间描房间的工作。

![公开样图的识别结果](docs/sample_floorplan_rooms.png)

## 流程

```
DWG ──(ODA File Converter，免费)──> DXF
DXF ── dxf_rooms.py ──> rooms.json + plan.svg   （房间形状、名称、面积）
rooms.json ── rooms_to_gbxml.py ──> .hbjson + .xml(gbXML) + .png
.xml ──> IES VE / DesignBuilder 导入 gbXML
```

全程在本机离线运行，不把图纸传给任何在线服务。

## 怎么认房间

CAD 里的墙通常是一根根散的线，没有房间框线。做法：

1. 读墙图层（默认图层名包含 `A-WALL`），再加上门窗过梁、开口图层（`A-HEADER`、`A-OPENING`），把门洞封上。
2. 每根线加一点宽度，合并成「墙体」。墙体里面围出来的空洞就是房间。
3. 没封上的门洞（宽度小于 `--close` 的两倍）用形态学闭运算补上。
4. 抵消临时线宽，按每栋建筑的轮廓向墙中线扩展，并共同简化相邻边界。仍需核对内外墙和开口。
5. 房间名从落在房间里的文字（`A-NOTE`、`A-TEXT` 图层）读取，跳过尺寸文字和门窗编号。

## 用法

```powershell
uv venv .venv --python 3.12
uv pip install --python .venv\Scripts\python.exe -r requirements-dxf.txt

.venv\Scripts\python.exe dxf_rooms.py 平面图.dxf --out out
.venv\Scripts\python.exe rooms_to_gbxml.py out\rooms.json --height 3.0 --out out
.venv\Scripts\python.exe check_gbxml.py out\dxf_model.xml
```

常用参数：

| 参数 | 说明 | 默认 |
|---|---|---|
| `--wall` / `--bridge` / `--label` | 墙、门窗开口、房间名所在的图层（包含这段文字即可，逗号分隔） | `A-WALL` / `A-HEADER,A-OPENING` / `A-NOTE,A-TEXT` |
| `--scale` | 图纸单位换算成米。英寸 0.0254，毫米 0.001 | 读取 DXF 的 `$INSUNITS`，不支持的单位须手动指定 |
| `--close` | 封门洞的半径（图纸单位） | 英寸图 20，其他图纸按 0.5 m 换算 |
| `--height` | 层高（米） | 2.44 |
| `--outdoor` | 名字符合就排除（阳台、门廊…） | `DECK\|PORCH\|COVERED\|BALCONY\|阳台\|露台` |
| `--unconditioned` | 名字符合就不开空调（车库、设备间…） | `GARAGE\|车库\|设备` |
| `--uses` | `keyword`：按房间名套 honeybee 2019 用途模板（`room_uses.py` 的离线关键词规则，不联网）；`generic`：全部用 `--program` | `keyword` |
| `--set` | 手动指定用途，可重复，例如 `--set "Room_3=機房"`，用途名见 `room_uses.USES` | — |

> 先用已知尺寸核对比例。文件头可能写错，尤其是本项目的公开住宅样图，实际为英寸，须显式加 `--scale 0.0254`。毫米图可加 `--scale 0.001`，其他长度参数会按单位换算默认值。手动覆盖时用图纸单位。

## 统计洁具、家电、工位、灯具（dxf_fixtures.py）

```powershell
.venv\Scripts\python.exe dxf_fixtures.py 平面图.dxf --rooms out\rooms.json --out out
```

输出 `fixtures_by_room.csv`（每间房各类数量）和 `fixtures.json`（每件的位置、来源、尺寸）。可以拿来核对卫生间排风的器具数、估算工位人数。

- 两种画法都支持：**图块**按一个插入算一件，用图块图形的中心定位；**散线**（洁具画在 `FIXTURE-WC` 这类图层上）把相连的线合成一件，嵌套轮廓（浴缸内外圈）合并，小于 `--min_m`（默认 0.15 m）的螺栓、按钮不计。
- 类型按「块名 + 图层名」匹配内置规则（马桶、小便器、洗手盆、厨房水槽、浴缸、淋浴、洗衣机、烘干机、冰箱、灶台、办公桌、椅子、灯具，中英文都有）。像洁具但认不出的标 `unclassified`，用 `--rule "lavatory=ovalbath"` 补规则，可重复，优先于内置规则。
- 比例优先取 `rooms.json` 里的 `scale`（与识别房间时一致），其次 `--scale`，最后才信 DXF 文件头的单位。公开住宅样图的文件头写的是毫米，实际是英寸。超过 30% 的物件落在房间外会警告。
- 公开样图实测：[ADA 卫生间](https://github.com/benchflow-ai/skillsbench/tree/main/tasks/ada-bathroom-plan-repair/environment/input)（散线）马桶、洗手盆、浴缸各 1；[floorplan.dxf](https://github.com/jscad/sample-files/blob/master/dxf/dxf-parser/floorplan.dxf)（图块）11 件全部落到正确房间，`FIXT-OVALBATH` 需要 `--rule` 指定。
- 统计结果是复核辅助，不是设计数量：家具图块可能只是示意，每家设计院的块名也不同，第一次用先看未识别清单。

## 导出前后怎么检查

- 需要 Shapely 2.1+ 和 GEOS 3.12+。识别普通、嵌套和阵列 INSERT 中可展开的墙线及文字，图块内 0 层继承插入图层。外部参照、曲墙和特殊对象请先手动检查。
- `area_m2` 是抵消临时线宽后的墙面围合估算面积，用于照明和新风清单。`model_area_m2` 是墙中线扩展并简化后的模型面积。单线墙缺少真实厚度，两者都需要核图。
- `--simplify_m` 默认 0.03 米，简化细碎短边。设为 0 关闭。检查 SVG、房间数量、面积和 gbXML 的内墙配对。相距不足 0.35 米的分离房间会产生警告，可能是墙未配对，也可能是真实间隙。
- 无效几何或 Honeybee 自检失败时停止导出，返回非零退出码。旧文件可能还在，请使用独立输出目录，检查本次运行状态。`check_gbxml.py` 核对空间引用和数量，未做完整 XSD 或 IES VE 导入验证。
- 运行 `python test_dxf.py -v` 可复测单线共墙、200/300 mm 隔墙、独立建筑、图块、中文车库和特殊字符。

## 测试结果（公开样图）

样图：[jscad/sample-files 的 floorplan.dxf](https://github.com/jscad/sample-files/blob/master/dxf/dxf-parser/floorplan.dxf)，美国一栋独栋住宅，墙是散线，没有房间框线。

- 认出 13 个房间，均有文字标签。车库标注约 41.0 m²，本次识别 40.97 m²。
- 甲板、门廊自动排除，车库标成不开空调。
- gbXML：11 个空间，38 面内墙、61 面外墙、27 个开口（Shapely 2.2.0，默认参数）。厨房组合空间和卧室 3 之间提示约 0.20 米的缝隙，需人工核图。统计值用于回归对照，不能代替工程验收。

## 目前的限制

- **走廊没认出来**：走廊跟外面或其他空间之间的开口太宽，没被封上。
- **开放式空间会合成一间**（厨房 + 客厅 + 餐厅）。从能耗角度通常可以接受，需要分开的话要手动切。
- **窗户还是按窗墙比摆的**，没有按图纸上的窗位置放。
- 只做单层；多层要每层分别跑，再按层高叠起来。
- 房间用途按名称关键词判断（导出时会逐间打印用途和依据），认不出的用 `--program`。判断有误时用 `--set` 修正。需要 `honeybee-energy-standards` 提供 2019 模板。
- 图层名称每家设计院都不一样，第一次用要先看图层，再调整 `--wall`、`--label` 参数。
