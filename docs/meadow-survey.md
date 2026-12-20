# 带十字定位点的多平面测绘图

测试图为英国谢菲尔德 [9–13 Meadow Street 测绘资料](https://archaeologydataservice.ac.uk/archives/collections/view/1009113/downloads.cfm?archive=Vector)。本次只测试几何。未使用求解器，未导入 DesignBuilder 验证，也没有独立房间清单用来计算识别准确率。原图和产物留在本机。

## 操作

将单份 DXF 放入独立项目目录，经常规 pipeline/flow.py 入口选择该目录。不提供 dxf 覆盖配置。没有层高时只输出二维。此次的 settings.json 使用 `{"draft_height_m":3.0,"gbxml":true}`。三维路径使用已有的 DBMCP_MODELER_PYTHON 环境，需安装 Honeybee、honeybee-designbuilder 及 Shapely。开启 gbXML 时主环境需有 honeybee-openstudio。

这条识别路径针对明确声明米制、有 Ground Floor、Mezzanine、First Floor 标题、match point 圆心十字及 cutline、doors、windows 后缀图层的测绘图。它假设同方向，图间空白可分，夹层嵌入通高首层，首层上方有局部一楼。不处理任意层数、异比例、镜像楼层、独立悬挑或自动纠正旋转。定位失败和大幅错位会中止。不同制图习惯仍需另外测试。分图 DXF 仅保留提取的线图及合门位置。

## 本机实测

图源 SHA-256 为 `a399b3de6f15dd4dafed21a173007b4f93d4f0ef861df3dde83f1c2442e38fe9`。仅由图元和文字定位，按图纸间空白拆图，以各自的十字为坐标原点。下表位移是移至原地面层坐标所需的米数。

| 平面 | ΔX | ΔY | 围合半径 m | 简化轮廓 m² | 接边后 m² | 大区 | 底标高 m |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 地面层 | 0 | 0 | 2.25 | 2163.84 | 2163.84 | 4 | 0 |
| 夹层 | −32.588 | −23.987 | 0.30 | 31.35 | 33.25 | 1 | 3 |
| 一楼 | −52.846 | 0 | 0.56 | 384.66 | 385.57 | 3 | 6 |

一楼按 flat roof 标注与窗线排除约 108.73 m²。夹层接边面积变化约 6.05%，需优先复核。地面层跨两个高度单元，夹层下方除外。楼层交接楼板约 418.819 m²，室外屋面与总投影面积相差小于 0.001 m²。这里验证的是内部几何一致性，外墙走向、屋面边界、缺口封闭及用途仍需复核。

- model/survey/ 含 G、M、L1 分图，registration.csv、areas.csv、linework.json、openings.csv 提供变换、面积、源图元和候选依据。
- 窗线按方向、偏移与重叠归并。43 个门块按开启弧与门扇求闭合轴，合并 1 对重合图块。共 60 窗、42 平开门、3 疑似大门。只写入匹配唯一外墙、方向与位置合格且不重叠的 35 窗和 4 门。未匹配的 66 个保留待核，包含潜在内门。窗底和窗顶假定为 0.90 和 2.10 m，门扇为 0.02 至 2.10 m。
- model/draft/geometry.json、model/draft/Survey.xml、model/geometry.xml 均核到 8 区和 39 个开口。model/draft/checks.json 可复查层间配对。model/zones.csv 为建议，未补造用途、系统、时刻表或新风参数。
- 合入房间与热区重名修复后，`python pipeline/check_offline.py` 共 85 项通过，含 5 个测绘用例。