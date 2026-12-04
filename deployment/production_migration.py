"""Add site/device configuration without importing measurements or changing accounts."""
import hashlib
import json
import sqlite3
from contextlib import closing

TABLE_COLUMNS = {
    'reservoirs': ('id','name_zh','name_en','site','min_level_mm','max_level_mm',
                   'sensor_reference_mm','capacity_curve_id','status'),
    'devices': ('device_id','name','loc','kind','reservoir_id','mains','enabled'),
}


def apply_site_config(path, configuration):
    """Only these two configuration tables may be written; no deletes or history replay."""
    if not isinstance(configuration,dict) or set(configuration)-set(TABLE_COLUMNS):
        raise ValueError('only reservoir and device configuration may be imported')
    with closing(sqlite3.connect(path)) as c, c:
        c.execute('BEGIN IMMEDIATE')
        for table, columns in TABLE_COLUMNS.items():
            rows=configuration.get(table,[])
            if not isinstance(rows,list) or len(rows)>200:
                raise ValueError('invalid configuration row count')
            for row in rows:
                if not isinstance(row,dict) or set(row)-set(columns) or not row.get(columns[0]):
                    raise ValueError('invalid configuration fields')
                selected=[key for key in columns if key in row]
                names=','.join(selected)
                updates=','.join(key+'=excluded.'+key for key in selected[1:])
                suffix='DO UPDATE SET '+updates if updates else 'DO NOTHING'
                c.execute('INSERT INTO '+table+'('+names+') VALUES('+','.join('?' for _ in selected)+') '
                          'ON CONFLICT('+columns[0]+') '+suffix,tuple(row[key] for key in selected))


def retention_snapshot(path, tables=('users','level_readings','flow_readings','device_telemetry','alerts')):
    result={}
    with closing(sqlite3.connect('file:'+str(path)+'?mode=ro',uri=True)) as c:
        for table in tables:
            if not c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",(table,)).fetchone():
                continue
            columns=[r[1] for r in c.execute('PRAGMA table_info('+table+')')]
            maximum=c.execute('SELECT COALESCE(MAX(rowid),0) FROM '+table).fetchone()[0]
            h=hashlib.sha256();count=0
            for row in c.execute('SELECT '+','.join(columns)+' FROM '+table+' WHERE rowid<=? ORDER BY rowid',(maximum,)):
                h.update(json.dumps(row,ensure_ascii=False,separators=(',',':')).encode());h.update(b'\n');count+=1
            result[table]={'max_rowid':maximum,'count':count,'sha256':h.hexdigest()}
    return result


def verify_retained(path,before):
    with closing(sqlite3.connect('file:'+str(path)+'?mode=ro',uri=True)) as c:
        for table,item in before.items():
            columns=[r[1] for r in c.execute('PRAGMA table_info('+table+')')]
            h=hashlib.sha256();count=0
            for row in c.execute('SELECT '+','.join(columns)+' FROM '+table+' WHERE rowid<=? ORDER BY rowid',(item['max_rowid'],)):
                h.update(json.dumps(row,ensure_ascii=False,separators=(',',':')).encode());h.update(b'\n');count+=1
            if count!=item['count'] or h.hexdigest()!=item['sha256']:
                raise RuntimeError('existing rows changed in '+table)
    return True
