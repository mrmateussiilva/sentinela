import asyncio
import json
from datetime import datetime, timedelta, timezone

import httpx
import pytest

import config
import database
import inference
import main
import monitor
from test_monitor import fixture, payload
from webhook import ingest


@pytest.fixture
def db(tmp_path, monkeypatch):
    conn = fixture(tmp_path, monkeypatch)
    monkeypatch.setattr(config,'LLM_BASE_URL','https://api.cloudflare.com/client/v4/accounts/'+'a'*32+'/ai/v1')
    monkeypatch.setattr(config,'LLM_API_KEY','test-only')
    monkeypatch.setattr(config,'LLM_MODEL',config.GRANITE)
    monkeypatch.setattr(config,'AI_FREE_ONLY',True)
    monkeypatch.setattr(config,'AI_DAILY_NEURON_BUDGET',8000)
    yield conn
    conn.close()


def reply(ids=('1',)):
    result = dict(status='awaiting_seller',pending=True,severity='high',category='commitment_pending',
                  summary='Entrega pendente.',expected_action='Verificar entrega.',evidence_message_ids=ids,
                  delivery_deadline='2026-01-06',confidence=0.95)
    return httpx.Response(200,json=dict(choices=[dict(message=dict(content=json.dumps(result)))],
                                        usage=dict(prompt_tokens=80,completion_tokens=40)))


def check(db):
    conv = db.execute('SELECT * FROM conversations').fetchone()
    asyncio.run(monitor.analyze_conversation(db,conv,database.settings(db)))
    db.commit()


def test_end_to_end_minimized_context_cache_and_due_date(db,monkeypatch):
    monkeypatch.setattr(monitor, 'now', lambda: datetime(2026,1,7,15,tzinfo=timezone.utc))
    sent = []
    async def post(body):
        sent.append(body)
        return reply()
    monkeypatch.setattr(inference,'post',post)
    for i, text in enumerate(['CPF 123.456.789-00, banco 123', 'Telefone +55 11 99999-9999',
                              'Comprovante de Maria', 'contrato '+ 'detalhes '*200,
                              'Maria, aguardo a entrega, maria@example.com, 12345678901']):
        ingest(db,payload(text,'external-secret-'+str(i)))
    check(db)
    body = sent[0]
    assert body['response_format']=={'type':'json_object'} and body['max_tokens']==250
    exported=json.loads(body['messages'][-1]['content'])
    assert exported==[dict(id='1',day='2026-01-05',direction='inbound',text='aguardo a entrega')]
    assert 'external-secret-' not in json.dumps(body)
    assert db.execute("SELECT evidence_key FROM alerts WHERE rule_code='R004'").fetchone()[0]=='external-secret-4'
    # A second worker or a changed record with identical provider context uses the cache.
    db.execute("UPDATE conversations SET last_analysis_at=NULL")
    check(db)
    ingest(db,payload('Obrigado!', 'thanks'))
    check(db)
    assert len(sent)==1
    row=db.execute("SELECT status,severity FROM alerts WHERE rule_code='R004'").fetchone()
    assert tuple(row)==('open','critical')
    stats=inference.dashboard(db)
    assert (stats['requests'],stats['pending'],stats['inputs'],stats['outputs'])==(1,0,80,40)
    assert stats['neurons']==pytest.approx((80*1542+40*10158)/1e6)


def test_budget_rollover_preserves_pending_and_deterministic_rules(db,monkeypatch):
    stamp=datetime(2026,1,5,23,59,tzinfo=timezone.utc)
    monkeypatch.setattr(inference,'clock',lambda:stamp)
    monkeypatch.setattr(config,'AI_DAILY_NEURON_BUDGET',0)
    calls=[]
    async def post(body):
        calls.append(1)
        return reply()
    monkeypatch.setattr(inference,'post',post)
    ingest(db,payload('Aguardo a proposta','a'))
    check(db)
    assert inference.dashboard(db)['pending']==1
    assert db.execute("SELECT count(*) FROM alerts WHERE rule_code='R001'").fetchone()[0]==1
    assert not calls
    monkeypatch.setattr(config,'AI_DAILY_NEURON_BUDGET',8)
    db.execute("INSERT INTO ai_requests(day,provider,status,neurons,json_mode) VALUES(?,?,'ok',8,1)",
               (str(stamp.date()),inference.provider_key()))
    check(db)
    assert not calls
    stamp+=timedelta(minutes=2)
    check(db)
    assert calls==[1] and inference.dashboard(db)['pending']==0
    assert inference.dashboard(db)['requests']==1


@pytest.mark.parametrize('failure,expected', [(429,'rate'),(3036,'quota'),(503,'unavailable'),(408,'timeout')])
def test_outage_and_restart(db,monkeypatch,failure,expected):
    stamp=datetime(2026,1,5,12,tzinfo=timezone.utc)
    monkeypatch.setattr(inference,'clock',lambda:stamp)
    calls=[]
    async def post(body):
        calls.append(body)
        if len(calls)>1:
            return reply()
        if failure==408:
            raise httpx.ReadTimeout('echo must stay private')
        return httpx.Response(429 if failure==3036 else failure,json={'errors':[{'code':failure}]})
    monkeypatch.setattr(inference,'post',post)
    ingest(db,payload('Aguardo a entrega'))
    check(db)
    with database.connect() as second:
        check(second)
    assert len(calls)==1 and inference.dashboard(db)['pending']==1
    assert inference.dashboard(db)['state']==inference.LABELS[expected]
    stamp+=timedelta(days=1)
    check(db)
    assert len(calls)==2 and inference.dashboard(db)['pending']==0


@pytest.mark.parametrize('response',[httpx.Response(200,json={}),reply(['absent']),
                                    httpx.Response(200,json={'choices':[{'message':{'content':'no JSON'}}]})])
def test_invalid_response_keeps_local_and_deduplicates(db,monkeypatch,response):
    async def post(body):
        return response
    monkeypatch.setattr(inference,'post',post)
    ingest(db,payload('Aguardo a entrega'))
    check(db)
    db.execute("UPDATE conversations SET last_analysis_at=NULL")
    check(db)
    assert inference.dashboard(db)['requests']==1
    assert json.loads(db.execute('SELECT analysis_state FROM conversations').fetchone()[0])['source']=='local'


def test_probe_json_unsupported_and_provider_policy(db,monkeypatch):
    bodies=[]
    async def post(body):
        bodies.append(body)
        if 'response_format' in body:
            return httpx.Response(400,json={'error':'response_format unsupported'})
        return reply()
    monkeypatch.setattr(inference,'post',post)
    response=asyncio.run(main.test_ai_connection())
    assert 'unsupported' in response.headers['location']
    ingest(db,payload('Aguardo entrega'))
    check(db)
    assert len(bodies)==2 and 'response_format' not in bodies[-1]
    assert inference.dashboard(db)['requests']==2
    monkeypatch.setattr(config,'LLM_BASE_URL','https://other.example/v1')
    assert 'blocked' in asyncio.run(main.test_ai_connection()).headers['location']
    assert len(bodies)==2
    monkeypatch.setattr(config,'AI_FREE_ONLY',False)
    asyncio.run(main.test_ai_connection())
    assert len(bodies)==3


def test_concurrent_calls_share_reservation(db,monkeypatch):
    ingest(db,payload('Aguardo entrega'))
    db.commit()
    monkeypatch.setattr(config,'AI_DAILY_NEURON_BUDGET',6)
    items=[dict(id='1',text='aguardo entrega')]
    async def exercise():
        entered, release = asyncio.Event(), asyncio.Event()
        async def post(body):
            entered.set()
            await release.wait()
            return reply()
        monkeypatch.setattr(inference,'post',post)
        first=asyncio.create_task(inference.infer(db,items,conversation_id=1))
        await asyncio.wait_for(entered.wait(),1)
        with database.connect() as other:
            assert (await inference.infer(other,items,conversation_id=1))[1]=='busy'
            assert (await inference.infer(other,items))[1]=='budget'
        release.set()
        assert (await first)[1]=='ok'
    asyncio.run(exercise())
    assert inference.dashboard(db)['requests']==1


def test_settings_and_actual_http_client(db,monkeypatch):
    from starlette.requests import Request

    client_class=httpx.AsyncClient
    def server(request):
        assert str(request.url)==config.LLM_BASE_URL+'/chat/completions'
        assert request.headers['authorization']=='Bearer test-only'
        body=json.loads(request.content)
        assert body['model']==config.GRANITE and body['response_format']['type']=='json_object'
        return reply()
    monkeypatch.setattr(httpx,'AsyncClient',lambda **kwargs:client_class(
        transport=httpx.MockTransport(server),**kwargs))
    response=asyncio.run(main.test_ai_connection())
    assert response.headers['location']=='/settings?probe=ok'
    request=Request({'type':'http','path':'/settings','query_string':b'probe=ok','scheme':'http',
                     'headers':[],'app':main.app})
    page=main.settings_page(request).body.decode()
    assert 'Teste de JSON Mode · Operacional' in page and '80 / 40' in page
    assert 'test-only' not in page and 'Aguardo a proposta' not in page


def test_local_deadline_survives_batched_ack_and_window(db,monkeypatch):
    stamp=datetime(2026,1,5,15,tzinfo=timezone.utc)
    monkeypatch.setattr(monitor,'now',lambda:stamp)
    ingest(db,payload('Vou enviar amanhã', 'promise',True))
    ingest(db,payload('Obrigado!', 'ack'))
    check(db)
    row=db.execute('SELECT severity,deadline FROM alerts JOIN alert_context ON alert_id=id').fetchone()
    assert tuple(row)==('high','2026-01-06')
    stamp+=timedelta(days=2)
    check(db)
    assert db.execute("SELECT severity FROM alerts WHERE rule_code='R004'").fetchone()[0]=='critical'
    assert inference.dashboard(db)['requests']==0


def test_context_cap_and_attachments(monkeypatch):
    monkeypatch.setattr(config,'AI_MAX_CONTEXT_MESSAGES',2)
    messages=[dict(external_message_id=str(i),timestamp='2026-01-01T12:00:00+00:00',
                   direction='inbound',message_type='text',content='aguardo') for i in range(25)]
    messages[-1].update(message_type='documentMessage',content='contrato confidencial')
    items, aliases=inference.context(messages)
    assert len(items)==1 and aliases=={'1':'23'}


def test_quota_preserves_promise_across_acknowledgement(db,monkeypatch):
    monkeypatch.setattr(config,'AI_DAILY_NEURON_BUDGET',0)
    ingest(db,payload('Conforme combinado, aguardo a entrega','promise'))
    check(db)
    ingest(db,payload('Obrigado!', 'thanks'))
    check(db)
    assert inference.dashboard(db)['pending']==1
    monkeypatch.setattr(config,'AI_DAILY_NEURON_BUDGET',8000)
    async def post(body):
        assert 'obrigado' not in body['messages'][-1]['content']
        return reply()
    monkeypatch.setattr(inference,'post',post)
    check(db)
    assert inference.dashboard(db)['pending']==0
    assert db.execute("SELECT evidence_key FROM alerts WHERE rule_code='R004'").fetchone()[0]=='promise'
    assert json.loads(db.execute('SELECT analysis_state FROM conversations').fetchone()[0])['source']=='local'
