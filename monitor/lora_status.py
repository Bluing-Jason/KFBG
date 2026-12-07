"""Public, credential-free projection of the local LoRa monitor snapshot."""
import json
import math
from datetime import datetime, timedelta, timezone
from pathlib import Path

POLL_SECONDS = 5
MONITOR_STALE_SECONDS = 30
SAMPLE_STALE_SECONDS = 900
BATTERY_STALE_SECONDS = 3780  # Same conservative one-hour + grace display as IoT.


def battery_fields(item):
    """Measured voltage and USB presence; neither SOC nor charging is inferred."""
    mv, usb = item.get("battery_mv"), item.get("usb_power")
    mv = mv if isinstance(mv, int) and not isinstance(mv, bool) and 0 <= mv <= 32767 else None
    usb = usb if isinstance(usb, bool) else None
    observed, age = parse_time(item.get("observed_at")), item.get("battery_age_s")
    received = None
    if observed and isinstance(age, int) and not isinstance(age, bool) and 0 <= age <= 31536000:
        try:
            received = stamp(observed - timedelta(seconds=age))
        except (OverflowError, ValueError):
            pass
    return {"battery_mv": mv, "usb_power": usb, "battery_received_at": received}


def public_battery(item, now, available):
    fields = battery_fields({**item, "observed_at": None})
    at = parse_time(item.get("battery_received_at"))
    fields["battery_received_at"] = stamp(at) if at else None
    age = (now - at).total_seconds() if at else None
    if age is not None and age < -5:
        fields.update(battery_mv=None, usb_power=None, battery_received_at=None)
    measured = fields["battery_mv"] is not None or fields["usb_power"] is not None
    fields["battery_state"] = ("missing" if not measured else "time_unknown" if at is None
                               else "reported" if available and -5 <= age <= BATTERY_STALE_SECONDS
                               else "last_known")
    return fields


def stamp(value=None):
    return (value or datetime.now(timezone.utc)).astimezone(timezone.utc).isoformat(timespec="milliseconds")


def parse_time(value):
    if not isinstance(value, str):
        return None
    try:
        result = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return result.astimezone(timezone.utc) if result.tzinfo is not None else None
    except ValueError:
        return None


def clean_time(value):
    parsed = parse_time(value)
    return stamp(parsed) if parsed else None


def text(value, limit=120):
    return value[:limit] if isinstance(value, str) else None


def number(value):
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) else None


def sanitize(endpoint, data):
    """Allowlist fields; never publish raw API bodies, exchanges or credentials."""
    if endpoint == "status":
        if not isinstance(data, dict) or not isinstance(data.get("connection_state"), str):
            raise ValueError("invalid status")
        device = data.get("device") if isinstance(data.get("device"), dict) else {}
        return {"connection_state": text(data.get("connection_state")), "mode": text(data.get("mode")),
                "device": {key: text(device.get(key)) for key in ("alias", "hardware_model", "firmware_version")}}
    if not isinstance(data, list) or len(data) > 200:
        raise ValueError("invalid device list")
    result = []
    for item in data:
        if not isinstance(item, dict):
            raise ValueError("invalid device")
        if endpoint == "buttons":
            if not isinstance(item.get("button_id"), str):
                raise ValueError("missing button id")
            count = item.get("press_count")
            if isinstance(count, bool) or not isinstance(count, int) or count < 0:
                raise ValueError("invalid press count")
            events = item.get("events") or []
            if not isinstance(events, list):
                raise ValueError("invalid button events")
            history = []
            for event in events[:20]:
                if not isinstance(event, dict):
                    raise ValueError("invalid button event")
                when, presses = clean_time(event.get("at")), event.get("presses")
                if when and isinstance(presses, int) and not isinstance(presses, bool) and presses > 0:
                    history.append({"at": when, "presses": presses})
            result.append({"button_id": text(item["button_id"]), "name": text(item.get("name")),
                           "node_num": number(item.get("node_num")), "node_alias": text(item.get("node_alias")),
                           "contact": text(item.get("contact")), "mode": text(item.get("mode")),
                           "state": item.get("state") if item.get("state") in ("pressed", "released", "unknown") else "unknown",
                           "press_count": count, "last_press_at": clean_time(item.get("last_press_at")),
                           "updated_at": clean_time(item.get("updated_at")), "events": history})
        elif endpoint == "sensors":
            if not isinstance(item.get("sensor_id"), str):
                raise ValueError("missing sensor id")
            live, failure = item.get("live"), item.get("failure")
            live = live if isinstance(live, dict) and live.get("kind") == "live" else {}
            failure = failure if isinstance(failure, dict) and failure.get("kind") == "live" else {}
            result.append({"sensor_id": text(item.get("sensor_id")), "name": text(item.get("name")),
                           "model": text(item.get("model")), "node_num": number(item.get("node_num")),
                           "node_alias": text(item.get("node_alias")),
                           "completed_at": clean_time(live.get("completed_at")),
                           "failed_at": clean_time(failure.get("failed_at")),
                           "failure_reason": text(failure.get("reason"))})
        elif endpoint == "nodes":
            observed, age = parse_time(item.get("observed_at")), number(item.get("heard_age_s"))
            heard = stamp(observed - timedelta(seconds=age)) if observed and age is not None and 0 <= age <= 31536000 else None
            result.append({"node_num": number(item.get("node_num")), "alias": text(item.get("alias")),
                           "role": item.get("role") if item.get("role") in ("node", "relay") else None,
                           "last_heard_at": heard, "snr_db": number(item.get("snr_db")),
                           "hops_away": number(item.get("hops_away")), **battery_fields(item)})
        else:
            raise ValueError("unknown endpoint")
    return result


def read_snapshot(path):
    try:
        p = Path(path)
        if p.stat().st_size > 2_000_000:
            return {}
        data = json.loads(p.read_text(encoding="utf-8"))
        if isinstance(data, dict) and data.get("version") == 1 and isinstance(data.get("endpoints"), dict):
            return data
    except (OSError, ValueError, TypeError):
        pass
    return {}


def public_status(snapshot, now=None):
    now = now or datetime.now(timezone.utc)
    checked = parse_time(snapshot.get("checked_at"))
    age = (now - checked).total_seconds() if checked else None
    fresh = age is not None and -5 <= age <= MONITOR_STALE_SECONDS
    endpoints = snapshot.get("endpoints") or {}
    status, sensors, nodes = (endpoints.get(k) or {} for k in ("status", "sensors", "nodes"))
    buttons = endpoints.get("buttons") or {}
    reachable = fresh and status.get("ok") is True
    base_data = status.get("data") or {}
    connection, mode = base_data.get("connection_state"), base_data.get("mode")
    connected = reachable and connection == "ready" and mode == "base"
    base_state = "connected" if connected else "not_connected" if reachable else "api_unavailable" if fresh else "monitor_stale"
    result = {"enabled": True, "server_time": stamp(now), "poll_seconds": POLL_SECONDS,
              "sample_stale_seconds": SAMPLE_STALE_SECONDS,
              "monitor": {"online": fresh, "checked_at": clean_time(snapshot.get("checked_at")),
                          "age_seconds": max(0, round(age)) if age is not None else None},
              "api": {"reachable": reachable, "last_success_at": clean_time(status.get("last_success_at")),
                      "error": text(status.get("error")) if fresh else None},
              "base": {"connected": connected, "state": base_state,
                       "connection_state": connection, "mode": mode,
                       "last_connected_at": clean_time(snapshot.get("last_base_connected_at")),
                       "alias": (base_data.get("device") or {}).get("alias")},
              "sensors_query": {"ok": fresh and sensors.get("ok") is True,
                                "error": text(sensors.get("error")),
                                "last_success_at": clean_time(sensors.get("last_success_at"))},
              "buttons_query": {"ok": fresh and buttons.get("ok") is True,
                                "error": text(buttons.get("error")),
                                "last_success_at": clean_time(buttons.get("last_success_at"))},
              "nodes_query": {"ok": fresh and nodes.get("ok") is True},
              "sensors": [], "buttons": [], "nodes": []}
    node_map = {n.get("node_num"): n for n in (nodes.get("data") or []) if isinstance(n, dict)}
    for n in node_map.values():
        heard = parse_time(n.get("last_heard_at"))
        heard_age = (now - heard).total_seconds() if heard else None
        available = connected and nodes.get("ok") is True
        recent = available and heard_age is not None and -5 <= heard_age <= SAMPLE_STALE_SECONDS
        result["nodes"].append({
            "node_num": number(n.get("node_num")), "alias": text(n.get("alias")),
            "role": n.get("role") if n.get("role") in ("node", "relay") else None,
            "last_heard_at": clean_time(n.get("last_heard_at")),
            "connection_state": "online" if recent else "unknown",
            "snr_db": number(n.get("snr_db")), "hops_away": number(n.get("hops_away")),
            **public_battery(n, now, available)})
    for button in buttons.get("data") or []:
        if not isinstance(button, dict):
            continue
        transport_ok = connected and fresh and buttons.get("ok") is True
        last_state = button.get("state") if button.get("state") in ("pressed", "released") else "unknown"
        node = node_map.get(button.get("node_num")) or {}
        times = [t for t in (parse_time(node.get("last_heard_at")), parse_time(button.get("last_press_at")))
                 if t and t <= now + timedelta(seconds=60)]
        last_contact = max(times) if times else None
        contact_age = (now - last_contact).total_seconds() if last_contact else None
        recent_contact = contact_age is not None and -60 <= contact_age <= 180
        result["buttons"].append({
            "button_id": text(button.get("button_id")), "name": text(button.get("name")),
            "node_num": number(button.get("node_num")), "node_alias": text(button.get("node_alias")),
            "contact": text(button.get("contact")), "mode": text(button.get("mode")),
            # Follow the physical contact; Console latch/toggle flags are not a new press.
            "state": last_state if transport_ok else "unknown", "last_reported_state": last_state,
            "available": transport_ok, "contact_recent": transport_ok and recent_contact,
            "last_contact_at": stamp(last_contact) if last_contact else None,
            "press_count": button.get("press_count"), "last_press_at": clean_time(button.get("last_press_at")),
            "last_changed_at": clean_time(button.get("updated_at")),
            "events": [{"at": clean_time(e.get("at")), "presses": e.get("presses")}
                       for e in (button.get("events") or [])[:20] if isinstance(e, dict)]})
    for s in sensors.get("data") or []:
        if not isinstance(s, dict):
            continue
        completed, failed = parse_time(s.get("completed_at")), parse_time(s.get("failed_at"))
        sample_age = (now - completed).total_seconds() if completed else None
        future = any(t and t > now + timedelta(seconds=60) for t in (completed, failed))
        if not fresh:
            state = "monitor_stale"
        elif not reachable:
            state = "api_unavailable"
        elif not connected:
            state = "base_unavailable"
        elif sensors.get("ok") is not True:
            state = "query_failed"
        elif future:
            state = "invalid_time"
        elif failed and (not completed or failed >= completed):
            state = "failed"
        elif not completed:
            state = "missing"
        elif sample_age > SAMPLE_STALE_SECONDS:
            state = "stale"
        else:
            state = "good"
        n = node_map.get(s.get("node_num")) or {}
        result["sensors"].append({
            "sensor_id": text(s.get("sensor_id")), "name": text(s.get("name")),
            "model": text(s.get("model")), "node_num": number(s.get("node_num")),
            "node_alias": text(s.get("node_alias")), "state": state,
            "sample_fresh": state == "good", "last_success_at": clean_time(s.get("completed_at")),
            "sample_age_seconds": max(0, round(sample_age)) if sample_age is not None else None,
            "last_failure_at": clean_time(s.get("failed_at")), "failure_reason": text(s.get("failure_reason")),
            "last_heard_at": clean_time(n.get("last_heard_at")),
            "snr_db": number(n.get("snr_db")), "hops_away": number(n.get("hops_away"))})
    return result


def load_status(path, now=None):
    return public_status(read_snapshot(path), now)
