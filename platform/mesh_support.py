"""LoRa health validation and meter-aware usage calculations."""
import json
import math
from datetime import datetime, timezone


def normalize_timestamp(value):
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        raise ValueError("timezone required")
    return dt.astimezone(timezone.utc).isoformat(timespec="microseconds")


def age_seconds(value, now=None):
    if not value:
        return None
    try:
        return max(0, ((now or datetime.now(timezone.utc)) - datetime.fromisoformat(normalize_timestamp(value))).total_seconds())
    except (ValueError, TypeError, AttributeError):
        return None


def finite(value):
    if value is not None and (isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value)):
        raise ValueError("finite numeric value required")
    return value


def reading_status(row, value_field, now=None):
    """Describe measurement freshness, independently of gateway connectivity."""
    result = {"state": "missing", "fresh": False, "last_read_at": None, "age_seconds": None}
    if row is None:
        return result
    try:
        value = finite(row[value_field])
        if value is None:
            return result
        when = normalize_timestamp(row["timestamp_utc"])
        age = ((now or datetime.now(timezone.utc)) - datetime.fromisoformat(when)).total_seconds()
        if row["quality"] not in (None, "good", "ok", "valid") or age < -120:
            result["state"] = "invalid"
            return result
        result.update(state="recent" if age <= 900 else "stale", fresh=age <= 900,
                      last_read_at=when, age_seconds=max(0, round(age)))
    except (KeyError, ValueError, TypeError, AttributeError, OverflowError):
        result["state"] = "invalid"
    return result


def reading_summary(readings):
    count = sum(bool(value["fresh"]) for value in readings.values())
    if count == len(readings):
        return "complete"
    if count:
        return "partial"
    if any(value["last_read_at"] for value in readings.values()):
        return "stale"
    return "missing"


def validate_heartbeat(body):
    if not isinstance(body, dict):
        raise ValueError("object required")
    gateway = body.get("gateway_id")
    if not isinstance(gateway, str) or not 1 <= len(gateway) <= 80:
        raise ValueError("gateway_id required")
    reported = normalize_timestamp(body["reported_at"])
    if abs((datetime.now(timezone.utc) - datetime.fromisoformat(reported)).total_seconds()) > 120:
        raise ValueError("gateway clock differs from server by more than 120 seconds")
    status = body.get("status") or {}
    connection = status.get("connection_state")
    if connection not in ("no_device", "discovering", "selecting", "connecting", "ready", "reboot_required", "reconnecting", "fault"):
        raise ValueError("invalid console connection state")
    if status.get("mode") not in (None, "base", "node"):
        raise ValueError("invalid console mode")
    result = {"gateway_id": gateway, "reported_at": reported,
              "status": {"connection_state": connection, "mode": status.get("mode")}}
    for key in ("pending_uploads", "blocked_uploads"):
        n = body.get(key, 0)
        if isinstance(n, bool) or not isinstance(n, int) or not 0 <= n <= 2000000:
            raise ValueError("invalid queue count")
        result[key] = n
    nodes, sensors = body.get("nodes", []), body.get("sensors", [])
    if not isinstance(nodes, list) or not isinstance(sensors, list) or len(nodes) > 200 or len(sensors) > 200:
        raise ValueError("invalid device array")
    for collection in (nodes, sensors):
        for item in collection:
            if not isinstance(item, dict) or item.get("reservoir_id") not in ("R3", "R6"):
                raise ValueError("invalid reservoir mapping")
            if not isinstance(item.get("device_id"), str) or not 1 <= len(item["device_id"]) <= 100:
                raise ValueError("invalid device_id")
            if item.get("node_num") is not None and (isinstance(item["node_num"], bool) or not isinstance(item["node_num"], int) or not 1 <= item["node_num"] <= 4294967294):
                raise ValueError("invalid node_num")
    result["nodes"] = []
    for n in nodes:
        hops = n.get("hops_away")
        if hops is not None and (isinstance(hops, bool) or not isinstance(hops, int) or not 0 <= hops <= 65534):
            raise ValueError("invalid hops_away")
        result["nodes"].append({"device_id": n["device_id"], "reservoir_id": n["reservoir_id"], "node_num": n.get("node_num"),
                                "last_heard_at": normalize_timestamp(n["last_heard_at"]) if n.get("last_heard_at") else None,
                                "snr_db": finite(n.get("snr_db")), "hops_away": hops})
    result["sensors"] = []
    for s in sensors:
        if s.get("kind") not in ("level", "flow") or s.get("state") not in ("good", "missing", "failed", "stale", "invalid"):
            raise ValueError("invalid sensor state")
        if not isinstance(s.get("sensor_id"), str) or not 1 <= len(s["sensor_id"]) <= 100:
            raise ValueError("invalid sensor_id")
        reason = s.get("reason")
        if reason is not None and (not isinstance(reason, str) or len(reason) > 100):
            raise ValueError("invalid reason")
        result["sensors"].append({"sensor_id": s["sensor_id"], "device_id": s["device_id"], "reservoir_id": s["reservoir_id"],
                                  "kind": s["kind"], "state": s["state"], "reason": reason, "node_num": s.get("node_num"),
                                  "completed_at": normalize_timestamp(s["completed_at"]) if s.get("completed_at") else None,
                                  "failure_at": normalize_timestamp(s["failure_at"]) if s.get("failure_at") else None})
    return result


def mesh_status(c, now=None):
    gateways = []
    for row in c.execute("SELECT * FROM mesh_gateways ORDER BY gateway_id").fetchall():
        data = json.loads(row["status_json"])
        age = age_seconds(row["received_at"], now)
        data["heartbeat_age_seconds"] = round(age) if age is not None else None
        data["bridge_online"] = age is not None and age <= 120
        data["online"] = data["bridge_online"] and data["status"]["connection_state"] == "ready" and data["status"]["mode"] == "base"
        for n in data["nodes"]:
            n["heard_age_seconds"] = age_seconds(n["last_heard_at"], now)
        for s in data["sensors"]:
            s["sample_age_seconds"] = age_seconds(s["completed_at"], now)
            s["sample_fresh"] = s["state"] == "good" and s["sample_age_seconds"] is not None and s["sample_age_seconds"] <= 900
        gateways.append(data)
    return {"enabled": bool(gateways), "gateways": gateways, "gateway_online": any(g["online"] for g in gateways)}


def device_health(status, device_id):
    matches = []
    for gateway in status["gateways"]:
        sensors = [s for s in gateway["sensors"] if s["device_id"] == device_id or
                   device_id == "KFBG-" + s["reservoir_id"] + ("-LV01" if s["kind"] == "level" else "-FM01")]
        if sensors:
            nodes = [n for n in gateway["nodes"] if n["device_id"] == sensors[0]["device_id"]]
            matches.append({"transport": "lora_mesh", "online": gateway["online"] and any(s["sample_fresh"] for s in sensors),
                            "gateway_online": gateway["online"], "heartbeat_age_seconds": gateway["heartbeat_age_seconds"],
                            "sensors": sensors, "nodes": nodes})
    return min(matches, key=lambda m: (not m["gateway_online"],
               m["heartbeat_age_seconds"] if m["heartbeat_age_seconds"] is not None else float("inf"))) if matches else None


def period_usage(c, rid, t0, t1):
    """Sum counter increments within each meter/installation; omit reset jumps.

    The increment belongs to the later sample. The first sample of a new meter
    establishes a baseline, and contributes no guessed usage.
    """
    row = c.execute("""
        WITH increments AS (
          SELECT timestamp_utc,total_forward_m3,
                 LAG(total_forward_m3) OVER (
                   PARTITION BY meter_id,counter_epoch ORDER BY timestamp_utc) AS previous
          FROM flow_readings
          WHERE reservoir_id=? AND total_forward_m3 IS NOT NULL AND timestamp_utc<?
        )
        SELECT COUNT(*) samples, COUNT(previous) paired,
          SUM(CASE WHEN previous IS NULL OR total_forward_m3<previous THEN 0
                   ELSE total_forward_m3-previous END) amount
        FROM increments WHERE timestamp_utc>=?
    """, (rid, t1, t0)).fetchone()
    if not row["samples"] or not row["paired"]:
        return None
    return round(row["amount"], 1)
