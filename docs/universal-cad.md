# 通用 CAD 離線建模

把一張 DWG 或 DXF 交給 `pipeline/cad_drop.py`。不帶圖紙時會開啟選檔視窗，每次輸出到獨立的 review 目錄。原圖只讀。執行過程不呼叫 AI、DesignBuilder 或 VE，也不跑模擬。是否可在工作環境使用，仍須依公司規定確認。

```text
python pipeline/cad_drop.py office.dxf --height 3.2 --out D:/CAD_Review
python pipeline/cad_drop.py office.dxf --mapping layers.json --scale 0.001
python pipeline/cad_drop.py office.dxf --decisions D:/CAD_Review/confirmed.xlsx
```

沿用專案的離線 Python 環境，包括 ezdxf、Shapely、Honeybee、Dragonfly、honeybee-openstudio 及試算表套件。DWG 需以環境變數 `DBMCP_DWG2DXF` 指向本機 LibreDWG dwg2dxf 的絕對路徑。GEM 另需 honeybee-iesve，本機測試版本為 0.1.0。缺少 GEM 依賴或回讀不符時保留其他結果並記錄原因。Windows 的 Start-CAD.cmd 使用本機環境及路徑，移機前要重新設定。

## 先看什麼

1. 開啟 `rooms.html`，選樓層，按房間看圖面與模型面積、用途線索、鄰接、外牆和缺項。分層軸測拉開樓層以方便檢視。預設高度單元 3 m，需查剖面確認。圖面圍合面積與接至牆中心的草模面積可能不同。
2. 核對 `model/room-map.csv`、`review/cad-review.csv` 和 `model/zones.csv`。無房名、同室多名、圖塊與文字衝突都要人工確認。外區按是否接觸外牆判定。熱區以房間為起點，系統、時刻和負荷資料不足時不宜合併。
3. 使用 `review/room_review.xlsx` 確認用途和參數，保留原始圖紙和設定，配合 `--decisions` 回讀。若有公司核准的參數表，可用原有 flow 專案目錄模式，加入 lpd.csv、oa.csv 等。未提供資料時保留缺值。
4. 每層輸出米制 DXF，含 ROOMS 閉合多段線與 ROOM-NAME 編號。工具重讀檔案，按插入點逐室比對輪廓。含內洞的樓層暫停簡化 DXF。HBJSON、gbXML 及 GEM 是供幾何交換測試的草模，GEM 以第三方讀寫器回讀後重建鄰接再比對，未驗證 VE 原生匯入或負荷傳遞。

## 圖層設定

批次專案可在 settings.json 設定 `{"cad_package":true,"gbxml":true,"draft_height_m":3}`。圖層別名放入 dxf 物件，單檔入口的 --mapping 則直接讀取該物件。

```json
{
  "layer_roles": {"Q-A":"wall","Q-B":"label","Q-C":"wall","Q-D":"label"},
  "layer_floors": {"Q-A":"F01","Q-B":"F01","Q-C":"F02","Q-D":"F02"}
}
```

可指定 space、wall、bridge、door、label、ignore。scale 是每圖面單位的米數，須有已知尺寸佐證。沒有可用房間圖層時，以至少兩個不重疊的閉合輪廓、至少兩個不同文字及八成以上單名覆蓋率尋找候選圖層。多組候選會要求指定別名。散線依牆線、封口和標註圖層圍合。多層散線依圖層分開處理，需要相同原點和方向。沒有交疊或樓層不連續會暫停疊樓。有交疊也要複核配準。一般圖的門窗線只輔助封口，未在三維補建。

英國實測圖有獨立的定位點、平移對齊、隔牆和開口處理規則。只適用於符合這組規則的圖。逐個核對 model/survey/openings.csv 的狀態、所在牆及高度。保留沒有放置的候選，不能將其視為已建成門窗。

## 設計參考

借鑑 [房間邊界整理工具](https://github.com/Frank-Zhang-ARUP/IESVE_DXF_Space_Builder_Streamlit_GitHub) 和 [ConstructDXF](https://help.iesve.com/ve2026/using_constructdxf.htm) 的圖層分工、房間閉合線與標籤思路。上游由本專案自行圍合散線、處理樓層、關聯舊有逐室工具。只參考工作流程，未複製該專案程式。
