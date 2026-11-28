import copy
import json
import sys
import unittest
from datetime import timedelta
from pathlib import Path
from urllib.error import URLError

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_status import NOW, snapshot
import lora_status as state
import lora_monitor as monitor


def button(physical_state="released"):
    return {"button_id": "button-node-1", "node_num": 1, "node_alias": "node_1", "endpoint_id": 22,
            "name": "node_1", "mode": "momentary", "contact": "normally_open", "state": physical_state,
            "triggered": True, "on": True, "press_count": 447,
            "last_press_at": state.stamp(NOW - timedelta(seconds=3)),
            "updated_at": state.stamp(NOW - timedelta(seconds=1)),
            "events": [{"at": state.stamp(NOW - timedelta(seconds=3)), "presses": 1}]}


def with_button(physical_state="released"):
    snap = snapshot()
    snap["endpoints"]["buttons"] = {"ok": True, "error": None, "last_success_at": state.stamp(NOW),
                                    "data": state.sanitize("buttons", [button(physical_state)])}
    return snap


class SOSTests(unittest.TestCase):
    def test_released_with_console_latch_flags_is_standby(self):
        view = state.public_status(with_button(), NOW)
        b = view["buttons"][0]
        self.assertEqual(b["state"], "released")
        self.assertEqual(b["press_count"], 447)
        self.assertNotIn("triggered", b)
        self.assertNotIn("on", b)

    def test_press_then_release_follows_physical_state_without_ack(self):
        snap = with_button("pressed")
        self.assertEqual(state.public_status(snap, NOW)["buttons"][0]["state"], "pressed")
        snap["endpoints"]["buttons"]["data"][0]["state"] = "released"
        self.assertEqual(state.public_status(snap, NOW)["buttons"][0]["state"], "released")
        self.assertEqual(state.public_status(snap, NOW)["buttons"][0]["press_count"], 447)

    def test_quiet_button_keeps_report_without_claiming_recent_contact(self):
        snap = with_button()
        b = snap["endpoints"]["buttons"]["data"][0]
        b["last_press_at"] = state.stamp(NOW - timedelta(hours=1))
        # A settings update is not evidence of radio contact.
        b["updated_at"] = state.stamp(NOW)
        view = state.public_status(snap, NOW)["buttons"][0]
        self.assertEqual(view["state"], "released")
        self.assertFalse(view["contact_recent"])

    def test_disconnect_is_unknown_and_retains_last_pressed_report(self):
        snap = with_button("pressed")
        for mutate in (
            lambda s: s["endpoints"]["buttons"].update(ok=False, error="unreachable"),
            lambda s: s["endpoints"]["status"].update(ok=False, error="http_401"),
            lambda s: s.update(checked_at=state.stamp(NOW - timedelta(seconds=31))),
        ):
            scenario = copy.deepcopy(snap)
            mutate(scenario)
            b = state.public_status(scenario, NOW)["buttons"][0]
            self.assertEqual(b["state"], "unknown")
            self.assertFalse(b["available"])
            self.assertEqual(b["last_reported_state"], "pressed")
            self.assertEqual(len(b["events"]), 1)

    def test_twenty_reports_and_aggregated_press_count_are_preserved(self):
        raw = button()
        raw["events"] = [{"at": state.stamp(NOW - timedelta(seconds=n)), "presses": 2} for n in range(25)]
        clean = state.sanitize("buttons", [raw])[0]
        self.assertEqual(len(clean["events"]), 20)
        self.assertEqual(clean["events"][0]["presses"], 2)
        self.assertEqual(clean["press_count"], 447)
        self.assertEqual(clean["last_press_at"], raw["last_press_at"])

    def test_invalid_counter_is_rejected_and_secrets_are_omitted(self):
        raw = button()
        raw["press_count"] = True
        with self.assertRaises(ValueError):
            state.sanitize("buttons", [raw])
        raw = button()
        raw["token"] = "test-private-value"
        self.assertNotIn("test-private-value", json.dumps(state.sanitize("buttons", [raw])))

    def test_poll_gets_buttons_and_retains_records_on_failure(self):
        snap = with_button()
        calls = []
        def fetch(endpoint):
            calls.append(endpoint)
            if endpoint == "buttons":
                raise URLError("offline")
            return snap["endpoints"][endpoint]["data"]
        polled = monitor.poll(snap, fetch)
        self.assertEqual(calls, ["status", "buttons", "sensors", "nodes"])
        self.assertEqual(polled["endpoints"]["buttons"]["data"], snap["endpoints"]["buttons"]["data"])
        self.assertFalse(polled["endpoints"]["buttons"]["ok"])


if __name__ == "__main__":
    unittest.main()
