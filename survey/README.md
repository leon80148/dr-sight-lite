# 判讀問卷 B2

GitHub Pages 發布來源為 `main` 的 `/docs`。公開影像位於 `docs/cases/`。瀏覽器對 `docs/config.json` 的 Apps Script 網址送出 JSON，使用 `text/plain` 以支援跨來源請求，收到吻合的回條才顯示模型比對。

## 收件

Google Drive 的私人資料夾「Dr Sight Lite 判讀回覆 B1」每例存一份 UTF-8 JSON。檔名是隨機的 submission_id。reader_id 只連結同一個瀏覽器分頁的作答。身分為填答者自述。重送同一份回覆會得到同一張回條，內容不同時會被拒絕。

依 case_id 和 image_sha256 對應影像，按 role、dr_grade、lesions 與 B2 的 clues 比較填答結果。model_reference 記錄在公開裁切影像上執行的模型版本與 DR 分級。grade_agreement 表示人機分級相同。病例分布來自模型分層抽樣，臨床參考標籤仍需醫師覆核。

## 維護

Apps Script 原始碼與資訊清單在 `apps-script/`。部署為網頁應用程式，以擁有者執行並開放所有人送件。Drive API v3 的 `drive.file` 權限限於此應用程式使用的檔案。更新程式後，在同一部署建立新版本以沿用網址。首次收件會在擁有者的「我的雲端硬碟」建立私人資料夾。

從原始碼目錄執行 `python -m uvicorn survey.server:app --port 8770` 可在 localhost 測試。此模式將回覆存入 `runtime/survey/responses.sqlite3`。執行 `python -m survey.server <輸出資料夾>` 可匯出本機回覆。

`python -m survey.prepare_cases <photo資料夾> <前期private_mapping.json> <新暫存資料夾>` 可重建候選題組。限定已檢視的相機版面，裁出中央圓形視野，重新編碼 JPEG，再以相同影像計算模型分級。逐張檢視後才發布。暫存中的 private-audit.json 與原始檔留在本機。發布新題組時同步更新前後端問卷版本、案例索引、影像與模型參考資料。

B2 保留 B1 的 12 例並新增 8 名不同受試者。以 `python -m survey.extend_cases <photo資料夾> <舊60例mapping> <B1私有暫存資料夾> <新的B2暫存資料夾>` 重建 20 例影像與回饋。標註與局部圖來自同張公開 JPEG 的 ONNX 推論，無法分級者僅提供影像品質回饋。

B1 與 B2 回覆使用同一私人資料夾，以 survey_version 區分。B2 的 clues 為選填，空陣列代表未作答，none 和 uncertain 分別代表明確選擇未見線索與無法判定。model_reference.lesion_counts 記錄分割區域數，clues 記錄模型觸發的線索，assessed 指示能否顯示可靠比對。
## 結束問卷與正式資料匯出

完成一例即可進入結束問卷。臨床幫助、DR 分級一致程度、多標及漏標頻率都是填答者的主觀使用經驗。空值表示略過，unsure 表示無法判斷。實測敏感度、特異度與偽陽性率需另用參考標準評估。

私人收件資料夾以 `exit-<reader_id>.json` 保存本次結束問卷。只有明確同意且具備姓名、工作機構、級職及電子郵件的回覆才歸為 formal。聯絡資料屬於自述，未做證照或信箱驗證。舊回覆、未完成結束問卷與匿名回覆預設僅供參考。病例 JSON 可用 reader_id 與結束問卷對應。

將私人 Drive 資料夾下載解壓到本機（或使用本機收件匯出目錄），執行 `python -m survey.export_formal <私人JSON目錄> <新的正式資料.jsonl>`。正式檔只輸出具名同意前本次提交的病例與主觀問卷選項，排除四項個資。研究原始收件及聯絡資料維持私有。
