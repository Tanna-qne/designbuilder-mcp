# 离线使用（公司电脑没网、不能用 AI 时）

本页的计算入口走本地规则，不调用模型服务。使用前确认公司允许安装和运行脚本，并把项目资料保存在获准的本地目录。仓库其他功能可能联网。
唯一需要网络的是第一次装依赖，所以先在有网的电脑上把安装包准备好。

## 1. 在有网的电脑上准备（一次）

```sh
# 有代理时加 HTTPS_PROXY
HTTPS_PROXY=http://127.0.0.1:7890 bash offline/make_bundle.sh
```

生成 `offline/bundle/`（约 120 MB）：Windows x64 + Python 3.12 的全部依赖，以及 Python 3.12 安装程序。
把**整个仓库文件夹**（含 `offline/bundle/`）拷到 U 盘。`bundle/` 不进 git。

## 2. 在 Windows 上安装（不需要网络）

双击 `offline\install.bat`：
- 没有 Python 3.12 时，用包里的安装程序装到当前用户（不需要管理员权限）；
- 建 `.venv`，从包里装依赖；
- 自动跑一遍全部测试，最后看到 `passed` 就是装好了。

> 公司电脑如果禁止安装软件，先问 IT。也可以只把 `lighting_oa` 拷过去：CSV 输出只需要 Python 标准库。

## 3. 日常使用

要用中文复核页、Excel 多字段回填和分项目记忆，可双击 `review.bat`，参见[本机复核说明](../offline_review/README.md)。以下保留原有批处理流程，两种复核表不混用。

拖放默认读取 DXF 文件头，务必用标注尺寸核对。仓库的公开住宅样图实际为英寸，请手动传 `--scale 0.0254`。

| 操作 | 做法 |
|---|---|
| 处理一张平面图 | 把 `.dxf` 拖到 `run_plan.bat` 上。依次识别房间 → 统计洁具 → 导出 gbXML → 生成照明新风 Excel，结果放在图纸旁边的 `图纸名_日期时间` 文件夹里，跑完自动打开 |
| 中国毫米图纸 | 在 cmd 里运行 `run_plan.bat 平面图.dxf --scale 0.001 --close 500 --wall_max 300 --line_buf 25` |
| 人工复核 | 打开 `lighting_oa.xlsx` 的 Review Required 表，在下拉框里选类型，保存，再把结果文件夹拖到 `apply_review.bat` 上 |

## 4. 项目设置（可选）

在 `offline\` 下新建 `settings.bat`，每次运行都会读：

```bat
set HEIGHT=3.0
set EXHAUST_RATE=50
set LPD=..\lighting_oa\tables\lpd_90_1_2019.csv
set OA=..\lighting_oa\tables\oa_62_1_2016.csv
```

- `LPD`、`OA` 指向按项目规范版本填好的系数表（默认模板是空的）。
- `EXHAUST_RATE` 是每件器具的排风量（cfm），按项目核定。
- 批处理将可复用的分类保存在该次输出目录的 `history.csv`，不会再自动读取全局历史。回填前关闭 Excel，脚本会保留最近输入的副本 `review_input.xlsx`。

`settings.bat` 和 `history.csv` 不进 git。
