#!/usr/bin/env python3
"""LoRa Console REST -> KFBG. Python 3.10+, standard library only.

This reads completed console samples; it does not trigger meter acquisition.
The console must already be running its own automatic sensor polling.
"""
import argparse
import json
import logging
import math
import os
import re
import sqlite3
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import Request, build_opener, HTTPRedirectHandler, ProxyHandler

LOG = logging.getLogger("kfbg.mesh")


def stamp(value=None):
    dt = datetime.now(timezone.utc) if value is None else datetime.fromisoformat(value.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        raise ValueError("timestamp requires timezone")
    return dt.astimezone(timezone.utc).isoformat(timespec="microseconds")


def number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError("expected a finite number")
    return float(value)


def load_config(path):
    path = Path(path).resolve()
    cfg = json.loads(path.read_text(encoding="utf-8-sig"))
    cfg["_dir"] = str(path.parent)
    if cfg.get("console_base_url", "http://127.0.0.1:47391") not in (
        "http://127.0.0.1:47391", "http://localhost:47391",
        "http://127.0.0.1:47392", "http://localhost:47392"
    ):
        raise ValueError("console_base_url must be the documented loopback API")
    cfg.setdefault("console_base_url", "http://127.0.0.1:47391")
    cloud = urlparse(cfg.get("cloud_base_url", ""))
    loopback_cloud = cfg.get("cloud_base_url", "").rstrip("/") in (
        "http://127.0.0.1:18095", "http://localhost:18095",
        "http://127.0.0.1:8095", "http://localhost:8095")
    if (cloud.scheme != "https" and not loopback_cloud) or not cloud.netloc or cloud.username or cloud.password or cloud.query or cloud.fragment or cloud.path not in ("", "/"):
        raise ValueError("cloud_base_url must be HTTPS or an approved local VPS platform listener")
    if not cfg.get("gateway_id") or len(cfg["gateway_id"]) > 80:
        raise ValueError("gateway_id required (maximum 80 characters)")
    if not isinstance(cfg.get("bindings"), list):
        raise ValueError("bindings must be an array")
    used, identifiers = set(), set()
    for b in cfg["bindings"]:
        key = (b.get("reservoir_id"), b.get("kind"))
        if key[0] not in ("R3", "R6") or key[1] not in ("level", "flow") or key in used:
            raise ValueError("one level and one flow binding allowed per R3/R6 reservoir")
        if not isinstance(b.get("sensor_id"), str) or not isinstance(b.get("device_id"), str) or not b["device_id"]:
            raise ValueError("sensor_id and device_id required")
        if not b["sensor_id"] or b["sensor_id"] in identifiers:
            raise ValueError("unique sensor_id and device_id required")
        if not isinstance(b["sensor_id"], str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,119}", b["sensor_id"]):
            raise ValueError("invalid sensor_id")
        if b.get("positive_total_unit") not in (None, "m3", "L"):
            raise ValueError("positive_total_unit must be null, m3 or L")
        if key[1] == "flow" and b.get("positive_total_unit") and not b.get("meter_epoch"):
            raise ValueError("meter_epoch required when forwarding cumulative totals")
        used.add(key)
        identifiers.add(b["sensor_id"])
    for key, default, low, high in (("poll_seconds", 30, 5, 3600), ("max_sample_age_seconds", 900, 30, 86400),
                                  ("max_queue_rows", 100000, 10, 2000000)):
        cfg[key] = int(cfg.get(key, default))
        if not low <= cfg[key] <= high:
            raise ValueError("invalid " + key)
    return cfg


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # Do not forward either API credential to a redirected host.
        return None


class HTTP:
    def __init__(self):
        self.opener = build_opener(NoRedirect())
        self.console_opener = build_opener(ProxyHandler({}), NoRedirect())

    def call(self, url, token, body=None, console=False):
        headers = {"Authorization" if console else "X-Gateway-Token": "Bearer " + token if console else token}
        if console:
            allowed = {base + "/v1/" + endpoint
                       for base in ("http://127.0.0.1:47391", "http://localhost:47391",
                                    "http://127.0.0.1:47392", "http://localhost:47392")
                       for endpoint in ("status", "sensors", "nodes")}
            if body is not None or url not in allowed:
                raise ValueError("read-only console endpoint required")
            headers["Host"] = "127.0.0.1:47391"
        data = None
        if body is not None:
            headers["Content-Type"] = "application/json"
            data = json.dumps(body, allow_nan=False).encode("utf-8")
        req = Request(url, data=data, headers=headers)
        loopback = urlparse(url).hostname in ("127.0.0.1", "localhost")
        with (self.console_opener if console or loopback else self.opener).open(req, timeout=20) as response:
            return json.load(response)


class Outbox:
    def __init__(self, path, limit=100000):
        self.db = sqlite3.connect(path)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=FULL")
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS outbox(
                id INTEGER PRIMARY KEY, sample_key TEXT UNIQUE, sensor_id TEXT,
                completed_at TEXT, body TEXT, state TEXT DEFAULT 'pending', error TEXT);
            CREATE TABLE IF NOT EXISTS checkpoint(sensor_id TEXT PRIMARY KEY, completed_at TEXT);
        """)
        self.db.commit()
        self.limit = limit

    def enqueue(self, sensor_id, completed_at, body):
        sample_key = sensor_id + ":" + completed_at
        old = self.db.execute("SELECT completed_at FROM checkpoint WHERE sensor_id=?", (sensor_id,)).fetchone()
        if old and completed_at <= old[0]:
            return False
        if self.db.execute("SELECT 1 FROM outbox WHERE sample_key=?", (sample_key,)).fetchone():
            return False
        if self.db.execute("SELECT COUNT(*) FROM outbox").fetchone()[0] >= self.limit:
            raise RuntimeError("outbox full; no new sample checkpoint committed")
        with self.db:
            self.db.execute("INSERT INTO outbox(sample_key,sensor_id,completed_at,body) VALUES(?,?,?,?)",
                            (sample_key, sensor_id, completed_at, json.dumps(body, allow_nan=False)))
            self.db.execute("INSERT INTO checkpoint VALUES(?,?) ON CONFLICT(sensor_id) DO UPDATE SET completed_at=excluded.completed_at",
                            (sensor_id, completed_at))
        return True

    def pending(self):
        return self.db.execute("SELECT COUNT(*) FROM outbox WHERE state='pending'").fetchone()[0]

    def blocked(self):
        return self.db.execute("SELECT COUNT(*) FROM outbox WHERE state='blocked'").fetchone()[0]

    def flush(self, http, base_url, token, batch_limit=100):
        sent = 0
        for row in self.db.execute("SELECT id,body FROM outbox WHERE state='pending' ORDER BY id LIMIT ?", (batch_limit,)).fetchall():
            try:
                result = http.call(base_url.rstrip("/") + "/api/v1/telemetry", token, json.loads(row[1]))
                if result.get("ok") is not True or result.get("accepted") != 1:
                    raise ValueError("platform did not acknowledge the record")
            except HTTPError as error:
                # Auth/server failures remain pending. Invalid records are retained
                # for operator review, so one record cannot block every later one.
                if error.code in (400, 404, 409, 413, 422):
                    with self.db:
                        self.db.execute("UPDATE outbox SET state='blocked',error=? WHERE id=?", ("HTTP " + str(error.code), row[0]))
                    continue
                LOG.warning("upload deferred (HTTP %s)", error.code)
                break
            except (OSError, URLError, ValueError, TimeoutError):
                LOG.warning("upload deferred; retained in durable outbox")
                break
            with self.db:
                self.db.execute("DELETE FROM outbox WHERE id=?", (row[0],))
            sent += 1
        return sent


def convert_sensor(sensor, binding, cfg, now=None):
    """Return (record, health). Unknown totals are omitted, never guessed."""
    now = now or datetime.now(timezone.utc)
    health = {"sensor_id": binding["sensor_id"], "device_id": binding["device_id"],
              "reservoir_id": binding["reservoir_id"], "kind": binding["kind"], "state": "missing",
              "completed_at": None, "failure_at": None, "reason": None}
    if sensor is None:
        return None, health
    health["node_num"] = sensor.get("node_num")
    if binding.get("node_num") is not None and sensor.get("node_num") != binding["node_num"]:
        health.update(state="invalid", reason="node_binding_mismatch")
        return None, health
    live = sensor.get("live") or {}
    failure = sensor.get("failure") or {}
    try:
        if failure.get("kind") == "live":
            health["failure_at"] = stamp(failure["failed_at"])
        if not live or live.get("kind") != "live":
            health.update(state="failed" if health["failure_at"] else "missing", reason=failure.get("reason"))
            return None, health
        completed = stamp(live["completed_at"])
        health["completed_at"] = completed
        if health["failure_at"] and health["failure_at"] >= completed:
            health.update(state="failed", reason=failure.get("reason"))
            return None, health
        age = (now - datetime.fromisoformat(completed)).total_seconds()
        if age < -60 or age > cfg["max_sample_age_seconds"]:
            health.update(state="stale", reason="sample_timestamp_out_of_range")
            return None, health
        values = live["values"]
        record = {"device_id": binding["device_id"], "reservoir_id": binding["reservoir_id"], "recorded_at": completed}
        if binding["kind"] == "level":
            if sensor.get("model") != "ultrasonic_level" or values.get("values") != "level_live":
                raise ValueError("unexpected level model")
            level = number(values["level_m"]) * 1000
            if level < 0:
                raise ValueError("negative water level")
            record["level"] = {"water_level_mm": round(level, 3), "quality": "good"}
            if values.get("space_m") is not None:
                distance = number(values["space_m"]) * 1000
                if distance < 0:
                    raise ValueError("negative distance")
                record["level"]["distance_mm"] = round(distance, 3)
        else:
            if sensor.get("model") != "water_meter" or values.get("values") != "water_live":
                raise ValueError("unexpected flow model")
            flow = {"flow_rate_m3h": number(values["flow_m3_per_h"]), "quality": "good",
                    "meter_id": binding["sensor_id"], "counter_epoch": binding.get("meter_epoch", "unconfirmed")}
            raw_total = values.get("positive_total")
            unit = binding.get("positive_total_unit")
            if isinstance(raw_total, dict):
                reported_unit = raw_total.get("unit")
                if reported_unit is not None and reported_unit not in ("m3", "L"):
                    raise ValueError("unknown cumulative volume unit")
                if reported_unit in ("m3", "L"):
                    if unit and unit != reported_unit:
                        raise ValueError("cumulative volume unit mismatch")
                    unit = reported_unit
                raw_total = raw_total.get("value")
            if unit and raw_total is not None:
                total = number(raw_total)
                if total < 0:
                    raise ValueError("negative total")
                flow["total_forward_m3"] = total * (0.001 if unit == "L" else 1)
            record["flow"] = flow
        health["state"] = "good"
        return record, health
    except (ValueError, TypeError, KeyError, OverflowError):
        health.update(state="invalid", reason="invalid_sample")
        return None, health


def make_records(snapshot, cfg, now=None):
    sensors = snapshot.get("sensors", [])
    by_id = {s["sensor_id"]: s for s in sensors}
    records, health = [], []
    for binding in cfg["bindings"]:
        record, state = convert_sensor(by_id.get(binding["sensor_id"]), binding, cfg, now)
        health.append(state)
        if record:
            records.append((binding["sensor_id"], {"gateway_id": cfg["gateway_id"], "records": [record]}))
    return records, health


def node_health(snapshot, cfg):
    mapped = {b["sensor_id"]: b for b in cfg["bindings"]}
    lookup = {s["node_num"]: mapped[s["sensor_id"]] for s in snapshot.get("sensors", []) if s.get("sensor_id") in mapped}
    result = []
    for node in snapshot.get("nodes", []):
        b = lookup.get(node["node_num"])
        if not b:
            continue
        last = None
        try:
            if node.get("heard_age_s") is not None and node.get("observed_at"):
                last = stamp((datetime.fromisoformat(stamp(node["observed_at"])) - timedelta(seconds=number(node["heard_age_s"]))).isoformat())
        except (ValueError, TypeError):
            pass
        result.append({"device_id": b["device_id"], "reservoir_id": b["reservoir_id"], "node_num": node["node_num"],
                       "last_heard_at": last, "snr_db": node.get("snr_db"), "hops_away": node.get("hops_away")})
    return result


def read_token(cfg):
    path = Path(cfg["console_token_file"]).expanduser()
    if not path.is_absolute():
        path = Path(cfg["_dir"]) / path
    token = path.read_text(encoding="utf-8").strip()
    if len(token) != 64 or any(c not in "0123456789abcdef" for c in token):
        raise ValueError("console token file must contain 64 lowercase hexadecimal digits")
    return token


def snapshot_console(http, cfg, token):
    base = cfg["console_base_url"]
    status = http.call(base + "/v1/status", token, console=True)
    if status.get("connection_state") != "ready" or status.get("mode") != "base":
        return {"status": status, "sensors": [], "nodes": []}
    return {"status": status, "sensors": http.call(base + "/v1/sensors", token, console=True),
            "nodes": http.call(base + "/v1/nodes", token, console=True)}


def run_cycle(cfg, box, http, console_token, cloud_token):
    sent = box.flush(http, cfg["cloud_base_url"], cloud_token)
    snapshot = {"status": {"connection_state": "fault", "mode": None}, "sensors": [], "nodes": []}
    try:
        snapshot = snapshot_console(http, cfg, console_token)
    except (OSError, URLError, ValueError, TimeoutError):
        LOG.warning("console unavailable; no synthetic sample created")
    records, health = make_records(snapshot, cfg)
    for sensor_id, body in records:
        box.enqueue(sensor_id, body["records"][0]["recorded_at"], body)
    sent += box.flush(http, cfg["cloud_base_url"], cloud_token)
    heartbeat = {"gateway_id": cfg["gateway_id"], "reported_at": stamp(), "status": snapshot["status"],
                 "pending_uploads": box.pending(), "blocked_uploads": box.blocked(), "nodes": node_health(snapshot, cfg), "sensors": health}
    try:
        http.call(cfg["cloud_base_url"].rstrip("/") + "/api/v1/mesh/heartbeat", cloud_token, heartbeat)
    except (OSError, URLError, ValueError, TimeoutError):
        LOG.warning("gateway heartbeat deferred (heartbeats are not replayed)")
    LOG.info("cycle: uploaded=%s pending=%s blocked=%s sensor_states=%s", sent, box.pending(), box.blocked(), [s["state"] for s in health])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", required=True)
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--inspect", action="store_true", help="Read local API only; no upload or outbox")
    parser.add_argument("--check-config", action="store_true")
    parser.add_argument("--dry-run", action="store_true", help="Print converted records; no database writes or upload")
    parser.add_argument("--snapshot", help="Offline JSON snapshot; requires --dry-run")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    cfg = load_config(args.config)
    if args.snapshot and not args.dry_run:
        parser.error("--snapshot requires --dry-run")
    if args.check_config:
        print(json.dumps({"ok": True, "bindings": len(cfg["bindings"]), "totals_unconfirmed": [b["sensor_id"] for b in cfg["bindings"] if b["kind"] == "flow" and not b.get("positive_total_unit")]}, indent=2))
        return
    if not args.inspect and not cfg["bindings"]:
        parser.error("configure actual sensor bindings before running")
    http = HTTP()
    token = None if args.snapshot else read_token(cfg)
    if args.inspect or args.dry_run:
        snap = json.loads(Path(args.snapshot).read_text(encoding="utf-8")) if args.snapshot else snapshot_console(http, cfg, token)
        if args.inspect:
            print(json.dumps(snap, ensure_ascii=False, indent=2))
        else:
            records, health = make_records(snap, cfg)
            print(json.dumps({"records": records, "sensors": health}, ensure_ascii=False, indent=2))
        return
    cloud_token = os.environ.get(cfg.get("gateway_token_env", "KFBG_GATEWAY_TOKEN"), "")
    if not cloud_token:
        parser.error("gateway token environment variable is empty")
    box = Outbox(Path(cfg["_dir"]) / cfg.get("outbox_file", "mesh-outbox.sqlite"), cfg["max_queue_rows"])
    try:
        while True:
            started = time.monotonic()
            run_cycle(cfg, box, http, token, cloud_token)
            if args.once:
                break
            time.sleep(max(1, cfg["poll_seconds"] - (time.monotonic() - started)))
    finally:
        box.db.close()


if __name__ == "__main__":
    main()
