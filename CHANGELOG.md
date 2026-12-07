# 更新記錄 / Changelog

## v1.0.4 — 2026-12-07

### 香港繁體中文

- 接收 mesh 2.0.0 的 `battery_mv`、`usb_power`、`battery_age_s`，獨立保留電池接收時間；不虛構百分比、充電狀態或新量度。
- 設備狀態新增 Node／Relay 供電清單；同一 Node 的水位、流量及 SOS 用途合併顯示。手機版使用直排資料卡。
- 把 SOS 從總覽及設備狀態移至獨立頁；保留實體放開復位、短按推送及近期紀錄，新增跨頁精簡觸發提示。
- 新增管理員的平臺 SOS 顯示選擇，未選擇的輸入不觸發 SOS 顯示。沒有設備參數寫入。
- 配件連線報表新增目前電壓詳情入口；原有離線、恢復和匯出語意不變。
- 77 項後端測試、三組隔離瀏覽器回歸通過，涵蓋空值、真實零值、時間、舊回報、選擇權限、短按、雙語及手機版。
- 更新前備份程式及資料庫，只更新 KFBG Web／monitor；保留帳戶、歷史、校準、採集／報表資料及獨立 IoT。Base API 憑證輪換的 KFBG 副本另作私密備份及認證驗證。

### English

- Accepts mesh 2.0.0 battery voltage, USB presence and independent receive age without inventing SOC, charging state or fresh measurements.
- Adds Node/Relay power inventory, grouped multifunction use and responsive mobile cards.
- Moves SOS to a dedicated page, retaining release-to-standby, short-tap events and recent history, with a compact cross-page notice.
- Adds administrator-controlled platform-only SOS input selection; unselected inputs do not appear as SOS. No device-setting writes.
- Adds current voltage details to connectivity inventory while preserving outage/recovery and export semantics.
- Passes 77 backend tests and three isolated browser regression suites, including missing/zero values, timestamps, old reports, permissions, short taps, bilingual and mobile checks.
- Backs up before updating only KFBG web/monitor; retains accounts, history, calibration, collectors/recorder and independent IoT. A rotated supplier credential is separately backed up and validated in the private KFBG copy.

## v1.0.3 — 2026-12-04

### 香港繁體中文

- 按使用者追加要求，把 KFBG 改為 Base 直接連正式主機的獨立 reverse SSH tunnel，使用正式 loopback `47392`，不再依賴測試 VPS。
- 直連驗證通過後，停用 Base 的舊 KFBG 測試連線、封鎖測試版四個 KFBG 服務、關閉其 `8095`／`18095`／`47391` 入口，並撤銷兩個已不用的 KFBG forwarding 身份金鑰。
- 正式版的中轉 SSH 服務停用及封鎖；既有 Base 控制台、USB、IoT 獨立隧道及正式 KFBG／IoT 應用程序保持運行。
- 歷史讀數、帳戶、正式設定及測試版冷備份保留。應用 Python 和前端檔案與 v1.0.2 完全相同，這次只更新接駁架構、服務範例及版本記錄。
- 新增 Base 端服務範例及明確的測試版退役規則。v1.0.2 的中轉方式只作歷史參考，不應重新啟用。

### English

- Replaces the intermediate test-host path with an independent direct Base-to-production reverse SSH tunnel on production loopback port 47392, as additionally requested by the user.
- After proving direct connectivity, disables the Base's old KFBG test tunnel, masks the four test KFBG services, closes test ports 8095 / 18095 / 47391, and revokes the two obsolete KFBG forwarding identities.
- Retires the production intermediate tunnel while keeping the existing field Console/USB, independent IoT tunnel and production KFBG/IoT application processes running.
- Preserves accounts, production configuration, historical readings and cold test backups. Application Python and frontend files are byte-identical to v1.0.2; this release changes integration architecture, templates and version records only.
- Adds the Base-side service example and explicit retirement rules. The v1.0.2 proxy route remains historical documentation and must not be reactivated.

## v1.0.2 — 2026-12-04

### 香港繁體中文

- 支援正式 KFBG 經獨立 loopback `47392` 通道讀取現有 Base；保留供應商要求的 `Host: 127.0.0.1:47391`。
- Monitor 及 collector 只允許固定的只讀端點；沒有新增硬件控制、採樣或參數寫入。
- 加入設備及水塘設定的交易式合併工具，保留正式帳戶、原有歷史讀數及其他設定，不匯入測試歷史。
- 正式切換包含 LoRa／SOS、感應器採集、配件狀態及離線／恢復報表；舊的 KFBG poller 在切換後停用，避免兩個來源同時上報。
- 採集設定同時支援正式 Web 的本機 `8095` 和測試版 `18095`，其他未批准的 HTTP 來源仍會拒絕。
- 新增傳輸驗證、只讀限制、設定合併及歷史資料保留測試。66 項後端測試及既有 SOS／連線報表瀏覽器測試通過。
- 不更改現場 Base、Console、USB、設備參數或 IoT 服務；測試版 KFBG 維持運行。

### English

- Supports a separate production KFBG loopback listener on port 47392 while preserving the supplier-required Host header for port 47391.
- Restricts monitor and collector access to fixed read-only endpoints; no hardware control, sampling or parameter writes are added.
- Adds transactional reservoir/device configuration merging with account/history retention and no import of test measurements.
- Production integration includes LoRa/SOS, measurement collection, accessory status and outage/recovery reports. The legacy KFBG poller is retired on cutover to avoid competing writers.
- Accepts the formal web app's loopback port 8095 as well as test port 18095, while still rejecting unapproved HTTP destinations.
- Adds transport, read-only scope, configuration migration and retention coverage. 66 backend tests and existing browser regression suites passed.
- Leaves field Base, Console, USB, equipment parameters and IoT services unchanged; the existing test KFBG remains running.

## v1.0.1 — 2026-11-28

### 香港繁體中文

- 首次將目前平臺的完整程式碼整理為 GitHub 發佈版本。
- 納入 R3／R6 監測、獨立水位／流量有效性、趨勢及匯出。
- 納入緊湊 SOS、實體放開即復位及事件推送。
- 納入 LoRa API 狀態監察、已完成量測採集及去重佇列。
- 納入配件狀態、離線／讀取中斷與恢復報表、CSV／XLSX。
- 未確認的 Node／Relay 回報週期保持保守判斷，並扣除監測空白時段。
- 補齊無憑證設定範例、服務範例、可移植測試及中英文說明。
- 不包含任何實際 Token、密碼、帳戶資料庫、現場歷史讀數或備份；不會自動部署至現有主機。

### English

- First GitHub source release of the current platform.
- Includes R3 / R6 monitoring, independent level / flow validity, trends and exports.
- Includes compact physical SOS state, release-to-standby behavior and live events.
- Includes LoRa API monitoring, completed-sample collection and durable deduplication.
- Includes accessory connectivity, outage / reading-interruption and recovery reports with CSV / XLSX.
- Keeps unconfirmed reporting intervals conservative and excludes monitoring gaps from observed interruption time.
- Adds credential-free configuration and service examples, portable tests and bilingual documentation.
- Excludes real tokens, passwords, account databases, field readings and backups. No automatic deployment to existing hosts.
