# -*- coding: utf-8 -*-
"""KFBG 水塘監測 — SQLite schema（依開發規格 §6）及示範數據播種"""
import sqlite3, math, hashlib, os, secrets, time
from datetime import datetime, timedelta, timezone

DB_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "kfbg.db")

def conn():
    c = sqlite3.connect(DB_PATH)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA journal_mode=WAL")
    return c

SCHEMA = """
CREATE TABLE IF NOT EXISTS reservoirs(
  id TEXT PRIMARY KEY, name_zh TEXT, name_en TEXT, site TEXT DEFAULT 'KFBG',
  min_level_mm REAL, max_level_mm REAL, sensor_reference_mm REAL,
  capacity_curve_id TEXT, status TEXT DEFAULT 'active'
);
CREATE TABLE IF NOT EXISTS level_readings(
  timestamp_utc TEXT NOT NULL, reservoir_id TEXT NOT NULL, sensor_id TEXT,
  distance_mm REAL, water_level_mm REAL, level_percent REAL, volume_m3 REAL,
  quality TEXT DEFAULT 'good', raw_value TEXT,
  UNIQUE(reservoir_id, sensor_id, timestamp_utc) ON CONFLICT IGNORE
);
CREATE INDEX IF NOT EXISTS idx_level_ts ON level_readings(reservoir_id, timestamp_utc);
CREATE TABLE IF NOT EXISTS flow_readings(
  timestamp_utc TEXT NOT NULL, reservoir_id TEXT NOT NULL,
  outlet_id TEXT DEFAULT 'MAIN', sensor_id TEXT,
  flow_rate_m3h REAL, direction TEXT, total_forward_m3 REAL, total_reverse_m3 REAL,
  quality TEXT DEFAULT 'good', pipe_full INTEGER,
  UNIQUE(reservoir_id, sensor_id, timestamp_utc) ON CONFLICT IGNORE
);
CREATE INDEX IF NOT EXISTS idx_flow_ts ON flow_readings(reservoir_id, timestamp_utc);
CREATE TABLE IF NOT EXISTS device_telemetry(
  timestamp_utc TEXT NOT NULL, device_id TEXT NOT NULL,
  battery_percent REAL, battery_voltage REAL, solar_voltage REAL, charging INTEGER,
  rssi_dbm REAL, snr_db REAL, packet_success_percent REAL,
  modbus_error_count INTEGER DEFAULT 0, uptime_seconds INTEGER, firmware_version TEXT,
  UNIQUE(device_id, timestamp_utc) ON CONFLICT IGNORE
);
CREATE INDEX IF NOT EXISTS idx_tel_ts ON device_telemetry(device_id, timestamp_utc);
CREATE TABLE IF NOT EXISTS devices(
  device_id TEXT PRIMARY KEY, name TEXT, loc TEXT, kind TEXT,
  reservoir_id TEXT, mains INTEGER DEFAULT 0, enabled INTEGER DEFAULT 1
);
CREATE TABLE IF NOT EXISTS alerts(
  id INTEGER PRIMARY KEY AUTOINCREMENT, type TEXT, severity TEXT,
  reservoir_id TEXT, device_id TEXT,
  started_at TEXT, last_seen_at TEXT, acknowledged_at TEXT, acknowledged_by TEXT,
  resolved_at TEXT, message_zh TEXT, message_en TEXT,
  value REAL, threshold REAL, operator_note TEXT
);
CREATE TABLE IF NOT EXISTS users(
  id INTEGER PRIMARY KEY AUTOINCREMENT, email TEXT UNIQUE, name TEXT,
  role TEXT DEFAULT 'viewer', pw_hash TEXT, salt TEXT, created_at TEXT
);
CREATE TABLE IF NOT EXISTS audit_log(
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, user_email TEXT,
  action TEXT, detail TEXT
);
CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS mesh_gateways(
  gateway_id TEXT PRIMARY KEY, reported_at TEXT NOT NULL,
  received_at TEXT NOT NULL, status_json TEXT NOT NULL
);
"""

def hash_pw(password: str, salt: str) -> str:
    return hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), 120000).hex()

def ensure_user(c, email, password, name="Administrator", role="admin"):
    row = c.execute("SELECT id FROM users WHERE email=?", (email,)).fetchone()
    if row:
        return
    salt = secrets.token_hex(16)
    c.execute("INSERT INTO users(email,name,role,pw_hash,salt,created_at) VALUES(?,?,?,?,?,?)",
              (email, name, role, hash_pw(password, salt), salt,
               datetime.now(timezone.utc).isoformat()))

def init_db(admin_email=None, admin_password=None):
    c = conn()
    c.executescript(SCHEMA)
    # Additive migration: preserve all existing readings and installation settings.
    columns = {row[1] for row in c.execute("PRAGMA table_info(flow_readings)")}
    for column in ("meter_id", "counter_epoch"):
        if column not in columns:
            c.execute(f"ALTER TABLE flow_readings ADD COLUMN {column} TEXT NOT NULL DEFAULT 'legacy'")
    if admin_email and admin_password:
        ensure_user(c, admin_email, admin_password)
    c.commit()
    if not c.execute("SELECT 1 FROM reservoirs LIMIT 1").fetchone():
        seed_demo(c)
    c.close()

# ── 示範數據（Demo Data）────────────────────────────────
RES_CFG = [
    # id, zh, en, min_mm, max_mm, base_pct, drift, day_amp, flow_base, flow_amp
    ("R3", "水塘3號", "Reservoir 3", 400, 2400, 74.0, 3.0, 1.6, 3.4, 2.4),
    ("R6", "水塘6號", "Reservoir 6", 350, 2250, 63.0, 2.4, 1.3, 1.9, 1.5),
]
DEVICES = [
    ("KFBG-R3-NODE01", "Field Node 3", "水塘3號（RS485：水位＋流量＋太陽能控制器）", "node", "R3", 0),
    ("KFBG-R6-NODE01", "Field Node 6", "水塘6號（RS485：水位＋流量＋太陽能控制器）", "node", "R6", 0),
    ("KFBG-WIFI-AP",   "現場 WiFi 網絡", "Upper Canteen AP", "network", None, 1),
    ("KFBG-SERVER",    "雲端伺服器", "Dashboard 平台", "server", None, 1),
]

def seed_demo(c, days=30, step_min=5):
    now = datetime.now(timezone.utc).replace(second=0, microsecond=0)
    now -= timedelta(minutes=now.minute % step_min)
    steps = days * 24 * 60 // step_min

    for (rid, zh, en, mn, mx, base, drift, amp, fb, fa) in RES_CFG:
        c.execute("INSERT INTO reservoirs(id,name_zh,name_en,min_level_mm,max_level_mm) "
                  "VALUES(?,?,?,?,?)", (rid, zh, en, mn, mx))
        lvl_rows, flow_rows, tel_rows = [], [], []
        total = 12000.0 if rid == "R3" else 8500.0
        node = f"KFBG-{rid}-NODE01"
        for i in range(steps + 1):
            ts = now - timedelta(minutes=(steps - i) * step_min)
            t = i / steps
            daily = math.sin((t * days) * math.pi * 2 - 1.2)
            pct = base - t * drift + daily * amp + math.sin(i * 0.35) * 0.35
            pct = max(5, min(98, pct))
            wl = mn + pct / 100.0 * (mx - mn)
            lvl_rows.append((ts.isoformat(), rid, f"{rid}-LV01",
                             None, round(wl, 1), round(pct, 1)))
            flow = max(0.0, fb + daily * fa + math.sin(i * 0.42) * 0.3)
            total += flow * step_min / 60.0
            flow_rows.append((ts.isoformat(), rid, f"{rid}-FM01",
                              round(flow, 2), "outflow" if flow > 0.05 else "stopped",
                              round(total, 2)))
            if i % (60 // step_min) == 0:  # 每小時遙測
                if rid == "R3":
                    batt = 80 + 8 * math.sin(t * days * math.pi * 2)
                    rssi, charging = -58 + math.sin(i * 0.2) * 4, daily > -0.2
                else:
                    batt = max(15, 40 - t * 24 + 4 * math.sin(t * days * math.pi * 2))
                    rssi, charging = -71 + math.sin(i * 0.25) * 4, False if t > 0.7 else daily > 0
                tel_rows.append((ts.isoformat(), node, round(batt, 1),
                                 round(11.8 + batt / 50, 2),
                                 round(18.4 if charging else 0.3, 1), int(charging),
                                 round(rssi, 1), 96.5))
        c.executemany("INSERT INTO level_readings(timestamp_utc,reservoir_id,sensor_id,"
                      "distance_mm,water_level_mm,level_percent) VALUES(?,?,?,?,?,?)", lvl_rows)
        c.executemany("INSERT INTO flow_readings(timestamp_utc,reservoir_id,sensor_id,"
                      "flow_rate_m3h,direction,total_forward_m3) VALUES(?,?,?,?,?,?)", flow_rows)
        c.executemany("INSERT INTO device_telemetry(timestamp_utc,device_id,battery_percent,"
                      "battery_voltage,solar_voltage,charging,rssi_dbm,packet_success_percent) "
                      "VALUES(?,?,?,?,?,?,?,?)", tel_rows)

    c.executemany("INSERT INTO devices(device_id,name,loc,kind,reservoir_id,mains) "
                  "VALUES(?,?,?,?,?,?)", DEVICES)

    def hk(dt): return dt.isoformat()
    a = [
        ("low_battery", "warning", "R6", "KFBG-R6-NODE01", hk(now - timedelta(hours=3)),
         None, None, "低電量警告", "Field Node 6 電池 18%，太陽能未有充電"),
        ("weak_signal", "warning", "R6", "KFBG-R6-NODE01", hk(now - timedelta(hours=5)),
         None, None, "WiFi 訊號過弱", "WiFi RSSI 持續低於 -70 dBm"),
        ("device_offline", "critical", "R3", "KFBG-R3-NODE01", hk(now - timedelta(hours=13)),
         "admin", hk(now - timedelta(hours=12, minutes=34)),
         "設備離線（已恢復）", "離線 26 分鐘，數據已補傳"),
        ("no_data", "warning", "R6", "KFBG-R6-NODE01", hk(now - timedelta(hours=21)),
         "admin", hk(now - timedelta(hours=20, minutes=42)),
         "感應器無數據（已恢復）", "流量計缺數 18 分鐘"),
        ("low_level", "warning", "R6", None, hk(now - timedelta(days=4)),
         "admin", hk(now - timedelta(days=4) + timedelta(hours=2)),
         "低水位警告（已恢復）", "水位 58% 持續 2 小時"),
    ]
    for (t, sev, rid, dev, started, ackby, resolved, mzh, detail) in a:
        c.execute("INSERT INTO alerts(type,severity,reservoir_id,device_id,started_at,"
                  "last_seen_at,acknowledged_at,acknowledged_by,resolved_at,message_zh,message_en)"
                  " VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                  (t, sev, rid, dev, started, started,
                   started if ackby else None, ackby, resolved, mzh, detail))
    c.execute("INSERT INTO meta(k,v) VALUES('demo_mode','1')")
    c.execute("INSERT INTO meta(k,v) VALUES('seeded_at',?)",
              (datetime.now(timezone.utc).isoformat(),))
    c.commit()

if __name__ == "__main__":
    init_db()
    print("DB initialised:", DB_PATH)
