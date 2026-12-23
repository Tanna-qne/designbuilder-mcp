# 從陌生 CAD 到能耗模型的實測紀錄

版本為 `f7a7461`。以實際產物判斷可用性。資料只取自公開圖紙及本機已有的舊圖，倉庫不含 CAD、轉檔、模型、權重、機器路徑或僱主資料。

## 先固定程式與輸入

用 `pipeline/cad_first_pass.py` 分兩次建立獨立的 freeze.json 和 first.json。先跑五道崗，因主圖無法讀出牆線才追加巴吉壘。下表區分預設入口、補充單位、人工拆圖和已適配的對照。不同操作的結果不能相加或折算成準確率。

|資料與操作|實際產出|不能交付的原因|
|---|---|---|
|[五道崗學校](https://www.jl.gov.cn/ggzy/lysggzy/lysjyxx/lyszfcg/ccszccggg/202607/t20260706_9660899.html) 教學樓及附屬建築，另有總圖|讀出四個樓層圖名，0 房。手動指定毫米仍失敗|LibreDWG 記錄 418 個 TCH_WALL 與 478 個 TCH_OPENING，預覽均僅 8 位元組，轉出的對應代理物件無可用線段。總圖僅作位置參考|
|[巴吉壘中學](https://www.jl.gov.cn/ggzy/ccsggzy/ccsjyxx/ccszfcg/ccszccggg/202606/t20260605_9645690.html) 原圖|預設入口在單位確認處停止|檔名帶 T3 仍需要核對單位|
|依施工說明補毫米，每單位 0.001 米|99 個區塊，87 個分離部分，全部在同一層。GEM 可回讀|83 個無名，14 個標成教室，另有材料、標高誤作房名。99 行人數、安裝功率、新風量均空白|
|人工指定三張平面範圍、對齊左端教室位置，再用局部 RGP|18 間教室、辦公室和值班室各一的候選。暫按 3.6 米層高建立 20 個 FreeCAD 複核實體|每個候選仍有約 5.2 米邊界缺少現有規則支持，並非實際缺口長度。未恢復完整走廊、樓梯，不匯出正式熱區|
|專門適配的英國實測舊圖|34 區，放置 77 個開口，輸出 GEM 及 gbXML|兩對夾層與挑高空間的相鄰關係需跨層複核，沒有在 IESVE 內實測|

以三層 18 個教室文字座標檢查巴吉壘整張圖的 99 區結果。12 個各落在獨立區塊，4 個兩兩被合併，2 個未落入任何區塊。這項核對不覆蓋未標名稱的房間。

## 重播與判讀

在已有 LibreDWG、Honeybee、honeybee-iesve 與 CAD2Graph 的本機環境執行。另見[首測](cad-first-pass-audit.md)和[局部複核](cad-mainland-first-pass.md)。每次用空白輸出路徑。輸入清單為含 file、id、sha256 欄位的 JSON 陣列，id 為檔名去掉副檔名。

```powershell
python pipeline/cad_first_pass.py roster.json first
python pipeline/cad_drop.py BJ-0.dwg --no-open --scale .001 --out with-units
python pipeline/cad_mainland_review.py BJ-0.dwg local.json --mode cluster --auto-mixed --scale .001 --root $env:CAD2GRAPH_ROOT
```

最後一行只測局部選區，不能重現人工挑選及疊樓。列入驗收的項目包括獨立樓層數、每層連通性、單一房名落點、相鄰面、開口位置、參數缺值及實際匯入。檔案能回讀只是其中一項。

優先解決代理物件相容、圖框與圖名配對、同名平面的版本選擇及樓層定位。把[既有局部牆線對照](sympoint-real.md)和整圖判讀分開。兩份已查看的學校圖往後僅供回歸，不能再當陌生盲測。
