# -*- coding: utf-8 -*-
"""KFBG 水塘監測 Dashboard — FastAPI 主程式
部署：kfbg.bluing.tech（nginx 反代 → 127.0.0.1:8095）
數據：示範模式由 DB 播種；Field Node/Gateway 日後以 POST /api/v1/telemetry 上報即轉真數據
"""
import os, hmac, base64, hashlib, time, json
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import yaml
from fastapi import FastAPI, Request, Response, HTTPException, Depends
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, StreamingResponse, Response
from fastapi.staticfiles import StaticFiles

import db
import mesh_support as mesh
import lora_status
import availability

BASE = os.path.dirname(os.path.abspath(__file__))
LORA_STATUS_PATH = os.environ.get("KFBG_LORA_STATUS_FILE", "/var/lib/kfbg-lora-monitor/status.json")
HK = ZoneInfo("Asia/Hong_Kong")

# ── 配置 ─────────────────────────────────────────────
CFG_PATH = os.path.join(BASE, "config.yaml")
if not os.path.exists(CFG_PATH):
    raise SystemExit("缺少 config.yaml：請由 config.yaml.example 複製並修改後再啟動")
with open(CFG_PATH, "r", encoding="utf-8") as f:
    CFG = yaml.safe_load(f)

SECRET = CFG["secret_key"].encode()
GW_TOKEN = CFG.get("gateway_token", "")
SESSION_MIN = int(CFG.get("session_idle_minutes", 30))
PORT = int(CFG.get("port", 8095))

db.init_db(CFG.get("admin_email"), CFG.get("admin_password"))

app = FastAPI(title="KFBG Water Monitoring", docs_url=None, redoc_url=None)

# ── Session（HMAC 簽名 cookie，閒置逾時自動失效）──────
def make_token(email: str) -> str:
    exp = int(time.time()) + SESSION_MIN * 60
    payload = f"{email}|{exp}"
    sig = hmac.new(SECRET, payload.encode(), hashlib.sha256).hexdigest()
    return base64.urlsafe_b64encode(f"{payload}|{sig}".encode()).decode()

def parse_token(token: str):
    try:
        payload = base64.urlsafe_b64decode(token.encode()).decode()
        email, exp, sig = payload.rsplit("|", 2)
        good = hmac.new(SECRET, f"{email}|{exp}".encode(), hashlib.sha256).hexdigest()
        if hmac.compare_digest(sig, good) and int(exp) > time.time():
            return email
    except Exception:
        pass
    return None

def set_session(resp: Response, email: str):
    resp.set_cookie("kfbg_session", make_token(email), httponly=True,
                    samesite="lax", max_age=SESSION_MIN * 60, path="/")

def current_user(request: Request, response: Response):
    email = parse_token(request.cookies.get("kfbg_session", ""))
    if not email:
        raise HTTPException(status_code=401, detail="unauthorized")
    set_session(response, email)          # 每次操作滑動延長
    return email

# ── 頁面 ─────────────────────────────────────────────
@app.get("/")
def index(request: Request):
    if parse_token(request.cookies.get("kfbg_session", "")):
        return FileResponse(os.path.join(BASE, "static", "app.html"))
    return RedirectResponse("/login")

@app.get("/login")
def login_page():
    return FileResponse(os.path.join(BASE, "static", "login.html"))

@app.get("/display/{rid}")
def display_page(rid: str):
    if rid not in ("R3", "R6"):
        raise HTTPException(404)
    return FileResponse(os.path.join(BASE, "static", "display.html"))

# ── 認證 API ─────────────────────────────────────────
@app.post("/api/v1/login")
async def api_login(request: Request):
    body = await request.json()
    email = (body.get("email") or "").strip().lower()
    password = body.get("password") or ""
    c = db.conn()
    row = c.execute("SELECT * FROM users WHERE email=?", (email,)).fetchone()
    ok = bool(row) and hmac.compare_digest(db.hash_pw(password, row["salt"]), row["pw_hash"])
    if ok:
        c.execute("INSERT INTO audit_log(ts,user_email,action,detail) VALUES(?,?,?,?)",
                  (datetime.now(timezone.utc).isoformat(), email, "login", ""))
        c.commit()
    c.close()
    if not ok:  # 不透露帳戶是否存在
        return JSONResponse({"ok": False, "msg": "電郵或密碼不正確"}, status_code=401)
    resp = JSONResponse({"ok": True})
    set_session(resp, email)
    return resp

@app.post("/api/v1/logout")
def api_logout():
    resp = JSONResponse({"ok": True})
    resp.delete_cookie("kfbg_session", path="/")
    return resp

# ── 共用查詢 ─────────────────────────────────────────
def utcnow():
    return datetime.now(timezone.utc)

def is_demo(c):
    r = c.execute("SELECT v FROM meta WHERE k='demo_mode'").fetchone()
    return bool(r and r["v"] == "1")

def latest_level(c, rid):
    return c.execute("SELECT * FROM level_readings WHERE reservoir_id=? "
                     "ORDER BY timestamp_utc DESC LIMIT 1", (rid,)).fetchone()

def latest_flow(c, rid):
    return c.execute("SELECT * FROM flow_readings WHERE reservoir_id=? "
                     "ORDER BY timestamp_utc DESC LIMIT 1", (rid,)).fetchone()

def hk_midnight_utc():
    now_hk = datetime.now(HK)
    mid = now_hk.replace(hour=0, minute=0, second=0, microsecond=0)
    return mid.astimezone(timezone.utc)

def today_out_m3(c, rid, latest):
    if not latest or latest["total_forward_m3"] is None:
        return None
    return period_out(c, rid, hk_midnight_utc().isoformat(), utcnow().isoformat())

def change_24h_mm(c, rid, latest):
    if not latest:
        return None
    ago = (utcnow() - timedelta(hours=24)).isoformat()
    old = c.execute("SELECT water_level_mm FROM level_readings WHERE reservoir_id=? "
                    "AND timestamp_utc<=? ORDER BY timestamp_utc DESC LIMIT 1",
                    (rid, ago)).fetchone()
    if not old or old["water_level_mm"] is None or latest["water_level_mm"] is None:
        return None
    return round(latest["water_level_mm"] - old["water_level_mm"])

def min_ago(ts_iso):
    if not ts_iso:
        return None
    ts = datetime.fromisoformat(ts_iso)
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)
    return max(0, int((utcnow() - ts).total_seconds() // 60))

def reservoir_payload(c, row):
    rid = row["id"]
    lv, fl = latest_level(c, rid), latest_flow(c, rid)
    readings = {"level": mesh.reading_status(lv, "water_level_mm"),
                "flow": mesh.reading_status(fl, "flow_rate_m3h")}
    last_data = max((value["last_read_at"] for value in readings.values() if value["last_read_at"]), default=None)
    stale_min = 15
    upd = min_ago(lv["timestamp_utc"]) if lv else None
    online = upd is not None and upd <= stale_min
    mesh_health = mesh.device_health(mesh.mesh_status(c), f"KFBG-{rid}-LV01")
    if mesh_health:
        online = mesh_health["online"]
    open_alert = c.execute("SELECT message_zh FROM alerts WHERE reservoir_id=? AND "
                           "resolved_at IS NULL ORDER BY started_at DESC LIMIT 1",
                           (rid,)).fetchone()
    return {
        "id": rid, "name_zh": row["name_zh"], "name_en": row["name_en"],
        "online": online,
        "readings": readings,
        "data_status": mesh.reading_summary(readings),
        "data_updated_min_ago": min_ago(last_data),
        "level_percent": lv["level_percent"] if lv else None,
        "water_level_mm": lv["water_level_mm"] if lv else None,
        "min_level_mm": row["min_level_mm"], "max_level_mm": row["max_level_mm"],
        "volume_m3": None, "volume_reason": "容量曲線尚未校準",
        "flow_rate_m3h": fl["flow_rate_m3h"] if fl else None,
        "direction": (fl["direction"] if fl else None) or "unknown",
        "today_out_m3": today_out_m3(c, rid, fl),
        "change_24h_mm": change_24h_mm(c, rid, lv),
        "last_alert": open_alert["message_zh"].split("，")[0] if open_alert else "暫無告警",
        "updated_min_ago": upd,
        "transport": "lora_mesh" if mesh_health else "legacy",
    }

def hk_label(ts_utc: datetime, fmt: str):
    return ts_utc.astimezone(HK).strftime(fmt)

TREND_CFG = {
    "24h": {"span_h": 24, "bucket_s": 900,   "fmt": "%H:%M", "every": 16},
    "7d":  {"span_h": 168, "bucket_s": 7200,  "fmt": "%-m/%-d", "every": 12},
    "30d": {"span_h": 720, "bucket_s": 43200, "fmt": "%-m/%-d", "every": 10},
}

def trend_data(c, rng):
    cfg = TREND_CFG.get(rng, TREND_CFG["24h"])
    since = (utcnow() - timedelta(hours=cfg["span_h"])).isoformat()
    b = cfg["bucket_s"]
    out = {"labels": [], "level": {}, "water_level_m": {}, "flow": {}}
    buckets_all, levels, flows = set(), {}, {}
    for rid in ("R3", "R6"):
        q = f"""SELECT (CAST(strftime('%s',timestamp_utc) AS INTEGER)/{b})*{b} AS bk,
                ROUND(AVG(level_percent),1) AS v, ROUND(AVG(water_level_mm)/1000.0,3) AS metres FROM level_readings
                WHERE reservoir_id=? AND timestamp_utc>=? GROUP BY bk ORDER BY bk"""
        lv = {r["bk"]: r for r in c.execute(q, (rid, since)).fetchall()}
        qf = f"""SELECT (CAST(strftime('%s',timestamp_utc) AS INTEGER)/{b})*{b} AS bk,
                ROUND(AVG(flow_rate_m3h),2) AS v FROM flow_readings
                WHERE reservoir_id=? AND timestamp_utc>=? GROUP BY bk ORDER BY bk"""
        fl = {r["bk"]: r["v"] for r in c.execute(qf, (rid, since)).fetchall()}
        levels[rid], flows[rid] = lv, fl
        buckets_all.update(lv)
        buckets_all.update(fl)
    buckets_all = sorted(buckets_all)
    for rid in ("R3", "R6"):
        out["level"][rid] = [levels[rid][bk]["v"] if bk in levels[rid] else None for bk in buckets_all]
        out["water_level_m"][rid] = [levels[rid][bk]["metres"] if bk in levels[rid] else None for bk in buckets_all]
        out["flow"][rid] = [flows[rid].get(bk) for bk in buckets_all]
    labels = []
    for i, bk in enumerate(buckets_all or []):
        if i % cfg["every"] == 0:
            labels.append(hk_label(datetime.fromtimestamp(bk, tz=timezone.utc), cfg["fmt"]))
        else:
            labels.append("")
    out["labels"] = labels
    return out

# ── 受保護 API（Dashboard 用）─────────────────────────
@app.get("/api/v1/overview")
def api_overview(user=Depends(current_user)):
    c = db.conn()
    mesh_state = mesh.mesh_status(c)
    reservoirs = [reservoir_payload(c, r) for r in
                  c.execute("SELECT * FROM reservoirs ORDER BY id").fetchall()]
    devices = []
    for d in c.execute("SELECT * FROM devices ORDER BY rowid").fetchall():
        tel = c.execute("SELECT * FROM device_telemetry WHERE device_id=? "
                        "ORDER BY timestamp_utc DESC LIMIT 1",
                        (d["device_id"],)).fetchone()
        upd = min_ago(tel["timestamp_utc"]) if tel else None
        mesh_health = mesh.device_health(mesh_state, d["device_id"])
        devices.append({
            "name": d["name"], "loc": d["loc"],
            "status": ("online" if mesh_health["online"] else "offline") if mesh_health else
                      ("online" if d["mains"] or (upd is not None and upd <= 75) else "offline"),
            "batt": tel["battery_percent"] if tel and not mesh_health else None,
            "charging": bool(tel["charging"]) if tel and not mesh_health and tel["charging"] is not None else None,
            "rssi": tel["rssi_dbm"] if tel and not mesh_health else None,
            "mains": bool(d["mains"]),
        })
    alerts = []
    for a in c.execute("SELECT * FROM alerts ORDER BY started_at DESC LIMIT 5").fetchall():
        st = datetime.fromisoformat(a["started_at"]).astimezone(HK)
        alerts.append({
            "id": a["id"],
            "sev": "crit" if a["severity"] == "critical" else "warn",
            "title": a["message_zh"], "where": a["device_id"] or a["reservoir_id"] or "系統",
            "time": st.strftime("%-m月%-d日 %H:%M"),
            "ack": a["acknowledged_at"] is not None, "msg": a["message_en"] or "",
        })
    open_alerts = c.execute("SELECT COUNT(*) n FROM alerts WHERE resolved_at IS NULL "
                            "AND acknowledged_at IS NULL").fetchone()["n"]
    lv_any = c.execute("SELECT MAX(timestamp_utc) t FROM (SELECT timestamp_utc FROM level_readings "
                       "UNION ALL SELECT timestamp_utc FROM flow_readings)").fetchone()["t"]
    payload = {
        "demo": is_demo(c),
        "server_time": datetime.now(HK).strftime("%Y-%m-%d %H:%M"),
        "summary": {
            "reservoir_ok": sum(1 for r in reservoirs if r["online"]),
            "reservoir_total": len(reservoirs),
            "open_alerts": open_alerts,
            "gateway_online": mesh_state["gateway_online"] if mesh_state["enabled"] else (
                min_ago(lv_any) is not None and min_ago(lv_any) <= 30),
            "last_data_min_ago": min_ago(lv_any),
            "availability_percent": None,
        },
        "reservoirs": reservoirs, "devices": devices, "alerts": alerts, "mesh": mesh_state,
    }
    c.close()
    return payload

@app.get("/api/v1/reservoirs/{rid}")
def api_reservoir(rid: str, user=Depends(current_user)):
    c = db.conn()
    row = c.execute("SELECT * FROM reservoirs WHERE id=?", (rid,)).fetchone()
    if not row:
        c.close()
        raise HTTPException(404)
    p = reservoir_payload(c, row)
    state = mesh.mesh_status(c)
    p["mesh"] = mesh.device_health(state, f"KFBG-{rid}-LV01") or mesh.device_health(state, f"KFBG-{rid}-NODE01")
    tel = c.execute("SELECT * FROM device_telemetry WHERE device_id=? "
                    "ORDER BY timestamp_utc DESC LIMIT 1",
                    (f"KFBG-{rid}-NODE01",)).fetchone()
    p["diag"] = {
        "battery_percent": tel["battery_percent"] if tel else None,
        "solar_voltage": tel["solar_voltage"] if tel else None,
        "charging": bool(tel["charging"]) if tel and tel["charging"] is not None else None,
        "rssi_dbm": tel["rssi_dbm"] if tel else None,
        "modbus_errors_24h": 0,
        "heartbeat_min_ago": min_ago(tel["timestamp_utc"]) if tel else None,
        "capacity_ah": _meta_get(c, "bat_capacity_ah", "100"),
    }
    if p["mesh"]:
        for key in ("battery_percent", "solar_voltage", "charging", "rssi_dbm", "modbus_errors_24h"):
            p["diag"][key] = None
        age = p["mesh"]["heartbeat_age_seconds"]
        p["diag"]["heartbeat_min_ago"] = None if age is None else int(age // 60)
    fl = latest_flow(c, rid)
    if fl:
        y_mid = hk_midnight_utc()
        y0 = (y_mid - timedelta(days=1)).isoformat()
        p["yesterday_out_m3"] = period_out(c, rid, y0, y_mid.isoformat())
        m0 = y_mid.astimezone(HK).replace(day=1).astimezone(timezone.utc).isoformat()
        p["month_out_m3"] = period_out(c, rid, m0, utcnow().isoformat())
    c.close()
    return p

@app.get("/api/v1/trend")
def api_trend(range: str = "24h", user=Depends(current_user)):
    c = db.conn()
    out = trend_data(c, range)
    c.close()
    return out

ALERT_STATUS = ("active", "acknowledged", "resolved")

@app.get("/api/v1/alerts")
def api_alerts(user=Depends(current_user)):
    c = db.conn()
    out, counts = [], {"active": 0, "acknowledged": 0, "resolved": 0}
    for a in c.execute("SELECT * FROM alerts ORDER BY started_at DESC LIMIT 300").fetchall():
        if a["resolved_at"]:
            st = "resolved"
        elif a["acknowledged_at"]:
            st = "acknowledged"
        else:
            st = "active"
        counts[st] += 1
        def hkt(x):
            return (datetime.fromisoformat(x).astimezone(HK).strftime("%Y-%m-%d %H:%M")
                    if x else None)
        out.append({
            "id": a["id"], "type": a["type"], "severity": a["severity"],
            "reservoir_id": a["reservoir_id"], "device_id": a["device_id"],
            "status": st,
            "started": hkt(a["started_at"]), "resolved": hkt(a["resolved_at"]),
            "ack_at": hkt(a["acknowledged_at"]), "ack_by": a["acknowledged_by"],
            "note": a["operator_note"] or "",
            "message_zh": a["message_zh"], "message_en": a["message_en"] or "",
        })
    c.close()
    return {"counts": counts, "alerts": out}

@app.post("/api/v1/alerts/{aid}/acknowledge")
async def api_ack(aid: int, request: Request, user=Depends(current_user)):
    body = await request.json() if int(request.headers.get("content-length") or 0) else {}
    c = db.conn()
    c.execute("UPDATE alerts SET acknowledged_at=?, acknowledged_by=?, operator_note=? "
              "WHERE id=? AND acknowledged_at IS NULL",
              (utcnow().isoformat(), user, body.get("note", ""), aid))
    c.execute("INSERT INTO audit_log(ts,user_email,action,detail) VALUES(?,?,?,?)",
              (utcnow().isoformat(), user, "ack_alert", str(aid)))
    c.commit(); c.close()
    return {"ok": True}

# ── 公開 API（訪客展示屏，只讀有限數據）───────────────
@app.get("/api/v1/public/reservoirs/{rid}")
def api_public_reservoir(rid: str):
    c = db.conn()
    row = c.execute("SELECT * FROM reservoirs WHERE id=?", (rid,)).fetchone()
    if not row:
        c.close()
        raise HTTPException(404)
    p = reservoir_payload(c, row)
    since = (utcnow() - timedelta(hours=24)).isoformat()
    spark = [r["v"] for r in c.execute(
        "SELECT (CAST(strftime('%s',timestamp_utc) AS INTEGER)/900)*900 bk,"
        "ROUND(AVG(level_percent),1) v FROM level_readings WHERE reservoir_id=? "
        "AND timestamp_utc>=? GROUP BY bk ORDER BY bk", (rid, since)).fetchall()]
    out = {k: p[k] for k in ("id", "name_zh", "name_en", "level_percent", "water_level_mm",
                             "flow_rate_m3h", "direction", "today_out_m3",
                             "change_24h_mm", "updated_min_ago")}
    out["spark"] = spark
    out["demo"] = is_demo(c)
    out["server_time"] = datetime.now(HK).strftime("%H:%M")
    c.close()
    return out

# ── Gateway / Field Node 上報（規格 §8.3，切換真數據入口）──
@app.post("/api/v1/telemetry")
async def api_telemetry(request: Request):
    if not GW_TOKEN or not hmac.compare_digest(request.headers.get("X-Gateway-Token", ""), GW_TOKEN):
        raise HTTPException(401, "bad gateway token")
    try:
        body = await request.json()
        records = body.get("records", [])
        if not isinstance(records, list) or len(records) > 1000:
            raise ValueError("records must be an array of at most 1000 records")
        checked = []
        for rec in records:
            if not isinstance(rec, dict) or not isinstance(rec.get("reservoir_id"), str):
                raise ValueError("reservoir_id required")
            rec = dict(rec)
            rec["recorded_at"] = mesh.normalize_timestamp(rec["recorded_at"])
            if datetime.fromisoformat(rec["recorded_at"]) > utcnow() + timedelta(seconds=120):
                raise ValueError("sample timestamp is in the future")
            if not isinstance(rec.get("device_id", ""), str) or len(rec.get("device_id", "")) > 100:
                raise ValueError("invalid device_id")
            has_data = False
            for group, names in (("level", ("water_level_mm", "distance_mm")),
                                 ("flow", ("flow_rate_m3h", "total_forward_m3", "total_reverse_m3")),
                                 ("telemetry", ("battery_percent", "battery_voltage", "solar_voltage", "rssi_dbm", "snr_db"))):
                value = rec.get(group) or {}
                if not isinstance(value, dict):
                    raise ValueError("invalid " + group)
                for key in names:
                    mesh.finite(value.get(key))
                if "quality" in value and (not isinstance(value["quality"], str) or len(value["quality"]) > 32):
                    raise ValueError("invalid quality")
                if group == "telemetry" and value.get("charging") is not None and not isinstance(value["charging"], bool):
                    raise ValueError("charging must be boolean")
                if any(value.get(key) is not None for key in names):
                    has_data = True
                elif group in rec:
                    rec.pop(group)
            fl = rec.get("flow") or {}
            for key in ("meter_id", "counter_epoch"):
                if key in fl and (not isinstance(fl[key], str) or not 1 <= len(fl[key]) <= 100):
                    raise ValueError("invalid meter identity")
            if has_data:
                checked.append(rec)
    except (ValueError, TypeError, KeyError, AttributeError) as error:
        raise HTTPException(422, str(error))
    c = db.conn()
    known = {r["id"] for r in c.execute("SELECT id FROM reservoirs")}
    if any(r["reservoir_id"] not in known for r in checked):
        c.close()
        raise HTTPException(422, "unknown reservoir_id")
    n = 0
    for rec in checked:
        rid = rec.get("reservoir_id")
        ts = rec.get("recorded_at")
        dev = rec.get("device_id", "")
        if not rid or not ts:
            continue
        if dev:   # 裝置自動註冊：新 device_id 首次上報即出現喺設備狀態頁
            c.execute("INSERT OR IGNORE INTO devices(device_id,name,loc,kind,reservoir_id,mains)"
                      " VALUES(?,?,?,?,?,0)",
                      (dev, dev, f"{rid} 現場設備（自動註冊）", "node", rid))
        lv = rec.get("level") or {}
        if lv:
            c.execute("INSERT OR IGNORE INTO devices(device_id,name,loc,kind,reservoir_id,"
                      "mains) VALUES(?,?,?,?,?,0)",
                      (f"KFBG-{rid}-LV01", "水位感應器", f"{rid} 超聲波水位", "sensor", rid))
            res = c.execute("SELECT * FROM reservoirs WHERE id=?", (rid,)).fetchone()
            wl = lv.get("water_level_mm")
            if wl is None and lv.get("distance_mm") is not None and res \
                    and res["sensor_reference_mm"] is not None:
                wl = res["sensor_reference_mm"] - lv["distance_mm"]
            pct = None
            if wl is not None and res and res["min_level_mm"] is not None \
                    and res["max_level_mm"] not in (None, res["min_level_mm"]):
                pct = round(max(0, min(100, (wl - res["min_level_mm"]) /
                            (res["max_level_mm"] - res["min_level_mm"]) * 100)), 1)
            c.execute("INSERT INTO level_readings(timestamp_utc,reservoir_id,sensor_id,"
                      "distance_mm,water_level_mm,level_percent,quality) VALUES(?,?,?,?,?,?,?)",
                      (ts, rid, f"{rid}-LV01", lv.get("distance_mm"), wl, pct,
                       lv.get("quality", "good")))
        fl = rec.get("flow") or {}
        if fl:
            c.execute("INSERT OR IGNORE INTO devices(device_id,name,loc,kind,reservoir_id,"
                      "mains) VALUES(?,?,?,?,?,0)",
                      (f"KFBG-{rid}-FM01", "流量計", f"{rid} 超聲波流量", "sensor", rid))
            rate = fl.get("flow_rate_m3h")
            deadband = 0.05
            if rate is None:
                direction = "unknown"
            elif rate > deadband:
                direction = "outflow"
            elif rate < -deadband:
                direction = "inflow"
            else:
                direction = "stopped"
            c.execute("INSERT INTO flow_readings(timestamp_utc,reservoir_id,sensor_id,"
                      "flow_rate_m3h,direction,total_forward_m3,total_reverse_m3,quality,meter_id,counter_epoch) "
                      "VALUES(?,?,?,?,?,?,?,?,?,?)",
                      (ts, rid, f"{rid}-FM01", rate, direction,
                       fl.get("total_forward_m3"), fl.get("total_reverse_m3"),
                       fl.get("quality", "good"), fl.get("meter_id", "legacy"), fl.get("counter_epoch", "legacy")))
        tel = rec.get("telemetry") or {}
        if tel and dev:
            bp = tel.get("battery_percent")
            bv = tel.get("battery_voltage")
            calc = battery_pct_from_v(c, bv)
            if calc is not None:
                bp = calc
            c.execute("INSERT INTO device_telemetry(timestamp_utc,device_id,battery_percent,"
                      "battery_voltage,solar_voltage,charging,rssi_dbm,snr_db) "
                      "VALUES(?,?,?,?,?,?,?,?)",
                      (ts, dev, bp, bv,
                       tel.get("solar_voltage"),
                       int(tel["charging"]) if tel.get("charging") is not None else None,
                       tel.get("rssi_dbm"), tel.get("snr_db")))
        n += 1
    # 首次收到真實數據即離開示範模式
    if n and is_demo(c):
        c.execute("UPDATE meta SET v='0' WHERE k='demo_mode'")
    c.commit(); c.close()
    return {"ok": True, "accepted": n}


@app.post("/api/v1/mesh/heartbeat")
async def api_mesh_heartbeat(request: Request):
    if not GW_TOKEN or not hmac.compare_digest(request.headers.get("X-Gateway-Token", ""), GW_TOKEN):
        raise HTTPException(401, "bad gateway token")
    try:
        heartbeat = mesh.validate_heartbeat(await request.json())
    except (ValueError, TypeError, KeyError, AttributeError) as error:
        raise HTTPException(422, str(error))
    c = db.conn()
    try:
        c.execute("INSERT INTO mesh_gateways(gateway_id,reported_at,received_at,status_json) VALUES(?,?,?,?) "
                  "ON CONFLICT(gateway_id) DO UPDATE SET reported_at=excluded.reported_at,received_at=excluded.received_at,"
                  "status_json=excluded.status_json WHERE excluded.reported_at>=mesh_gateways.reported_at",
                  (heartbeat["gateway_id"], heartbeat["reported_at"], mesh.normalize_timestamp(utcnow().isoformat()), json.dumps(heartbeat)))
        c.commit()
    finally:
        c.close()
    return {"ok": True}


@app.get("/api/v1/mesh/status")
def api_mesh_status(user=Depends(current_user)):
    c = db.conn()
    try:
        return mesh.mesh_status(c)
    finally:
        c.close()


@app.get("/api/v1/lora/status")
def api_lora_status(response: Response, user=Depends(current_user)):
    response.headers["Cache-Control"] = "no-store"
    return lora_view()


def sos_button_ids():
    c = db.conn()
    try:
        row = c.execute("SELECT v FROM meta WHERE k='sos_button_ids'").fetchone()
        value = json.loads(row['v']) if row else []
        return [v for v in value if isinstance(v, str)] if isinstance(value, list) else []
    except (ValueError, TypeError):
        return []
    finally:
        c.close()


def lora_view():
    result = lora_status.load_status(LORA_STATUS_PATH)
    selected = set(sos_button_ids())
    for button in result['buttons']:
        button['sos_enabled'] = button['button_id'] in selected
    return result


@app.get('/api/v1/sos/settings')
def api_sos_settings(response: Response, user=Depends(current_user)):
    response.headers['Cache-Control'] = 'no-store'
    return {'button_ids': sos_button_ids(), 'role': get_role(user)}


@app.put('/api/v1/sos/settings')
async def api_sos_settings_save(request: Request, user=Depends(current_user)):
    require_admin(user)
    body = await request.json()
    ids = body.get('button_ids') if isinstance(body, dict) else None
    if (not isinstance(ids, list) or len(ids) > 200 or
            any(not isinstance(v, str) or not 1 <= len(v) <= 120 for v in ids) or len(set(ids)) != len(ids)):
        raise HTTPException(400, 'button_ids must be a unique list of button IDs')
    known = {b['button_id'] for b in lora_status.load_status(LORA_STATUS_PATH)['buttons']} | set(sos_button_ids())
    if set(ids) - known:
        raise HTTPException(400, 'unknown button ID')
    c = db.conn()
    try:
        c.execute("INSERT OR REPLACE INTO meta(k,v) VALUES('sos_button_ids',?)", (json.dumps(sorted(ids)),))
        audit(c, user, 'sos_display_selection', json.dumps(sorted(ids)))
        c.commit()
    finally:
        c.close()
    return {'ok': True, 'button_ids': sorted(ids)}


@app.get("/api/v1/lora/events")
async def api_lora_events(request: Request, user=Depends(current_user)):
    import asyncio
    cookie = request.cookies.get("kfbg_session", "")

    async def stream():
        revision, sent = object(), 0
        while parse_token(cookie) and not await request.is_disconnected():
            try:
                st = os.stat(LORA_STATUS_PATH)
                current = (st.st_mtime_ns, st.st_size)
            except OSError:
                current = None
            now = time.monotonic()
            # A periodic snapshot also expires stale health if the monitor stops.
            if current != revision or now - sent >= 5:
                data = lora_view()
                yield "event: lora.status\ndata: " + json.dumps(data, ensure_ascii=False, allow_nan=False) + "\n\n"
                revision, sent = current, now
            await asyncio.sleep(.25)

    return StreamingResponse(stream(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})

# ── 歷史數據（查詢＋匯出）─────────────────────────────
@app.get('/api/v1/availability/status')
def api_availability_status(response: Response, user=Depends(current_user)):
    response.headers['Cache-Control'] = 'no-store'
    try:
        result = availability.status(path=availability.DB_PATH)
    except (OSError, availability.sqlite3.Error):
        raise HTTPException(503, 'connectivity monitoring is not ready')
    result['role'] = get_role(user)
    nodes = {"node:" + str(n['node_num']): n for n in lora_status.load_status(LORA_STATUS_PATH)['nodes']}
    for row in result['devices']:
        if row['key'] in nodes:
            row['battery'] = nodes[row['key']]
    return result


def availability_query(request, export=False):
    q = request.query_params
    now = time.time()
    start = availability.ts(q.get('from')) if 'from' in q else now-7*86400
    end = availability.ts(q.get('to')) if 'to' in q else now
    try:
        result = availability.report(start,end,device=q.get('device',''),kind=q.get('kind',''),
                                     state=q.get('state',''),page=1 if export else int(q.get('page','1')),
                                     page_size=50000 if export else min(200,int(q.get('page_size','50'))),path=availability.DB_PATH)
        if export and result['total'] > 50000:
            raise HTTPException(422,'too many rows; select a shorter date range')
        return result
    except (ValueError,TypeError):
        raise HTTPException(422,'invalid report filters or date range (maximum 366 days)')
    except (OSError,availability.sqlite3.Error):
        raise HTTPException(503,'connectivity monitoring is not ready')


@app.get('/api/v1/availability/report')
def api_availability_report(request: Request,response: Response,user=Depends(current_user)):
    response.headers['Cache-Control']='no-store'
    return availability_query(request)


@app.get('/api/v1/availability/export')
def api_availability_export(request: Request,user=Depends(current_user)):
    fmt=request.query_params.get('format','csv')
    if fmt not in ('csv','xlsx'):
        raise HTTPException(422,'format must be csv or xlsx')
    data,mime=availability.export_file(availability_query(request,True),fmt)
    return Response(data,media_type=mime,headers={'Cache-Control':'no-store',
        'Content-Disposition':f'attachment; filename="kfbg-connectivity-{datetime.now(HK):%Y%m%d}.{fmt}"'})


@app.put('/api/v1/availability/devices/{key}/policy')
async def api_availability_policy(key: str,request: Request,user=Depends(current_user)):
    require_admin(user)
    try:
        body=await request.json()
        if not isinstance(body,dict) or set(body) != {'offline_after_seconds'}:
            raise ValueError('only offline_after_seconds is accepted')
        availability.set_policy(key,body['offline_after_seconds'],user,path=availability.DB_PATH)
    except (ValueError,TypeError) as e:
        raise HTTPException(422,str(e))
    except (OSError,availability.sqlite3.Error):
        raise HTTPException(503,'connectivity monitoring is not ready')
    return {'ok':True,'scope':'platform monitoring only'}


from fastapi import Query as FQuery
import io, csv

DIR_ZH = {"outflow": "流出", "inflow": "流入", "stopped": "停止", "unknown": "未知"}

def _hist_sql(dtype, gran, rid):
    """回傳 (sql, params_extra, headers, row_mapper)。時間條件由呼叫方補上。"""
    if gran == "hourly":
        b, off = 3600, 0
    elif gran == "daily":
        b, off = 86400, 28800          # 香港日界（UTC+8）
    else:
        b = None
    if dtype == "level":
        if b is None:
            sql = ("SELECT timestamp_utc ts, water_level_mm mm, level_percent pct, quality q "
                   "FROM level_readings WHERE reservoir_id=? AND timestamp_utc>=? "
                   "AND timestamp_utc<=?")
        else:
            sql = (f"SELECT ((CAST(strftime('%s',timestamp_utc) AS INTEGER)+{off})/{b})*{b}-{off} bk,"
                   "ROUND(AVG(water_level_mm),1) mm, ROUND(AVG(level_percent),1) pct, COUNT(*) q "
                   "FROM level_readings WHERE reservoir_id=? AND timestamp_utc>=? "
                   "AND timestamp_utc<=? GROUP BY bk")
        headers = ["時間 (HKT)", "水位 mm", "水位 %", "品質/樣本數"]
    elif dtype == "flow":
        if b is None:
            sql = ("SELECT timestamp_utc ts, flow_rate_m3h rate, direction dir, "
                   "total_forward_m3 total FROM flow_readings WHERE reservoir_id=? "
                   "AND timestamp_utc>=? AND timestamp_utc<=?")
            headers = ["時間 (HKT)", "流量 m³/h", "方向", "累積正向 m³"]
        else:
            sql = (f"SELECT ((CAST(strftime('%s',timestamp_utc) AS INTEGER)+{off})/{b})*{b}-{off} bk,"
                   "ROUND(AVG(flow_rate_m3h),2) rate, MAX(direction) dir, "
                   "ROUND(SUM(CASE WHEN previous_total IS NULL OR total_forward_m3<previous_total "
                   "THEN NULL ELSE total_forward_m3-previous_total END),1) total "
                   "FROM (SELECT f.*, (SELECT p.total_forward_m3 FROM flow_readings p "
                   "WHERE p.reservoir_id=f.reservoir_id AND p.meter_id=f.meter_id "
                   "AND p.counter_epoch=f.counter_epoch AND p.timestamp_utc<f.timestamp_utc "
                   "AND p.total_forward_m3 IS NOT NULL ORDER BY p.timestamp_utc DESC LIMIT 1) "
                   "previous_total FROM flow_readings f) WHERE reservoir_id=? AND timestamp_utc>=? "
                   "AND timestamp_utc<=? GROUP BY bk")
            headers = ["時間 (HKT)", "平均流量 m³/h", "方向", "時段出水量 m³"]
    else:  # telemetry
        node = f"KFBG-{rid}-NODE01"
        if b is None:
            sql = ("SELECT timestamp_utc ts, battery_percent batt, solar_voltage solar, "
                   "charging chg, rssi_dbm rssi FROM device_telemetry WHERE device_id=? "
                   "AND timestamp_utc>=? AND timestamp_utc<=?")
        else:
            sql = (f"SELECT ((CAST(strftime('%s',timestamp_utc) AS INTEGER)+{off})/{b})*{b}-{off} bk,"
                   "ROUND(AVG(battery_percent),1) batt, ROUND(AVG(solar_voltage),1) solar, "
                   "MAX(charging) chg, ROUND(AVG(rssi_dbm),1) rssi "
                   "FROM device_telemetry WHERE device_id=? AND timestamp_utc>=? "
                   "AND timestamp_utc<=? GROUP BY bk")
        headers = ["時間 (HKT)", "電池 %", "太陽能 V", "充電", "WiFi dBm"]
        return sql, node, headers
    return sql, rid, headers

def _hist_ts(row, gran):
    if gran in ("hourly", "daily"):
        ts = datetime.fromtimestamp(row["bk"], tz=timezone.utc)
    else:
        ts = datetime.fromisoformat(row[0] if isinstance(row, tuple) else row["ts"])
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=timezone.utc)
    fmt = "%Y-%m-%d" if gran == "daily" else "%Y-%m-%d %H:%M"
    return ts.astimezone(HK).strftime(fmt)

def _hist_rows(c, dtype, gran, rid, t0, t1, limit=None, offset=None):
    sql, key, headers = _hist_sql(dtype, gran, rid)
    order = " ORDER BY 1 DESC"
    lim = f" LIMIT {int(limit)} OFFSET {int(offset)}" if limit is not None else " LIMIT 100000"
    rows = c.execute(sql + order + lim, (key, t0, t1)).fetchall()
    out = []
    for r in rows:
        t = _hist_ts(r, gran)
        if dtype == "level":
            out.append([t, r["mm"], r["pct"], r["q"]])
        elif dtype == "flow":
            out.append([t, r["rate"], DIR_ZH.get(r["dir"], r["dir"] or "—"), r["total"]])
        else:
            chg = r["chg"]
            out.append([t, r["batt"], r["solar"],
                        ("是" if chg else "否") if chg is not None else "—", r["rssi"]])
    total_sql = f"SELECT COUNT(*) n FROM ({sql})"
    total = c.execute(total_sql, (key, t0, t1)).fetchone()["n"]
    return headers, out, total

@app.get("/api/v1/history")
def api_history(reservoir: str = "R3", type: str = "level", granularity: str = "raw",
                page: int = 1, page_size: int = 50,
                frm: str = FQuery(None, alias="from"), to: str = None,
                user=Depends(current_user)):
    if reservoir not in ("R3", "R6") or type not in ("level", "flow", "telemetry"):
        raise HTTPException(400)
    page = max(1, page); page_size = min(200, max(10, page_size))
    t1 = to or utcnow().isoformat()
    t0 = frm or (utcnow() - timedelta(days=7)).isoformat()
    c = db.conn()
    headers, rows, total = _hist_rows(c, type, granularity, reservoir, t0, t1,
                                      limit=page_size, offset=(page - 1) * page_size)
    c.close()
    return {"headers": headers, "rows": rows, "total": total,
            "page": page, "pages": max(1, -(-total // page_size))}

@app.get("/api/v1/history/export")
def api_history_export(reservoir: str = "R3", type: str = "level",
                       granularity: str = "raw", format: str = "csv",
                       frm: str = FQuery(None, alias="from"), to: str = None,
                       user=Depends(current_user)):
    if reservoir not in ("R3", "R6") or type not in ("level", "flow", "telemetry"):
        raise HTTPException(400)
    t1 = to or utcnow().isoformat()
    t0 = frm or (utcnow() - timedelta(days=7)).isoformat()
    c = db.conn()
    headers, rows, total = _hist_rows(c, type, granularity, reservoir, t0, t1)
    res = c.execute("SELECT name_zh FROM reservoirs WHERE id=?", (reservoir,)).fetchone()
    demo = is_demo(c)
    c.close()
    rows = rows[::-1]  # 匯出按時間順序
    name_zh = res["name_zh"] if res else reservoir
    tname = {"level": "水位", "flow": "流量", "telemetry": "設備遙測"}[type]
    gname = {"raw": "原始", "hourly": "每小時", "daily": "每日"}[granularity]
    stamp = datetime.now(HK).strftime("%Y%m%d_%H%M")
    fname = f"KFBG_{reservoir}_{type}_{granularity}_{stamp}"
    meta = [f"KFBG 水塘監測 — {name_zh}｜{tname}｜{gname}",
            f"時間範圍 (UTC)：{t0} 至 {t1}",
            f"匯出時間：{datetime.now(HK).strftime('%Y-%m-%d %H:%M')} HKT"
            + ("｜示範數據 Demo Data" if demo else ""), ""]

    if format == "xlsx":
        try:
            from openpyxl import Workbook
            from openpyxl.styles import Font, PatternFill
        except ImportError:
            return JSONResponse({"ok": False, "msg":
                "伺服器未安裝 openpyxl：pip3 install openpyxl --break-system-packages"},
                status_code=500)
        wb = Workbook(); ws = wb.active; ws.title = tname
        for m in meta[:-1]:
            ws.append([m])
        ws.append(headers)
        hrow = ws.max_row
        for cell in ws[hrow]:
            cell.font = Font(bold=True, color="FFFFFF")
            cell.fill = PatternFill("solid", fgColor="0B3732")
        for r in rows:
            ws.append(r)
        widths = [19] + [14] * (len(headers) - 1)
        for i, w in enumerate(widths, 1):
            ws.column_dimensions[chr(64 + i)].width = w
        ws.freeze_panes = f"A{hrow+1}"
        buf = io.BytesIO(); wb.save(buf); buf.seek(0)
        return StreamingResponse(buf,
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={"Content-Disposition": f'attachment; filename="{fname}.xlsx"'})

    buf = io.StringIO()
    buf.write("\ufeff")            # BOM：Excel 開 CSV 中文唔會亂碼
    w = csv.writer(buf)
    for m in meta[:-1]:
        w.writerow([m])
    w.writerow(headers)
    w.writerows(rows)
    return Response(buf.getvalue(), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="{fname}.csv"'})

# ── 設備狀態 API ─────────────────────────────────────
@app.get("/api/v1/devices")
def api_devices(user=Depends(current_user)):
    c = db.conn()
    mesh_state = mesh.mesh_status(c)
    out = []
    for d in c.execute("SELECT * FROM devices ORDER BY rowid").fetchall():
        tel = c.execute("SELECT * FROM device_telemetry WHERE device_id=? "
                        "ORDER BY timestamp_utc DESC LIMIT 1",
                        (d["device_id"],)).fetchone()
        hb = min_ago(tel["timestamp_utc"]) if tel else None
        last_value = None
        if d["kind"] == "sensor" and d["reservoir_id"]:
            if d["device_id"].endswith("LV01"):
                r = c.execute("SELECT timestamp_utc, water_level_mm, distance_mm FROM "
                              "level_readings WHERE reservoir_id=? ORDER BY timestamp_utc "
                              "DESC LIMIT 1", (d["reservoir_id"],)).fetchone()
                if r:
                    hb = min_ago(r["timestamp_utc"])
                    if r["water_level_mm"] is not None:
                        last_value = f"水位 {round(r['water_level_mm'])} mm"
                    elif r["distance_mm"] is not None:
                        last_value = f"距離 {round(r['distance_mm'])} mm（未校準）"
            elif d["device_id"].endswith("FM01"):
                r = c.execute("SELECT timestamp_utc, flow_rate_m3h FROM flow_readings "
                              "WHERE reservoir_id=? ORDER BY timestamp_utc DESC LIMIT 1",
                              (d["reservoir_id"],)).fetchone()
                if r:
                    hb = min_ago(r["timestamp_utc"])
                    if r["flow_rate_m3h"] is not None:
                        last_value = f"{r['flow_rate_m3h']} m³/h"
        status = "online" if d["mains"] or (hb is not None and hb <= 75) else "offline"
        mesh_health = mesh.device_health(mesh_state, d["device_id"])
        if mesh_health:
            status = "online" if mesh_health["online"] else "offline"
            age = mesh_health["heartbeat_age_seconds"]
            hb = None if age is None else int(age // 60)
            tel = None  # The documented Mesh API does not report battery/solar/RSSI.
        out.append({
            "last_value": last_value,
            "device_id": d["device_id"], "name": d["name"], "loc": d["loc"],
            "kind": d["kind"], "reservoir_id": d["reservoir_id"],
            "mains": bool(d["mains"]), "status": status, "heartbeat_min_ago": hb,
            "batt": tel["battery_percent"] if tel else None,
            "charging": (bool(tel["charging"]) if tel and tel["charging"] is not None
                         else None),
            "solar": tel["solar_voltage"] if tel else None,
            "rssi": tel["rssi_dbm"] if tel else None,
            "packet": tel["packet_success_percent"] if tel else None,
            "fw": tel["firmware_version"] if tel else None,
            "mesh": mesh_health,
        })
    cap = _meta_get(c, "bat_capacity_ah", "100")
    c.close()
    return {"devices": out, "role": get_role(user), "bat_capacity_ah": cap, "mesh": mesh_state}

@app.post("/api/v1/devices")
async def api_save_device(request: Request, user=Depends(current_user)):
    require_admin(user)
    b = await request.json()
    did = (b.get("device_id") or "").strip()
    if not did or b.get("kind") not in ("node", "network", "server", "sensor") \
            or b.get("reservoir_id") not in ("R3", "R6", None, ""):
        return JSONResponse({"ok": False, "msg": "device_id 必填；類型/水塘不正確"},
                            status_code=400)
    c = db.conn()
    c.execute("INSERT INTO devices(device_id,name,loc,kind,reservoir_id,mains,enabled) "
              "VALUES(?,?,?,?,?,?,1) ON CONFLICT(device_id) DO UPDATE SET "
              "name=excluded.name, loc=excluded.loc, kind=excluded.kind, "
              "reservoir_id=excluded.reservoir_id, mains=excluded.mains",
              (did, b.get("name") or did, b.get("loc") or "", b["kind"],
               b.get("reservoir_id") or None, 1 if b.get("mains") else 0))
    audit(c, user, "save_device", did)
    c.commit(); c.close()
    return {"ok": True}

@app.delete("/api/v1/devices/{device_id}")
def api_del_device(device_id: str, user=Depends(current_user)):
    require_admin(user)
    c = db.conn()
    row = c.execute("SELECT 1 FROM devices WHERE device_id=?", (device_id,)).fetchone()
    if not row:
        c.close(); raise HTTPException(404)
    c.execute("DELETE FROM devices WHERE device_id=?", (device_id,))
    audit(c, user, "delete_device", device_id)
    c.commit(); c.close()
    return {"ok": True}

@app.get("/api/v1/devices/{device_id}/history")
def api_device_history(device_id: str, range: str = "7d", user=Depends(current_user)):
    span = {"24h": 24, "7d": 168, "30d": 720}.get(range, 168)
    since = (utcnow() - timedelta(hours=span)).isoformat()
    c = db.conn()
    rows = c.execute("SELECT * FROM device_telemetry WHERE device_id=? AND "
                     "timestamp_utc>=? ORDER BY timestamp_utc LIMIT 800",
                     (device_id, since)).fetchall()
    c.close()
    fmt = "%H:%M" if range == "24h" else "%-m/%-d %H:%M"
    return {
        "labels": [datetime.fromisoformat(r["timestamp_utc"]).astimezone(HK).strftime(fmt)
                   for r in rows],
        "batt": [r["battery_percent"] for r in rows],
        "solar": [r["solar_voltage"] for r in rows],
        "rssi": [r["rssi_dbm"] for r in rows],
    }

# ── 角色 ─────────────────────────────────────────────
def get_role(email):
    c = db.conn()
    r = c.execute("SELECT role FROM users WHERE email=?", (email,)).fetchone()
    c.close()
    return r["role"] if r else "viewer"

def require_admin(user):
    if get_role(user) != "admin":
        raise HTTPException(403, "admin only")

def audit(c, user, action, detail=""):
    c.execute("INSERT INTO audit_log(ts,user_email,action,detail) VALUES(?,?,?,?)",
              (utcnow().isoformat(), user, action, detail))

def total_at(c, rid, ts_iso):
    row = c.execute("SELECT total_forward_m3 v FROM flow_readings WHERE reservoir_id=? "
                    "AND timestamp_utc<=? ORDER BY timestamp_utc DESC LIMIT 1",
                    (rid, ts_iso)).fetchone()
    return row["v"] if row and row["v"] is not None else None

def period_out(c, rid, t0_iso, t1_iso):
    return mesh.period_usage(c, rid, t0_iso, t1_iso)

# ── 出水位置 ─────────────────────────────────────────
@app.get("/api/v1/outlets")
def api_outlets(user=Depends(current_user)):
    c = db.conn()
    out = []
    mid = hk_midnight_utc()
    for r in c.execute("SELECT * FROM reservoirs ORDER BY id").fetchall():
        rid = r["id"]
        fl = latest_flow(c, rid)
        since = (utcnow() - timedelta(hours=24)).isoformat()
        spark = [x["v"] for x in c.execute(
            "SELECT (CAST(strftime('%s',timestamp_utc) AS INTEGER)/900)*900 bk,"
            "ROUND(AVG(flow_rate_m3h),2) v FROM flow_readings WHERE reservoir_id=? "
            "AND timestamp_utc>=? GROUP BY bk ORDER BY bk", (rid, since)).fetchall()]
        latest_total = fl["total_forward_m3"] if fl else None
        base_today = total_at(c, rid, mid.isoformat())
        out.append({
            "reservoir_id": rid, "name_zh": r["name_zh"], "name_en": r["name_en"],
            "outlet_id": "MAIN", "outlet_name": "主要總出水 Main Outflow",
            "flow_rate_m3h": fl["flow_rate_m3h"] if fl else None,
            "direction": (fl["direction"] if fl else None) or "unknown",
            "updated_min_ago": min_ago(fl["timestamp_utc"]) if fl else None,
            "today_m3": today_out_m3(c, rid, fl),
            "yesterday_m3": period_out(c, rid, (mid - timedelta(days=1)).isoformat(),
                                       mid.isoformat()),
            "month_m3": period_out(
                c, rid,
                mid.astimezone(HK).replace(day=1).astimezone(timezone.utc).isoformat(),
                utcnow().isoformat()),
            "spark": spark,
        })
    c.close()
    return {"outlets": out}

# ── 報表 ─────────────────────────────────────────────
def _day_bounds(hk_date):
    d0 = datetime.strptime(hk_date, "%Y-%m-%d").replace(tzinfo=HK)
    return d0.astimezone(timezone.utc), (d0 + timedelta(days=1)).astimezone(timezone.utc)

def _report_daily(c, hk_date):
    t0, t1 = _day_bounds(hk_date)
    rows = []
    for r in c.execute("SELECT * FROM reservoirs ORDER BY id").fetchall():
        rid = r["id"]
        lv = c.execute("SELECT MIN(level_percent) mn, MAX(level_percent) mx "
                       "FROM level_readings WHERE reservoir_id=? AND timestamp_utc>=? AND timestamp_utc<?",
                       (rid, t0.isoformat(), t1.isoformat())).fetchone()
        flow = c.execute("SELECT ROUND(AVG(flow_rate_m3h),2) fr FROM flow_readings "
                         "WHERE reservoir_id=? AND timestamp_utc>=? AND timestamp_utc<?",
                         (rid, t0.isoformat(), t1.isoformat())).fetchone()
        first = c.execute("SELECT level_percent p, water_level_mm m FROM level_readings "
                          "WHERE reservoir_id=? AND timestamp_utc>=? AND timestamp_utc<? "
                          "ORDER BY timestamp_utc LIMIT 1",
                          (rid, t0.isoformat(), t1.isoformat())).fetchone()
        last = c.execute("SELECT level_percent p, water_level_mm m FROM level_readings "
                         "WHERE reservoir_id=? AND timestamp_utc>=? AND timestamp_utc<? "
                         "ORDER BY timestamp_utc DESC LIMIT 1",
                         (rid, t0.isoformat(), t1.isoformat())).fetchone()
        n_alert = c.execute("SELECT COUNT(*) n FROM alerts WHERE reservoir_id=? AND "
                            "started_at>=? AND started_at<?",
                            (rid, t0.isoformat(), t1.isoformat())).fetchone()["n"]
        rows.append({
            "reservoir": r["name_zh"],
            "out_m3": period_out(c, rid, t0.isoformat(), t1.isoformat()),
            "level_start": first["p"] if first else None,
            "level_end": last["p"] if last else None,
            "level_change_mm": (round(last["m"] - first["m"])
                                if first and last and first["m"] is not None
                                and last["m"] is not None else None),
            "level_min": lv["mn"], "level_max": lv["mx"],
            "avg_flow": flow["fr"], "alerts": n_alert,
        })
    return {"kind": "daily", "date": hk_date, "rows": rows,
            "headers": ["水塘", "出水量 m³", "水位開始 %", "水位結束 %", "水位變化 mm",
                        "最低 %", "最高 %", "平均流量 m³/h", "告警數"]}

def _report_days(c, day_list):
    rows = []
    for hk_date in day_list:
        t0, t1 = _day_bounds(hk_date)
        r3 = period_out(c, "R3", t0.isoformat(), t1.isoformat())
        r6 = period_out(c, "R6", t0.isoformat(), t1.isoformat())
        tot = (r3 or 0) + (r6 or 0) if (r3 is not None or r6 is not None) else None
        rows.append({"date": hk_date, "r3": r3, "r6": r6,
                     "total": None if tot is None else round(tot, 1)})
    return rows

@app.get("/api/v1/reports")
def api_reports(kind: str = "daily", date: str = None, month: str = None,
                user=Depends(current_user)):
    c = db.conn()
    today_hk = datetime.now(HK).strftime("%Y-%m-%d")
    try:
        if kind == "daily":
            out = _report_daily(c, date or today_hk)
        elif kind == "weekly":
            end = datetime.strptime(date or today_hk, "%Y-%m-%d")
            days = [(end - timedelta(days=i)).strftime("%Y-%m-%d") for i in range(6, -1, -1)]
            rows = _report_days(c, days)
            out = {"kind": "weekly", "date": days[0] + " 至 " + days[-1], "rows": rows,
                   "headers": ["日期", "水塘3號 m³", "水塘6號 m³", "合計 m³"]}
        elif kind == "monthly":
            m = month or datetime.now(HK).strftime("%Y-%m")
            d0 = datetime.strptime(m + "-01", "%Y-%m-%d")
            nd = (d0.replace(day=28) + timedelta(days=4)).replace(day=1)
            days = []
            cur = d0
            today = datetime.now(HK).replace(tzinfo=None)
            while cur < nd and cur <= today:
                days.append(cur.strftime("%Y-%m-%d"))
                cur += timedelta(days=1)
            rows = _report_days(c, days)
            s3 = sum(r["r3"] or 0 for r in rows); s6 = sum(r["r6"] or 0 for r in rows)
            out = {"kind": "monthly", "date": m, "rows": rows,
                   "headers": ["日期", "水塘3號 m³", "水塘6號 m³", "合計 m³"],
                   "sum": {"r3": round(s3, 1), "r6": round(s6, 1),
                           "total": round(s3 + s6, 1),
                           "avg": round((s3 + s6) / max(1, len(rows)), 1)}}
        else:
            raise HTTPException(400)
        out["demo"] = is_demo(c)
        return out
    finally:
        c.close()

@app.get("/api/v1/reports/export")
def api_reports_export(kind: str = "daily", date: str = None, month: str = None,
                       user=Depends(current_user)):
    d = api_reports(kind, date, month, user)
    try:
        from openpyxl import Workbook
        from openpyxl.styles import Font, PatternFill
    except ImportError:
        return JSONResponse({"ok": False, "msg": "伺服器未安裝 openpyxl"}, status_code=500)
    kname = {"daily": "日報", "weekly": "週報", "monthly": "月報"}[kind]
    wb = Workbook(); ws = wb.active; ws.title = kname
    ws.append([f"KFBG 水塘監測 — {kname}（{d['date']}）"
               + ("｜示範數據 Demo Data" if d.get("demo") else "")])
    ws.append([f"生成時間：{datetime.now(HK).strftime('%Y-%m-%d %H:%M')} HKT"])
    ws.append([])
    ws.append(d["headers"])
    hrow = ws.max_row
    for cell in ws[hrow]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="0B3732")
    if kind == "daily":
        for r in d["rows"]:
            ws.append([r["reservoir"], r["out_m3"], r["level_start"], r["level_end"],
                       r["level_change_mm"], r["level_min"], r["level_max"],
                       r["avg_flow"], r["alerts"]])
    else:
        for r in d["rows"]:
            ws.append([r["date"], r["r3"], r["r6"], r["total"]])
        if kind == "monthly" and "sum" in d:
            s = d["sum"]
            ws.append(["月總計", s["r3"], s["r6"], s["total"]])
            ws.append(["日均", "", "", s["avg"]])
            for cell in ws[ws.max_row - 1]:
                cell.font = Font(bold=True)
    for i in range(1, len(d["headers"]) + 1):
        ws.column_dimensions[chr(64 + i)].width = 15
    ws.column_dimensions["A"].width = 18
    ws.freeze_panes = f"A{hrow+1}"
    buf = io.BytesIO(); wb.save(buf); buf.seek(0)
    safe_date = "".join(ch for ch in (d["date"] or "") if ch.isascii())[:20].replace(" ", "")
    fname = f"KFBG_report_{kind}_{safe_date}_{datetime.now(HK).strftime('%H%M')}"
    return StreamingResponse(buf,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{fname}.xlsx"'})

# ── 設定 ─────────────────────────────────────────────
THRESH_KEYS = {"low_level_pct": "20", "high_level_pct": "95", "low_batt_pct": "25",
               "weak_rssi_dbm": "-70", "offline_min": "30"}
BAT_KEYS = {"bat_mode": "controller", "bat_chem": "lead12",
            "bat_full_v": "12.7", "bat_empty_v": "11.8", "bat_capacity_ah": "100"}
BAT_CURVES = {   # 靜態電壓 → SOC%（標準放電曲線，線性內插）
    "lead12": [(12.70, 100), (12.50, 90), (12.42, 80), (12.32, 70), (12.20, 60),
               (12.06, 50), (11.90, 40), (11.75, 30), (11.58, 20), (11.31, 10), (10.50, 0)],
    "lead24": [(25.40, 100), (25.00, 90), (24.84, 80), (24.64, 70), (24.40, 60),
               (24.12, 50), (23.80, 40), (23.50, 30), (23.16, 20), (22.62, 10), (21.00, 0)],
    "lifepo12": [(13.60, 100), (13.35, 95), (13.25, 80), (13.15, 60), (13.05, 40),
                 (12.95, 25), (12.80, 15), (12.40, 5), (12.00, 0)],
}

def battery_pct_from_v(c, voltage):
    """bat_mode=voltage 時由電壓換算 SOC；否則回 None（用控制器值）"""
    if voltage is None:
        return None
    if (_meta_get(c, "bat_mode", "controller") or "controller") != "voltage":
        return None
    try:
        chem = _meta_get(c, "bat_chem", "lead12") or "lead12"
        if chem == "linear":
            full = float(_meta_get(c, "bat_full_v", "12.7"))
            empty = float(_meta_get(c, "bat_empty_v", "11.8"))
            if full <= empty:
                return None
            return round(max(0.0, min(100.0, (voltage - empty) / (full - empty) * 100)), 1)
        curve = BAT_CURVES.get(chem)
        if not curve:
            return None
        if voltage >= curve[0][0]:
            return 100.0
        if voltage <= curve[-1][0]:
            return 0.0
        for (v1, p1), (v2, p2) in zip(curve, curve[1:]):
            if v2 <= voltage <= v1:
                return round(p2 + (voltage - v2) / (v1 - v2) * (p1 - p2), 1)
        return None
    except Exception:
        return None

@app.get("/api/v1/settings")
def api_settings(user=Depends(current_user)):
    role = get_role(user)
    c = db.conn()
    res = [dict(r) for r in c.execute("SELECT * FROM reservoirs ORDER BY id").fetchall()]
    th = dict(THRESH_KEYS)
    for k in THRESH_KEYS:
        row = c.execute("SELECT v FROM meta WHERE k=?", ("th_" + k,)).fetchone()
        if row:
            th[k] = row["v"]
    users = []
    if role == "admin":
        users = [{"id": u["id"], "email": u["email"], "name": u["name"],
                  "role": u["role"]} for u in
                 c.execute("SELECT * FROM users ORDER BY id").fetchall()]
    email = {}
    if role == "admin":
        email = load_email_cfg(c)
        email["has_pass"] = bool(email.pop("em_pass"))
        email["em_last_error"] = _meta_get(c, "em_last_error", "")
        email["em_last_sent"] = _meta_get(c, "em_last_sent", "")
    engine_last = _meta_get(c, "engine_last_check", "")
    battery = {k: _meta_get(c, k, dv) for k, dv in BAT_KEYS.items()}
    c.close()
    return {"role": role, "me": user, "reservoirs": res, "thresholds": th,
            "users": users, "email": email, "engine_last_check": engine_last,
            "battery": battery}

@app.post("/api/v1/settings/battery")
async def api_set_battery(request: Request, user=Depends(current_user)):
    require_admin(user)
    b = await request.json()
    if b.get("bat_mode") not in ("controller", "voltage"):
        return JSONResponse({"ok": False, "msg": "mode 需為 controller 或 voltage"},
                            status_code=400)
    if b.get("bat_chem") not in ("lead12", "lead24", "lifepo12", "linear"):
        return JSONResponse({"ok": False, "msg": "電池類型不正確"}, status_code=400)
    try:
        cap = float(b.get("bat_capacity_ah"))
        if cap <= 0:
            raise ValueError
    except Exception:
        return JSONResponse({"ok": False, "msg": "容量 AH 需為正數"}, status_code=400)
    if b["bat_chem"] == "linear":
        try:
            if float(b.get("bat_full_v")) <= float(b.get("bat_empty_v")):
                raise ValueError
        except Exception:
            return JSONResponse({"ok": False, "msg": "滿電電壓需大於放空電壓"},
                                status_code=400)
    else:
        b.setdefault("bat_full_v", "12.7"); b.setdefault("bat_empty_v", "11.8")
    c = db.conn()
    for k in BAT_KEYS:
        _meta_set(c, k, str(b[k]))
    audit(c, user, "set_battery", json.dumps(b))
    c.commit(); c.close()
    return {"ok": True}

@app.post("/api/v1/settings/reservoir")
async def api_set_reservoir(request: Request, user=Depends(current_user)):
    require_admin(user)
    b = await request.json()
    rid = b.get("id")
    if rid not in ("R3", "R6"):
        raise HTTPException(400)
    c = db.conn()
    c.execute("UPDATE reservoirs SET min_level_mm=?, max_level_mm=?, sensor_reference_mm=? "
              "WHERE id=?", (b.get("min_level_mm"), b.get("max_level_mm"),
                             b.get("sensor_reference_mm"), rid))
    audit(c, user, "set_reservoir", json.dumps(b, ensure_ascii=False))
    c.commit(); c.close()
    return {"ok": True}

@app.post("/api/v1/settings/thresholds")
async def api_set_thresholds(request: Request, user=Depends(current_user)):
    require_admin(user)
    b = await request.json()
    c = db.conn()
    for k in THRESH_KEYS:
        if k in b:
            c.execute("INSERT INTO meta(k,v) VALUES(?,?) "
                      "ON CONFLICT(k) DO UPDATE SET v=excluded.v",
                      ("th_" + k, str(b[k])))
    audit(c, user, "set_thresholds", json.dumps(b, ensure_ascii=False))
    c.commit(); c.close()
    return {"ok": True}

@app.post("/api/v1/users")
async def api_add_user(request: Request, user=Depends(current_user)):
    require_admin(user)
    b = await request.json()
    email = (b.get("email") or "").strip().lower()
    pw = b.get("password") or ""
    if not email or len(pw) < 8 or b.get("role") not in ("admin", "viewer"):
        return JSONResponse({"ok": False, "msg": "電郵必填，密碼至少8位，角色 admin/viewer"},
                            status_code=400)
    c = db.conn()
    if c.execute("SELECT 1 FROM users WHERE email=?", (email,)).fetchone():
        c.close()
        return JSONResponse({"ok": False, "msg": "此電郵已存在"}, status_code=400)
    db.ensure_user(c, email, pw, b.get("name") or email.split("@")[0], b["role"])
    audit(c, user, "add_user", f"{email} ({b['role']})")
    c.commit(); c.close()
    return {"ok": True}

@app.post("/api/v1/users/{uid}/password")
async def api_reset_pw(uid: int, request: Request, user=Depends(current_user)):
    require_admin(user)
    b = await request.json()
    pw = b.get("password") or ""
    if len(pw) < 8:
        return JSONResponse({"ok": False, "msg": "密碼至少8位"}, status_code=400)
    import secrets as _s
    salt = _s.token_hex(16)
    c = db.conn()
    row = c.execute("SELECT email FROM users WHERE id=?", (uid,)).fetchone()
    if not row:
        c.close(); raise HTTPException(404)
    c.execute("UPDATE users SET pw_hash=?, salt=? WHERE id=?",
              (db.hash_pw(pw, salt), salt, uid))
    audit(c, user, "reset_password", row["email"])
    c.commit(); c.close()
    return {"ok": True}

@app.delete("/api/v1/users/{uid}")
def api_del_user(uid: int, user=Depends(current_user)):
    require_admin(user)
    c = db.conn()
    row = c.execute("SELECT email FROM users WHERE id=?", (uid,)).fetchone()
    if not row:
        c.close(); raise HTTPException(404)
    if row["email"] == user:
        c.close()
        return JSONResponse({"ok": False, "msg": "不能刪除自己"}, status_code=400)
    c.execute("DELETE FROM users WHERE id=?", (uid,))
    audit(c, user, "delete_user", row["email"])
    c.commit(); c.close()
    return {"ok": True}

@app.post("/api/v1/me/password")
async def api_my_pw(request: Request, user=Depends(current_user)):
    b = await request.json()
    old, new = b.get("old") or "", b.get("new") or ""
    if len(new) < 8:
        return JSONResponse({"ok": False, "msg": "新密碼至少8位"}, status_code=400)
    c = db.conn()
    row = c.execute("SELECT * FROM users WHERE email=?", (user,)).fetchone()
    if not row or not hmac.compare_digest(db.hash_pw(old, row["salt"]), row["pw_hash"]):
        c.close()
        return JSONResponse({"ok": False, "msg": "現有密碼不正確"}, status_code=400)
    import secrets as _s
    salt = _s.token_hex(16)
    c.execute("UPDATE users SET pw_hash=?, salt=? WHERE email=?",
              (db.hash_pw(new, salt), salt, user))
    audit(c, user, "change_password", "")
    c.commit(); c.close()
    return {"ok": True}

@app.get("/api/v1/audit")
def api_audit(user=Depends(current_user)):
    require_admin(user)
    c = db.conn()
    rows = [{"ts": datetime.fromisoformat(r["ts"]).astimezone(HK).strftime("%Y-%m-%d %H:%M"),
             "user": r["user_email"], "action": r["action"], "detail": r["detail"]}
            for r in c.execute("SELECT * FROM audit_log ORDER BY id DESC LIMIT 100").fetchall()]
    c.close()
    return {"log": rows}

# ── 告警引擎＋Email 通知 ─────────────────────────────
import asyncio, smtplib, ssl as ssl_mod
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
from email.utils import formataddr

EMAIL_KEYS = {"em_enabled": "0", "em_host": "smtp.qq.com", "em_port": "465",
              "em_security": "ssl", "em_user": "", "em_pass": "",
              "em_from_name": "KFBG 水塘監測", "em_recipients": "",
              "em_min_sev": "warning", "em_recovery": "1"}

def _meta_get(c, k, default=None):
    r = c.execute("SELECT v FROM meta WHERE k=?", (k,)).fetchone()
    return r["v"] if r else default

def _meta_set(c, k, v):
    c.execute("INSERT INTO meta(k,v) VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v",
              (k, str(v)))

def load_email_cfg(c):
    return {k: _meta_get(c, k, dv) for k, dv in EMAIL_KEYS.items()}

def get_thresholds(c):
    return {k: float(_meta_get(c, "th_" + k, dv)) for k, dv in THRESH_KEYS.items()}

def send_email_now(cfg, subject, html):
    """同步發送；回傳 None＝成功，否則錯誤字串"""
    try:
        recips = [x.strip() for x in (cfg["em_recipients"] or "").replace(";", ",").split(",")
                  if x.strip()]
        if not recips:
            return "未設定收件人"
        msg = MIMEMultipart("alternative")
        msg["Subject"] = subject
        msg["From"] = formataddr((cfg["em_from_name"] or "KFBG", cfg["em_user"]))
        msg["To"] = ", ".join(recips)
        msg.attach(MIMEText(html, "html", "utf-8"))
        host, port = cfg["em_host"], int(cfg["em_port"] or 465)
        sec = cfg["em_security"]
        if sec == "ssl":
            with smtplib.SMTP_SSL(host, port, timeout=20,
                                  context=ssl_mod.create_default_context()) as s:
                if cfg["em_user"]:
                    s.login(cfg["em_user"], cfg["em_pass"])
                s.sendmail(cfg["em_user"], recips, msg.as_string())
        else:
            with smtplib.SMTP(host, port, timeout=20) as s:
                s.ehlo()
                if sec == "starttls":
                    s.starttls(context=ssl_mod.create_default_context())
                    s.ehlo()
                if cfg["em_user"]:
                    s.login(cfg["em_user"], cfg["em_pass"])
                s.sendmail(cfg["em_user"], recips, msg.as_string())
        return None
    except Exception as e:
        return f"{type(e).__name__}: {e}"

SEV_ZH = {"warning": "警告", "critical": "嚴重"}

def alert_email_html(kind, a):
    color = "#D64B4B" if a["severity"] == "critical" else "#E69A2D"
    if kind == "recovery":
        color = "#1FA36D"
    title = {"new": "新告警", "recovery": "告警已恢復", "test": "測試郵件"}[kind]
    rows = ""
    for k, v in [("項目", a.get("message_zh", "")), ("位置", a.get("where", "")),
                 ("讀數 / 門檻", a.get("vt", "")), ("時間 (HKT)", a.get("time", ""))]:
        if v:
            rows += (f'<tr><td style="padding:6px 12px;color:#5E7A73">{k}</td>'
                     f'<td style="padding:6px 12px;font-weight:700">{v}</td></tr>')
    return f"""
<div style="font-family:'Noto Sans TC',Arial,sans-serif;max-width:520px;margin:0 auto;
  border:1px solid #DCE8E3;border-radius:12px;overflow:hidden">
  <div style="background:#0B3732;color:#EAF4F0;padding:14px 18px;font-size:15px;font-weight:700">
    KFBG 嘉道理農場水塘監測</div>
  <div style="background:{color};color:#fff;padding:10px 18px;font-size:16px;font-weight:900">
    {title}{'' if kind=='test' else '：' + a.get('message_zh','')}</div>
  <table style="border-collapse:collapse;width:100%;font-size:13.5px">{rows}</table>
  <div style="padding:12px 18px;font-size:12px;color:#5E7A73;border-top:1px solid #EEF3F0">
    詳情請登入 <a href="https://kfbg.bluing.tech">kfbg.bluing.tech</a>
    ・此為系統自動通知，請勿直接回覆</div>
</div>"""

def _notify(c, cfg, kind, alert_dict):
    if cfg["em_enabled"] != "1":
        return
    if kind == "recovery" and cfg["em_recovery"] != "1":
        return
    if (kind == "new" and cfg["em_min_sev"] == "critical"
            and alert_dict["severity"] != "critical"):
        return
    sev = SEV_ZH.get(alert_dict["severity"], "")
    subj = ("【已恢復】" if kind == "recovery" else f"【{sev}】") + alert_dict["message_zh"] \
           + " - KFBG 水塘監測"
    err = send_email_now(cfg, subj, alert_email_html(kind, alert_dict))
    _meta_set(c, "em_last_error", err or "")
    _meta_set(c, "em_last_sent", "" if err else datetime.now(HK).strftime("%Y-%m-%d %H:%M"))

def _upsert_alert(c, cfg, cond, typ, sev, rid, dev, msg_zh, msg_en, value, threshold):
    """cond=True 開/維持告警；False 自動解決。回傳有否變化。"""
    row = c.execute("SELECT * FROM alerts WHERE type=? AND IFNULL(reservoir_id,'')=? AND "
                    "IFNULL(device_id,'')=? AND resolved_at IS NULL",
                    (typ, rid or "", dev or "")).fetchone()
    now = utcnow().isoformat()
    hk_now = datetime.now(HK).strftime("%Y-%m-%d %H:%M")
    where = dev or rid or "系統"
    if cond:
        if row:
            c.execute("UPDATE alerts SET last_seen_at=?, value=? WHERE id=?",
                      (now, value, row["id"]))
            return False
        c.execute("INSERT INTO alerts(type,severity,reservoir_id,device_id,started_at,"
                  "last_seen_at,message_zh,message_en,value,threshold) "
                  "VALUES(?,?,?,?,?,?,?,?,?,?)",
                  (typ, sev, rid, dev, now, now, msg_zh, msg_en, value, threshold))
        _notify(c, cfg, "new", {"severity": sev, "message_zh": msg_zh, "where": where,
                                "vt": f"{value} / 門檻 {threshold}" if value is not None else "",
                                "time": hk_now})
        return True
    else:
        if row:
            c.execute("UPDATE alerts SET resolved_at=? WHERE id=?", (now, row["id"]))
            _notify(c, cfg, "recovery", {"severity": row["severity"],
                    "message_zh": row["message_zh"], "where": where,
                    "vt": f"目前 {value}" if value is not None else "", "time": hk_now})
            return True
    return False

def check_alerts():
    c = db.conn()
    try:
        th = get_thresholds(c)
        cfg = load_email_cfg(c)
        mesh_state = mesh.mesh_status(c)
        for r in c.execute("SELECT * FROM reservoirs ORDER BY id").fetchall():
            rid = r["id"]
            name = r["name_zh"]
            lv = latest_level(c, rid)
            upd = min_ago(lv["timestamp_utc"]) if lv else None
            offline = upd is None or upd > th["offline_min"]
            mesh_health = mesh.device_health(mesh_state, f"KFBG-{rid}-LV01")
            if mesh_health:
                offline = not mesh_health["online"]
            _upsert_alert(c, cfg, offline, "device_offline", "critical", rid,
                          f"KFBG-{rid}-NODE01",
                          f"{name} 數據離線", f"{r['name_en']} data offline",
                          upd, th["offline_min"])
            if not offline and lv["level_percent"] is not None:
                p = lv["level_percent"]
                _upsert_alert(c, cfg, p <= th["low_level_pct"], "low_level", "warning",
                              rid, None, f"{name} 低水位", f"{r['name_en']} low level",
                              p, th["low_level_pct"])
                _upsert_alert(c, cfg, p >= th["high_level_pct"], "high_level", "warning",
                              rid, None, f"{name} 高水位", f"{r['name_en']} high level",
                              p, th["high_level_pct"])
        for d in c.execute("SELECT * FROM devices WHERE kind='node'").fetchall():
            dev = d["device_id"]
            if mesh.device_health(mesh_state, dev):
                continue  # Old WiFi/battery telemetry is not a Mesh health source.
            tel = c.execute("SELECT * FROM device_telemetry WHERE device_id=? "
                            "ORDER BY timestamp_utc DESC LIMIT 1", (dev,)).fetchone()
            if not tel:
                continue
            hb = min_ago(tel["timestamp_utc"])
            stale = hb is not None and hb > max(90, th["offline_min"] * 3)
            if not stale:
                if tel["battery_percent"] is not None:
                    _upsert_alert(c, cfg, tel["battery_percent"] < th["low_batt_pct"],
                                  "low_battery", "warning", d["reservoir_id"], dev,
                                  f"{d['name']} 低電量", f"{d['name']} low battery",
                                  tel["battery_percent"], th["low_batt_pct"])
                if tel["rssi_dbm"] is not None:
                    _upsert_alert(c, cfg, tel["rssi_dbm"] < th["weak_rssi_dbm"],
                                  "weak_signal", "warning", d["reservoir_id"], dev,
                                  f"{d['name']} WiFi 訊號弱", f"{d['name']} weak WiFi",
                                  tel["rssi_dbm"], th["weak_rssi_dbm"])
        _meta_set(c, "engine_last_check", datetime.now(HK).strftime("%Y-%m-%d %H:%M:%S"))
        c.commit()
    finally:
        c.close()

@app.on_event("startup")
async def _start_engine():
    async def loop():
        await asyncio.sleep(8)
        while True:
            try:
                await asyncio.to_thread(check_alerts)
            except Exception as e:
                print("alert engine error:", e)
            await asyncio.sleep(60)
    asyncio.create_task(loop())

# ── Email 設定 API ───────────────────────────────────
@app.post("/api/v1/settings/email")
async def api_set_email(request: Request, user=Depends(current_user)):
    require_admin(user)
    b = await request.json()
    c = db.conn()
    for k in EMAIL_KEYS:
        if k == "em_pass":
            if b.get("em_pass"):          # 留空＝保留原密碼
                _meta_set(c, k, b["em_pass"])
        elif k in b:
            _meta_set(c, k, str(b[k]))
    audit(c, user, "set_email", ",".join(f"{k}={b[k]}" for k in b
                                         if k not in ("em_pass",)))
    c.commit(); c.close()
    return {"ok": True}

@app.post("/api/v1/settings/email/test")
async def api_test_email(user=Depends(current_user)):
    require_admin(user)
    c = db.conn()
    cfg = load_email_cfg(c)
    c.close()
    err = await asyncio.to_thread(send_email_now, cfg,
        "【測試】KFBG 水塘監測 Email 通知",
        alert_email_html("test", {"severity": "warning",
            "message_zh": "SMTP 設定測試成功", "where": "系統",
            "time": datetime.now(HK).strftime("%Y-%m-%d %H:%M")}))
    c = db.conn()
    _meta_set(c, "em_last_error", err or "")
    if not err:
        _meta_set(c, "em_last_sent", datetime.now(HK).strftime("%Y-%m-%d %H:%M"))
    audit(c, user, "test_email", err or "success")
    c.commit(); c.close()
    if err:
        return JSONResponse({"ok": False, "msg": err}, status_code=400)
    return {"ok": True}

# ── 靜態 ─────────────────────────────────────────────
app.mount("/static", StaticFiles(directory=os.path.join(BASE, "static")), name="static")

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="127.0.0.1", port=PORT)
