# 從 CAD 論文與平面圖 LoRA 得到的驗證案例

## 研究範圍

本機索引包含三個期刊壓縮包的 153 份不同 PDF，含編委頁。重點核讀以下三份。

- [VECTOR2BEM](https://doi.org/10.1016/j.autcon.2026.106882) 第 7–9、15、17、22 頁。一般線段先按牆厚及投影重疊篩選，牆心線按牆種延伸後求交封閉。表 2 的空間精確率平均 97.2%，複雜裝飾牆案例降到 45.6%。表 3 另含 25–35 分鐘人工辨認。跨來源評估需單列人工工作。
- [AURA](https://doi.org/10.1016/j.buildenv.2026.115387) 第 3–4、18 頁。從已封閉且近似正交的房間草圖建立幾何鄰接。邊的投影相交後，仍須排除中間有第三間房的情況。另存真正的門窗連通。
- [BIM 空間與開口轉能耗幾何](https://doi.org/10.1016/j.autcon.2026.106840) 第 4–6、11 頁。先檢查空間體有效且無重疊，再用相向表面投影交集辨認共牆。

## 離線複核

資料來源為 [AURA v0.0.1-alpha](https://github.com/juliet29/aura/tree/v0.0.1-alpha)、[svg2plan](https://github.com/juliet29/svg2plan/tree/7921bac600bd3f12aeb72eb8e7edbc8812a2e632) 和 [plan2eplus](https://github.com/juliet29/plan2eplus/tree/bd4a22c42382c3ce6cf306b5db448906c970c662)。僅讀取資料。本倉庫不包含外部程式、論文、圖紙、權重或其衍生座標。

```text
python pipeline/cad_reference_audit.py svg2plan.zip --prediction output.txt
```

按 SVG 雜湊去重得到 4 份平面、36 個矩形。座標容差 0.011，排除點接觸。66 對共邊中 34 對有作者指定的內部連通，這些連通都能對上共邊。其餘 32 對不可自行補門。此檢查只衡量資料一致性。

## 本機模型試跑

[平面圖 SFT 適配器](https://huggingface.co/mudasir13cs/qwen25-vl-3b-floorplan-sft/tree/361a2d71b9ba800936eba774721ca2c7e1b23f6f) 配 Qwen2.5-VL-3B-Instruct，在 RTX 2070 SUPER 上以 NF4 載入。20 個檔案通過校驗，696 個適配器張量回讀吻合。測試為 504 × 336 的兩房合成平面，使用模型卡提示、貪婪解碼、最多 768 個新 token。約 151 秒後輸出被截斷。第 7–19 條牆從同一點回到自身，不能作為建模輸入。需把解碼重複和截斷分開檢驗。未訓練，未用於生產。