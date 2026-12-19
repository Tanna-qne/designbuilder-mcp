# 本机房间复核

在本地核对房间用途、照明、新风和图块线索。复核工具使用关键词、同义词和数值规则，无需 AI 账号。项目目录里的工作簿、SQLite 和图纸仍是项目资料，请勿同步到公共仓库或个人网盘。

## 先跑演示

1. Windows 按[离线安装](../offline/README.md)准备好环境，双击 `offline/review.bat`。也可以在仓库根目录执行 `python offline_review/desktop.py`，图形入口需要 Tk。
2. 选择 `offline_review/example.csv`，输出目录选仓库外的本地文件夹，项目代号填 TEST。参数表留空，版本保留 DEMO。生成后应有 10 间房，其中 6 间需要复核。
3. 打开 `review.xlsx`。先在「房间明细」查看候选项和复核原因，再到「人工确认」蓝色格里选类型、填人数或功率。空白代表沿用原输入。只填常量，保留序号、名称及隐藏列，另存为 xlsx 并关闭。
4. 保留原文件和原参数，把改好的 Excel 选为「回填复核表」，再生成。每次导出新目录。输入、规则、参数版本或项目变动会拦截旧表。使用图纸时会另存包含 rooms.json 和 plan.svg 的中间目录。
5. 需要保存分类经验时，勾选「启用项目记忆」并在表中明确选定照明类型、把「记住分类」改为「是」。历史建议存在所选目录的 decisions.sqlite3，按项目代号、版本、参数表和规则隔离。下次只展示建议，需人工决定。

## 命令行

在仓库根目录运行。Excel 需要 XlsxWriter 和 openpyxl，处理 DXF 另需 dxf_import/requirements-dxf.txt 中的依赖。

```sh
python offline_review/review.py offline_review/example.csv --project TEST --directory ../review-output
python offline_review/review.py plan.dxf --unit mm --project TEST --directory ../review-output --gbxml
```

- 正式试算须同时提供项目核定的 `--lpd`、`--oa`、`--version` 和 `--ez`。演示参数与 Ez 默认值 1 只供练习。房间新风量之和不能直接当作系统新风量。
- 默认读取图纸单位，文件头可能有误。先用已知尺寸核对，再按需指定 `--unit mm`、`inch` 或 `m`。房间名、墙体图层可用 `--label` 和 `--wall` 指定。
- 图块按插入点归属，边界或重叠项进入「图块来源」的未分配行。按项目修改 `--blocks` 指向的 [JSON 副本](../dxf_import/block_rules.json)，可为各灯具型号填 watts。图块仅供复核，不直接当作设计人数、安装功率或排风数量。此入口不统计散线，原批处理的 dxf_fixtures.py 可辅助检查散线。
- 用 `--rules` 指定 [rules.json](rules.json) 的本地副本调整阈值与同义词。阈值是筛查经验值。输入表可加 `ies_area_m2` 对照模型面积，`repeat_id` 和 `floor` 用于比较跨层同户型。多种独立用途和不明房间保留待确认。
- CLI 回填使用相同原文件和参数，加 `--decisions 已确认.xlsx`，可选 `--remember`。原批处理中的 Review Required 表使用另一种格式，不能混用。
- gbXML 只输出几何和默认用途初稿，类别复核不会回写模拟模板。需另核建筑几何、开窗、热区、负荷、系统与时刻表。未在 IES VE 中实测导入。
