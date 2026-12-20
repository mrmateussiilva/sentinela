from datetime import datetime, timezone
import asyncio
import config
import database
import monitor
from webhook import ingest

def fixture(tmp_path, monkeypatch):
    monkeypatch.setattr(config, 'DB', str(tmp_path/'test.db'))
    database.init_db()
    db=database.connect()
    db.execute("INSERT INTO instances(seller_name,instance_name,token,created_at,updated_at) VALUES('Vendedor','sentinela-test','token','2026-01-01','2026-01-01')")
    db.commit()
    return db

def payload(text='Preciso de orçamento', ident='a', from_me=False):
    return {'instance':'sentinela-test','event':'MESSAGE','data':{'key':{'remoteJid':'5511999999999@s.whatsapp.net','id':ident,'fromMe':from_me},'message':{'conversation':text},'messageTimestamp':'1767610800'}}

def test_dedup_and_groups(tmp_path,monkeypatch):
    db=fixture(tmp_path,monkeypatch)
    assert ingest(db,payload())
    assert not ingest(db,payload())
    group=payload(ident='b'); group['data']['key']['remoteJid']='123@g.us'
    assert not ingest(db,group)
    assert db.execute('SELECT count(*) FROM messages').fetchone()[0]==1

def test_business_hours():
    cfg={'business_days':'0,1,2,3,4','business_start':'08:00','business_end':'17:00'}
    assert monitor.business_minutes(datetime.fromisoformat('2026-01-02T19:30:00+00:00'),datetime.fromisoformat('2026-01-05T12:30:00+00:00'),cfg)==60

def test_terminal():
    assert monitor.terminal('Obrigado!')
    assert not monitor.terminal('Preciso do orçamento')

def test_alert_dedup_and_discard(tmp_path,monkeypatch):
    db=fixture(tmp_path,monkeypatch)
    args=(db,1,None,'R006','critical','disconnected','desc','action','evidence','one')
    monitor.alert(*args); monitor.alert(*args)
    assert db.execute('SELECT count(*) FROM alerts').fetchone()[0]==1
    db.execute("UPDATE alerts SET status='false_positive'")
    monitor.alert(*args)
    assert db.execute('SELECT count(*) FROM alerts').fetchone()[0]==1

def test_r001_followup_preserves_wait(tmp_path, monkeypatch):
    db = fixture(tmp_path, monkeypatch)
    clock = datetime.fromisoformat('2026-01-05T13:00:00+00:00')
    monkeypatch.setattr(monitor, 'now', lambda: clock)
    async def offline(messages):
        return None
    monkeypatch.setattr(monitor, 'classify', offline)
    cfg = database.settings(db)
    cfg['message_limit'] = '1'
    def send(ident, minute, outgoing=False):
        event = payload('Orçamento?', ident, outgoing)
        event['data']['messageTimestamp'] = int(clock.timestamp()) - 3600 + minute*60
        assert ingest(db, event)
    def check():
        conv = db.execute('SELECT * FROM conversations').fetchone()
        asyncio.run(monitor.analyze_conversation(db, conv, cfg))
        return db.execute("SELECT count(*) FROM alerts WHERE rule_code='R001' AND status='open'").fetchone()[0]
    send('pedido', 0)
    send('cobranca', 50)
    assert check() == 1
    send('resposta', 55, True)
    assert check() == 0
    send('novo', 59)
    assert check() == 0


def test_r006_webhook_and_poll_share_transition(tmp_path, monkeypatch):
    db = fixture(tmp_path, monkeypatch)
    def event(name):
        assert ingest(db, {'instance':'sentinela-test','event':name})
    event('Connected')
    event('Disconnected')
    monitor.record_connection(db, 1, 'disconnected')
    event('Disconnected')
    assert [r[0] for r in db.execute('SELECT status FROM alerts')] == ['open']
    event('Connected')
    assert db.execute('SELECT status FROM alerts').fetchone()[0] == 'resolved'
    monitor.record_connection(db, 1, 'disconnected')
    assert db.execute('SELECT count(*) FROM alerts').fetchone()[0] == 2
