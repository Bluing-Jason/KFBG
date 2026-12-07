import copy
import json
import unittest
from datetime import timedelta

from test_status import NOW, snapshot
import lora_status as state


def node(**extra):
    return dict(node_num=1, alias='Node 1', role='node', observed_at=state.stamp(NOW),
                heard_age_s=10, battery_mv=3679, usb_power=False, battery_age_s=640, **extra)


class BatteryTests(unittest.TestCase):
    def view(self, raw=None):
        snap = snapshot()
        snap['endpoints']['nodes']['data'] = state.sanitize('nodes', [raw or node()])
        return snap, state.public_status(snap, NOW)['nodes'][0]

    def test_voltage_usb_and_independent_receive_time(self):
        _, row = self.view()
        self.assertEqual(row['battery_mv'], 3679)
        self.assertIs(row['usb_power'], False)
        self.assertEqual(row['battery_received_at'], state.stamp(NOW-timedelta(seconds=640)))
        self.assertEqual(row['last_heard_at'], state.stamp(NOW-timedelta(seconds=10)))
        self.assertEqual(row['battery_state'], 'reported')
        self.assertNotIn('battery_percent', row)
        self.assertNotIn('charging', row)

    def test_refetch_cached_reading_does_not_renew_battery_time(self):
        raw=node(); first=state.sanitize('nodes',[raw])[0]
        raw.update(observed_at=state.stamp(NOW+timedelta(seconds=50)),battery_age_s=690)
        second=state.sanitize('nodes',[raw])[0]
        self.assertEqual(first['battery_received_at'],second['battery_received_at'])

    def test_invalid_voltages_are_not_coerced_or_clamped(self):
        for bad in [-1,32768,3.679,'3679',True,None,float('nan'),float('inf')]:
            with self.subTest(value=bad):
                raw=node();raw['battery_mv']=bad
                self.assertIsNone(self.view(raw)[1]['battery_mv'])

    def test_valid_zero_and_usb_true_are_preserved(self):
        raw=node();raw.update(battery_mv=0,usb_power=True)
        _,row=self.view(raw)
        self.assertEqual(row['battery_mv'],0)
        self.assertIs(row['usb_power'],True)

    def test_missing_fields_on_old_firmware_remain_missing(self):
        raw={'node_num':2,'alias':'Old firmware'}
        _,row=self.view(raw)
        self.assertIsNone(row['battery_mv'])
        self.assertIsNone(row['usb_power'])
        self.assertEqual(row['battery_state'],'missing')

    def test_invalid_age_usb_and_unknown_time(self):
        for bad in [True,-1,1.5,'10',None,31536001]:
            raw=node();raw.update(battery_age_s=bad,usb_power=1)
            _,row=self.view(raw)
            self.assertIsNone(row['usb_power'])
            self.assertIsNone(row['battery_received_at'])
            self.assertEqual(row['battery_state'],'time_unknown')

    def test_old_battery_does_not_renew_on_recent_node_contact(self):
        raw=node();raw['battery_age_s']=4000
        _,row=self.view(raw)
        self.assertEqual(row['connection_state'],'online')
        self.assertEqual(row['battery_state'],'last_known')

    def test_stale_monitor_failed_nodes_and_base_loss_keep_last_known(self):
        snap,row=self.view()
        for changed in ['monitor','nodes','base']:
            x=copy.deepcopy(snap)
            if changed=='monitor':x['checked_at']=state.stamp(NOW-timedelta(seconds=60))
            elif changed=='nodes':x['endpoints']['nodes']['ok']=False
            else:x['endpoints']['status']['data']['connection_state']='disconnected'
            result=state.public_status(x,NOW)['nodes'][0]
            self.assertEqual(result['battery_mv'],3679)
            self.assertEqual(result['battery_state'],'last_known')
            self.assertEqual(result['connection_state'],'unknown')

    def test_future_report_is_not_a_measurement(self):
        raw=node();raw.update(observed_at=state.stamp(NOW+timedelta(minutes=10)),battery_age_s=0)
        _,row=self.view(raw)
        self.assertIsNone(row['battery_mv'])
        self.assertIsNone(row['usb_power'])
        self.assertEqual(row['battery_state'],'missing')

    def test_allowlist_excludes_raw_keys_and_payload(self):
        raw=node();raw.update(private_key='DO_NOT_EXPOSE',token='DO_NOT_EXPOSE',raw_payload='DO_NOT_EXPOSE')
        snap,row=self.view(raw)
        self.assertNotIn('DO_NOT_EXPOSE',json.dumps(snap))


if __name__=='__main__':unittest.main()
