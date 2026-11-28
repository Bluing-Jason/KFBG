import copy
import importlib
import io
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'platform'))
import availability as a
import lora_status

NOW=1794916800.


def snapshot(now=NOW,heard=None,success=None,failure=None):
    endpoints={k:{'ok':True,'last_success_at':a.iso(now),'data':[]} for k in ('status','nodes','sensors','buttons')}
    endpoints['status']['data']={'connection_state':'ready','mode':'base'}
    endpoints['nodes']['data']=[{'node_num':1,'alias':'Node test','role':'node','last_heard_at':a.iso(now if heard is None else heard)},
                                {'node_num':2,'alias':None,'role':'relay','last_heard_at':None}]
    endpoints['sensors']['data']=[{'sensor_id':'level','name':'Level test','model':'ultrasonic_level','node_num':1,
       'completed_at':a.iso(now if success is None else success),'failed_at':a.iso(failure)}]
    endpoints['buttons']['data']=[{'button_id':'sos','name':'SOS','node_num':1,'state':'released','last_press_at':None}]
    return {'checked_at':a.iso(now),'endpoints':endpoints}


class AvailabilityTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.db=str(Path(self.tmp.name)/'availability.db');a.initialize(self.db)
    def tearDown(self):self.tmp.cleanup()
    def tick(self,s=None,t=NOW):a.tick(s or snapshot(t),self.db,t)
    def status(self,t=NOW):return {r['key']:r for r in a.status(self.db,t)['devices']}
    def report(self,t=NOW+10,start=NOW-10,end=NOW+86400,**kw):return a.report(start,end,path=self.db,now=t,**kw)
    def broken(self,t):return snapshot(t,heard=t,success=NOW-1000,failure=NOW-1)

    def test_initial_inventory_and_roles_without_false_history(self):
        self.tick();d=self.status();self.assertEqual(len(d),5)
        self.assertEqual(d['node:2']['kind'],'relay');self.assertEqual(d['node:2']['state'],'unknown')
        self.assertEqual(d['button:sos']['state'],'online');self.assertEqual(self.report()['total'],0)

    def test_unknown_interval_old_contact_never_becomes_offline(self):
        self.tick(snapshot(heard=NOW-2000,success=NOW-2000))
        d=self.status();self.assertEqual(d['node:1']['state'],'unknown')
        self.assertEqual(d['node:1']['reason'],'heartbeat_unconfigured')
        self.assertIsNone(d['node:1']['offline_after_seconds'])
        self.assertEqual(self.report(kind='node')['total'],0)

    def test_null_receive_record_after_reboot_is_unknown(self):
        self.tick();s=snapshot(NOW+5,success=NOW-2000);s['endpoints']['nodes']['data'][0]['last_heard_at']=None
        self.tick(s,NOW+5);self.assertEqual(self.status(NOW+5)['node:1']['reason'],'heartbeat_unconfigured')

    def test_configured_node_timeout_and_new_contact_recovers(self):
        self.tick();a.set_policy('node:1',60,'admin',self.db,NOW+1)
        for t in range(5,71,5):self.tick(snapshot(NOW+t,heard=NOW,success=NOW),NOW+t)
        self.assertEqual(self.status(NOW+70)['node:1']['state'],'offline')
        self.tick(snapshot(NOW+75),NOW+75);r=self.report(t=NOW+75,kind='node')['rows'][0]
        self.assertEqual(r['status'],'recovered');self.assertEqual(r['confirmed_offline_seconds'],10)

    def test_first_failed_reading_starts_now_not_at_historical_failure(self):
        self.tick(self.broken(NOW));r=self.report()['rows'][0]
        self.assertEqual(r['offline_at'],a.iso(NOW));self.assertEqual(r['kind'],'level')
        self.assertIsNone(r['recovered_at']);self.assertEqual(r['reason'],'reading_failed')

    def test_fresh_success_supersedes_old_failure(self):
        self.tick(snapshot(success=NOW,failure=NOW-10));self.assertEqual(self.status()['sensor:level']['state'],'online')
        self.assertEqual(self.report()['total'],0)

    def test_base_failure_does_not_cascade_to_devices(self):
        self.tick()
        for dt in (5,10,15,20):
            s=snapshot(NOW+dt);s['endpoints']['status'].update(ok=False,error='unreachable')
            self.tick(s,NOW+dt)
        d=self.status(NOW+20);self.assertEqual(d['base']['state'],'offline')
        self.assertTrue(all(v['state']=='unknown' for k,v in d.items() if k!='base'))
        self.assertEqual(self.report(t=NOW+20)['total'],1)
        self.tick(snapshot(NOW+25),NOW+25)
        self.assertEqual(self.report(t=NOW+25)['rows'][0]['status'],'recovered')

    def test_authentication_error_is_unknown_not_base_offline(self):
        for dt in range(0,30,5):
            s=snapshot(NOW+dt);s['endpoints']['status'].update(ok=False,error='http_401')
            self.tick(s,NOW+dt)
        self.assertEqual(self.status(NOW+25)['base']['reason'],'configuration');self.assertEqual(self.report()['total'],0)

    def test_old_endpoint_success_cannot_be_refreshed_by_button_event(self):
        self.tick();s=snapshot(NOW+35);s['endpoints']['nodes']['last_success_at']=a.iso(NOW)
        self.tick(s,NOW+35);self.assertEqual(self.status(NOW+35)['node:1']['state'],'unknown')

    def test_stale_monitor_marks_all_unknown(self):
        self.tick(snapshot(),NOW+40)
        self.assertTrue(all(r['state']=='unknown' for r in self.status(NOW+40).values()))
        self.assertEqual(self.report()['total'],0)

    def test_no_press_does_not_make_sos_offline(self):
        self.tick();self.assertEqual(self.status()['button:sos']['state'],'online')
        self.assertIn('未能自檢',self.status()['button:sos']['reason_zh'])
        self.assertEqual(self.report(kind='button')['total'],0)

    def test_gap_is_excluded_from_observed_duration(self):
        self.tick(self.broken(NOW));self.tick(self.broken(NOW+5),NOW+5)
        self.tick(self.broken(NOW+100),NOW+100);self.tick(snapshot(NOW+105),NOW+105)
        r=self.report(t=NOW+105)['rows'][0]
        self.assertEqual(r['confirmed_offline_seconds'],10);self.assertEqual(r['elapsed_seconds'],105)
        self.assertTrue(r['uncertain']);self.assertEqual(r['status'],'recovered')

    def test_base_loss_unknown_segment_is_excluded(self):
        self.tick(self.broken(NOW));self.tick(self.broken(NOW+5),NOW+5)
        for dt in (10,15,20):
            s=self.broken(NOW+dt);s['endpoints']['status']['ok']=False;self.tick(s,NOW+dt)
        self.tick(snapshot(NOW+25),NOW+25)
        r=self.report(t=NOW+25,kind='level')['rows'][0]
        self.assertEqual(r['confirmed_offline_seconds'],10);self.assertTrue(r['uncertain'])

    def test_stale_recorder_does_not_claim_unobserved_offline_duration(self):
        self.tick(self.broken(NOW));self.tick(self.broken(NOW+5),NOW+5)
        r=self.report(t=NOW+100)['rows'][0]
        self.assertEqual(r['confirmed_offline_seconds'],5);self.assertTrue(r['uncertain'])
        self.assertTrue(all(v['state']=='unknown' for v in self.status(NOW+100).values()))

    def test_range_summary_clips_overlapping_outage(self):
        self.tick(self.broken(NOW))
        for dt in (5,10,15,20):self.tick(self.broken(NOW+dt),NOW+dt)
        r=self.report(t=NOW+20,start=NOW+5,end=NOW+15)
        self.assertEqual(r['total'],1);self.assertEqual(r['summary']['confirmed_offline_seconds'],10)
        self.assertEqual(r['rows'][0]['confirmed_offline_seconds'],20)

    def test_policy_change_is_not_recorded_as_recovery(self):
        self.tick();a.set_policy('node:1',60,'admin',self.db,NOW+1)
        for dt in range(5,71,5):self.tick(snapshot(NOW+dt,heard=NOW,success=NOW),NOW+dt)
        a.set_policy('node:1',None,'admin',self.db,NOW+71)
        r=self.report(t=NOW+71,kind='node')['rows'][0]
        self.assertEqual(r['status'],'ended');self.assertEqual(r['end_reason'],'policy_changed')
        self.assertIsNone(r['recovered_at'])
        with a.connect(self.db,True) as c:self.assertEqual(c.execute('SELECT COUNT(*) FROM policy_audit').fetchone()[0],2)

    def test_missing_from_inventory_is_not_a_recovery_or_offline(self):
        self.tick(self.broken(NOW));s=snapshot(NOW+5);s['endpoints']['sensors']['data']=[];self.tick(s,NOW+5)
        self.assertEqual(self.status(NOW+5)['sensor:level']['active'],0)
        self.assertEqual(self.report(t=NOW+5)['rows'][0]['end_reason'],'not_listed')

    def test_policy_validation(self):
        self.tick()
        for seconds in (True,-1,0,59,604801,'60',1.5):
            with self.assertRaises(ValueError):a.set_policy('node:1',seconds,'admin',self.db,NOW)
        with self.assertRaises(ValueError):a.set_policy('sensor:level',60,'admin',self.db,NOW)

    def test_filters_pagination_and_invalid_range(self):
        self.tick(self.broken(NOW));self.assertEqual(self.report(kind='flow')['total'],0)
        self.assertEqual(self.report(device='sensor:level',state='open')['total'],1)
        self.assertEqual(self.report(page=2,page_size=1)['rows'],[])
        for kw in ({'start':None},{'end':NOW-100},{'kind':'bogus'},{'state':'bad'},{'page':0}):
            with self.assertRaises(ValueError):self.report(**kw)

    def test_exports_hk_time_and_formula_injection(self):
        s=self.broken(NOW);s['endpoints']['sensors']['data'][0]['name']=' =HYPERLINK("bad")';self.tick(s)
        r=self.report();data,mime=a.export_file(r,'csv')
        self.assertTrue(data.startswith(b'\xef\xbb\xbf'));self.assertIn("' =HYPERLINK",data.decode('utf-8-sig'))
        from openpyxl import load_workbook
        data,mime=a.export_file(r,'xlsx');w=load_workbook(io.BytesIO(data))
        self.assertNotEqual(w.active['A2'].data_type,'f');self.assertEqual(w.active.max_row,2)
        self.assertEqual(w.active['C2'].value,'2026-11-17 20:00:00')

    def test_sanitizer_preserves_only_role_and_safe_fields(self):
        row=lora_status.sanitize('nodes',[{'node_num':1,'role':'relay','key_fingerprint':'secret','observed_at':a.iso(NOW),'heard_age_s':5}])[0]
        self.assertEqual(row['role'],'relay');self.assertNotIn('key_fingerprint',row)
        self.assertEqual(row['last_heard_at'],a.iso(NOW-5))


class ApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from fastapi.testclient import TestClient
        cls.tmp=tempfile.TemporaryDirectory();base=Path(cls.tmp.name)
        for file in ('app.py','db.py','mesh_support.py','lora_status.py','availability.py'):shutil.copy2(ROOT/'platform'/file,base/file)
        shutil.copytree(ROOT/'platform/static',base/'static')
        (base/'config.yaml').write_text('secret_key: isolated-connectivity-test\n',encoding='utf8')
        sys.path.insert(0,str(base));sys.modules.pop('db',None);sys.modules.pop('app',None)
        cls.app=importlib.import_module('app');cls.app.availability.DB_PATH=str(base/'availability.db')
        a.initialize(cls.app.availability.DB_PATH);a.tick(snapshot(time.time()),cls.app.availability.DB_PATH)
        cls.client=TestClient(cls.app.app)
    @classmethod
    def tearDownClass(cls):
        cls.client.close();sys.path.pop(0)
        for m in ('app','db'):sys.modules.pop(m,None)
        cls.tmp.cleanup()
    def tearDown(self):self.app.app.dependency_overrides.clear()
    def test_all_new_endpoints_require_auth(self):
        for path in ('status','report','export?format=csv','export?format=xlsx'):
            self.assertEqual(self.client.get('/api/v1/availability/'+path).status_code,401)
        self.assertEqual(self.client.put('/api/v1/availability/devices/node:1/policy',json={'offline_after_seconds':60}).status_code,401)
    def test_viewer_reads_and_exports_but_cannot_change_policy(self):
        self.app.app.dependency_overrides[self.app.current_user]=lambda:'viewer@test.invalid'
        self.assertEqual(self.client.get('/api/v1/availability/status').json()['role'],'viewer')
        self.assertEqual(self.client.get('/api/v1/availability/report').status_code,200)
        for fmt in ('csv','xlsx'):self.assertEqual(self.client.get('/api/v1/availability/export?format='+fmt).status_code,200)
        self.assertEqual(self.client.put('/api/v1/availability/devices/node:1/policy',json={'offline_after_seconds':60}).status_code,403)
    def test_admin_policy_and_invalid_requests(self):
        self.app.app.dependency_overrides[self.app.current_user]=lambda:'admin@test.invalid'
        with patch.object(self.app,'get_role',return_value='admin'):
            self.assertEqual(self.client.put('/api/v1/availability/devices/node:1/policy',json={'offline_after_seconds':120}).status_code,200)
            self.assertEqual(self.client.put('/api/v1/availability/devices/node:1/policy',json={'offline_after_seconds':60,'radio':1}).status_code,422)
        for query in ('from=bad','page=bad','from=2020-01-01T00:00:00Z','kind=bad','page_size=0'):
            self.assertEqual(self.client.get('/api/v1/availability/report?'+query).status_code,422)
        self.assertEqual(self.client.get('/api/v1/availability/export?format=bad').status_code,422)


if __name__=='__main__':unittest.main(verbosity=2)
