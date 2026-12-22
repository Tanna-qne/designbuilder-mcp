# 從整張 CAD 到可核對的房間模型

本次是技術選型調研。已查原始碼、作者說明、權重目錄及本機已有檔案，沒有安裝、執行外部專案或重跑識別。以下的可用性屬於文件與靜態檢查結果。各專案的授權標示分開記錄，第三方相依套件及資料另計。

## 結論

首選是在現有匯出工具前，用本機已具備的 **plan-extract 版面分區**選取正確平面，先準備有類型的牆和開口，再用 **CAD2Graph 的兩種幾何方法**交叉判斷房間，用原圖和獨立資料檢查漏房及重複計算。對一般 DWG 先沿用既有讀取器，轉檔失敗或圖框不清楚時才考慮 go-cad。未找到已證明可以直接把多視圖、多公司 DWG 穩定轉為經 IESVE 核實整棟熱區的公開成套方案。

最重要的交付物是每一層採用的平面、排除的視圖、建築範圍、未解決的空間和每一條判斷所依據的原圖位置。這能讓使用者在匯出前察覺漏畫或重算。

## 一、值得先接手的工作

### 1. 整張圖與框內拆圖

[瑞士 BBL 的 plan-extract](https://github.com/bbl-dres/plan-extract) 是本次最接近完整建模前處理的研究框架。已在本機核對 pilot/v2-pipeline/scripts/fpx 下列檔案。儲存庫採 MIT，作者仍列為研究試作。

|可直接研究的模組|已存在的能力|仍需核對的界線|
|---|---|---|
|[inputs.py](https://github.com/bbl-dres/plan-extract/blob/main/pilot/v2-pipeline/scripts/fpx/inputs.py)|逐頁、逐佈局處理，保留原生文字、視口裁切區與比例|DWG 需另外轉檔。列印樣式和旋轉可能使渲染與紙圖不同。|
|[layout.py](https://github.com/bbl-dres/plan-extract/blob/main/pilot/v2-pipeline/scripts/fpx/layout.py)|不用訓練即可分離圖框、圖例、標題欄、指北針和圖面區域。利用標題位置、文字、比例與樓層線索推斷圖種。|黏連視圖可能合為一張。斷裂牆線也可能造成過度拆分。原生文字缺失時不能靠規則讀出標題，中文及其他語言也須實測。|
|[pipeline.py](https://github.com/bbl-dres/plan-extract/blob/main/pilot/v2-pipeline/scripts/fpx/pipeline.py)|已有整份文件分頁、每張平面各自取比例與裁切的順序。|不要將整張圖紙共用同一比例。版面分區能獨立使用，後續分割模型另有權重需求。|
|[rooms.py](https://github.com/bbl-dres/plan-extract/blob/main/pilot/v2-pipeline/scripts/fpx/rooms.py) 與 [qa.py](https://github.com/bbl-dres/plan-extract/blob/main/pilot/v2-pipeline/scripts/fpx/qa.py)|處理通向圖邊的缺口，從房間、牆、開口及樓梯推外輪廓，檢查房名與小空間。|需要可信的牆和開口遮罩。前面的牆體分類若出錯，仍可能保留封閉的室外區。|

[上游試驗紀錄](https://github.com/bbl-dres/plan-extract/tree/main/pilot/v2-pipeline)說明分割權重沒有納入 Git。本機這份也沒有找到其預設的 segmenter.pt。該團隊已記錄合成驗證選出的模型不一定最適用於真圖，與我們的問題一致。其[設計文件](https://github.com/bbl-dres/plan-extract/blob/main/docs/pipeline.md)提到的功能須逐項以程式實作為準。

[go-cad](https://github.com/unitedrhino/go-cad) 採 Apache-2.0，提供 DWG/DXF 解析、模型空間圖框切分、圖名與文字清單、無框內容補充分區。適合先檢查 F162 的轉檔與 F150 的大圖拆分。它處理的「一幅圖框」可能仍包含多份平面和立面。原生佈局和視口若已存在，優先保留原資料，避免只保留一張渲染圖。

### 2. 外輪廓、庭院和重複樓層

先把三種邊界分開記錄。圖框界定紙張，地界界定用地，外牆與樓板才是建築範圍的證據。熱工邊界還需要用途和剖面判斷，車棚、陽台及挑空應單列。

- **G150 外圈。** 移除圖框、尺寸及註記後，從圖外可達空白區判斷外部。遇到缺口時，同時保留未封口與有門窗證據的封口結果。若仍有封閉外圈，查真實外牆支持、室內標註和相鄰空間。庭院與四周封閉的用地是反例。只取最大閉合面或只刪無名空間都不可靠。
- **F079 重複畫法。** 先把建築平面和尺寸平面各自切出，拿牆角、核心筒及樓梯對齊，忽略家具後比對分區重合度。保留尺寸圖作尺度佐證，同層只計一次。若樓層標題不同，或一張為既有、一張為改造，幾何重合只能觸發複核。沒有找到能可靠自動裁決此類語義差異的通用權重。
- **F098 相似兩翼。** 同一幅圖的連通走廊及鏡像房間不能憑相似度刪除。測試必須同時包含「相同平面兩種表達」與「相似但都存在的兩翼」。

[CAD2IngeTrazo](https://github.com/mtak35/cad2ingetrazo) 已提供分層 CAD 匯入、牆角對齊、地界與外牆、逐層樓板、樓梯孔和門窗的工作流。依賴 IngeTrazo 宿主，儲存庫標示 GPL-3.0。可借鑑其人機確認點和幾何處理，沒有核實可直接接到我們的 GEM 匯出。

### 3. 房間拓撲優先研究 CAD2Graph

[CAD2Graph](https://github.com/WeiyaChen/CAD2Graph) 採 MIT。它把 DXF 轉 SVG、構件解析、空間輪廓、鄰接、房間用途和 JSON-LD 視覺化串起來。這是最值得接著開發的房間分析框架。本次核對的[版本](https://github.com/WeiyaChen/CAD2Graph/tree/ac80af1a245a1d0a71c5e54e9fef7f287ac99675)有範例 DXF、SVG 與預測檔。能讀範例不代表能讀新公司的原始圖。

**最容易漏掉的依賴是逐圖元的分類結果。** [轉檔器](https://github.com/WeiyaChen/CAD2Graph/blob/main/src/io/dxf_to_svg.py)保留圖層，[預設 SVG 入口](https://github.com/WeiyaChen/CAD2Graph/blob/main/src/io/extractor.py)接著呼叫[標註模組](https://github.com/WeiyaChen/CAD2Graph/blob/main/src/io/svg_modifier.py)，按圖元索引讀取該圖的實例預測檔，找不到 .pkl 便報錯。[解析器](https://github.com/WeiyaChen/CAD2Graph/blob/main/src/io/svg_parser.py)將缺少任一標籤的圖元視為背景，再從已知牆線向外補牆。換一張圖或改過裁切與圖元順序，原預測便不能直接套用。舊版 SymPoint V2 小窗測試的分數也代替不了這個輸入。

工作端值得取用的是後段兩種方法。先核對能否將我們現有的牆、門、窗和原圖座標直接交給幾何處理，跳過依賴預測檔的入口。未驗證此介面能否無修改接通。即使停用房間分類，前段輸入要求仍在。不要直接執行預設流程。

|幾何方法|做法|最有價值的反例|
|---|---|---|
|RGP 平面構面|端點吸附、合併線段、補有依據的缺口、切開交點後取封閉面，去除狹小面及無界外部|G147 漏房可否找回。G150 已閉合的室外圈仍可能通過。|
|CDT 約束三角剖分|以牆和開口處的虛擬阻隔限制三角形合併，從網格生長成房間|F175 大範圍漏建。需查門洞漏判後是否誤併相鄰房。|

[作者基準與評估說明](https://github.com/WeiyaChen/CAD2Graph/blob/main/docs/benchmark_protocol.md)將輪廓、用途及端到端分開。[作者結果表](https://github.com/WeiyaChen/CAD2Graph/blob/main/docs/benchmark_protocol.md)使用 39 張圖、1,916 個參考房間。下表只是該資料上的純輪廓結果。

|方法|覆蓋率|一對一匹配率|平均交並比|
|---|---:|---:|---:|
|RGP|65.6%|54.5%|0.754|
|CDT|54.7%|48.3%|0.860|
|VecFloorSeg|47.0%|33.0%|0.622|

RGP 覆蓋較多，CDT 的匹配形狀較準。先看兩者有分歧的房間，避免合併兩份輸出導致重算。兩者都看不到的房間要靠原圖、外輪廓與獨立清單查漏。這些數字不能和本機的 7 份草模或 29 張圖的圖元題直接換算。

[預設設定](https://github.com/WeiyaChen/CAD2Graph/blob/main/src/config/settings.yaml)有最小面積 2 m²、最小寬度 0.6 m 等條件，可能漏掉管井或小廁所。補線的距離上限不能當成封堵每個開口的依據。測輪廓應依協議選 NoOp，另停用語義擴充及外部服務。預設 LLMMultiStage 會使用大模型，還可能改變空間切分。公司禁用 AI 的情境只評估已獨立分離、已查明無模型依賴的幾何部分。

### 4. 哪些現成方法能補足它

- [roomgraph](https://github.com/aec-platform/roomgraph) 採 MIT，先比對平行牆面，再重建房間，區分共牆與開門可通行。可參考尺寸、房面積及門表的交叉核對。[作者限制](https://github.com/aec-platform/roomgraph/blob/main/docs/LIMITATIONS.md)包含乾淨向量 PDF 和典型 60–420 mm 雙線牆。單線、實心填充和曲牆應分開測。
- [DWG Vision 架構](https://github.com/ZhouBay-TF/dwg-vision-object-recognition/blob/main/docs/CURRENT_ARCHITECTURE.md)把 CAD 圖元 ID、局部圖與全圖的座標連起來，再整合 SymPoint V2 結果。值得借鑑來源追溯。多尺度切片尚未接成預設流程，未核實明確開源許可，僅研究設計。
- [Multiview2BIM](https://github.com/hyunjun97/Multiview2BIM)使用已分離的平面和立面，藉幾何配對推垂直資訊。兩個分割權重未隨庫提供，部分流程使用外部 API，[授權限非商業](https://github.com/hyunjun97/Multiview2BIM/blob/main/LICENSE)。留作樓層對齊參考。
- [ResPlan](https://github.com/m-agour/ResPlan) 提供約 1.7 萬份住宅平面多邊形及關係圖，適合檢查房間、門和鄰接關係的定義。缺少與本案等價的混雜 CAD 輸入，不能用於證明自動拆圖可靠。另見 [svg2plan](https://github.com/juliet29/svg2plan)，其有規範的 SVG 輸入需要事先處理。

## 二、能找到哪些現成權重

下列檔案只核對公開清單和作者說明，未下載或實跑。大小以十進制計。公司工作端不使用任何一項模型。

|項目|核實到的內容|取捨|
|---|---|---|
|[CAD2Graph SAGE-E](https://github.com/WeiyaChen/CAD2Graph/tree/main/data)|核心模型 sagee_cad2graph_core.npz 為 62,948 bytes，另有類別表及[設定](https://github.com/WeiyaChen/CAD2Graph/blob/main/data/sagee_cad2graph_core.meta.json)。依房間形狀和拓撲判用途。|已在專案內。不能替新圖預測牆線、產生 .pkl 或補回漏房。|
|[GreenMap YOLO11x](https://huggingface.co/GreenMap/yolo11x-blueprint-layout-detector)|[yolo_layout.pt](https://huggingface.co/GreenMap/yolo11x-blueprint-layout-detector/blob/main/yolo_layout.pt) 約 115 MB。模型卡標 Apache-2.0，執行框架另計。|可框出圖面、標題欄、圖例。沒有平面、立面或重複樓層類別。等有圖框難例再考慮。|
|[Cornell Raster2Seq](https://github.com/Cornell-VAILab/Raster2Seq)|[CubiCasa5K checkpoint](https://huggingface.co/haopt/Raster2Seq/tree/main/cubicasa5k) 約 1.45 GB。由裁好的平面影像生成房間多邊形。程式 MIT，[權重 CC BY-NC 4.0](https://huggingface.co/haopt/Raster2Seq)。|只留私人非商業研究作獨立對照。需要配套設定及編譯環境，本機 Windows 相容性未驗證。尚無理由下載其他資料集版本。|
|[VecFloorSeg](https://github.com/DrZiji/VecFloorSeg) 與 [FloorPlanFormer](https://github.com/LTayfaker/FloorPlanFormer)|可查到研究程式，未核實可直接用於本流程的完整預訓練權重。|CAD2Graph 有 VecFloorSeg 介面，另需對應環境及任務權重。通用骨幹權重無法替代。|

## 三、下一輪怎樣決定值不值得接

以[既有複盤](cad-first-pass-audit.md)的 28 份為診斷集。18 份停止裡有 9 份先卡在牆層定位。房間算法只改善後段，需把輸入錯誤和幾何錯誤分開。以下是建議試驗，還沒有執行。

1. **先測整張圖。** F150 和 F185 核對分區、圖種、樓層和比例。F079 必須只建一次並保留尺寸來源，F098 不得刪除真實兩翼。F162 獨立記為讀檔問題。
2. **固定相同裁切，換兩套輸入。** G147、G150、F168、F175 各用原始自動辨識結果和人工核對過的牆門窗各跑一次。兩套輸入都比較既有方法、RGP 和 CDT。只在人工核對後改善，先修構件識別。兩套都差，回查補線、室內外及分房規則。
3. **逐區驗收。** 記漏房、誤收室外面積、重複面積、誤併及誤拆、一對一邊界交並比、共牆、可通行門及修正分鐘數。G281 留作回歸，核對 11 室內區與 18 對鄰接中的 3 對虛擬邊界，保留車棚例外。不能拿先前輸出當獨立真值。
4. **另留未見公司做盲測。** 同一原圖的重繪、不同表達及相同標準層留在同一組。若增加候選同時增加誤收或清理時間，就不切換預設方法。只有在已證實主要誤差來自圖元分類，且私人研究有獨立標註和未見公司測試集時，再討論租 GPU。

## 下載決策

本機已有 plan-extract。下一輪若要預備資料，只需 [CAD2Graph 固定版本 ZIP](https://github.com/WeiyaChen/CAD2Graph/archive/ac80af1a245a1d0a71c5e54e9fef7f287ac99675.zip) 供檢閱。保留原包即可。第三方預測檔先檢查來源，不直接載入未知 pickle。暫不需要新論文、其他模型或 GPU。
