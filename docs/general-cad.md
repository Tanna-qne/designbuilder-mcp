# 通用 CAD 离线草模

从 73369ed 继续。保留专用 dwgLAB 入口。普通项目只放一份 DXF 或 DWG，可另外提供参数表。运行 `python pipeline/flow.py 项目目录 --out 输出目录`。DWG 使用环境变量 DBMCP_DWG2DXF 指定本机 LibreDWG dwg2dxf 可执行文件的绝对路径。原图不改写，转换诊断保存在 model/drawing 下。源图纸及实际结果不提交。

## 识别和复核

- 先按图层和图元类型识别房间轮廓。支持常见中、日、英文，识别 F01、L01、1階 等楼层后缀。重合坐标按层隔离。用源图元句柄区分同名房间，换图后应重新核对。显式指定 dxf.wall、bridge 或 label 则走散线识别。
- 对缺少可靠房间轮廓的平面改走墙线围合。检查窗、门与开口图层，过滤风管等专业标注。开启 room 轮廓路径时仅使用模型空间顶层房间线。带弧段、套图、参照块、未明确标高或未对齐的多层平面可能需要人工处理。没有房间多段线时仍沿用旧版散线图块展开。
- 发现非 Unicode 旧图编码异常，尝试按可识别图层类型数量判别。面积标注至少三条且至少 80% 支持同一候选单位时，可给出比例建议。畳数只用于数量级检查。单位冲突需复核，不能作最终面积。可在 settings.json 用 dxf.scale（米/单位）和 dxf.encoding 明确指定。面积记录、排除项见 model/cad_check.csv 和 model/excluded.csv，手动复查无名区域、门廊和挑空。狭缝配对只用于正交图形，保留原轮廓。
- 默认只提取二维。可在 settings.json 指定 `{"draft_height_m":3.0,"gbxml":true}`。3.0 是演示层高，自动堆叠同坐标系的连续楼层。需使用 DBMCP_MODELER_PYTHON 和原有 Honeybee、Dragonfly 环境。按真实围合面生成无门窗的几何草模，校验 HB 房数、面积、屋面、配对和 gbXML 编号。不要把这些模型的开口数量当作真实窗墙比。未启动原生软件或求解器。
- 原始资料、复核问题和逐层平面见 dashboard.html。dsbXML、HBJSON 和 gbXML 分别位于 model/draft/CAD_Draft.xml、model/draft/geometry.json 与 model/geometry.xml。通过静态检查只说明这些几何可以写出，不能证明房间全部识别、可原生导入或适合仿真。

## 复测

执行 `python pipeline/check_offline.py`。包括几何重叠、同坐标多层、多语言标签、英制单位、面积比例推断、室外过滤与墙缝配对。65 项原检查、6 项新版清单回归及 6 项通用 CAD 用例共 77 项。原办公楼专用规则仍可从 DXF 离线重建。新样本是开发集，含两版同一底图。不要以成模数推断独立项目识别率。