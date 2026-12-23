# CAD 转 IES VE

把单张 DWG 或 DXF 拖到 `cad2ies.bat` 上，或者双击选图。输入层高（米），回车使用 3.0 米。如果没有图纸单位，核对提示的单位。输出文件夹会自动打开。图纸在本机处理。

| 文件 | 用途 |
|---|---|
| 项目名.gem | 主模型，使用 honeybee-ies 导出 |
| 项目名_edit_rooms.dxf | 自动识别后生成，打开这份图补框、删框 |
| 项目名_clean_underlay.dxf | 同原点、米制，三个内容层为墙线、门窗、房名 |
| 项目名.xml | gbXML 备用几何 |
| 项目名_rooms.csv | 楼层、空间编号、房名、建模面积、主朝向与大开间切分提示 |
| 项目名_params.csv / .xlsx | **用途/热区建议 + ASHRAE 90.1 照明限值 & 62.1 新风量表（`.xlsx` 带动态公式、标红未匹配行、3 个分页）** |

**第一次用，先让工具画框。**

1. 把原图拖到桌面「CAD 转 IES VE」，打开结果中的 `_edit_rooms.dxf`。绿色框是已识别的房间，灰色是墙，青色是门窗，黄色是原图文字。
2. 只改绿框。选错框按 Delete，漏的在当前层 `IES_ROOMS` 用 BO 拾取内部点。遇到门洞不闭合，用 PL 沿转角画完后按 C 闭合。合并了两间就删掉大框再画两个小框。需要命名时，在框内放一个房名。紫色 `IES_VOID` 表示框内留空的部分。
3. 保存 DXF，把编辑图拖回同一入口。工具沿用图中保存的层高，按剩下的框重新出 GEM。编辑图已经吸附过墙缝，默认保留画出的边界，删掉的框不会被自动补回。若 CAD 丢失附加信息，请保留文件名中的 `_edit_rooms` 并重新确认层高。

**自己画整层时**，用 BO / BOUNDARY 创建闭合多段线，单层放在 `IES_ROOMS`，多层放在 `IES_F1`、`IES_F2` 等。只要已有可用房间框，工具就按框建模。各层使用同一平面原点，房名放在框内。重叠楼层可把文字放在各自的楼层图层，或用 1F、2F 加空格作前缀。相对、平行且重叠的横竖边按实际间距向中线延伸，默认最大墙缝 250 mm。

**没有画框时**，优先用明确墙层、门窗线和结构柱尝试围合。适合一次一张楼层平面。漏房、合并、室外空间和走廊请对照底图核查。没有识别到可用房间时保留底图。天正自定义实体缺线时先另存普通图元或 T3，文件命名如 `学校_t3.dwg`，与 `学校.dwg` 放在一起可尝试配回丢失的中文。

门窗符号保留在二维 DXF。默认不按比例虚构三维外窗。CSV 面积取自模型，空调标记是名称推测，模型没有分配正式负荷或空调系统。请在 VE 内核对导入单位、门窗和楼层。输出目录已有内容时另建文件夹，保留原结果。

## 上海大境中学宿舍楼补框示例

[下载二至六楼练习包](examples/shanghai-dajing/dajing-2f-6f.zip) · [三楼修改前后对照](examples/shanghai-dajing/3f.png) · [原图来源：中国政府采购网](https://www.ccgp.gov.cn/cggg/dfgg/gkzb/202508/t20250804_25097543.htm)

解压后，先打开「原始框按层」里的 `3F_edit_rooms.dxf`，对照「修改后按层」中的同名文件练习。三楼有 30 个自动框，保留 24 个，删除 6 个，补画或重画 8 个。压缩包还包含五层 GEM、逐室面积表、各层精简底图和对照图。

整张弱电施工图直接转换得到 357 个候选框，混有总平面和地下室。本例另行拆分、对齐二至六楼，得到 145 个候选框，保留 121 个、删除 24 个、补画或重画 41 个，最终共 162 个空间。小隔间用途和公共区域边界按图估计。

模型以二楼为零标高，层高 3.6 米。`cad2ies.py` 现已内置**斜墙闭合实体保护**：交叉切分导致个别房间不闭合时，自动回退为不切分配对或逐室独立闭合实体。示例未在 IES VE 实机验证，使用前请核对墙面相邻关系、楼板和门窗。

## 进阶：分层层高、周边/核心区切分、用途/热区/照明/新风闭环

```powershell
# 分层层高（例如 1F 大堂 4.5m，2F 及以上标准层 3.6m）
.venv\Scripts\python.exe cad2ies.py F1.dxf F2.dxf F3.dxf --height 4.5,3.6

# 大面积空调房间自动切 4.5m 周边区 + 核心区
.venv\Scripts\python.exe cad2ies.py plan.dxf --height 3.6 --split-core

# 分朝向窗墙比（也支持单值 0.25）
.venv\Scripts\python.exe cad2ies.py plan.dxf --height 3.6 --wwr N:0.2,S:0.4,E:0.3,W:0.3

# 若老版/英文版 IES VE 导入中文房名乱码，加 --ascii-gem（中文仍保留在 CSV/Excel）
.venv\Scripts\python.exe cad2ies.py plan.dxf --height 3.6 --ascii-gem

# 墙体材料层算 U 值 / 逐室冷热负荷异常自检（标出 0 W/m² 和过高房间）
.venv\Scripts\python.exe check_tools.py uvalue layers.csv --out uvalues.csv
.venv\Scripts\python.exe check_tools.py loads loads.csv --out loads_check.csv

# 填入项目指定版本的规范系数后，单独重算用途/热区/照明/新风表（CSV + 动态公式 Excel）
.venv\Scripts\python.exe room_params.py 项目名_rooms.csv --ez 0.8
```

- **系数表**：`tables/lpd_90_1.csv` 和 `tables/oa_62_1.csv` 默认只留空间类型与中英关键词（宿舍、办公、会议、洗衣房、学习交流等），**数值留空**；拿到项目指定版本（如 90.1-2010 / 2016）填入一次即可自动算出允许照明功率（W）和房间新风量（cfm / L/s）。
- **热区建议（`zone_id`）**：同楼层、同用途、同空调标记且单一朝向的房间自动归入同一建议热区；多朝向或未匹配房间保留独立编号，避免误合并。
- **IES VE 批量灌参数起手脚本**：`iesve_apply_params.py` 是给 IES VE 内置 Python 编辑器用的模板（默认 `DRY_RUN = True`），等装上 IES VE 后核对 API 字段即可一键按 `room_id` 批量套模板。

## 在另一台电脑安装

在本目录用 Python 3.12 建立 `.venv`，安装 `requirements.txt`。直接读 DWG 需另行提供 LibreDWG 的 dwg2dxf.exe 及配套 DLL，放在本目录下的 tools 中，或配置 DBMCP_DWG2DXF。原图文字恢复还需要同目录的 dwgread.exe。仓库不包含这些二进制文件。

```powershell
uv venv .venv --python 3.12
uv pip install --python .venv/Scripts/python.exe -r requirements.txt
```

命令行可用 `--units mm` 指定毫米，`--height 3.6` 指定层高，`--wwr 0.25` 估算 25% 窗墙比，`--preview` 另存平面预览。多个独立文件按输入顺序逐层处理，须预先对齐。
