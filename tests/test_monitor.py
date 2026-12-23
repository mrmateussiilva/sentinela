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
    assert monitor.business_minutes(datetime.fromisoformat('2026-01-02T19:30:00+00:00'),datetime.fromisoformat('2026-01-05T11:30:00+00:00'),cfg)==60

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
    monkeypatch.setattr(config, 'LLM_API_KEY', '')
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


def test_history_keeps_search_and_status_when_paging(tmp_path, monkeypatch):
    from html import unescape
    from urllib.parse import parse_qs, urlsplit
    import re
    from starlette.requests import Request
    import main

    db = fixture(tmp_path, monkeypatch)
    db.execute("UPDATE instances SET seller_name='Ana & Bia'")
    db.executemany("""INSERT INTO alerts(instance_id,rule_code,severity,category,description,
        recommended_action,evidence,evidence_key,created_at,updated_at)
        VALUES(1,'R006','critical','disconnected','desc','action','evidence',?,
               '2026-01-01','2026-01-01')""", [(str(i),) for i in range(52)])
    db.execute("UPDATE alerts SET status='resolved' WHERE id=1")
    db.commit()
    db.close()
    request = Request({'type': 'http', 'path': '/history', 'query_string': b'',
                       'scheme': 'http', 'headers': [], 'app': main.app})
    first = main.history(request, q='Ana & Bia', status='open')
    assert len(first.context['alerts']) == 50
    link = re.search(r'rel="next" href="([^"]+)"', first.body.decode()).group(1)
    assert parse_qs(urlsplit(unescape(link)).query) == {
        'q': ['Ana & Bia'], 'status': ['open'], 'page': ['2']}
    second = main.history(request, page=2, q='Ana & Bia', status='open')
    assert len(second.context['alerts']) == 1
    assert not second.context['more']
    empty = main.history(request, q='Outro', status='open')
    assert 'Nenhum resultado' in empty.body.decode()


def test_conversation_overview_tracks_payment_and_reply(tmp_path, monkeypatch):
    from starlette.requests import Request
    import main

    db = fixture(tmp_path, monkeypatch)
    monkeypatch.setattr(config, 'LLM_API_KEY', '')
    request = Request({'type': 'http', 'path': '/conversations', 'query_string': b'',
                       'scheme': 'http', 'headers': [], 'app': main.app})

    def analyze():
        conv = db.execute('SELECT * FROM conversations').fetchone()
        asyncio.run(monitor.analyze_conversation(db, conv, database.settings(db)))
        db.commit()

    assert ingest(db, payload('Já paguei', 'pagamento'))
    assert ingest(db, payload('Tem novidade?', 'retorno'))
    analyze()
    html = main.conversation_detail(request, 1).body.decode()
    assert 'Conferir o pagamento' in html and html.count('Evidência da análise') == 2
    assert 'Regras locais' in html
    assert 'Vendedor deve retornar' in main.conversations(request, q='Vendedor').body.decode()
    assert ingest(db, payload('Você recebeu o pedido?', 'resposta', True))
    analyze()
    assert 'Aguardando cliente' in main.conversations(request).body.decode()
    assert db.execute("SELECT status FROM alerts WHERE rule_code='R002'").fetchone()[0] == 'resolved'


def test_operations_queue_separates_wait_priority_and_closed(tmp_path, monkeypatch):
    from starlette.requests import Request
    import board
    import main

    db = fixture(tmp_path, monkeypatch)
    ingest(db, payload())
    for key, severity, since in [
        ('recente','high','2026-01-04'), ('antiga','medium','2026-01-01'),
        ('prioritaria','critical','2026-01-03'), ('acompanhada','high','2026-01-02'),
        ('concluida','critical','2025-12-30'),
    ]:
        monitor.alert(db,1,1,'R004',severity,'commitment_pending',key,'Verificar entrega',
                      'mensagem',key,waiting_since=since+'T09:00:00+00:00')
    db.execute("UPDATE alerts SET status='following' WHERE evidence_key='acompanhada'")
    db.execute("UPDATE alerts SET status='resolved' WHERE evidence_key='concluida'")
    db.commit()
    request = Request({'type':'http','path':'/','query_string':b'','scheme':'http',
                       'headers':[],'app':main.app})
    data = board.dashboard_data(request)
    assert [r['description'] for r in data['queue']] == ['prioritaria','acompanhada','recente','antiga']
    assert data['oldest']['description']=='antiga'
    seller = board.seller_rows(db)[0]
    assert seller['opened']==data['counts']['opened']==4
    assert seller['critical']==1 and seller['oldest_id']==data['oldest']['id']
