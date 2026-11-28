"""Exercise measurement freshness independently of device connectivity."""
import importlib
import shutil
import sys
import tempfile
import unittest
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'platform'))
import mesh_support as mesh

NOW = datetime.now(timezone.utc)


def sample(value=0.0, age=0, quality='good'):
    return {'flow_rate_m3h': value, 'water_level_mm': value,
            'timestamp_utc': (NOW - timedelta(seconds=age)).isoformat(), 'quality': quality}


class FreshnessTests(unittest.TestCase):
    def test_zero_is_a_successful_recent_flow_reading(self):
        status = mesh.reading_status(sample(0.0), 'flow_rate_m3h', NOW)
        self.assertEqual(status['state'], 'recent')
        self.assertTrue(status['fresh'])
        self.assertEqual(status['age_seconds'], 0)
        self.assertIsNotNone(status['last_read_at'])

    def test_missing_water_with_recent_flow_is_partial(self):
        readings = {'level': mesh.reading_status(None, 'water_level_mm', NOW),
                    'flow': mesh.reading_status(sample(), 'flow_rate_m3h', NOW)}
        self.assertEqual(readings['level']['state'], 'missing')
        self.assertEqual(mesh.reading_summary(readings), 'partial')

    def test_both_recent_measurements_are_complete(self):
        readings = {kind: mesh.reading_status(sample(), field, NOW)
                    for kind, field in [('level', 'water_level_mm'), ('flow', 'flow_rate_m3h')]}
        self.assertEqual(mesh.reading_summary(readings), 'complete')

    def test_freshness_expires_after_fifteen_minutes(self):
        self.assertTrue(mesh.reading_status(sample(age=900), 'flow_rate_m3h', NOW)['fresh'])
        stale = mesh.reading_status(sample(age=901), 'flow_rate_m3h', NOW)
        self.assertEqual(stale['state'], 'stale')
        self.assertIsNotNone(stale['last_read_at'])
        self.assertEqual(mesh.reading_summary({'flow': stale,
                         'level': mesh.reading_status(None, 'water_level_mm', NOW)}), 'stale')

    def test_no_data_is_distinct_from_stale_data(self):
        missing = mesh.reading_status(None, 'flow_rate_m3h', NOW)
        self.assertEqual(mesh.reading_summary({'flow': missing, 'level': missing}), 'missing')
        self.assertIsNone(missing['last_read_at'])

    def test_invalid_and_future_values_never_get_a_green_badge(self):
        for row in [sample(float('nan')), sample(float('inf')), sample(True), sample('0'),
                    sample(quality='bad'), sample(age=-121)]:
            with self.subTest(row=row):
                status = mesh.reading_status(row, 'flow_rate_m3h', NOW)
                self.assertEqual(status['state'], 'invalid')
                self.assertFalse(status['fresh'])


class PayloadTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        base = Path(cls.temp.name)
        for name in ['app.py', 'db.py', 'mesh_support.py', 'lora_status.py', 'availability.py']:
            shutil.copy2(ROOT / 'platform' / name, base / name)
        shutil.copytree(ROOT / 'platform/static', base / 'static')
        (base / 'config.yaml').write_text('secret_key: isolated-test-only\ngateway_token: test-only\n')
        sys.path.insert(0, str(base))
        cls.app = importlib.import_module('app')
        cls.base = base

    @classmethod
    def tearDownClass(cls):
        for name in ['app', 'db', 'lora_status']:
            sys.modules.pop(name, None)
        sys.path.remove(str(cls.base))
        cls.temp.cleanup()

    def setUp(self):
        with closing(self.app.db.conn()) as c, c:
            for table in ['level_readings', 'flow_readings', 'mesh_gateways', 'alerts']:
                c.execute('DELETE FROM ' + table)

    def insert_reading(self, kind, age=0):
        when = (datetime.now(timezone.utc) - timedelta(seconds=age)).isoformat()
        with closing(self.app.db.conn()) as c, c:
            if kind == 'flow':
                c.execute("INSERT INTO flow_readings(timestamp_utc,reservoir_id,flow_rate_m3h,direction) VALUES(?,'R3',0,'stopped')", (when,))
            else:
                c.execute("INSERT INTO level_readings(timestamp_utc,reservoir_id,water_level_mm) VALUES(?,'R3',2460)", (when,))

    def test_real_detail_and_overview_use_flow_even_when_legacy_level_is_offline(self):
        self.insert_reading('flow')
        detail = self.app.api_reservoir('R3', user='test@example.invalid')
        self.assertFalse(detail['online'])  # preserve the old field for existing integrations
        self.assertEqual(detail['data_status'], 'partial')
        self.assertEqual(detail['flow_rate_m3h'], 0)
        self.assertEqual(detail['readings']['flow']['state'], 'recent')
        self.assertEqual(detail['readings']['level']['state'], 'missing')
        self.assertEqual(detail['data_updated_min_ago'], 0)
        overview = self.app.api_overview(user='test@example.invalid')
        r3 = next(row for row in overview['reservoirs'] if row['id'] == 'R3')
        self.assertEqual(r3['readings'], detail['readings'])
        self.assertEqual(r3['data_status'], 'partial')

    def test_complete_stale_and_missing_are_exposed_by_real_handlers(self):
        self.assertEqual(self.app.api_reservoir('R3', user='test')['data_status'], 'missing')
        self.insert_reading('flow', age=901)
        stale = self.app.api_reservoir('R3', user='test')
        self.assertEqual(stale['data_status'], 'stale')
        self.assertEqual(stale['readings']['flow']['state'], 'stale')
        self.insert_reading('flow')
        self.insert_reading('level')
        self.assertEqual(self.app.api_reservoir('R3', user='test')['data_status'], 'complete')


if __name__ == '__main__':
    unittest.main()
