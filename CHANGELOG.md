# 更新記錄 / Changelog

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
