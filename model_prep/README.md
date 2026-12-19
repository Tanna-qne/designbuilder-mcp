# 建模准备工具

比较房间清单或 DXF 平面图、计算不透明构件传热系数、生成逐时时刻表。三个功能可分开使用，也可以在同一目录运行。报告为本地静态 HTML 与 UTF-8 CSV。脚本不调用 AI、网络、IES VE 或在线文件转换器。

## 第一次打开

下载并解压整个分支。用 Python 3.9+ 运行本目录，练习和纯 CSV 功能只依赖标准库。

- Windows 双击 `demo.bat`，打开新生成目录里的 **report.html**。双击 `start.bat` 可选择自己的输入目录。已有仓库 .venv 时优先使用它，文件夹选择器需要 Tk。
- macOS / Linux 在 model_prep 目录启动终端，运行 `python3 prepare.py --demo`。结果在个人主目录的 EnergyPractice 下，终端也会打印位置。
- 练习目录内的 `input` 就是可修改的样例。保留一份原始输入，再用 `python3 prepare.py "/路径/input"` 重跑。Windows 可将 python3 换成 py -3。每次新建目录，不改输入。计算中断不会把半成品当成结果。

从仓库根目录也可以执行以下命令。把路径替换成实际目录。

```sh
python3 model_prep/prepare.py --demo --year 2027
python3 model_prep/prepare.py "/项目/输入" --out "/项目/输出" --tolerance 0.1
python3 results_review/review_results.py "/项目/输出/某次输出/results_ready"
```

存真实项目资料时选用公司批准的本机目录，避开代码仓库及同步盘。无需上传到 GitHub。练习输入包含 DEMO.txt，正式使用请新建独立输入目录。

## 1　找出两版图纸中的房间变化

在同一个输入目录放一份 old 和一份 new，扩展名可选 .csv、.json、.dxf。两个版本都提供更可靠的稳定编号时，优先用它们。不要把自动排序生成的序号当作跨版本 ID。

- CSV 至少提供 name、area_m2。建议加 floor、room_id。其他可比较列有 people、installed_w、space_type、system、cooling_kw、heating_kw、model_area_m2、lamp_hint_w。无关列不会比较。每个楼层的非空房间编号必须唯一。
- JSON 可用[原图纸工具](../dxf_import/)生成的 rooms.json，复制两份并重命名为 old.json 和 new.json。有 polygon_m 时需 Shapely 2.1+。两版都带轮廓时比较几何，含内洞。
- DXF 复用仓库的 dxf_import/dxf_rooms.py 和 block_rules.json。使用已有 DXF 环境，或在允许的环境中安装 ezdxf、Shapely 2.1+（GEOS 3.12+）。一对图对应同一层、同一坐标系。DWG 请先在本地转 DXF。默认按图纸头读取单位，用已知尺寸核对。可指定 `--scale 0.001 --wall A-WALL --label A-TEXT,A-NOTE --bridge A-HEADER,A-OPENING`，示例比例适用于毫米图，两张都会使用同一组覆盖值。单位或图层不同时请先分别导出 JSON。
- 每层先按稳定编号匹配。未匹配的轮廓只有在双向唯一、交并比至少 60% 时才按几何匹配。重叠达较小房间 30% 时计为候选。缺少几何才用同层唯一名称兜底，自动生成的 Room_序号 不当作稳定名称。不同显式编号不会强制配对。缺编号、同名、拆分合并、平移或改号可能需要手动判别。
- `changes.csv` 列出全部结果，包括新旧记录序号和依据。默认面积差或轮廓对称差面积超过 0.1 m² 提醒。DXF 还会在 old、new 子目录生成 plan.svg 和 rooms.json，请看原图对照和 warnings.txt（如有）。图块只提供数量线索。此功能不逐个比较所有 CAD 图元，不能保证发现门窗、标注或机电图层的全部变化。

**动手试**　把 new.csv 会议室人数由 20 改回 12 再运行。此前的“复核人数、新风和内热”应消失，而办公室面积仍多出 25 m²。

## 2　逐层计算围护结构

输入 layers.csv。表头和可复制的内容见演示 input。每个构件独立编号，内侧到外侧连续编号 1、2、3……。

| 列 | 填法 |
|---|---|
| assembly、layer、material | 构件名、层号、材料名 |
| thickness_mm、lambda_w_mk | 厚度 mm 及正的导热系数 W/(m·K) |
| fixed_r | 直接给定层热阻 m²·K/W 时，前两项留空 |
| rsi、rse | 每个构件至少写一次内、外表面热阻 m²·K/W；重复填写须一致 |
| target_u | 可选的项目上限 W/(m²·K) |

层热阻 = 厚度毫米数 ÷ 1000 ÷ 导热系数。U = 1 ÷ (Rsi + 各层热阻之和 + Rse)。逐层结果在 resistances.csv，汇总在 u_values.csv。目标比较用计算值，容许 1e-12 相对浮点误差。仅适合串联均质层的一维稳态估算，未计入热桥、龙骨并联、地面传热和门窗整体系数。材料与表面热阻必须复核，练习参数无规范效力。

**动手试**　把外墙 A 的保温层从 60 改为 80 mm。U 应从约 0.556 降到 0.435 W/(m²·K)，可以观察是否越过示例目标 0.5。

## 3　生成人员、照明、设备和空调时刻表

在 year.txt 写入年份，或用 --year 覆盖。提供 profiles.csv，按需另加 calendar.csv 和 hourly.csv。

- profiles.csv 表头为 day_type,start,end,occupied,people,lighting,equipment,hvac。至少提供 workday 和 weekend，各类型覆盖全天 0 到 24 点，整点左闭右开，跨夜要在午夜拆开。occupied 为使用状态 0 或 1，其余四项为独立的 0 至 1 倍率。例如 7 至 8 点空调预冷时可设 occupied=0、hvac=1。
- calendar.csv 表头为 date,day_type，日期如 2027-01-02。默认周一至周五使用 workday，其余使用 weekend。指定日期覆盖默认规则，可标调休工作日或自定义日类型。不内置任何法定假期。
- schedule.csv 按当地标准时间的小时起点输出，普通年 8760 行，闰年 8784 行，不做夏令时调整。monthly_hours.csv 汇总各项等效满负荷小时。倍率需结合实际设计值使用，不能直接当作用电量或温控设定值。
- 若有同年、整点连续、时间格式为 YYYY-MM-DD HH:00 的 hourly.csv（必含 timestamp、base_kwh，另可加其他方案_kwh），会按时间添加 occupied，生成 [能耗复核工具](../results_review/) 能读的 results_ready/hourly.csv。可只提供部分时段。有冲突时停止，不覆盖已有标记。没有用电量时只输出时刻表，不会凭空估算用电。演示只附两天的虚拟用电数据，时刻表仍覆盖全年。

**动手试**　删除 calendar.csv 中 2027-01-02 的调休记录再生成。这一天是周六，会回到 weekend。演示用电表只是练习，实际使用要核实项目日历。

## 测试

从本目录执行 `python3 -m unittest -v test_prep.py`。全量测试需要同仓库 results_review、dxf_import 与上述 DXF 依赖。测试动态构造两张 DXF 和其他小样例，不使用外部图纸。
