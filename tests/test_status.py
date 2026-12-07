import copy
import importlib.util
import json
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.error import HTTPError, URLError

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "platform"))
import lora_status as state
sys.path.insert(0, str(ROOT / "monitor"))
import lora_monitor as monitor

NOW = datetime.now(timezone.utc)


def snapshot():
    data = {
        "status": {"connection_state": "ready", "mode": "base", "device": {"alias": "base"}},
        "sensors": [{"sensor_id": "sensor-flow", "name": "node_1 Water meter", "model": "water_meter", "node_num": 1,
                     "live": {"kind": "live", "completed_at": state.stamp(NOW - timedelta(seconds=20))}, "failure": None},
                    {"sensor_id": "sensor-level", "name": "node_2", "model": "ultrasonic_level", "node_num": 2,
                     "live": {"kind": "live", "completed_at": state.stamp(NOW - timedelta(days=1))},
                     "failure": {"kind": "live", "reason": "timeout", "failed_at": state.stamp(NOW - timedelta(minutes=2))}}],
        "nodes": [{"node_num": 1, "alias": "node_1", "heard_age_s": None, "observed_at": state.stamp(NOW)}]}
    return {"version": 1, "checked_at": state.stamp(NOW), "last_base_connected_at": state.stamp(NOW),
            "endpoints": {k: {"ok": True, "last_success_at": state.stamp(NOW), "error": None, "data": state.sanitize(k, v)}
                          for k, v in data.items()}}


class StatusTests(unittest.TestCase):
    def test_current_base_and_sensor_success_are_independent(self):
        view = state.public_status(snapshot(), NOW)
        self.assertTrue(view["base"]["connected"])
        self.assertEqual([s["state"] for s in view["sensors"]], ["good", "failed"])
        self.assertIsNone(view["sensors"][0]["last_heard_at"])

    def test_cached_old_read_does_not_become_fresh_when_polled(self):
        snap = snapshot()
        sensor = snap["endpoints"]["sensors"]["data"][0]
        sensor["completed_at"] = state.stamp(NOW - timedelta(days=1))
        view = state.public_status(snap, NOW)
        self.assertEqual(view["sensors"][0]["state"], "stale")
        self.assertEqual(view["sensors"][0]["last_success_at"], sensor["completed_at"])

    def test_old_failure_does_not_override_newer_recovery(self):
        snap = snapshot()
        sensor = snap["endpoints"]["sensors"]["data"][1]
        sensor["completed_at"] = state.stamp(NOW - timedelta(seconds=5))
        view = state.public_status(snap, NOW)
        self.assertEqual(view["sensors"][1]["state"], "good")
        self.assertIsNotNone(view["sensors"][1]["last_failure_at"])

    def test_monitor_stop_expires_base_and_sensor_health(self):
        view = state.public_status(snapshot(), NOW + timedelta(seconds=91))
        self.assertFalse(view["monitor"]["online"])
        self.assertFalse(view["api"]["reachable"])
        self.assertFalse(view["base"]["connected"])
        self.assertTrue(all(s["state"] == "monitor_stale" for s in view["sensors"]))

    def test_usb_disconnection_does_not_show_healthy_sensors(self):
        snap = snapshot()
        snap["endpoints"]["status"]["data"]["connection_state"] = "no_device"
        view = state.public_status(snap, NOW)
        self.assertTrue(view["api"]["reachable"])
        self.assertFalse(view["base"]["connected"])
        self.assertEqual(view["sensors"][0]["state"], "base_unavailable")

    def test_sensor_endpoint_failure_is_not_a_successful_read(self):
        snap = snapshot()
        snap["endpoints"]["sensors"].update(ok=False, error="http_500")
        view = state.public_status(snap, NOW)
        self.assertTrue(view["base"]["connected"])
        self.assertFalse(view["sensors_query"]["ok"])
        self.assertEqual(view["sensors"][0]["state"], "query_failed")

    def test_future_device_time_cannot_show_healthy(self):
        snap = snapshot()
        snap["endpoints"]["sensors"]["data"][0]["completed_at"] = state.stamp(NOW + timedelta(hours=1))
        self.assertEqual(state.public_status(snap, NOW)["sensors"][0]["state"], "invalid_time")

    def test_auth_failure_retains_history_without_refreshing_success(self):
        old = snapshot()
        def reject(endpoint):
            raise HTTPError("http://127.0.0.1:47391/v1/" + endpoint, 401, "unauthorized", {}, None)
        polled = monitor.poll(old, reject)
        view = state.public_status(polled)
        self.assertFalse(view["base"]["connected"])
        self.assertEqual(view["api"]["error"], "http_401")
        self.assertEqual(view["sensors"][0]["last_success_at"], old["endpoints"]["sensors"]["data"][0]["completed_at"])
        self.assertEqual(view["api"]["last_success_at"], old["endpoints"]["status"]["last_success_at"])
        self.assertEqual(len(view["sensors"]), 2)

    def test_allowlist_drops_secrets_and_raw_payloads(self):
        secret = "do-not-publish-test-secret"
        raw = {"sensor_id": "sensor-1", "token": secret, "name": "test", "model": "water_meter",
               "live": {"kind": "live", "completed_at": state.stamp(NOW), "exchanges": [{"response_hex": secret}]},
               "failure": None}
        self.assertNotIn(secret, json.dumps(state.sanitize("sensors", [raw])))
        self.assertNotIn(secret, json.dumps(state.sanitize("status", {"connection_state": "ready", "token": secret})))

    def test_missing_or_corrupt_snapshot_is_unknown(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "state.json"
            self.assertFalse(state.load_status(path)["base"]["connected"])
            path.write_text("{broken", encoding="utf-8")
            self.assertFalse(state.load_status(path)["monitor"]["online"])


class APITests(unittest.TestCase):
    def test_sos_selection_requires_admin_and_changes_display_only(self):
        import asyncio
        import httpx
        from unittest.mock import patch
        from test_sos import with_button
        self.snapshot.write_text(json.dumps(with_button()), encoding='utf-8')
        async def check():
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app.app), base_url='http://test') as client:
                self.assertEqual((await client.put('/api/v1/sos/settings',json={'button_ids':[]})).status_code,401)
                client.cookies.set('kfbg_session',self.app.make_token('viewer@example.invalid'))
                self.assertEqual((await client.put('/api/v1/sos/settings',json={'button_ids':[]})).status_code,403)
                with patch.object(self.app,'get_role',return_value='admin'):
                    for ids in [['not-a-button'],['button-node-1','button-node-1'],[True],None]:
                        self.assertEqual((await client.put('/api/v1/sos/settings',json={'button_ids':ids})).status_code,400)
                    r=await client.put('/api/v1/sos/settings',json={'button_ids':['button-node-1']})
                    self.assertEqual(r.status_code,200)
                    self.assertEqual((await client.get('/api/v1/sos/settings')).json()['button_ids'],['button-node-1'])
                    self.assertTrue((await client.get('/api/v1/lora/status')).json()['buttons'][0]['sos_enabled'])
                    # A new button is not implicitly designated as SOS.
                    x=with_button();new=dict(x['endpoints']['buttons']['data'][0],button_id='new-input')
                    x['endpoints']['buttons']['data'].append(new);self.snapshot.write_text(json.dumps(x),encoding='utf8')
                    self.assertFalse((await client.get('/api/v1/lora/status')).json()['buttons'][1]['sos_enabled'])
                    self.assertEqual((await client.put('/api/v1/sos/settings',json={'button_ids':[]})).status_code,200)
                    self.assertFalse((await client.get('/api/v1/lora/status')).json()['buttons'][0]['sos_enabled'])
        asyncio.run(check())

    @classmethod
    def setUpClass(cls):
        cls.folder = tempfile.TemporaryDirectory()
        base = Path(cls.folder.name)
        import shutil
        for name in ("app.py", "db.py", "mesh_support.py", "lora_status.py", "availability.py"):
            shutil.copy2(ROOT / "platform" / name, base / name)
        shutil.copytree(ROOT / "platform" / "static", base / "static")
        (base / "config.yaml").write_text("secret_key: status-test-secret\ngateway_token: test-gateway-token\n", encoding="utf-8")
        sys.path.insert(0, str(base))
        import app
        cls.app = app
        cls.snapshot = base / "snapshot.json"
        app.LORA_STATUS_PATH = str(cls.snapshot)

    @classmethod
    def tearDownClass(cls):
        for name in ("app", "db", "mesh_support"):
            sys.modules.pop(name, None)
        sys.path.remove(cls.folder.name)
        cls.folder.cleanup()

    def test_status_requires_login_and_response_is_not_cached(self):
        self.snapshot.write_text(json.dumps(snapshot()), encoding="utf-8")
        import asyncio
        import httpx
        async def check():
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app.app), base_url="http://test") as client:
                self.assertEqual((await client.get("/api/v1/lora/status")).status_code, 401)
                client.cookies.set("kfbg_session", self.app.make_token("viewer@example.invalid"))
                response = await client.get("/api/v1/lora/status")
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.headers["cache-control"], "no-store")
                self.assertEqual(len(response.json()["sensors"]), 2)
                self.assertTrue(response.json()["base"]["connected"])
        asyncio.run(check())


if __name__ == "__main__":
    unittest.main()
