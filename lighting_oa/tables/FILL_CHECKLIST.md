# 系数表填写清单

照着标准原文逐行抄进 `lpd_90_1.csv` 和 `oa_62_1.csv`。这里**只写去哪查、抄哪列**，不写数值。
表中的「标准里的行名」是常见写法，不同版本措辞和分档会变，以你手上的原文为准。

## 0. 开始前先问清楚（问带你的同事）

- [ ] 项目用 **90.1 哪一版**？（2010 / 2016 / 2019 / 2022）
- [ ] 项目用 **62.1 哪一版**？
- [ ] 有没有公司内部已经填好的表？有就直接用，不用自己抄。
- [ ] 卫生间排风按什么算：每个器具多少 cfm，还是按面积？用哪个数？
- [ ] Ez（送风效率）项目统一取多少？

**去哪查**：ASHRAE 官网的免费只读版（Read-only versions of ASHRAE Standards，注册免费账号就能在线看），或公司的正式版。

**一定用 IP（英制）版的数**：工具要的单位是 W/ft²、cfm/人、cfm/ft²、人/1000 ft²。如果拿到的是 SI 版（W/m²、L/s），要先换算，或者另找 IP 版。

**建议另存一份**，不要改原模板：例如 `lpd_90_1_2019.csv`、`oa_62_1_2016.csv`，文件名写上版本号。运行时用 `--lpd`、`--oa` 指定，或写进 `offline/settings.bat`。

## 1. 照明：`lpd_90_1.csv` 的 `lpd_w_per_ft2` 列

来源：90.1 **Table 9.6.1**（逐空间法 Space-by-Space Method），单位 W/ft²。

| 本工具的 space_type | 标准里的行名（常见写法） | 注意 |
|---|---|---|
| Office - enclosed | Office — enclosed | 2016 起分 ≤250 ft² 和 >250 ft² 两档，数值不同。工具不按面积自动分档，按项目主要情况选一档，或拆成两行 |
| Office - open plan | Office — open plan | |
| Conference/meeting | Conference / Meeting / Multipurpose Room | |
| Corridor | Corridor — all other | 医院、厂房走廊另有行 |
| Lobby | Lobby — general | 酒店、电梯厅等另有行 |
| Restroom | Restroom — all other | |
| Break room/pantry | Lounge / Breakroom — all other | |
| Storage | Storage Room | 2016 起按面积分档（例如 <50 ft²、50–1000 ft²、其他）|
| Electrical/mechanical | Electrical / Mechanical Room | 服务器机房有的版本有 Computer Room 单独一行 |
| Stairwell | Stairwell | |
| Copy/print | Copy / Print Room | |
| Training/classroom | Classroom / Lecture Hall / Training Room | |
| Dining area | Dining Area — 按餐厅类型分 | cafeteria / fast food 和其他不同 |
| Food preparation | Food Preparation Area | |
| Retail - sales area | Sales Area | |
| Laboratory | Laboratory — all other | 教学实验室可能单独一行 |

- [ ] 每行抄完，在 `source_note` 写上版本和原文行名，例如 `90.1-2019 Office enclosed <=250ft2`，以后别人核对方便。
- [ ] 项目里有、表里没有的空间（展厅、健身房、病房……）：照格式加新行，`keywords` 写上会出现的房间名。

## 2. 新风：`oa_62_1.csv` 的三列

来源：62.1 **Table 6.2.2.1**（通风率法 Ventilation Rate Procedure）。

| 列 | 标准里的列 | 单位 |
|---|---|---|
| `rp_cfm_per_person` | People Outdoor Air Rate Rp | cfm/人 |
| `ra_cfm_per_ft2` | Area Outdoor Air Rate Ra | cfm/ft² |
| `default_people_per_1000ft2` | Default Occupant Density | 人/1000 ft² |

| 本工具的 space_type | 标准里的行名（常见写法） | 注意 |
|---|---|---|
| Office - enclosed / open plan | Office Buildings — Office space | 两行一般抄同一组数 |
| Conference/meeting | Conference / meeting（General 或 Office Buildings 下） | 会议室最好在房间清单里填实际人数 |
| Corridor | Corridors | 通常没有人员项：Rp 填 0，密度留空 |
| Lobby | Reception areas / Main entry lobbies | 前台和门厅不同，选对行 |
| Restroom | **不在 6.2.2.1**，查排风表（2016 版是 Table 6.5） | 见第 3 节 |
| Break room/pantry | Breakrooms | |
| Storage | Storage rooms / Occupiable storage | 有人进出和没人进出不同 |
| Electrical/mechanical | Electrical equipment rooms | 有的版本没有人员项 |
| Stairwell | 查原文有没有单独条目 | 没有的话问同事怎么处理 |
| Copy/print | Office 相关行 + 排风表的 copy/printing rooms | 排风另算 |
| Training/classroom | Educational — Lecture classroom 或 Classroom | |
| Dining area | Restaurant dining rooms / Cafeteria, fast-food dining | |
| Food preparation | 新风行 + 排风表的 kitchen (cooking) | 排风另算 |
| Retail - sales area | Retail — Sales | |
| Laboratory | Educational — Science laboratories | 研究实验室另有标准 |

- [ ] `source_note` 写上版本和原文行名。**需要排风的行，备注里保留 `exhaust` 这个词**，工具才会提醒你核对排风。

## 3. 排风（卫生间、复印间、厨房）

来源：62.1 排风表（2016 版是 **Table 6.5** Minimum Exhaust Rates）。

- [ ] 找到 Toilets — public 这一行（每个大便器 / 小便器多少 cfm），确认项目按哪种计。
- [ ] 把「每器具 cfm」写进 `offline/settings.bat`：`set EXHAUST_RATE=数值`。器具数量会从图纸自动统计（`dxf_fixtures.py`）。
- [ ] 卫生间行的 Rp / Ra：项目如果按「只排风、不单独送新风」处理，可以都填 0，但备注要保留 `exhaust`。这一步先问同事。

## 4. 填完自检

```powershell
python lighting_oa.py example_rooms.csv --lpd tables\lpd_90_1_2019.csv --oa tables\oa_62_1_2016.csv --out 自检.xlsx
```

- [ ] Review Required 表里不应再出现 `missing LPD`、`missing Rp`、`missing Ra`（Mystery Room 这类认不出的房间除外）。
- [ ] 抽 2–3 间房，用计算器按 README 里的公式手算一遍，对得上再用。
