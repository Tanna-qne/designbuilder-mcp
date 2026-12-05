# designbuilder-mcp

讓 AI 助理（透過 MCP）或 Dify 表單直接操作 **DesignBuilder 2025.1**：由參數建模、套用途與作息、套構造與空調、換地點、跑 EnergyPlus 年度模擬、讀逐時結果，再寫成白話報告。DesignBuilder 仍然是建模工具，這個專案只是把重複的步驟自動化，模型（`.dsb`）可以隨時用 DB 打開精修。

> 這不是 DesignBuilder 官方專案。需要一台裝好 DesignBuilder 2025.1（含有效授權）的 Windows 電腦。
> *Not an official DesignBuilder project. Requires Windows and a licensed DesignBuilder 2025.1.*


## 项目展示 / Project overview

**[查看项目概览、实际输出与开源贡献](https://tanna-qne.github.io/#designbuilder)** · **[English portfolio](https://tanna-qne.github.io/?lang=en#designbuilder)**

[热区划分示例](docs/images/example-plan-U.svg) · [技术实现与接口问题处理](docs/designbuilder-integration.md) · [工具链验证案例](https://tanna-qne.github.io/#validation)

## In English

An MCP server that lets an AI assistant drive DesignBuilder 2025.1 in the background, and an HTTP service with a Dify workflow on top for non-technical users. It works through DesignBuilder's own `/process=` command line ([db-process](https://github.com/DesignBuilderSoftware/db-process)) and a small C# script that runs inside DesignBuilder at its scripting hooks ([DbMcpBridge.cs](DbMcpBridge.cs)). DesignBuilder stays the modelling tool: every model is a normal `.dsb` that can be opened and refined by hand.

**What it does**
- Builds models from parameters: rectangle, L, U, T, courtyard, podium with tower; perimeter and core zones; rotation and window-to-wall ratio per facade; a zoning plan page ([example](docs/images/example-plan-U.svg)).
- Applies DesignBuilder's ASHRAE 90.1 / 62.1-2019 activity templates by use, library schedules, ASHRAE 90.1-2019 Appendix G baseline constructions for the climate zone (or measured U-values and SHGC), one of seven simple-HVAC templates, and a library location with its weather file.
- Runs the annual EnergyPlus simulation, converts ideal loads to electricity and gas with the HVAC template's seasonal efficiencies, and exports hourly results per zone to CSV.
- Reads every value it writes back from the model and flags mismatches. All numbers come from DesignBuilder's library or the simulation.
- With [building-energy-toolchain](https://github.com/Tanna-qne/building-energy-toolchain): eight retrofit measures with savings and simple payback.
- Prototype, no DesignBuilder needed: `ifc_import.py` turns an IFC (BIM) model into a honeybee energy model (one zone per IfcSpace, boundaries moved to wall centrelines, windows placed from the IFC, constructions from the IFC U-values or material layers), `room_uses.py` assigns a use to each zone (by the AI client itself, an LLM API, or keyword rules, with manual overrides), and `hb_simulate.py` runs it directly in EnergyPlus.

**Quick start**
1. `uv venv .venv --python 3.12` and `uv pip install --python .venv\Scripts\python.exe -r requirements.txt`.
2. For parametric modelling, create a second environment from `requirements-modeler.txt` and set `DBMCP_MODELER_PYTHON` to its `python.exe`.
3. Register the server with your MCP client, using the base Python 3.12 (packages load from `.venv`): `claude mcp add designbuilder -- <python.exe> <path>\server.py`.
4. Install `DbMcpBridge.cs` once in a model through Script Manager, and pass that model as `template_dsb` on the first `db_build_model` call.
5. Optional: `python http_server.py --port 8765` and import a workflow from [dify/](dify/) ([setup guide in Chinese](dify/README.md)).

**More:** [docs/designbuilder-integration.md](docs/designbuilder-integration.md) lists every tool, the problems found while automating DesignBuilder and how each was handled, known limitations, and the questions sent to DesignBuilder with their answers. The rest of this README is in Chinese.

## 能做什麼

| 類別 | 工具 | 說明 |
|---|---|---|
| 建模 | `db_build_model` | 矩形、L、U、T、回字、裙樓加塔樓；每層切 4.5 m 周邊區加核心區；可給朝向、各立面窗牆比；附分區平面圖網頁 |
| 用途與作息 | `db_assign_activity`、`db_find_schedules`、`db_assign_schedule` | 25 種中文用途對應 DB 的 ASHRAE 90.1 / 62.1-2019 範本；照明功率用 90.1-2019 Table G3.7 |
| 外殼 | `db_assign_construction` | 依氣候區套 ASHRAE 90.1-2019 附錄 G 基準構造；有實際數據時給外牆、屋頂、外挑樓板、外窗的 U 值與外窗 SHGC |
| 空調 | `db_assign_hvac` | 7 種 DB 簡易空調範本；冷熱需求用範本的季節效率換算成實際的電與天然氣。詳細空調請在 DB 裡載入（見下方） |
| 地點 | `db_find_locations`、`db_set_location` | DB 的 6,368 個地點；氣象檔要在本機 |
| 模擬與結果 | `db_simulate`、`db_results` | 年度模擬、全年摘要；逐時、逐熱區結果輸出 CSV |
| 節能措施 | `db_measures_report`、`db_report_status` | 8 種措施的省能與回本（需要 [building-energy-toolchain](https://github.com/Tanna-qne/building-energy-toolchain)） |
| 完整流程 | `db_workflow`、`db_job_start`、`db_job_status` | 一次跑完：建模 → 地點 → 構造 → 空調 → 模擬 → 節能措施，回傳結構化結果 |
| 其他 | `db_status`、`db_inspect`、`db_zones`、`db_calculate`、`db_open`、`db_update_bridge`、`db_create_model` | 檢查授權、讀模型、列熱區、打開模型、更新模型裡的腳本 |

所有數值都來自 DB 的範本庫或 EnergyPlus 的模擬結果；工具每次寫入後都會讀回核對，對不上就在結果裡標出來。

### 範例

`db_build_model` 附的分區圖：U 形量體（60 × 40 m、4 層），每層切 4.5 m 周邊區加核心區，同一層同朝向的周邊區會編號。圖的上方是北。

![U 形量體標準層的分區圖](docs/images/example-plan-U.svg)

Dify 表單實際跑一次（芝加哥 O'Hare、30 × 20 m、3 層、1 樓大廳、2–3 樓辦公、VRF 全電空調，約 11 分鐘）的結果：

| | 數值 |
|---|---:|
| 建築需要的冷熱量（EnergyPlus 理想負載） | 316,079 kWh，188.8 kWh/m²·年 |
| 實際用能（用 VRF 範本的季節效率換算：供暖 2.5、供冷 3.0；熱水用天然氣 0.85） | 189,194 kWh，113.0 kWh/m²·年 |
| 其中電 / 天然氣 | 171,626 / 17,568 kWh |
| 用電量最大的兩項 | 供暖 67,026 kWh（35.4%）、照明 61,280 kWh（32.4%） |

### IFC 匯入（原型，不需要 DesignBuilder）

建築師的 BIM 模型（IFC）→ 能耗模型 → EnergyPlus 結果，整條不經過 DB：

```
tools/modeler/.venv/Scripts/python.exe ifc_import.py 模型.ifc 輸出資料夾 [--dsbxml]
python room_uses.py 輸出資料夾/模型_zones.json [--prompt | --uses-file uses.json | --offline] [--set "熱區=用途"]
tools/modeler/.venv/Scripts/python.exe hb_simulate.py 輸出資料夾/模型.hbjson 氣象.epw 模擬資料夾 --zones 輸出資料夾/模型_zones.json [--hvac VRF]
python hb_report.py 模擬資料夾 --zones 輸出資料夾/模型_zones.json [--prompt | --answer-file 結論.md | --offline] [--context "..."]
```

- `ifc_import.py`：每個房間（IfcSpace）一個熱區；房間邊界整條平移到牆中心線（只平移不轉動，牆不會歪），重疊的部分讓給大房間；貼在厚牆上的內襯牆（Revit 常把立筋內襯另畫成一道牆）不拿來對齊，一條邊沿著兩道錯開的牆時切開各自對齊；窗照 IFC 的位置與尺寸放到外牆上，放不上牆的窗當天窗放到正下方房間的屋頂；外門放上外牆（只認順著外牆的門），名稱像玻璃門、拉門、陽台門的當窗；名稱像屋頂、閣樓的空間不開空調；構造從 IFC 讀（見下）。輸出 honeybee 模型（HBJSON）、各層平面圖網頁、熱區表；加 `--dsbxml` 另寫一份給 DB 匯入。
- `ifc_constructions.py`：牆、屋頂、地面樓板、樓層間樓板、窗、外門的構造從 IFC 來（天窗用窗的構造）。每個構件依序取：IFC 直接給的 U 值（`Pset_*Common.ThermalTransmittance`）→ 材料層（`IfcMaterialLayerSet`；材料沒有熱性質時照名稱查典型值，例如磚、混凝土、保溫、石膏板、空氣層）→ honeybee 預設。有 U 值就把熱阻最大那層調到這個 U 值，厚度與蓄熱不變。外牆逐面對應到所在的那道 IfcWall（同一棟可以有好幾種外牆），其他用面積最大的那種；比 5 cm 薄的樓板當地坪面材不採用。熱區表的 `constructions` 寫出每一類用了什麼、資料從哪來、U 值多少。
- `room_uses.py`：判斷每個熱區的用途（與 DB 流程同一份 25 種用途，另加「無空調」）。房間名稱可以是任何語言或縮寫；先看全部名稱推斷建築類型，再逐間歸類（例如住宅裡的廚房、浴室算住宅，不是營業廚房、公廁）。判斷來源依序：
  - **人工指定** `--set "3 Bad=廁所"`：一直保留，重新判斷也不會洗掉。
  - **正在對話的 AI**（不需要 API 金鑰）：`--prompt` 印出提示詞，AI 依提示詞寫出回答存成 JSON，再用 `--uses-file` 套用。
  - **大模型 API**：設了 `DBMCP_LLM_API_KEY`（或 `DEEPSEEK_API_KEY`）時自動呼叫；OpenAI 相容介面，網址與模型用 `DBMCP_LLM_BASE_URL`、`DBMCP_LLM_MODEL` 改。送出去的只有房間名稱、樓層、面積、窗數。
  - **關鍵字規則**（中、英、德文）：沒有上面三種、或 API 失敗時自動補上；`--offline` 只用這個。
- `hb_simulate.py`：每個熱區照判斷的用途套 honeybee 2019 用途範本（無空調的拿掉空調；沒給 `--zones` 時全部套同一個範本），直接跑 EnergyPlus，用 `eplus_summary.py` 整理成摘要，並寫一份設計報告（重點用規則產生）。空調預設是理想空調（只算冷熱需求）；`--hvac` 換成真的系統，用 honeybee 的範本名稱，例如 `VRF`、`DOAS_VRF`（VRF＋新風）、`ResidentialHP`（住宅熱泵）、`PTHP`、`FCU_Chiller_Boiler`（冰水主機＋鍋爐＋風機盤管）；設備容量自動計算、效率照 ASHRAE 90.1-2019，結果是設備實際耗的電與燃料。真的系統經 OpenStudio（venv 裡的 `openstudio` 套件）轉成 IDF，再用 EnergyPlus 附的 Transition 程式升到 EnergyPlus 的版本（程式複製到 modeler home 的快取執行，不寫進 EnergyPlus 的安裝資料夾）。實測芝加哥：FZK-Haus 用 VRF 全年 30,378 kWh（理想空調算需求是 54,469 kWh），空調耗電 11,047 kWh；Duplex 用 VRF 有 975 小時供暖不足（芝加哥冬天比 VRF 的最低運轉溫度還冷，需要輔助熱源），報告會標出超過上限。
- `hb_report.py`：給建築師看的設計報告（report.md、report.html，另存 report_facts.json）。數字全部由程式從 EnergyPlus 報表與熱區表算好：全年用能分項與單位面積能耗、各立面窗牆比、外殼各部位的構造／U 值／面積與熱損失佔比（UA = U × 面積，並註明構造資料來自 IFC 還是預設）、各房間的設計負荷與單位面積負荷。開頭的結論與設計重點可以由 AI 寫，來源與 `room_uses.py` 相同（`--prompt` + `--answer-file`、大模型 API、或規則）；AI 只拿到程式算好的數字，寫出來的數字若在結果裡找不到，報告的注意事項會列出來請人核對。
- 實測：buildingSMART 的 Duplex（21 區；24 扇窗全放進，其中 2 扇是天窗；2 扇外門、2 扇玻璃門）與 KIT 的 FZK-Haus（7 區；11 扇窗全放進；大門 1 扇，陽台拉門當窗）都能從 IFC 一路跑出全年能耗。構造：FZK-Haus 全部用 IFC 的 U 值（外牆 0.4、窗 1.4、屋頂 0.3），14 面外牆都對到自己的牆；Duplex（Revit 匯出，沒有 U 值）全部用材料層，外牆是磚＋砌塊（U 0.42），窗沒有資料用預設；分戶牆兩側原本被內襯牆擋住、算成外牆（92 m²），改成不對齊內襯後變成兩戶之間的內牆。芝加哥氣象下供暖：FZK-Haus 33,197 → 31,444 kWh，Duplex 52,100 → 63,811 kWh（地面是沒保溫的 127 mm 混凝土），分戶牆改成內牆後 51,972 kWh。
- 斜屋頂（傾斜 5 度以上）：房間的頂照 IFC 屋頂的底面切成斜的，牆只做到屋頂；FZK-Haus 的閣樓從「2 m 高的平頂盒子」變成真的 30° 雙斜屋頂（屋頂 120 → 138 m²、外牆 89 → 50 m²），芝加哥氣象下供暖 31,331 → 28,856 kWh。
- 跨層空間（樓梯間、挑空）：每層各一段，上下段之間是空氣邊界、算同一個熱區（熱區表用 `part_of` 標出上段）。Duplex 的兩座樓梯間（5.7 m 高）都這樣處理。
- 限制：牆一律垂直；平屋頂與沒有屋頂幾何的房間用等體積高度；室內門不處理；材料名稱查表用的是典型值，鋼架、木擱柵層一律當空氣層（不知道有沒有塞保溫）；空調是理想空調，數字用來比較方案。IFC 裡要有房間（IfcSpace）。

## 安裝

1. Windows、DesignBuilder 2025.1、Python 3.12。
2. 在這個資料夾建環境、裝套件：

```powershell
uv venv .venv --python 3.12
uv pip install --python .venv\Scripts\python.exe -r requirements.txt
```

3. 參數建模（`db_build_model`）另外需要一個裝 dragonfly 與 honeybee-designbuilder 的 Python，用環境變數 `DBMCP_MODELER_PYTHON` 指過去：

```powershell
uv venv .modeler --python 3.12
uv pip install --python .modeler\Scripts\python.exe -r requirements-modeler.txt
$env:DBMCP_MODELER_PYTHON = "$PWD\.modeler\Scripts\python.exe"
```

4. 註冊成 MCP server（以 Claude Code 為例）。要用 Python 的「基底」執行檔，不要用 `.venv\Scripts\python.exe`；套件會自動從 `.venv` 載入：

```powershell
claude mcp add designbuilder -- "C:\Path\To\Python312\python.exe" "C:\Path\To\designbuilder-mcp\server.py"
```

5. **第一次使用要裝一次 DB 腳本**：在 DB 打開任一個模型 → Scripts → Script Manager，把 [DbMcpBridge.cs](DbMcpBridge.cs) 加進 CS-Script 庫、Enable program 設為 Yes、用綠色勾勾選進左邊的 Script 欄、勾選 Enable scripts，存檔後關掉 DB。第一次呼叫 `db_build_model` 時用 `template_dsb` 參數指定這個模型當模板，之後建的新模型都會自動帶上腳本。腳本改版時用 `db_update_bridge` 更新，不用再開 DB。

放在 building-energy-toolchain 的 `tools/designbuilder_mcp` 時，一鍵安裝會處理以上步驟，節能措施也能用。

## 設定（環境變數，都是選填）

| 變數 | 用途 | 預設 |
|---|---|---|
| `DBMCP_WORK` | 模型副本與模擬結果的資料夾 | 在 toolchain 裡是 `db_models\dbmcp`，單獨使用是這裡的 `work\` |
| `DBMCP_TOOLCHAIN` | building-energy-toolchain 的位置（節能措施用） | 上兩層資料夾 |
| `DBMCP_MODELER_PYTHON` | 參數建模用的 Python | toolchain 的 `tools\modeler\.venv` |
| `DBMCP_ALLOWED_DIRS` | HTTP 模式下允許讀寫的其他資料夾（分號分隔） | 只有工作資料夾 |

## Dify 表單應用

`http_server.py` 把同一套工具開成 HTTP 服務，配合 Dify 工作流 [dify/designbuilder-workflow.yml](dify/designbuilder-workflow.yml)（必填只有幾項，其他欄位都標了【選填】，不填就用預設值）：在 Dify 填表，DB 電腦建模、模擬，DeepSeek 寫白話報告。設定步驟（通道、token、匯入）見 [dify/README.md](dify/README.md)。

## 使用時要知道的事

- **操作的都是副本**：工具把模型複製到工作資料夾再改，不動你原本的 `.dsb`。
- **DB 一次只能開一個**：工具在背景開 DB，執行時不要自己開 DB；工作會排隊依序跑。每次約 1 分鐘起，新建模型的完整流程約 6–8 分鐘。
- **簡易空調**：EnergyPlus 算的是冷熱需求（理想負載），報告用空調範本的季節效率換算成電與天然氣，和 DB 結果畫面同一算法，不含風機與水泵。
- **詳細空調**：在 DB 的 HVAC 頁用 *Load HVAC template* 載入（例如 ASHRAE 附錄 G 的 System No. 3 PSZ-AC），精靈會接好所有熱區；之後的模擬、結果、報告都可以交給工具。API 目前無法自動接熱區，原因見說明頁。
- **外殼數據**：有實際項目數據就填 U 值和 SHGC；沒填的部位用 ASHRAE 附錄 G 基準，不是規範的最低要求值。
- **窗戶**：DB 匯入模型時可能重排窗戶，流程會讀出模擬實際的各立面窗牆比，和指定值差超過 3 個百分點會警告。
- **氣象檔**：地點的氣象檔要已經在 DB 電腦上（在 DB 的地點設定下載），或提供 EPW 檔。

## 授權與致謝

程式碼以 [MIT 授權](LICENSE) 釋出。建立在 DesignBuilder 官方的 [db-process](https://github.com/DesignBuilderSoftware/db-process)、Ladybug Tools 的 [dragonfly](https://github.com/ladybug-tools/dragonfly-core) 與 [honeybee-designbuilder](https://github.com/ladybug-tools/honeybee-designbuilder)、[Model Context Protocol](https://modelcontextprotocol.io) 之上。DesignBuilder 範本庫的資料屬於 DesignBuilder Software，這個倉庫不包含任何範本資料，全部在執行時從你本機的 DB 讀取。
