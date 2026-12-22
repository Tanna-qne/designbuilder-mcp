# 場館盲測與借閱清單

固定 aa945e7 後，在本機把候選圖和既有 CAD 檔及來源索引比對。先跑原檔，保存結果後才核對參考圖。不同發布方不能證明繪圖團隊相互獨立。這是偏向大型場館的壓力測試，無完整房間真值，不能從生成率推論房間準確率。

## 結果

德國 Kassel、TEC Event Campus、Eurogress Aachen，日本吹上、高周波文化、米子及韓國 COEX Magok 共七份。原始版本 5 份停止、1 份出現局部、1 份轉檔後缺圖塊定義導致批次異常。沒有完整模型。米子原圖含兩層，僅取到三個無房名區域，不能視為三個正確的房間。

- TrattoCAD 公寓與舊檔位元相同，跑前排除。CADdillo 住宅雖產出 10 房三維草模，與既有 P022 同題異格式，跑後排除。往後先比對來源頁和去副檔名的檔名，再檢查檔案及幾何雜湊。
- 巴西 Ibiporã 申報範本單列負例，不列入七張應有室內空間的場館。
- 德國案例的展位網格與尺寸線很多。增加數字前綴牆層、填充及逃生路線排除規則、日韓房名辨認、DXF 結構錯誤隔離。修改後以相同檔案重播，Eurogress 進到重疊檢查後停止，韓國案例不再中止整批。未增加三維通過數。重播不能回填首測。
- 前輪 11 條建議中，G060 三條均有 Wall 雙線、中間約 0.76 m 留口及附近 DOOR 圖層支持。三條為重複戶型，保留一組弱證據。G385 有一條部分依賴 DASH，隔離。其餘七條證據不足。未確認切線均不寫入人工真值。

## 學校圖書館查閱順序

以下按公開摘要或模型卡整理，未重現論文成績。

1. [Semi-automated reconstruction and editing of building energy models from vector floor plans](https://doi.org/10.1016/j.autcon.2026.106882)，Automation in Construction。最值得借閱。看牆端延伸多遠、如何封閉空間及排除錯接、哪些高度要人提供。對照我們的 11 處切線。
2. [AURA: Automated universal floor plan replication for airflow and thermal analysis](https://doi.org/10.1016/j.buildenv.2026.115387)，Building and Environment。看 svg2plan 如何處理牆隙與共牆，房間鄰接如何連到氣流模型。核對對正交及不重疊輸入的限制。
3. [Automated process for analyzing 2D CAD floor plan drawings and generating FloorspaceJS-compatible space objects for building energy simulations](https://doi.org/10.1016/j.rineng.2025.105575)，Results in Engineering。看怎樣找出封閉面、處理內環和重複線。重點查案例是否預先整理 CAD。
4. [A gbXML Reconstruction Workflow and Tool Development to Improve the Geometric Interoperability between BIM and BEM](https://doi.org/10.3390/buildings12020221)，Buildings。檢查共面、鄰接和 gbXML 轉換後的幾何誤差，和我們的共牆回讀比較。

檢索式

- `("floor plan" OR "floorplan") AND ("vector drawing" OR "2D CAD") AND ("building energy model" OR gbXML OR "thermal zoning")`
- `("floor plan parsing" OR "CAD symbol spotting") AND ("cross-dataset" OR "domain generalization" OR LoRA)`

優先查輸入是否已清圖、跨來源切分方式、誤合併與誤切統計、面積和鄰接誤差、仍需人工輸入的欄位。不要混用房間分類、框選與閉合輪廓指標。

## LoRA 試驗判斷

- [Qwen2.5-VL-3B 適配器](https://huggingface.co/mudasir13cs/qwen25-vl-3b-floorplan-sft/tree/main) 有實際權重。[模型卡](https://huggingface.co/mudasir13cs/qwen25-vl-3b-floorplan-sft) 標記研究用途。與現有 Qwen3-VL 2B 基座不同。
- [MiniCPM-V-4 平面構件辨識](https://huggingface.co/Barath/minicpmv4-floorplan-lora) 報告僅語言部分 LoRA 的偵測 F1 為 0，加上視覺微調後為 0.105。樣本數和訓練步數也不同，無法歸因於單一因素。
- [FloorplanVLM](https://arxiv.org/abs/2602.06507) 可參考圖面向量化和幾何評估。[FloorPlanCAD](https://openaccess.thecvf.com/content/ICCV2021/papers/Fan_FloorPlanCAD_A_Large-Scale_CAD_Drawing_Dataset_for_Panoptic_Symbol_Spotting_ICCV_2021_paper.pdf) 可參考構件標註方式。

先修輸入編碼、單位證據、異常圖塊與重疊診斷。在可正常讀取且有可靠答案的多來源圖上，若牆與家具、門洞與缺線等分類錯誤仍主導失敗，再在獨立研究環境對比規則、基座和小型微調。以未見來源的錯接、漏間、區域交並比和共牆正確率衡量。工作端維持離線規則，不載入模型。未確認訓練用途的外部 CAD 只用來測試。
