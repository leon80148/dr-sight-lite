# Dr Sight Lite｜糖眼醫助

> **純 CPU 輕量眼底影像 AI 輔助判讀工具**

上傳單眼或雙眼（OD + OS）眼底照片，**不需要顯示卡、不需要 Ollama、全程本機離線**，在一般電腦純 CPU 上約 **2～3 秒**即可完成：

* **簡短臨床 `Impression`（初步印象）**：一目了然列出 DR 分級、黃斑水腫 (DME) 風險、霧化／無法分級提醒與主要非 DR 線索。
* **四類疑似病灶標註與重點放大圖**：自動圈選棉絮斑（CWS）、硬性滲出物（EX）、出血（HE）、微血管瘤（MA），搭配視神經盤與黃斑定位標出解剖位置，並產生局部放大對照圖（`focus_crops.png`）。
* **可列印 A4 臨床報告（PDF / Markdown / JSON / ZIP）**：支援單眼與**雙眼合併報告（OD + OS）**，第一頁即並列摘要、病灶分佈與原圖／標註圖對照，並附可勾選醫師覆核簽核欄。

> **免責聲明**：本工具為**研究與教育測試版**，**不是**已核准醫療器材（TFDA / FDA）。所有輸出結果僅供醫師參考覆核，不可單獨作為臨床診斷或治療依據。

---

## 參與眼底影像判讀研究

[開啟公開問卷](https://leon80148.github.io/dr-sight-lite/)。以實習醫師、醫師、專科醫師或眼科專科醫師身分參與。每次看一張去識別化眼底照片，提交 DR 分級、可見病灶與其他疾病線索後，即可對照 AI 判讀、標註圖與局部放大，完成一例即可結束。

B2 題組有 20 例，已依原研究的受試者鍵值排除舊盲測 60 例。收件使用 Google Apps Script，每例一份 JSON 存入研究維護者的私人 Drive。公開問卷與本機臨床分析工具分開運作。[問卷維護說明](survey/README.md)

每完成一例即可進入結束問卷，回饋臨床幫助、分級一致程度及多標或漏標的情形。預設僅供研究參考；願意提供姓名、工作機構、級職與電子郵件並明確同意者，本次判讀才會納入正式優化資料。

## 快速安裝與啟動

### 方式一：Windows 獨立安裝檔（最簡單，**免裝 Python、免連網、內含全部模型**）
1. 至 [GitHub Releases](https://github.com/leon80148/dr-sight-lite/releases) 下載 **`DrSightLite-1.0.0-Windows-Setup.exe`**（或免安裝版 `DrSightLite-1.0.0-Windows-Portable.zip`）。
2. 雙擊執行安裝精靈（免系統管理員權限，自動安裝至個人程式資料夾並建立桌面捷徑）。
3. 點擊桌面 **`Dr Sight Lite`** 捷徑即自動在背景啟動並開啟瀏覽器 <http://127.0.0.1:8765>（開始功能表亦提供「區網分享模式 LAN」與「停止 Dr Sight Lite」捷徑）。

### 方式二：從 GitHub 原始碼一鍵安裝（自動從 Hugging Face 下載模型）
1. 確認電腦已安裝 Python 3.10～3.12（或 `uv`）。
2. 雙擊 **`install.bat`**（或於 PowerShell 執行 `.\install.ps1`）——會自動安裝純 CPU 輕量套件，並自動從 Hugging Face（[`leon80148/dr-sight-lite-onnx`](https://huggingface.co/leon80148/dr-sight-lite-onnx)）補齊 4 顆 ONNX 模型檔（免裝 PyTorch 與 CUDA）。
3. 雙擊 **`start.bat`**（或執行 `.\start.ps1`），瀏覽器將自動開啟 <http://127.0.0.1:8765>；停止服務執行 `.\stop.ps1`。

> 若要手動下載模型檔，可執行：`.venv\Scripts\python.exe scripts\download_models.py`
> 若要自行重新編譯獨立 Windows 安裝檔（`Setup.exe`＋免安裝版 ZIP），在已安裝 Inno Setup 6 與 `uv` 的電腦執行 `.\build_installer.ps1` 即可。

### 方式三：跨平台 Python 安裝（Windows / macOS / Linux）
```bash
python -m venv .venv
# Windows: .venv\Scripts\activate  |  macOS/Linux: source .venv/bin/activate
pip install -e .
python scripts/download_models.py
dr-sight-lite --open
```

---

## 模型檔案說明（託管於 Hugging Face）

因 GitHub 一般程式碼倉庫有單檔 100 MB 上限，本專案的 4 顆預訓練 ONNX 模型權重（合計約 **425 MB**）統一託管於 Hugging Face：**[`https://huggingface.co/leon80148/dr-sight-lite-onnx`](https://huggingface.co/leon80148/dr-sight-lite-onnx)**（下載後皆放置於本機 `models/onnx/` 目錄；使用 Windows `Setup.exe` 安裝檔則已直接內含，免另外下載）：

| 檔案名稱 | 大小 | 功能與架構 | 訓練資料來源 | 授權層級 |
| :--- | :--- | :--- | :--- | :--- |
| **`lesions_seg.onnx`** | 131.6 MB | **四類 DR 病灶像素分割**（CWS / EX / HE / MA）<br>`UNet + SE-ResNeXt50`（1024×1024） | 上游開源權重（DDR、IDRiD、FGADR、Messidor、RETLES） | **MIT** |
| **`anatomy_loc.onnx`** | 81.2 MB | **視神經盤與黃斑中心定位**（計算解剖位置與 DME 風險）<br>`ResNet34`（384×384） | IDRiD Localization | **CC BY 4.0** |
| **`dr_grader.onnx`** | 106.2 MB | **DR 0–4 分級與可分級性評估**<br>`ConvNeXt-Tiny`（512×512） | APTOS 2019、Messidor-2、IDRiD、EyePACS | **僅限非商業研究與教育** |
| **`multidisease.onnx`** | 106.2 MB | **非 DR 疾病線索與嚴重霧化／白內障攔截**<br>`ConvNeXt-Tiny`（384×384） | ODIR-5K、RFMiD、REFUGE | **僅限非商業研究與教育** |
| **`manifest.json`** | < 5 KB | 記錄模型版本、各驗證集 AUC 指標與雙專科醫師盲測校準門檻 | 公開驗證統計與門檻參數（不含任何病患資料） | MIT |

---

## 模型表現速覽

詳細訓練材料、技術原理與完整限制請見 **[MODEL_CARD.md](MODEL_CARD.md)**。

* **整套大小**：4 顆 ONNX 模型合計約 **425 MB**（純 CPU 推論總耗時約 **0.8 秒**，含 PDF 匯出約 **2～3 秒**）。
* **需轉診 DR (≥Grade 2) 實測 AUC**：
  * 公開獨立驗證集（APTOS + Messidor-2 + IDRiD，n=976）：**AUC `0.983`**（QWK `0.905`）
  * EyePACS 跨來源驗證（n=1,517）：**AUC `0.939`**
  * 實拍眼底機 60 例雙眼科專科醫師盲測：**AUC `0.928` ～ `0.974`**（雙醫師共識案例 **`0.986`**）
* **多疾病篩檢（ODIR-5K + RFMiD + REFUGE，n=2,633）**：**Macro AUC `0.930`**（高度近視 `0.996`、白內障／霧化 `0.974`、青光眼 `0.934`、AMD `0.915`）。

---

## 本機隱私與 API

* **100% 離線執行**：程式啟動即強制 `HF_HUB_OFFLINE=1`、停用 Gradio 遙測，不會上傳任何病患照片。
* **內建 HTTP API**（方便串接院內系統或 ComfyUI）：
  * `GET /health`、`GET /ready`
  * `POST /api/analyze`（單眼分析）
  * `POST /api/analyze_bilateral`（雙眼合併報告）
  * `GET /docs`（FastAPI 互動文件）

---

## 授權說明

* **程式碼框架**：採 **MIT License**（見 [LICENSE](LICENSE)）。
* **ONNX 模型權重**：
  * `lesions_seg.onnx`：MIT（衍生自 `ClementP/fundus-lesions-segmentation-unet_seresnext50_32x4d`）
  * `anatomy_loc.onnx`：CC BY 4.0（訓練資料來源：IDRiD）
  * `dr_grader.onnx`、`multidisease.onnx`：**僅限非商業研究與教育用途**（訓練資料含 APTOS 2019、Messidor-2、EyePACS、ODIR-5K、REFUGE、IDRiD、RFMiD）。

---

## 致謝

特別感謝 **台全診所 王聖文醫師** 以及 **為恭紀念醫院 林俊賢醫師** 協助進行臨床盲測覆核與模型校正判讀。

---

## ⚠️ 重要警語

**本模型與軟體僅供研究和實驗使用，並非核准之醫療器材，絕不可作為臨床診斷、分級或治療決策之單一依據。**

實際眼底影像判讀受到許多臨床與技術因素影響，包含但不限於：**照片品質（對焦清晰度、曝光、反光與屈光介質混濁）、拍照廣度（視野範圍與未拍攝到之周邊視網膜）、拍照技術、不同廠牌眼底機色調差異、雷射後疤痕及病人配合度**等等。所有 AI 輸出結果（分級建議、病灶標記與初步印象）皆須由合格眼科或臨床醫師結合完整檢查資料親自覆核。

