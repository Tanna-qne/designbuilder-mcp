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
4. 房间互相「长大」到墙中线，相邻房间的边界完全重合，转成模型后内墙能正确配对。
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
| `--scale` | 图纸单位换算成米。英寸 0.0254，毫米 0.001 | 0.0254 |
| `--close` | 封门洞的半径（图纸单位） | 20 |
| `--height` | 层高（米） | 2.44 |
| `--outdoor` | 名字符合就排除（阳台、门廊…） | `DECK\|PORCH\|COVERED\|BALCONY\|阳台\|露台` |
| `--unconditioned` | 名字符合就不开空调（车库、设备间…） | `GARAGE\|车库\|设备` |

> 中国图纸单位一般是毫米：加 `--scale 0.001`，`--close`、`--wall_max` 也要按毫米给（例如 `--close 500 --wall_max 300 --line_buf 25`）。

## 测试结果（公开样图）

样图：[jscad/sample-files 的 floorplan.dxf](https://github.com/jscad/sample-files/blob/master/dxf/dxf-parser/floorplan.dxf)，美国一栋独栋住宅，墙是散线，没有房间框线。

- 认出 13 个房间，名字全部对上；面积和图上标注的尺寸相差约 3% 以内（例如车库标注 21'2 × 20'10 ≈ 41.0 m²，识别 40.3 m²）。
- 甲板、门廊自动排除，车库标成不开空调。
- gbXML：11 个空间，81 面内墙（相邻房间已配对），56 面外墙，25 扇窗。

## 目前的限制

- **走廊没认出来**：走廊跟外面或其他空间之间的开口太宽，没被封上。
- **开放式空间会合成一间**（厨房 + 客厅 + 餐厅）。从能耗角度通常可以接受，需要分开的话要手动切。
- **窗户还是按窗墙比摆的**，没有按图纸上的窗位置放。
- 只做单层；多层要每层分别跑，再按层高叠起来。
- 房间用途统一用通用办公模板，之后可以接 `room_uses.py` 按房间名自动判断。
- 图层名称每家设计院都不一样，第一次用要先看图层，再调整 `--wall`、`--label` 参数。
