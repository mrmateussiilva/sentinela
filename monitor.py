import json
import logging
import re
from datetime import datetime, timedelta, timezone, time
from zoneinfo import ZoneInfo
import config, evolution
import inference
from analyzer import local_analysis
from database import connect, settings, operational_state

log = logging.getLogger('sentinela')
def now(): return datetime.now(timezone.utc)

def business_minutes(start, end, cfg):
    zone = ZoneInfo(config.TIMEZONE)
    start, end = start.astimezone(zone), end.astimezone(zone)
    if start >= end: return 0
    days = {int(x) for x in cfg['business_days'].split(',') if x}
    opening = time.fromisoformat(cfg['business_start']); closing = time.fromisoformat(cfg['business_end'])
    total = 0.0
    d = start.date()
    while d <= end.date():
        if d.weekday() in days:
            a = max(start,datetime.combine(d,opening,zone)); b = min(end,datetime.combine(d,closing,zone))
            total += max(0,(b-a).total_seconds()/60)
        d += timedelta(days=1)
    return total

def alert(db, instance_id, conv_id, code, severity, category, description, action, evidence, key, diagnosis=None, deadline=None, waiting_since=None):
    current = now().isoformat()
    query = "SELECT * FROM alerts WHERE instance_id=? AND conversation_id IS ? AND rule_code=?"
    params = [instance_id, conv_id, code]
    if code in ('R003','R004','R005'):
        query += ' AND evidence_key=?'
        params.append(key)
    existing = db.execute(query+' ORDER BY id DESC LIMIT 1', params).fetchone()
    if existing:
        if existing['status'] in ('open','following'):
            db.execute('UPDATE alerts SET severity=?,description=?,recommended_action=?,evidence=?,evidence_key=?,updated_at=? WHERE id=?',(severity,description,action,evidence,key,current,existing['id']))
            alert_id = existing['id']
        elif existing['evidence_key'] == key:
            return
        else:
            existing = None
    if not existing:
        alert_id = db.execute('INSERT INTO alerts(instance_id,conversation_id,rule_code,severity,category,description,recommended_action,evidence,evidence_key,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)',(instance_id,conv_id,code,severity,category,description,action,evidence,key,current,current)).lastrowid
    db.execute('''INSERT INTO alert_context VALUES(?,?,?,?) ON CONFLICT(alert_id) DO UPDATE SET
               diagnosis=excluded.diagnosis,deadline=coalesce(excluded.deadline,alert_context.deadline),
               waiting_since=excluded.waiting_since''',
               (alert_id, diagnosis, deadline, waiting_since))


def resolve_rule(db, conv_id, code):
    t=now().isoformat()
    db.execute("UPDATE alerts SET status='resolved',resolved_at=?,updated_at=? WHERE conversation_id=? AND rule_code=? AND status IN ('open','following')",(t,t,conv_id,code))

def terminal(text):
    return bool(re.fullmatch(r'\s*(?:obrigad[oa]|valeu|gratidão|tchau|até logo|até mais|ok|okay|certo|beleza|combinado|perfeito|entendi|sim|não|👍|🙏)[!.\s]*',text.lower()))

def first_unanswered(db, conv_id):
    first = None
    for message in db.execute(
        'SELECT direction,message_type,content,timestamp,external_message_id FROM messages '
        'WHERE conversation_id=? ORDER BY timestamp DESC,id DESC', (conv_id,)
    ):
        if message['direction'] == 'outbound' or terminal(message['content'] or ''):
            break
        first = message
    return first


def record_connection(db, instance_id, state, phone=None):
    instance = db.execute('SELECT * FROM instances WHERE id=?', (instance_id,)).fetchone()
    if not instance:
        return
    stamp = now().isoformat()
    db.execute('UPDATE instances SET connection_status=?,phone_number=COALESCE(?,phone_number),updated_at=? WHERE id=?',
               (state, phone, stamp, instance_id))
    if state == 'connected':
        db.execute("UPDATE alerts SET status='resolved',updated_at=?,resolved_at=? WHERE instance_id=? "
                   "AND rule_code='R006' AND status IN ('open','following')", (stamp, stamp, instance_id))
    elif (state == 'disconnected' and instance['connection_status'] == 'connected'
          and instance['monitoring_enabled'] and settings(db)['rule_R006'] == '1'):
        alert(db, instance_id, None, 'R006', 'critical', 'disconnected',
              'Instância WhatsApp desconectada.', 'Verificar e reconectar a instância.',
              'Conexão anteriormente ativa; status atual desconectado.', stamp)


async def analyze_conversation(db, conv, cfg):
    rows = db.execute('SELECT * FROM messages WHERE conversation_id=? ORDER BY timestamp DESC,id DESC LIMIT ?',(conv['id'],int(cfg['message_limit']))).fetchall()
    today = now().astimezone(ZoneInfo(config.TIMEZONE)).date()
    # Commitments survive subsequent acknowledgements and the context window.
    db.execute("""UPDATE alerts SET severity='critical',updated_at=? WHERE conversation_id=?
        AND rule_code IN ('R003','R004','R005') AND status IN ('open','following')
        AND severity!='critical' AND id IN (SELECT alert_id FROM alert_context WHERE deadline < ?)""",
        (now().isoformat(),conv['id'],str(today)))
    if not rows:
        db.execute('DELETE FROM ai_pending WHERE conversation_id=?', (conv['id'],))
        return
    messages = list(reversed(rows)); latest=messages[-1]
    changed = not conv['last_analysis_at'] or conv['updated_at'] > conv['last_analysis_at']
    content = latest['content'] or ''
    waiting = latest['direction']=='inbound' and (latest['message_type']!='text' or not terminal(content))
    first = first_unanswered(db, conv['id']) if waiting and cfg['rule_R001']=='1' else None
    if first and business_minutes(datetime.fromisoformat(first['timestamp']),now(),cfg) >= int(cfg['response_timeout_minutes']):
        alert(db,conv['instance_id'],conv['id'],'R001','medium','awaiting_response','Cliente aguardando resposta no horário comercial.','Retornar ao cliente.',content or '[Mídia recebida]',latest['external_message_id'], waiting_since=first['timestamp'])
    elif not waiting: resolve_rule(db,conv['id'],'R001')
    local = local_analysis(messages)
    if cfg['rule_R002']=='1' and local['category']=='payment_pending':
        evidence = next(m for m in messages if m['external_message_id']==local['evidence_message_ids'][0])
        alert(db,conv['instance_id'],conv['id'],'R002','high','payment_pending',local['summary'],
              local['expected_action'],evidence['content'],evidence['external_message_id'])
    elif not waiting: resolve_rule(db,conv['id'],'R002')
    if changed and cfg['rule_R004']=='1':
        for m in messages:
            if m['direction'] != 'outbound' or (conv['last_analysis_at'] and m['created_at'] <= conv['last_analysis_at']):
                continue
            promise = local_analysis([m])
            if promise['category']=='commitment_pending':
                deadline = promised_date(m)
                severity = 'critical' if deadline and deadline < str(today) else 'high'
                alert(db,conv['instance_id'],conv['id'],'R004',severity,promise['category'],
                      promise['summary'],promise['expected_action'],m['content'],m['external_message_id'],
                      deadline=deadline)
    pending = db.execute('SELECT * FROM ai_pending WHERE conversation_id=?',(conv['id'],)).fetchone()
    if not (changed or pending or not conv['analysis_state']):
        return
    state = local
    items, ids = inference.context(messages)
    # Generic questions may still refer to a prior promise or a repeated request.
    semantic = local['status']=='unknown' or (
        local['category']=='general' and len(messages)>1 and
        re.search(r'promet|pendente|de novo|novamente|prazo|evento|ainda não',content,re.I))
    semantic = semantic and latest['external_message_id'] in ids.values() and not terminal(content)
    if pending and not semantic:
        # A later greeting or acknowledgement cannot cancel unprocessed promises.
        items, ids = json.loads(pending['context']), json.loads(pending['aliases'])
    if semantic or pending:
        result, status = await inference.infer(db, items, conversation_id=conv['id'], aliases=ids)
        if not db.in_transaction:
            db.execute('BEGIN IMMEDIATE')
        current = db.execute('SELECT updated_at FROM conversations WHERE id=?', (conv['id'],)).fetchone()
        if not current or current['updated_at'] != conv['updated_at']:
            return
        if result:
            result.evidence_message_ids = [ids[key] for key in result.evidence_message_ids]
            mapping={'quote_pending':'R003','commitment_pending':'R004','event_pending':'R005','repeated_request':'R007','payment_pending':'R002'}
            code=mapping.get(result.category)
            relevant = semantic or code in ('R003','R004','R005')
            if relevant and code and cfg.get('rule_'+code)=='1' and result.pending and result.confidence>=0.7:
                evidence=' | '.join((m['content'] or '[mídia]') for m in messages if m['external_message_id'] in result.evidence_message_ids)
                deadline = result.delivery_deadline or result.event_date
                severity = 'critical' if deadline and deadline < today else {'R003':'medium','R004':'high','R005':'critical','R007':'high','R002':'high'}[code]
                alert(db,conv['instance_id'],conv['id'],code,severity,result.category,result.summary,result.expected_action,
                      evidence,','.join(sorted(result.evidence_message_ids)), diagnosis=result.summary, deadline=deadline.isoformat() if deadline else None)
            if semantic and not result.pending and result.status in ('closed','awaiting_customer'):
                resolve_rule(db,conv['id'],'R007')
            if semantic:
                state = result.model_dump(mode='json')
            state['context_hash'] = inference.context_hash(items)
        if status=='ok':
            operational_state(db,'analysis',conv['instance_id'],False,now().isoformat())
        elif status in ('invalid','denied','timeout','unavailable'):
            operational_state(db,'analysis',conv['instance_id'],True,now().isoformat())
    else:
        status = 'local'
    if status in ('ok','local','invalid'):
        db.execute('DELETE FROM ai_pending WHERE conversation_id=?',(conv['id'],))
    db.execute('UPDATE conversations SET last_analysis_at=?,analysis_state=? WHERE id=?',
               (now().isoformat(),json.dumps(state,ensure_ascii=False),conv['id']))


def promised_date(message):
    text = (message['content'] or '').lower()
    day = datetime.fromisoformat(message['timestamp']).astimezone(ZoneInfo(config.TIMEZONE)).date()
    match = re.search(r'\b(\d{2}/\d{2}/\d{4})\b', text)
    if match:
        try:
            return datetime.strptime(match[1],'%d/%m/%Y').date().isoformat()
        except ValueError:
            return None
    if 'depois de amanhã' in text:
        return str(day + timedelta(days=2))
    if re.search(r'\bamanh[ãa]\b', text):
        return str(day + timedelta(days=1))
    return str(day) if re.search(r'\bhoje\b', text) else None


async def check_conversation(conversation_id):
    try:
        with connect() as db:
            db.execute('BEGIN IMMEDIATE')
            conv = db.execute(
                'SELECT c.* FROM conversations c JOIN instances i ON i.id=c.instance_id '
                'WHERE c.id=? AND i.monitoring_enabled=1', (conversation_id,)
            ).fetchone()
            if conv:
                await analyze_conversation(db, conv, settings(db))
                operational_state(db, 'conversation', conversation_id, False, now().isoformat())
    except Exception:
        with connect() as db:
            operational_state(db, 'conversation', conversation_id, True, now().isoformat())
        log.error('{"event":"conversation_analysis_failed"}')

async def run_monitor():
    try:
        await monitor_cycle()
    except Exception:
        with connect() as db:
            operational_state(db, 'monitor', '', True, now().isoformat())
        raise
    with connect() as db:
        operational_state(db, 'monitor', '', False, now().isoformat())


async def monitor_cycle():
    with connect() as db:
        cfg=settings(db)
        instances=db.execute('SELECT * FROM instances WHERE monitoring_enabled=1').fetchall()
    for inst in instances:
        try:
            result=await evolution.status(inst['token'])
            if not result.get('myJid') and inst['gateway_id']:
                try:
                    details = await evolution.info(inst['gateway_id'])
                    if isinstance(details, dict):
                        result['myJid'] = details.get('jid') or details.get('Jid')
                except evolution.EvolutionError:
                    pass
            state='connected' if result.get('connected') and result.get('loggedIn') else 'disconnected'
            with connect() as db:
                operational_state(db, 'gateway', inst['id'], False, now().isoformat())
                # A webhook received during the HTTP request has fresher state.
                current = db.execute('SELECT updated_at FROM instances WHERE id=?', (inst['id'],)).fetchone()
                if current and current['updated_at'] == inst['updated_at']:
                    record_connection(db, inst['id'], state, (result.get('myJid') or '').split('@')[0] or None)
        except evolution.EvolutionError:
            with connect() as db:
                operational_state(db, 'gateway', inst['id'], True, now().isoformat())
            log.warning('{"event":"gateway_unavailable"}')
    with connect() as db:
        conversations=db.execute('SELECT c.* FROM conversations c JOIN instances i ON i.id=c.instance_id WHERE i.monitoring_enabled=1').fetchall()
    for conv in conversations:
        await check_conversation(conv['id'])
    with connect() as db:
        cutoff=(now()-timedelta(days=int(cfg['message_retention_days']))).isoformat()
        db.execute('DELETE FROM messages WHERE timestamp < ?', (cutoff,))
        db.execute("INSERT OR REPLACE INTO settings VALUES('last_monitor_run',?)",(now().isoformat(),))
