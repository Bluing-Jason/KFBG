import io
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch
from contextlib import closing

ROOT=Path(__file__).resolve().parents[1]
for name in ('monitor','collector','deployment','platform'):
    sys.path.insert(0,str(ROOT/name))
import lora_monitor
import mesh_bridge
import production_migration as migration
import db


class Response(io.BytesIO):
    def __enter__(self):return self
    def __exit__(self,*args):self.close()


class APITransportTests(unittest.TestCase):
    def test_monitor_uses_separate_loopback_but_preserves_supplier_host(self):
        with tempfile.TemporaryDirectory() as directory:
            token=Path(directory)/'token';token.write_text('a'*64)
            observed=[]
            class Opener:
                def open(self,request,timeout):
                    observed.append((request,timeout));return Response(b'{}')
            with patch.dict(os.environ,{'KFBG_LORA_API_URL':'http://127.0.0.1:47392'}),patch.object(lora_monitor.urllib.request,'build_opener',return_value=Opener()):
                with lora_monitor.open_api('status',token) as response:self.assertEqual(response.read(),b'{}')
            request,_=observed[0]
            self.assertEqual(request.full_url,'http://127.0.0.1:47392/v1/status')
            self.assertEqual(request.get_header('Host'),'127.0.0.1:47391')
            self.assertEqual(request.get_method(),'GET')

    def test_monitor_rejects_external_urls_and_control_endpoints(self):
        for base in ('http://example.invalid','http://127.0.0.1:47393','http://name:password@127.0.0.1:47392'):
            with patch.dict(os.environ,{'KFBG_LORA_API_URL':base}),self.assertRaises(ValueError):
                lora_monitor.open_api('status','not-read')
        with patch.dict(os.environ,{'KFBG_LORA_API_URL':'http://127.0.0.1:47392'}),self.assertRaises(ValueError):
            lora_monitor.open_api('messages','not-read')

    def test_collector_get_on_47392_preserves_host(self):
        http=mesh_bridge.HTTP();seen=[]
        class Opener:
            def open(self,request,timeout):
                seen.append(request);return Response(b'{"connection_state":"ready"}')
        http.console_opener=Opener()
        self.assertEqual(http.call('http://127.0.0.1:47392/v1/status','test-only',console=True)['connection_state'],'ready')
        self.assertEqual(seen[0].get_header('Host'),'127.0.0.1:47391')
        self.assertEqual(seen[0].get_method(),'GET')
        with self.assertRaises(ValueError):http.call('http://127.0.0.1:47392/v1/status','test-only',{},console=True)
        with self.assertRaises(ValueError):http.call('http://127.0.0.1:47392/v1/messages','test-only',console=True)

    def test_collector_config_accepts_production_listener_only(self):
        base=json.loads((ROOT/'collector/config.example.json').read_text())
        with tempfile.TemporaryDirectory() as directory:
            p=Path(directory)/'config.json'
            base['console_base_url']='http://127.0.0.1:47392';p.write_text(json.dumps(base))
            self.assertEqual(mesh_bridge.load_config(p)['console_base_url'],base['console_base_url'])
            base['console_base_url']='http://example.invalid:47392';p.write_text(json.dumps(base))
            with self.assertRaises(ValueError):mesh_bridge.load_config(p)

    def test_collector_accepts_formal_cloud_port_without_allowing_external_http(self):
        base=json.loads((ROOT/'collector/config.example.json').read_text())
        with tempfile.TemporaryDirectory() as directory:
            p=Path(directory)/'config.json'
            for url in ('http://127.0.0.1:8095','http://localhost:8095','http://127.0.0.1:18095'):
                base['cloud_base_url']=url;p.write_text(json.dumps(base))
                self.assertEqual(mesh_bridge.load_config(p)['cloud_base_url'],url)
            for url in ('http://example.invalid:8095','http://127.0.0.1:8096','http://user:password@127.0.0.1:8095'):
                base['cloud_base_url']=url;p.write_text(json.dumps(base))
                with self.assertRaises(ValueError):mesh_bridge.load_config(p)


class MigrationTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.path=str(Path(self.temp.name)/'db.sqlite')
        with closing(sqlite3.connect(self.path)) as c, c:
            c.executescript(db.SCHEMA)
            c.execute("INSERT INTO users(email,pw_hash,salt) VALUES('original@example.invalid','existing-hash','existing-salt')")
            c.execute("INSERT INTO reservoirs(id,min_level_mm,max_level_mm) VALUES('R3',20,600)")
            c.execute("INSERT INTO devices(device_id,name) VALUES('existing','Existing device')")
            c.execute("INSERT INTO level_readings(timestamp_utc,reservoir_id,water_level_mm) VALUES('2026-11-18T00:00:00Z','R3',200)")
            c.execute("INSERT INTO flow_readings(timestamp_utc,reservoir_id,flow_rate_m3h) VALUES('2026-11-18T00:00:00Z','R3',0)")
            c.execute("INSERT INTO meta(k,v) VALUES('email-secret','preserve-local-secret')")
        self.before=migration.retention_snapshot(self.path)
    def tearDown(self):self.temp.cleanup()

    def test_import_configuration_retains_accounts_history_and_unrelated_devices(self):
        config={'reservoirs':[{'id':'R3','min_level_mm':3000,'max_level_mm':10000,'sensor_reference_mm':2000}],
                'devices':[{'device_id':'new','name':'New node','kind':'node','reservoir_id':'R3'}]}
        migration.apply_site_config(self.path,config)
        self.assertTrue(migration.verify_retained(self.path,self.before))
        with closing(sqlite3.connect(self.path)) as c:
            self.assertEqual(c.execute('SELECT COUNT(*) FROM devices').fetchone()[0],2)
            self.assertEqual(c.execute("SELECT v FROM meta WHERE k='email-secret'").fetchone()[0],'preserve-local-secret')
            self.assertEqual(c.execute("SELECT min_level_mm FROM reservoirs WHERE id='R3'").fetchone()[0],3000)
        migration.apply_site_config(self.path,config)
        with closing(sqlite3.connect(self.path)) as c:self.assertEqual(c.execute('SELECT COUNT(*) FROM devices').fetchone()[0],2)

    def test_cannot_import_history_or_credentials(self):
        for config in ({'users':[]},{'level_readings':[]},{'devices':[{'device_id':'new','password':'bad'}]}):
            with self.assertRaises(ValueError):migration.apply_site_config(self.path,config)
        self.assertTrue(migration.verify_retained(self.path,self.before))

    def test_invalid_later_row_rolls_back_the_whole_configuration(self):
        with self.assertRaises(ValueError):migration.apply_site_config(self.path,{'reservoirs':[{'id':'R3','min_level_mm':3000}],'devices':[{'wrong':'bad'}]})
        with closing(sqlite3.connect(self.path)) as c:self.assertEqual(c.execute("SELECT min_level_mm FROM reservoirs WHERE id='R3'").fetchone()[0],20)

    def test_retention_check_detects_historical_overwrite(self):
        with closing(sqlite3.connect(self.path)) as c, c:c.execute('UPDATE level_readings SET water_level_mm=999')
        with self.assertRaises(RuntimeError):migration.verify_retained(self.path,self.before)


if __name__=='__main__':unittest.main()
