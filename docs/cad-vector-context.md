# 第五輪 CAD 模型輸入與對照

只做本機直線圖元交換、回讀和無訓練幾何對照。**未載入外部模型，也未宣稱重現論文。** 未上傳圖紙、座標、外部程式或權重。原生 CAD 仍是唯一幾何來源，試驗輸出不得自動生成牆或熱區。

## 可接續的上游

- [SymPoint V2](https://github.com/nicehuster/SymPointV2/tree/24594875d89a36c1a91da748c999588c8599fe9b) 在 master。作者 README 列有 [Google Drive 權重](https://drive.google.com/file/d/1ZeWtgZJKD_yWmFNWwBOMN9_4-x-ZXUuS/view?usp=drive_link)，本次未驗證 Drive 存取。按 [解析器](https://github.com/nicehuster/SymPointV2/blob/24594875d89a36c1a91da748c999588c8599fe9b/parse_svg_v5.py) 和 [實際資料讀取器](https://github.com/nicehuster/SymPointV2/blob/24594875d89a36c1a91da748c999588c8599fe9b/svgnet/data/svg3.py) 的欄位準備 test 下的 *_s2.json。以圖元分組編號保留 CAD 圖層，省略名稱。按線段起訖與三等分位置寫入 4 點，顏色及筆寬採固定值。讀取器負責正規化及補齊至至少 2048 筆。未驗證權重是否與此解析流程完全一致，[上游問題 14](https://github.com/nicehuster/SymPointV2/issues/14) 有第三方載入記錄及待釐清項目，包含授權和訓練前處理。不可將佔位標籤當成真值計算指標。
- [CADSpotting](https://github.com/yangfy2023/CADspotting/tree/0086140edcfa2d26c1828380efca1c9c67be2540) 在 main。以 [preprocess_floorplan.py](https://github.com/yangfy2023/CADspotting/blob/0086140edcfa2d26c1828380efca1c9c67be2540/tools/preprocess_floorplan.py) 為格式依據。線段在 140 方形內按 140/980 間距採樣，保留元素編號、長度、色彩、外接框與反查表。尚未做下一階段 MMDet3D 轉換。[測試腳本](https://github.com/yangfy2023/CADspotting/blob/0086140edcfa2d26c1828380efca1c9c67be2540/test.sh) 預設路徑與實際檔案樹不符。未找到 download_public_ckpt.sh、預設設定或示例目錄，核對時 [Releases](https://github.com/yangfy2023/CADspotting/releases) 為空，[問題 1](https://github.com/yangfy2023/CADspotting/issues/1) 尚無可核實下載答覆。
- WSL Ubuntu 22.04 可看到 RTX 2070 SUPER。現有 Windows 訓練套件與兩個上游的 CUDA 相依組合不同。未調整本機環境、下載權重或執行外部程式。兩者均為獨立圖元模型，不能當成 Qwen 的 LoRA 檔直接掛載。優先驗證 SymPoint V2 的單視窗輸入與真實類別序，保留 CUDA 擴充及點運算環境的獨立版本。

## 重跑與對照

LAB 為第四輪研究目錄，ARCHIVE 為 Cad100/release/100。OUT 使用新的本機輸出位置。DWG 仍需既有轉檔設定。權重推理須另外執行，不能以格式測試取代。

```text
python pipeline/cad_context_cache.py LAB ARCHIVE OUT/trace
python pipeline/cad_vector_exchange.py LAB OUT
python pipeline/cad_vector_context.py LAB OUT
```

29 份原檔逐一比對 SHA-256，保留圖塊實例並找回 203 組來源候選。每組取以候選長度五倍為邊長的兩個視窗，沿長軸向兩側各偏 18%，相互重疊 64%。外框裁切後僅保留可採樣直線。406 個視窗共 85,158 段、5,351,314 個點，含重複，13,426 個過短片段略過。曲線、圖層名稱、文字未編入推論資料。標籤為背景 35、實例 -1，原始圖塊指標和候選位置留在外部對照檔。

將每個視窗的預測還原成不含補齊資料的圖元類別後，可用以下命令核對。JSON 的鍵是視窗編號，值為該視窗的零起始類別整數陣列。CADSpotting 須先將採樣點還原至元素順序。僅在各視窗與來源雙線結論一致時給確定類別，背景不等於尺寸。尚未用真實輸出驗證類別轉換。以合成編號驗證 203 組往返映射。

```text
python pipeline/cad_vector_merge.py OUT classes.json decisions.json
```

|規則與圖層推定一致|牆 /84|家具 /85|尺寸 /34|平行 /129|全體 /203|
|---|---:|---:|---:|---:|---:|
|平行全當牆|84|45|29|84|158|
|周邊幾何|71|51|30|78|152|
|同圖層線網|65|54|31|76|150|
|再考慮緊湊圖塊|65|62|31|84|158|

圖層用於挑題和推定答案。規則只讀幾何、匿名圖層及圖塊歸屬，未讀圖層字串。74 個單線全部是非牆，造成取樣偏差。圖塊版相對全猜平行線為牆多認出 17 個家具和 2 個尺寸反例，也漏了 19 組牆。這批不能用來宣稱新方案較好。後續應補入單線牆、更多成對非牆與分來源獨立人工真值，再決定是否在原有離線工作流程採用。