# KFBG 水塘監測平臺

版本 **v1.0.4** · [English](README.en.md)

本儲存庫保存水塘監測平臺、LoRa API 監察、讀數採集及配件連線記錄服務的程式碼。目前正式版位於 `https://kfbg.bluing.tech/`；測試版已退役。版本發佈與正式部署須分別驗證。

## 功能

- R3／R6 總覽、水位與流量趨勢、歷史數據、報表及水塘參數。
- 水位及流量分開判斷有效讀數；有效零流量仍為正常讀數。
- 實體 SOS 狀態、累計次數及最近記錄；放開按鍵即恢復待命。
- Base API、Node、Relay、感應器及 SOS 的連線狀態與最後更新時間。
- 離線／讀取中斷與恢復報表、日期及配件篩選、CSV／XLSX 匯出。
- Node／Relay 回報週期未確認時，過期訊號保守標為「未能確認」。平臺監測門檻不會修改設備回報週期。
- 監測空白不計入已觀測中斷時長；感應器「讀取中斷」不等同確認斷電。

## 目錄

| 目錄 | 內容 |
| --- | --- |
| `platform/` | FastAPI 網頁、SQLite 資料層及前端 |
| `monitor/` | 每 5 秒讀取 Base API，輸出不含憑證的狀態快照 |
| `collector/` | 每 30 秒讀取已完成量測、去重、持久佇列及平臺上報 |
| `recorder/` | 以獨立資料庫記錄已觀測連線及中斷時段 |
| `deployment/` | systemd 服務和 Nginx 範例 |
| `tests/` | 臨時資料庫及模擬資料的回歸測試 |

## 本機啟動

Python 3.12 或相容版本；Linux 部署可使用 systemd。下列指令在儲存庫根目錄執行：

```sh
python -m venv .venv
# Linux / macOS
. .venv/bin/activate
python -m pip install -r requirements-dev.txt
cp platform/config.yaml.example platform/config.yaml
```

Windows 可用 `.venv\Scripts\Activate.ps1` 啟動環境，並用 `Copy-Item` 複製設定範例。開啟 `platform/config.yaml`，自行填入管理員登入、隨機 session 金鑰及 gateway token；這些實際值不應提交到 Git。

```sh
python -m uvicorn app:app --app-dir platform --host 127.0.0.1 --port 18095
```

開啟 `http://127.0.0.1:18095`。空資料庫首次啟動會建立原有程式的示範資料，介面有 Demo 標示；示範資料不代表現場量測。本版本不包含任何現有帳戶、校準參數或實測歷史資料庫。

## LoRa 接駁與部署

請參閱 [部署及接駁說明](deployment/README.md)。API Token 保存在執行主機的私密檔案，不在前端或此儲存庫內。Base 控制台須保持開啟並啟用 Local REST API。反向 SSH 隧道的既有設定獨立於此版本；本儲存庫不安裝或更改 Base 服務。

採集服務只讀取控制台已完成的讀數，**不會觸發現場採樣**。感應器自動讀取週期仍由 Base 控制台／現場設備設定決定。新增或重新建立控制台感應器後，必須核對實際 sensor ID、Node 及水塘映射。

## 測試

```sh
python -m unittest discover -s tests -p 'test_*.py' -v
npm install
npx playwright install chromium
npm run test:ui
```

瀏覽器測試全部使用模擬端點，不會連接 Base。可透過 `BROWSER_EXECUTABLE` 指定既有 Chromium／Chrome，或以 `PLAYWRIGHT_MODULE_PATH` 指定已安裝的 Playwright。測試圖像及結果輸出到已忽略的 `qa/`。

## 版本範圍

`v1.0.3` 保留 `v1.0.1` 的功能基準及 `v1.0.2` 的正式版支援，改用 Base 直接連正式主機，並退役測試版接收服務。Token 同步屬個別執行環境的操作，不會將 Token 值納入版本。功能及限制見 [更新記錄](CHANGELOG.md)。`SOURCE_MANIFEST.json` 記錄版本程式的 SHA-256；`VERSION` 與 Git 標籤識別發佈版本。

## v1.0.4 電池與 SOS

- 「設備狀態」新增 Node／Relay 電池電壓、USB 狀態及原始回報時間；空值不當作零，不估算百分比或充電狀態。電池回報時間使用 `observed_at - battery_age_s`，不以輪詢時間刷新。
- 未有回報顯示缺值，時間不明會標示；超過一小時加三分鐘寬限、監察過期或查詢／Base 失聯時，保留為上次回報。Node／Relay 未確認的在線監測門檻維持原有保守處理。
- SOS 移到獨立頁；總覽和設備頁不再顯示大型 SOS 面板。按下時全站有精簡提示，放開恢復待命。
- 管理員可在 SOS 頁選擇用途輸入，儲存在平臺 `meta.sos_button_ids`，不寫入 Base。未選擇的新輸入不自動當成 SOS。升級時只初始化目前既有按鍵清單，之後保留使用者選擇。
- 配件連線報表保留原有離線／恢復時間與匯出，可點電壓看目前供電詳情；此更新不加入歷史電壓趨勢。
- 只需更新 KFBG Web 及 monitor 的欄位白名單，重啟這兩個服務。Collector、連線 recorder、Base、USB、隧道、IoT 和設備參數維持原狀。API Token 若因供應商升級更換，只經加密 SSH 更新 KFBG 的 root-only 副本，先備份、不記入 Git。
