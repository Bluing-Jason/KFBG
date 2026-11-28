# 部署及 API 接駁 / Deployment and API integration

## 香港繁體中文

這些是程式碼及服務範例，並非自動部署或資料遷移工具。更新既有系統前，先備份程式及 SQLite 資料庫；保留實際 `config.yaml`、帳戶、歷史讀數、校準及 token 檔案。

### 元件與路徑

| 元件 | 程式路徑 | 個別環境資料 |
| --- | --- | --- |
| Web | `platform/` → `/var/www/kfbg/` | `config.yaml`、`kfbg.db`、Python venv |
| Monitor | `monitor/` → `/opt/kfbg-lora-monitor/` | `/var/lib/kfbg-lora-monitor/status.json` |
| Collector | `collector/` → `/opt/kfbg-mesh-collector/` | `/etc/kfbg-mesh-collector/config.json`、gateway token、持久佇列 |
| Recorder | `recorder/` → `/opt/kfbg-availability/` | `/var/lib/kfbg-availability/availability.db` |

Web 以 `kfbg` 帳戶執行，例子監聽 `127.0.0.1:18095`；由 Nginx 代理對外。需要建立相同的系統帳戶、目錄及 Python 環境，並按目標主機調整範例。`recorder/availability.py` 與 `platform/availability.py` 是同一版本；更改時應同步。

`systemd/` 保存服務範例，另有 Web 關閉等待上限的 drop-in。Recorder 以 `kfbg` 執行，只讀取已過濾的狀態檔，沒有 API Token，亦沒有網絡存取。Monitor 需要讀取 Token，狀態目錄須讓 `kfbg` 群組可讀。Token 目錄應只允許 root 存取，Token 檔權限 `0600`。

### API 通道

```text
平臺監察／採集 → VPS 127.0.0.1:47391
                         ↓ 既有反向 SSH 隧道
                  Base 127.0.0.1:47391 → LoRa 控制台
```

Local REST API 只在控制台運行並啟用該選項時可用。請求保留 `Host: 127.0.0.1:47391` 並提供 Bearer Token。VPS 範例 Token 檔為 `/etc/kfbg-lora-api/local-api-token`；它須與目前控制台資料目錄中的 `local-api-token` 一致。控制台換帳戶、資料目錄或重新產生 Token 後，要重新核對及安全同步。HTTP 401 是認證失敗，不能單憑此判斷 Base 斷電。

這個版本不安裝 Base 控制台、不修改 USB／串口、不設定硬件回報週期，也不啟動第二個控制台實例。

### 感應器映射及週期

複製 `collector/config.example.json` 至目標設定路徑，按實際控制台填入 bindings。`bindings.example.json` 全部使用示例 ID，不能直接當作現場設備。gateway token 檔須與 Web 設定的 gateway token 相符。未確認累計量單位時，保留 `positive_total_unit: null`；不要猜測累計量單位或 meter epoch。

Web 狀態每 5 秒更新；collector 每 30 秒讀取已完成量測；實體採樣頻率另由控制台設定。這三個週期不是同一回事。

Node／Relay 監測門檻預設留空，舊訊號保守顯示未能確認。確認實際回報週期後，可由 Web 管理員調整平臺門檻；這個操作不會發送設備指令。離線報表由監測啟用後開始，沒有回填過往斷線紀錄。

## English

These are source and service templates, not an automatic deployment or migration tool. Back up code and SQLite databases before an upgrade. Preserve installation configuration, accounts, readings, calibration and private token files.

The table above maps repository components to example runtime locations. The web app runs as `kfbg` at `127.0.0.1:18095`, behind Nginx. Create the required system account, directories and Python environment, and adapt templates for the destination. Keep the duplicated recorder and platform `availability.py` files synchronized.

The recorder runs as `kfbg`, reads only the sanitized monitor snapshot and has no network or token access. The monitor reads the root-only API token and publishes group-readable status. Use root-private token directories and mode `0600` for tokens.

The existing reverse SSH tunnel forwards VPS loopback port 47391 to the Base console loopback port 47391. The console must be running with Local REST API enabled. Keep the accepted loopback Host header and use the current Bearer token. The example VPS token path is `/etc/kfbg-lora-api/local-api-token`; it must match the active console data directory's `local-api-token`. Recheck and securely synchronize tokens after a console account, data directory or token change. HTTP 401 is an authentication failure, not proof of Base power loss.

This release does not install the Base console, change USB / serial configuration, change device reporting intervals or start another console instance.

Copy the collector configuration example to the target configuration location and fill in verified sensor bindings. All binding examples use fictional IDs. Keep the collector gateway token consistent with the web configuration. Leave cumulative total units null until verified; do not guess meter units or counter epochs.

Web status refresh is five seconds; the collector reads completed samples every 30 seconds. Physical sampling is configured separately in the console. Node / Relay offline thresholds default to unset; stale contact remains unconfirmed. Administrators can configure platform-only thresholds after verifying reporting intervals. Reports begin when monitoring is enabled, without historical backfill.
