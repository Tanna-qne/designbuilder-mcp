# 從實測圖辨識用途並試算逐室負荷

沿用 [獨立熱區](survey-rooms.md) 的輸入。在 settings.json 開啟 `{"survey_rooms":true,"draft_height_m":3.0,"gbxml":true,"activity_preview":true}`。使用 pipeline/flow.py 產生新報告，從看板開啟 review/activity.html。點樓層和房間查看線索與範本，review/activity.csv 保留數值、來源和 CAD 圖元編號，project.json 的 rooms 內有 activity_preview 記錄。

## 聯動與限制

- 按拆圖後的樓層和位移歸屬房名。潔具圖塊的外接矩形至少 80% 落入一間房才作為用途依據，25% 至不足 80% 的重疊標成跨界。外接矩形只是定位線索。梯間圖層至少四條近似同向、等長的線段或踏步才提示樓梯，單獨出現仍需確認。電梯、吊車及裝卸註記沒有預設辦公用途。
- 用 zones.csv 的 room_id、name 和 area_m2 關聯淨面積。可從 survey_readback.compare_xml 的核對結果、對應的 project.json 資料和逐區 areas.csv 呼叫 survey_readback.survey_net_table 產生該表。逐室比對輪廓與內表面，差距達 0.001 m² 即暫停。缺少面積表時沿用輪廓並顯示來源。換圖後要重新回讀，相同面積不能證明是同一幾何。
- 先讀人工確認的 space_type 或原表分類，再看指定 use，最後才用圖面線索。指定分類與指定用途矛盾時暫停。原生範本試算獨立保存，未覆蓋人工設計表、時刻表、air.csv 或 DSB。各項數值取自本機 dblibrary，沒有本機範本時仍能查看線索。
- 用本機活動範本的人員密度乘面積得到等效人數。照明與新風透過 lighting_oa.calculate 計算，按本機 SI 值轉換，Ez 沿用設定，預設 1。每區新風為人員項與面積項之和除以 Ez。設備只計入啟用且按面積計量的 Computers、Equipment、Miscellaneous 和 Catering，保留分項。絕對功率和缺欄需另核。
- 辦公室暫用開放辦公照明，樓梯用走廊活動範本。活動來源可能混用 UK NCT 和 2019 ASHRAE，照明用本機 G3.7 範本。廚房及廁所另核排風和補風。結果不得用作實裝、法規符合性、系統選型或全年能耗結論。

## Meadow Street 回歸

34 區合計 2441.054 m²，12 區試算 327.765 m²。其餘 22 區留空。L1_C10 和 L1_C11 共用跨界圖元 1E8B0、1E8C3，暫停自動套用。三個大廠房需確認工藝及人員資料。逐區核對既有原生匯出 XML 和新版草模，34 區、131 段隔牆、77 個實體開口。測試使用 pipeline/check_offline.py。
