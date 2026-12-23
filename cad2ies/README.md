# cad2ies：CAD 平面图直接转 IES VE（`.gem`）

**只有 1 个脚本 + 1 个双击 `.bat`，没有一堆审核报告，拿到图直接出能导进 IES VE 干活的文件。**

全程本机离线运行，图纸不会上传给任何 AI。

## 安装（一次性）

```powershell
cd cad2ies
uv venv .venv --python 3.12
uv pip install --python .venv\Scripts\python.exe -r requirements.txt
```

> 如果是 `.dwg`，先用 CAD「另存为 DXF」或免费的 **ODA File Converter** 转成 `.dxf`。

## 最快用法

**把 `.dxf` 文件直接拖到 `cad2ies.bat` 上**，按回车确认层高（默认 3.0 m）和窗墙比（默认 0.25）。跑完会自动打开输出文件夹。

输出文件（都在 `<文件名>_ies/` 里）：

| 文件 | 用途 |
|---|---|
| `<名>.gem` | **IES VE 原生模型**（主文件） |
| `<名>.xml` | gbXML 备用格式（没有 IES VE 时可先导进 DesignBuilder 看效果） |
| `<名>_rooms.csv` | 房间面积、外墙、窗面积清单（Excel 直接打开，中文不乱码） |
| `<名>_preview.png` | 各层平面预览图（灰 = 无空调，蓝线 = 窗） |
| `<名>_clean_underlay.dxf` | 模式 B 自动导出的**精简底图 DXF**（米制，只留墙、开口、房名） |

## 两种模式（自动切换）

### 模式 A：CAD 点房间框（最稳，任何国内乱图都行）

1. 在 AutoCAD / 浩辰 / LibreCAD 里新建图层 **`IES_ROOMS`**（多层就建 `IES_F1`、`IES_F2`、`IES_F3`…）。
2. 输入 `BO`（边界）命令，往每个房间空白处点一下，自动生成闭合框。
3. 保存 DXF，拖到 `cad2ies.bat` 上。

脚本会自动：
- 读取房间里的中文/英文房名（自动跳过 `M1021` 门窗号、`±0.000` 标高、纯尺寸文字）；
- 把 200 mm 左右的墙缝吸附到墙中心线，让相邻房间自动配对成内墙；
- 阳台/露台跳过，车库/机房/楼梯标为无空调；
- 按层高叠楼、开窗、直出 `.gem`。

### 模式 B：不改图直接拖（尽力自动扣房 + 洗底图）

如果没建 `IES_ROOMS` 图层，直接拖图进来就行：
- 会尽力从墙线 + 门窗线自动扣出房间，先给你一份 `.gem`（漏一两间进 IES 手补就行）；
- **同时**吐出一份删掉标注、填充、家具、轴网的米制精简底图 `<名>_clean_underlay.dxf`，直接给 IES VE 的 `Attach DXF File` 或 `ConstructDXF` 用。

## 常用命令行参数

```powershell
# 多层独立 DXF 叠楼（顺序就是 F1、F2、F3）
.venv\Scripts\python.exe cad2ies.py F1.dxf F2.dxf F3.dxf --units mm --height 3.6 --wwr 0.3

# 如果图纸标错了单位（比如实际是英寸但写了 mm），手动指定
.venv\Scripts\python.exe cad2ies.py floorplan.dxf --units in

# 自定义图层关键词
.venv\Scripts\python.exe cad2ies.py plan.dxf --wall-layer WALL,墙 --close-mm 600
```

> 跑完先看控制台打印的 **外包尺寸（m）**，一眼就能判断单位对不对。

## 导入 IES VE / DesignBuilder

- **IES VE**：`ModelIT` → `File` → `Import` → `BIM File` → 文件类型选 **GEM files (`*.gem`)**。
- **精简底图 DXF**：`ModelIT` → `File` → `Reference Files` → `Attach DXF File`（或 `ConstructDXF`）。
- **DesignBuilder（先预览用）**：`File` → `Import` → `gbXML`，选 `<名>.xml`。
