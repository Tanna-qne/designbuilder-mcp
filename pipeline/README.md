# 建筑性能复核流水线

把一个项目的输入放在同一目录，运行一次生成本地看板、复核表和计算明细。也能一次处理多个项目。按文件名自动启用相应步骤，不要求先有模拟结果。脚本不联网，不调用 AI、IES VE 或其他模拟引擎，不改写原图或模型。

## 从这里开始

下载并解压 **整个分支**，保留同级的 model_prep、results_review 和 dxf_import 目录。推荐 Python 3.12，最低 3.9。练习和纯 CSV 处理只用 Python 标准库。选文件夹需要 Tk，命令行传入目录无需 Tk。Windows 优先使用仓库自带路径 .venv 下的 Python，再尝试 py -3 和 python。

| 想做什么 | Windows 在 pipeline 文件夹 | macOS 或 Linux 在仓库根目录 |
|---|---|---|
| 看全年示例 | 双击 demo.bat | `python3 pipeline/flow.py --demo` |
| 复核一个项目 | 双击 start.bat，选项目目录 | `python3 pipeline/flow.py "/本地资料/项目A"` |
| 批量复核 | 双击 batch.bat，选父目录 | `python3 pipeline/flow.py --batch "/本地资料"` |

演示结果位于个人主目录 EnergyPractice 下，打开 dashboard.html。想改数据时只改练习目录里的 **input** 文件，再对这个 input 目录跑单项目模式。每次新建结果目录，历史结果保留。Windows 也能用 py -3 替代上述 python3。加 --out 指定输出根目录，默认单项目输出在输入目录，批量输出在父目录下的 _reports。

批处理每个直接子文件夹算一个项目，跳过以点或下划线开头的目录、符号链接、输出目录本身和已有 dashboard.html 的目录。**index.html** 给出项目状态、看板入口和失败原因，index.csv 可留档。任一项目失败，其他项目继续；进程返回非零值。适合在专用的项目父目录运行。不要选择整个下载目录。

输入输出请放在公司批准的本地位置，避开代码仓库和自动同步盘。报告、日志、图纸副本和中间文件也属于项目资料。本程序拒绝将结果写入仓库。正式项目用独立目录，别混入练习文件或 DEMO.txt。

## 一次运行能做什么

1. 先交图纸，提取待确认房间、相邻关系和候选外墙。初次读 DXF 时核对单位、原点、房间数量、内外墙和门窗。缺失的墙高与开窗面积不会自动补零。
2. 补好朝向、房间用途、材料、运行时间与新风工况，重跑得到计算结果及热区建议。可跳过图纸直接提交清单。
3. 在获准的模拟软件里完成建模和计算。将逐时结果按下列列名整理、放回相同项目目录，重跑即可看峰值、持续曲线和用电热力图。每次重新读取全部现有输入，不依赖上次的报告。程序不直接读取 IES VE 原生模型，也没有自动操作软件。
4. 用浏览器打开 dashboard.html。看板无需脚本或本地服务器，悬停查看曲线和热力图，展开新风工况。配套数据在 model、loads、review 目录；只创建实际运行的部分。run_log.csv 记录已运行步骤。

## 文件约定

使用 UTF-8 逗号分隔文件，首行表头。只放需要的输入，模板可从 demo 的 input 复制。注意 **zones.csv** 是分区输入，**rooms.csv** 是设计负荷清单，程序导出的文件用来读结果，不能直接替代同名输入。

### 图纸、热区和朝向

- plan.dxf 或 plan.json 只放一份。JSON 使用原来的 [DXF 工具](../dxf_import/)生成的单层带 polygon_m 的 rooms.json。缺少显式 plan 时也可用 new.dxf 或带轮廓的 new.json。DXF 需原仓库依赖 ezdxf、Shapely 2.1+（GEOS 3.12+）；JSON 几何需 Shapely。复杂图层或单位请先按 DXF 工具说明单独处理。只支持已对齐单层，输入必须是可确认的完整楼层。DWG 先在本地转 DXF。
- 从房间模型轮廓去除共享线段，导出 model/walls_candidate.csv 和 model/zones_candidate.csv。缝隙、漏室、凹口和内院会影响识别，不自动判定真实外墙。轮廓内洞未当外墙处理。确认后将两表复制到输入目录，分别改名为 walls.csv 和 zones.csv。自动房号仅当次适用，换图后重新核对。
- walls.csv 列为 `wall_id,room_id,x1_m,y1_m,x2_m,y2_m,height_m,window_m2`。每行一段垂直外墙，沿起点到终点行走时室内在左，朝外法向在右。north.txt 单独填图纸 +Y 轴顺时针转到真北的角度，范围 [0,360)，正北朝上填 0。按真北顺时针分八方位，毛墙面积为长度乘高度，分向窗墙比为窗面积合计除以毛墙面积合计。无窗填 0，未核实留空时会暂停计算。请自行检查开窗边界与项目计算口径。
- zones.csv 列为 `room_id,name,area_m2,floor,space_type,system,schedule,adjacent,exposure`。前两项必填，ID 全项目唯一。用竖线列出相邻房号，例如 R02|R03。朝向可由墙段传入，也可手填北、东北、东、东南、南、西南、西、西北或内区。无墙记录不会默认为内区。没有 zones.csv 时尝试读取含唯一房号的 new.csv。
- 仅当楼层、用途、系统、时刻表和朝向完整且一致，邻接双方互相确认，才对连通房间提出合并建议。多朝向、未知项和单向邻接保留单列。候选编号不表示已完成热区划分，需复核控制点、负荷、内外区深度与实际边界。
- old 与 new 两版输入启用版本比较。layers.csv 启用围护结构计算，profiles.csv 和 year.txt 启用时刻表生成，calendar.csv 可选。格式沿用 [model_prep](../model_prep/)。若有 hourly.csv 按时间附加 occupied，已填标记冲突会停止。

### 新风与焓湿图

air.csv 列为 `case,outdoor_c,outdoor_rh,indoor_c,indoor_rh,pressure_kpa,outdoor_m3_h`。每行一个工况，干球温度为 °C，湿度为百分数，气压填当地绝对气压 kPa，流量为室外实际体积流量 m³/h。图示前 10 个工况，CSV 保存全部。含湿量和焓以每千克干空气计，冰点以下用冰面饱和压力和霜点，零湿或低于求解下限的露点留空。

按理想湿空气关系估算。总热量 = 干空气质量流量 ×（室外焓 − 室内焓）。分解时先用室外含湿量算显热，再以总热量减去显热得到潜热。正值表示需要移除热量，负值表示需要补充，显热和潜热可能方向相反。未计热回收、旁通、盘管与风机，不直接作为设备选型值。公式参考 [ASHRAE Fundamentals 第 1 章](https://handbook.ashrae.org/handbooks/F21/IP/f21_ch01/f21_ch01_ip.aspx) 和 [PsychroLib 的 SI 公式](https://github.com/psychrometrics/psychrolib/blob/master/src/c/psychrolib.c)。

### 模拟结果

- cooling.csv、heating.csv 可只交其中一个。宽表第一列 timestamp，其余各列以房号命名，例如 `timestamp,R01,R02`。每格为该小时的非负房间平均负荷 kW。冷热分表，不相抵。请先确认原始数据的符号、单位和统计口径。若启用分区，负荷列编号需能在房间清单找到。
- 同时峰值 = 各小时房间负荷之和的最大值。同时系数 = 同时峰值 ÷ 各房间峰值之和。全零时系数留空。按全部输入房间及已知系统分组输出。缺房间时仅代表所交范围，不会补算设备或管网损耗。持续曲线按负荷降序，原时间保留在 CSV。分月累计热量按 1 小时间隔积分。
- hourly.csv、weather.csv、rooms.csv、limits.json 用 [results_review](../results_review/) 原格式。基准用电为每小时 kWh，不能把冷热负荷 kW 直接当电耗。设计负荷清单和逐时计算峰值分列展示。相关系数为同一小时的室外干球温度与基准用电的 Pearson 相关，不解释因果。
- 逐时数据一律按当地标准时间小时起点，如 2025-01-01 00:00。单个自然年、连续整点、范围一致，气象需整天。可提交部分时段。正常年 8760 点，闰年 8784 点。周末按星期，使用时段按 occupied，两个统计口径有重叠。

## 自测

在仓库根目录运行 `python3 -m unittest discover -s pipeline -p test_flow.py`。DXF 测试需上述依赖。示例均为人为构造的练习曲线与房间，不能用来验证实际项目性能或法规符合性。
