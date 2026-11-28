"""Offline tests: real platform handlers, SQLite, bridge conversion and durable retry.

Run from the update folder: python -m unittest discover -s tests -v
Requires the platform's existing fastapi/pyyaml dependencies; no device or network.
"""
import copy
from contextlib import closing
import importlib.util
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.error import HTTPError, URLError

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "platform"))
sys.path.insert(0, str(ROOT / "collector"))
import mesh_bridge as bridge
sys.path.insert(0, str(ROOT))


def inline(coro):
    try:
        coro.send(None)
    except StopIteration as done:
        return done.value
    raise AssertionError("unexpected asynchronous I/O")


class Request:
    def __init__(self, body, token="test-token"):
        self.headers = {"X-Gateway-Token": token}
        self.body = body

    async def json(self):
        return self.body


NOW = datetime.now(timezone.utc)
LEVEL_ID = "7c1e0a52-3f8b-4d6e-9a21-5b0c8d4f2e17"
FLOW_ID = "8c1e0a52-3f8b-4d6e-9a21-5b0c8d4f2e17"


def binding(kind="level"):
    return {"sensor_id": LEVEL_ID if kind == "level" else FLOW_ID, "kind": kind,
            "reservoir_id": "R3", "device_id": "KFBG-R3-NODE01", "positive_total_unit": None}


def sensor(kind="level", when=None):
    return {"sensor_id": LEVEL_ID if kind == "level" else FLOW_ID,
            "model": "ultrasonic_level" if kind == "level" else "water_meter", "node_num": 100,
            "live": {"kind": "live", "completed_at": bridge.stamp((when or NOW).isoformat()),
                     "values": {"values": "level_live", "level_m": 2.46, "space_m": 1.54} if kind == "level" else
                               {"values": "water_live", "flow_m3_per_h": 3.2, "positive_total": 12345.6}},
            "failure": None}


class BridgeTests(unittest.TestCase):
    def setUp(self):
        self.cfg = {"max_sample_age_seconds": 900}

    def test_units_and_original_timestamp(self):
        record, state = bridge.convert_sensor(sensor(), binding(), self.cfg, NOW)
        self.assertEqual(record["level"]["water_level_mm"], 2460)
        self.assertEqual(record["level"]["distance_mm"], 1540)
        self.assertEqual(record["recorded_at"], sensor()["live"]["completed_at"])
        self.assertEqual(state["state"], "good")

    def test_unknown_total_is_omitted_and_litres_are_converted(self):
        b = binding("flow")
        record, _ = bridge.convert_sensor(sensor("flow"), b, self.cfg, NOW)
        self.assertNotIn("total_forward_m3", record["flow"])
        b.update(positive_total_unit="L", meter_epoch="installed-1")
        record, _ = bridge.convert_sensor(sensor("flow"), b, self.cfg, NOW)
        self.assertAlmostEqual(record["flow"]["total_forward_m3"], 12.3456)

    def test_failed_read_does_not_refresh_old_good_read(self):
        s = sensor()
        s["failure"] = {"kind": "live", "reason": "timeout", "failed_at": bridge.stamp((NOW + timedelta(seconds=1)).isoformat())}
        record, state = bridge.convert_sensor(s, binding(), self.cfg, NOW)
        self.assertIsNone(record)
        self.assertEqual(state["state"], "failed")
        s["failure"]["failed_at"] = bridge.stamp((NOW - timedelta(seconds=1)).isoformat())
        self.assertIsNotNone(bridge.convert_sensor(s, binding(), self.cfg, NOW)[0])

    def test_stale_future_invalid_and_misbound_samples_rejected(self):
        for when in (NOW - timedelta(hours=1), NOW + timedelta(hours=1)):
            self.assertIsNone(bridge.convert_sensor(sensor(when=when), binding(), self.cfg, NOW)[0])
        for value in (float("nan"), float("inf"), -1, True, "2.46"):
            s = sensor()
            s["live"]["values"]["level_m"] = value
            self.assertIsNone(bridge.convert_sensor(s, binding(), self.cfg, NOW)[0])
        b = binding()
        b["node_num"] = 101
        self.assertIsNone(bridge.convert_sensor(sensor(), b, self.cfg, NOW)[0])

    def test_node_age_uses_observed_time(self):
        cfg = {"bindings": [binding()]}
        snap = {"sensors": [sensor()], "nodes": [{"node_num": 100, "observed_at": NOW.isoformat(), "heard_age_s": 42, "snr_db": 6.5, "hops_away": 2}]}
        n = bridge.node_health(snap, cfg)[0]
        self.assertEqual(datetime.fromisoformat(n["last_heard_at"]), NOW - timedelta(seconds=42))
        self.assertNotIn("rssi_dbm", n)

    def test_outbox_survives_restart_and_ack_loss(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "queue.sqlite"
            box = bridge.Outbox(path)
            body = {"records": [{"recorded_at": bridge.stamp(NOW.isoformat())}]}
            self.assertTrue(box.enqueue(LEVEL_ID, bridge.stamp(NOW.isoformat()), body))
            class Failure:
                def call(self, *args):
                    raise URLError("offline")
            self.assertEqual(box.flush(Failure(), "https://example.invalid", "fake"), 0)
            box.db.close()
            box = bridge.Outbox(path)
            self.assertEqual(box.pending(), 1)
            self.assertFalse(box.enqueue(LEVEL_ID, bridge.stamp(NOW.isoformat()), body))
            class OK:
                def call(self, *args):
                    return {"ok": True, "accepted": 1}
            self.assertEqual(box.flush(OK(), "https://example.invalid", "fake"), 1)
            self.assertEqual(box.pending(), 0)
            self.assertFalse(box.enqueue(LEVEL_ID, bridge.stamp(NOW.isoformat()), body))
            box.db.close()

    def test_bad_record_retained_and_auth_failure_retried(self):
        with tempfile.TemporaryDirectory() as folder:
            box = bridge.Outbox(Path(folder) / "queue.sqlite")
            box.enqueue(LEVEL_ID, bridge.stamp(NOW.isoformat()), {"records": [{}]})
            class Reject:
                def __init__(self, code): self.code = code
                def call(self, *args): raise HTTPError("https://example.invalid", self.code, "test", {}, None)
            box.flush(Reject(401), "https://example.invalid", "fake")
            self.assertEqual(box.pending(), 1)
            box.flush(Reject(422), "https://example.invalid", "fake")
            self.assertEqual(box.blocked(), 1)
            box.db.close()
