"""Observed connectivity only. Reads the sanitized monitor; never calls a device API."""
import csv
import io
import json
import math
import os
import sqlite3
import time
from datetime import datetime, timezone, timedelta
from pathlib import Path
from contextlib import contextmanager

DB_PATH = os.environ.get('KFBG_AVAILABILITY_DB', '/var/lib/kfbg-availability/availability.db')
STALE = 30
GAP = 20
SAMPLE_TIMEOUT = 900
KINDS = ('base', 'node', 'relay', 'level', 'flow', 'sensor', 'button')
REASONS = {
    'ready': ('通道正常', 'Connection ready'),
    'base_unavailable': ('Base／連接通道未就緒', 'Base or connection unavailable'),
    'checking': ('正在確認連接', 'Checking connection'),
    'monitor_stale': ('監測資料未更新', 'Monitor data is stale'),
    'recorder_stale': ('狀態記錄服務未更新', 'Recorder is stale'),
    'query_unavailable': ('未能取得最新設備資料', 'Device query unavailable'),
    'configuration': ('連接驗證或設定需檢查', 'Authentication or configuration requires review'),
    'parent_unavailable': ('上游通訊未能確認', 'Upstream connection unconfirmed'),
    'contact_recent': ('近期有通訊', 'Recent communication'),
    'heartbeat_unconfigured': ('回報週期未確認', 'Reporting interval unconfirmed'),
    'never_heard': ('尚未收到通訊回報', 'No received communication record'),
    'contact_overdue': ('超過平臺監測門檻未有通訊', 'No communication within monitoring threshold'),
    'reading_recent': ('近期有成功讀數', 'Recent successful reading'),
    'reading_failed': ('最近讀取失敗', 'Latest reading failed'),
    'reading_overdue': ('超過 15 分鐘未有成功讀數', 'No successful reading within 15 minutes'),
    'no_reading': ('尚未有成功讀數', 'No successful reading yet'),
    'button_node_recent': ('節點通訊正常；按鍵線路未能自檢', 'Node communicating; button wiring cannot be self-tested'),
    'button_unconfirmed': ('未能確認實體按鍵狀態', 'Physical button state unconfirmed'),
    'not_listed': ('目前設備清單未列出', 'Not in the current inventory'),
    'monitor_gap': ('監測中斷', 'Monitoring gap'),
    'policy_changed': ('監測門檻已更改', 'Monitoring threshold changed'),
}


def ts(value):
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value) if math.isfinite(value) else None
    try:
        d = datetime.fromisoformat(value.replace('Z', '+00:00'))
        return d.timestamp() if d.tzinfo else None
    except (AttributeError, ValueError, TypeError, OverflowError):
        return None


def iso(value):
    return datetime.fromtimestamp(value, timezone.utc).isoformat(timespec='milliseconds') if value is not None else None


def recent(value, now, limit):
    value = ts(value)
    return value is not None and -5 <= now - value <= limit


@contextmanager
def connect(path=DB_PATH, readonly=False):
    if readonly:
        c = sqlite3.connect(Path(path).resolve().as_uri() + '?mode=ro', uri=True, timeout=10)
    else:
        c = sqlite3.connect(path, timeout=10)
    c.row_factory = sqlite3.Row
    c.execute('PRAGMA busy_timeout=10000')
    c.execute('PRAGMA foreign_keys=ON')
    try:
        with c:
            yield c
    finally:
        c.close()


def initialize(path=DB_PATH):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    with connect(path) as c:
        c.execute('PRAGMA journal_mode=WAL')
        c.executescript('''
        CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY,value TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS devices(
          key TEXT PRIMARY KEY,name TEXT NOT NULL,kind TEXT NOT NULL,parent TEXT,
          state TEXT NOT NULL,reason TEXT NOT NULL,last_contact REAL,state_since REAL NOT NULL,
          checked_at REAL NOT NULL,active INTEGER NOT NULL DEFAULT 1,pending_since REAL);
        CREATE TABLE IF NOT EXISTS policies(
          device_key TEXT PRIMARY KEY REFERENCES devices(key),offline_after_seconds INTEGER,
          updated_at REAL NOT NULL,updated_by TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS policy_audit(
          id INTEGER PRIMARY KEY,device_key TEXT NOT NULL,old_seconds INTEGER,new_seconds INTEGER,
          updated_at REAL NOT NULL,updated_by TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS transitions(
          id INTEGER PRIMARY KEY,device_key TEXT NOT NULL,at REAL NOT NULL,
          old_state TEXT,new_state TEXT NOT NULL,reason TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS outages(
          id INTEGER PRIMARY KEY,device_key TEXT NOT NULL REFERENCES devices(key),
          name TEXT NOT NULL,kind TEXT NOT NULL,offline_at REAL NOT NULL,
          recovered_at REAL,ended_at REAL,end_reason TEXT,reason TEXT NOT NULL,
          uncertain INTEGER NOT NULL DEFAULT 0);
        CREATE UNIQUE INDEX IF NOT EXISTS one_open_outage ON outages(device_key) WHERE ended_at IS NULL;
        CREATE INDEX IF NOT EXISTS outage_dates ON outages(offline_at,ended_at);
        CREATE TABLE IF NOT EXISTS segments(
          id INTEGER PRIMARY KEY,outage_id INTEGER NOT NULL REFERENCES outages(id),
          started_at REAL NOT NULL,ended_at REAL);
        CREATE INDEX IF NOT EXISTS segments_outage ON segments(outage_id);
        ''')


def metadata(c):
    return {r['key']: json.loads(r['value']) for r in c.execute('SELECT * FROM meta')}


def put_meta(c, key, value):
    c.execute('INSERT OR REPLACE INTO meta VALUES(?,?)', (key, json.dumps(value)))


def derive(snapshot, now, previous, policies):
    """Inventory plus conservative evidence, independent of storage and hardware."""
    endpoints = snapshot.get('endpoints', {}) if isinstance(snapshot, dict) else {}
    fresh = recent(snapshot.get('checked_at'), now, STALE)
    def good(key):
        e = endpoints.get(key, {})
        return fresh and e.get('ok') is True and recent(e.get('last_success_at'), now, STALE)
    def data(key):
        v = endpoints.get(key, {}).get('data')
        return v if isinstance(v, list) else []
    status = endpoints.get('status', {})
    body = status.get('data') or {}
    ready = good('status') and body.get('connection_state') == 'ready' and body.get('mode') == 'base'
    rows = {key: {**v, 'state': 'unknown', 'reason': 'query_unavailable', 'pending_since': None}
            for key, v in previous.items()}
    def add(key, name, kind, parent=None, contact=None):
        old = rows.get(key, {})
        rows[key] = {**old, 'key': key, 'name': (name or key)[:160], 'kind': kind, 'parent': parent,
                     'state': 'unknown', 'reason': 'query_unavailable', 'active': 1,
                     'last_contact': ts(contact) if ts(contact) is not None else old.get('last_contact'),
                     'pending_since': None}
        return rows[key]
    base = add('base', 'Base', 'base', contact=status.get('last_success_at') if ready else None)
    if not fresh:
        base['reason'] = 'monitor_stale'
    elif status.get('ok') is True and not good('status'):
        base['reason'] = 'query_unavailable'
    elif status.get('error') in ('http_401', 'http_403', 'token_unavailable', 'invalid_response') or (good('status') and body.get('mode') != 'base'):
        base['reason'] = 'configuration'
    elif ready:
        base.update(state='online', reason='ready')
    else:
        start = previous.get('base', {}).get('pending_since')
        start = now if start is None else start
        base.update(state='offline' if now - start >= 15 else 'unknown',
                    reason='base_unavailable' if now - start >= 15 else 'checking', pending_since=start)
    inventory_keys = {}
    for endpoint in ('nodes', 'sensors', 'buttons'):
        if ready and good(endpoint):
            inventory_keys[endpoint] = set()
            for item in data(endpoint):
                if endpoint == 'nodes':
                    if not isinstance(item.get('node_num'), int):
                        continue
                    key = 'node:' + str(item['node_num'])
                    kind = 'relay' if item.get('role') == 'relay' else 'node'
                    row = add(key, item.get('alias') or (('Relay ' if kind == 'relay' else 'Node ') + str(item['node_num'])), kind, 'base', item.get('last_heard_at'))
                else:
                    rawid = item.get('sensor_id' if endpoint == 'sensors' else 'button_id')
                    if not isinstance(rawid, str):
                        continue
                    key = ('sensor:' if endpoint == 'sensors' else 'button:') + rawid
                    kind = {'ultrasonic_level': 'level', 'water_meter': 'flow'}.get(item.get('model'), 'sensor') if endpoint == 'sensors' else 'button'
                    row = add(key, item.get('name'), kind, 'node:' + str(item.get('node_num')),
                              item.get('completed_at') if endpoint == 'sensors' else item.get('last_press_at'))
                inventory_keys[endpoint].add(key)
    for key, row in rows.items():
        if key == 'base':
            continue
        endpoint = 'nodes' if row['kind'] in ('node', 'relay') else 'buttons' if row['kind'] == 'button' else 'sensors'
        if endpoint in inventory_keys and key not in inventory_keys[endpoint]:
            row.update(state='unknown', reason='not_listed', active=0)
        elif not fresh:
            row.update(state='unknown', reason='monitor_stale')
        elif not ready:
            row.update(state='unknown', reason='parent_unavailable')
        elif not good(endpoint):
            row.update(state='unknown', reason='query_unavailable')
    # A real completed sample or button press also proves communication from its node.
    contacts = {}
    if ready:
        for endpoint, field in (('sensors', 'completed_at'), ('buttons', 'last_press_at')):
            if good(endpoint):
                for item in data(endpoint):
                    t = ts(item.get(field))
                    if t is not None and t <= now + 5:
                        key = 'node:' + str(item.get('node_num'))
                        contacts[key] = max(t, contacts.get(key, t))
    for item in data('nodes') if ready and good('nodes') else []:
        key = 'node:' + str(item.get('node_num'))
        row = rows.get(key)
        if row is None:
            continue
        heard = ts(item.get('last_heard_at'))
        evidence = max([t for t in (heard, contacts.get(key)) if t is not None and t <= now + 5], default=None)
        if evidence is None:
            row['reason'] = 'never_heard'
            continue
        row['last_contact'] = max(evidence, row.get('last_contact') or evidence)
        timeout = policies.get(key)
        if recent(evidence, now, timeout if timeout is not None else SAMPLE_TIMEOUT):
            row.update(state='online', reason='contact_recent')
        elif timeout is None:
            row['reason'] = 'heartbeat_unconfigured'
        else:
            row.update(state='offline', reason='contact_overdue')
    for item in data('sensors') if ready and good('sensors') else []:
        row = rows.get('sensor:' + str(item.get('sensor_id')))
        if row is None:
            continue
        parent = rows.get(row['parent'])
        if not parent or parent['state'] == 'offline' or parent['reason'] in ('query_unavailable', 'not_listed', 'monitor_stale'):
            row['reason'] = 'parent_unavailable'
            continue
        success, failure = ts(item.get('completed_at')), ts(item.get('failed_at'))
        if failure is not None and failure <= now + 5 and (success is None or failure > success):
            row.update(state='offline', reason='reading_failed')
        elif recent(success, now, SAMPLE_TIMEOUT):
            row.update(state='online', reason='reading_recent')
        elif success is not None and success <= now:
            row.update(state='offline', reason='reading_overdue')
        else:
            row['reason'] = 'no_reading'
    for item in data('buttons') if ready and good('buttons') else []:
        row = rows.get('button:' + str(item.get('button_id')))
        if row is None:
            continue
        parent = rows.get(row['parent'])
        if parent and parent['state'] == 'online' and item.get('state') in ('pressed', 'released'):
            row.update(state='online', reason='button_node_recent')
            row['last_contact'] = parent['last_contact']
        else:
            row['reason'] = 'button_unconfirmed' if parent and parent['state'] == 'online' else 'parent_unavailable'
    return rows


def close_segment(c, outage_id, at):
    c.execute('UPDATE segments SET ended_at=MAX(started_at,?) WHERE outage_id=? AND ended_at IS NULL', (at, outage_id))


def transition(c, key, old, new, reason, at):
    if old != new:
        c.execute('INSERT INTO transitions(device_key,at,old_state,new_state,reason) VALUES(?,?,?,?,?)', (key, at, old, new, reason))


def tick(snapshot, path=DB_PATH, now=None):
    now = time.time() if now is None else now
    with connect(path) as c:
        c.execute('BEGIN IMMEDIATE')
        meta = metadata(c)
        if 'started_at' not in meta:
            put_meta(c, 'started_at', now)
        previous = {r['key']: dict(r) for r in c.execute('SELECT * FROM devices')}
        last = meta.get('last_tick')
        if last is not None and (now - last > GAP or now < last - 5):
            for row in previous.values():
                o = c.execute('SELECT id FROM outages WHERE device_key=? AND ended_at IS NULL', (row['key'],)).fetchone()
                if o:
                    close_segment(c, o['id'], last)
                    c.execute('UPDATE outages SET uncertain=1 WHERE id=?', (o['id'],))
                transition(c, row['key'], row['state'], 'unknown', 'monitor_gap', last)
                row.update(state='unknown', reason='monitor_gap', state_since=last, pending_since=None)
        policies = {r['device_key']: r['offline_after_seconds'] for r in c.execute('SELECT * FROM policies')}
        derived = derive(snapshot, now, previous, policies)
        for key, row in derived.items():
            old = previous.get(key, {})
            changed = old.get('state') != row['state']
            row['state_since'] = now if changed else old.get('state_since', now)
            transition(c, key, old.get('state'), row['state'], row['reason'], now)
            c.execute('''INSERT INTO devices(key,name,kind,parent,state,reason,last_contact,state_since,checked_at,active,pending_since)
              VALUES(?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(key) DO UPDATE SET
              name=excluded.name,kind=excluded.kind,parent=excluded.parent,state=excluded.state,reason=excluded.reason,
              last_contact=excluded.last_contact,state_since=excluded.state_since,checked_at=excluded.checked_at,
              active=excluded.active,pending_since=excluded.pending_since''',
              tuple(row.get(k) for k in ('key','name','kind','parent','state','reason','last_contact','state_since')) + (now,row.get('active',1),row.get('pending_since')))
            outage = c.execute('SELECT * FROM outages WHERE device_key=? AND ended_at IS NULL', (key,)).fetchone()
            if row['state'] == 'offline':
                if not outage:
                    oid = c.execute('INSERT INTO outages(device_key,name,kind,offline_at,reason) VALUES(?,?,?,?,?)', (key,row['name'],row['kind'],now,row['reason'])).lastrowid
                else:
                    oid = outage['id']
                if not c.execute('SELECT 1 FROM segments WHERE outage_id=? AND ended_at IS NULL', (oid,)).fetchone():
                    c.execute('INSERT INTO segments(outage_id,started_at) VALUES(?,?)', (oid,now))
            elif outage:
                close_segment(c, outage['id'], now)
                if row['state'] == 'online':
                    c.execute("UPDATE outages SET recovered_at=?,ended_at=?,end_reason='recovered' WHERE id=?", (now,now,outage['id']))
                elif row['reason'] == 'not_listed':
                    c.execute("UPDATE outages SET ended_at=?,end_reason='not_listed',uncertain=1 WHERE id=?", (now,outage['id']))
                else:
                    c.execute('UPDATE outages SET uncertain=1 WHERE id=?', (outage['id'],))
        put_meta(c, 'last_tick', now)
        put_meta(c, 'source_checked_at', snapshot.get('checked_at'))


def set_policy(key, seconds, user, path=DB_PATH, now=None):
    if seconds is not None and (isinstance(seconds, bool) or not isinstance(seconds, int) or not 60 <= seconds <= 604800):
        raise ValueError('timeout must be null or an integer from 60 to 604800 seconds')
    now = time.time() if now is None else now
    with connect(path) as c:
        c.execute('BEGIN IMMEDIATE')
        row = c.execute('SELECT * FROM devices WHERE key=?', (key,)).fetchone()
        if not row or row['kind'] not in ('node','relay'):
            raise ValueError('only registered Node / Relay monitoring thresholds may be changed')
        old = c.execute('SELECT offline_after_seconds FROM policies WHERE device_key=?', (key,)).fetchone()
        before = old[0] if old else None
        if before == seconds:
            return
        c.execute('INSERT OR REPLACE INTO policies VALUES(?,?,?,?)', (key,seconds,now,user))
        c.execute('INSERT INTO policy_audit(device_key,old_seconds,new_seconds,updated_at,updated_by) VALUES(?,?,?,?,?)', (key,before,seconds,now,user))
        outage = c.execute('SELECT id FROM outages WHERE device_key=? AND ended_at IS NULL', (key,)).fetchone()
        if outage:
            close_segment(c, outage['id'], now)
            c.execute("UPDATE outages SET ended_at=?,end_reason='policy_changed' WHERE id=?", (now,outage['id']))
        transition(c,key,row['state'],'unknown','policy_changed',now)
        c.execute("UPDATE devices SET state='unknown',reason='policy_changed',state_since=?,pending_since=NULL WHERE key=?", (now,key))


def status(path=DB_PATH, now=None):
    now = time.time() if now is None else now
    with connect(path, True) as c:
        meta = metadata(c)
        alive = recent(meta.get('last_tick'), now, GAP)
        policies = {r['device_key']: r['offline_after_seconds'] for r in c.execute('SELECT * FROM policies')}
        rows = []
        for r in c.execute("SELECT * FROM devices ORDER BY CASE kind WHEN 'base' THEN 0 WHEN 'relay' THEN 1 WHEN 'node' THEN 2 ELSE 3 END,name,key"):
            d = dict(r)
            if not alive:
                d.update(state='unknown',reason='recorder_stale')
            for k in ('last_contact','state_since','checked_at'):
                d[k] = iso(d[k])
            d['offline_after_seconds'] = policies.get(d['key']) if d['kind'] in ('node','relay') else SAMPLE_TIMEOUT if d['kind'] in ('level','flow','sensor') else None
            d['reason_zh'], d['reason_en'] = REASONS.get(d['reason'], ('未能確認','Cannot confirm'))
            d.pop('pending_since',None)
            rows.append(d)
        return {'started_at':iso(meta.get('started_at')),'checked_at':iso(meta.get('last_tick')),
                'source_checked_at':meta.get('source_checked_at'),'recorder_online':alive,'devices':rows,
                'summary':{state:sum(d['state']==state and d['active'] for d in rows) for state in ('online','offline','unknown')}}


def report(start, end, device='', kind='', state='', page=1, page_size=50, path=DB_PATH, now=None):
    now = time.time() if now is None else now
    if not all(isinstance(x,(int,float)) and math.isfinite(x) for x in (start,end)) or end <= start or end-start > 366*86400:
        raise ValueError('date range must be between 0 and 366 days')
    if kind and kind not in KINDS or state not in ('','open','recovered','ended'):
        raise ValueError('invalid report filter')
    if not 1 <= page <= 1000000 or not 1 <= page_size <= 50000:
        raise ValueError('invalid pagination')
    where, params = ['o.offline_at<?', '(o.ended_at IS NULL OR o.ended_at>?)'], [end,start]
    if device:
        where.append('o.device_key=?');params.append(device)
    if kind:
        where.append('o.kind=?');params.append(kind)
    if state:
        where.append({'open':'o.ended_at IS NULL','recovered':'o.recovered_at IS NOT NULL','ended':'o.ended_at IS NOT NULL AND o.recovered_at IS NULL'}[state])
    sql = 'SELECT o.* FROM outages o WHERE ' + ' AND '.join(where) + ' ORDER BY o.offline_at DESC,o.id DESC'
    with connect(path, True) as c:
        meta = metadata(c)
        last_tick = meta.get('last_tick',now)
        alive = recent(last_tick,now,GAP)
        cutoff = now if alive else min(now,last_tick)
        # Stream all matching rows for clipped summary; retain only the requested page.
        rows, total, confirmed, recovered, opened = [], 0, 0., 0, 0
        for r in c.execute(sql,params):
            d = dict(r)
            total += 1
            recovered += d['recovered_at'] is not None
            opened += d['ended_at'] is None
            duration, in_range = 0., 0.
            for seg in c.execute('SELECT started_at,ended_at FROM segments WHERE outage_id=?',(d['id'],)):
                a, b = seg['started_at'], seg['ended_at'] if seg['ended_at'] is not None else cutoff
                duration += max(0,b-a)
                in_range += max(0,min(b,end)-max(a,start))
            confirmed += in_range
            if (page-1)*page_size <= total-1 < page*page_size:
                d['confirmed_offline_seconds'] = round(duration,1)
                d['elapsed_seconds'] = round(max(0,(d['ended_at'] or now)-d['offline_at']),1)
                d['uncertain'] = bool(d['uncertain'] or (not alive and d['ended_at'] is None))
                d['status'] = 'recovered' if d['recovered_at'] is not None else 'ended' if d['ended_at'] is not None else 'open'
                for k in ('offline_at','recovered_at','ended_at'):
                    d[k] = iso(d[k])
                d['reason_zh'],d['reason_en'] = REASONS.get(d['reason'],('未能確認','Cannot confirm'))
                rows.append(d)
        return {'started_at':iso(meta.get('started_at')),'recorder_online':alive,'from':iso(start),'to':iso(end),
                'page':page,'page_size':page_size,'total':total,'rows':rows,
                'summary':{'outages':total,'recovered':recovered,'open':opened,'confirmed_offline_seconds':round(confirmed,1)}}


def safe_cell(value):
    text = '' if value is None else str(value)
    return "'" + text if text.lstrip().startswith(('=','+','-','@')) or text.startswith(('\t','\r','\n')) else text


def export_rows(result):
    header = ['配件 Accessory','類型 Type','離線／中斷時間 HKT','恢復時間 HKT','結束時間 HKT',
              '觀測中斷秒數 Observed offline seconds','總經過秒數 Elapsed seconds','狀態 Status',
              '包含未能確認時段 Includes unknown period','原因 Reason','結束原因 End reason']
    hk = timezone(timedelta(hours=8))
    def local(t):
        return datetime.fromtimestamp(ts(t),hk).strftime('%Y-%m-%d %H:%M:%S') if t else ''
    yield header
    for row in result['rows']:
        yield [safe_cell(row['name']),row['kind'],local(row['offline_at']),local(row['recovered_at']),local(row['ended_at']),
               row['confirmed_offline_seconds'],row['elapsed_seconds'],
               {'open':'未恢復 Open','recovered':'已恢復 Recovered','ended':'已結束（非恢復） Ended without recovery'}[row['status']],
               '是 Yes' if row['uncertain'] else '否 No',row['reason_zh']+' / '+row['reason_en'],row['end_reason'] or '']


def export_file(result, fmt):
    if fmt == 'csv':
        out = io.StringIO(newline='')
        writer = csv.writer(out)
        writer.writerows(export_rows(result))
        return ('\ufeff'+out.getvalue()).encode('utf-8'), 'text/csv; charset=utf-8'
    if fmt != 'xlsx':
        raise ValueError('format must be csv or xlsx')
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill
    from openpyxl.utils import get_column_letter
    wb = Workbook()
    ws = wb.active
    ws.title = 'Connectivity report'
    for row in export_rows(result):
        ws.append(row)
    ws.freeze_panes = 'A2'
    ws.auto_filter.ref = ws.dimensions
    for cell in ws[1]:
        cell.font = Font(bold=True,color='FFFFFF')
        cell.fill = PatternFill('solid',fgColor='0B3732')
    for index in range(1,12):
        ws.column_dimensions[get_column_letter(index)].width = 25 if index != 10 else 55
    notes = wb.create_sheet('說明 Notes')
    for row in [ ['監測開始 Monitoring started (UTC)',result['started_at']],
                 ['篩選起點 Filter from (UTC)',result['from']],['篩選終點 Filter to (UTC)',result['to']],
                 ['已觀測中斷秒數（篩選時段內） Observed offline seconds in range',result['summary']['confirmed_offline_seconds']],
                 ['說明','只記錄啟用後觀測；未能確認時段不計入觀測中斷秒數。感應器中斷表示讀取中斷，不等同斷電。'],
                 ['Notes','Observed since monitoring started. Unknown periods are excluded. Sensor outages mean reading interruptions, not confirmed loss of power.'] ]:
        notes.append(row)
    notes.column_dimensions['A'].width=65
    notes.column_dimensions['B'].width=110
    out = io.BytesIO();wb.save(out)
    return out.getvalue(), 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
