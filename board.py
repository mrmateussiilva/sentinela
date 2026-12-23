"""Consultas de leitura do quadro comercial."""
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
import json
import config
from database import connect, settings

CATEGORIES = {
    'awaiting_response': 'Espera por resposta', 'payment_pending': 'Pagamento informado',
    'quote_pending': 'Orçamento prometido', 'commitment_pending': 'Compromisso pendente',
    'event_pending': 'Evento próximo', 'repeated_request': 'Cobrança repetida',
    'disconnected': 'Desconexão do WhatsApp',
}
SOURCES = {'analysis': 'IA sem análise válida', 'gateway': 'API do Evolution indisponível',
           'conversation': 'Falha ao verificar conversa', 'monitor': 'Erro no ciclo de monitoramento'}
COMMERCIAL = "a.conversation_id IS NOT NULL AND a.rule_code != 'R006'"
ACTIVE = "a.status IN ('open','following')"
SELECT = """SELECT a.*, i.seller_name,c.contact_name,c.contact_phone,
    x.diagnosis,x.deadline,x.waiting_since,c.analysis_state
    FROM alerts a JOIN instances i ON i.id=a.instance_id
    LEFT JOIN conversations c ON c.id=a.conversation_id
    LEFT JOIN alert_context x ON x.alert_id=a.id"""


def presentation(row):
    a = dict(row)
    # Older installations only kept the most recent analysis for each conversation.
    if not a['diagnosis'] and a['analysis_state']:
        try:
            state = json.loads(a['analysis_state'])
        except (ValueError, TypeError):
            state = {}
        if (isinstance(state, dict) and state.get('category') == a['category']
                and state.get('summary') == a['description']
                and sorted(state.get('evidence_message_ids') or []) == sorted(a['evidence_key'].split(','))):
            a['diagnosis'] = state['summary']
            a['deadline'] = state.get('delivery_deadline') or state.get('event_date')
    start = datetime.fromisoformat(a['waiting_since'] or a['created_at'])
    end = datetime.fromisoformat(a['resolved_at']) if a['resolved_at'] else datetime.now(timezone.utc)
    minutes = max(0, int((end.timestamp() - start.timestamp()) / 60))
    a['wait'] = f'{minutes // 1440}d {minutes % 1440 // 60}h' if minutes >= 1440 else (
        f'{minutes // 60}h {minutes % 60}min' if minutes >= 60 else f'{minutes}min')
    return a


def sidebar_state(request):
    with connect() as db:
        opened = db.execute(f"SELECT count(*) FROM alerts a WHERE {COMMERCIAL} AND {ACTIVE}").fetchone()[0]
        cfg = settings(db)
        failures = db.execute('SELECT count(*) FROM operational_events WHERE recovered_at IS NULL').fetchone()[0]
        offline = db.execute("SELECT count(*) FROM instances WHERE monitoring_enabled=1 AND connection_status!='connected'").fetchone()[0]
    last = cfg.get('last_monitor_run')
    state = 'Em execução' if request.app.state.scheduler.running else 'Pausado'
    if state == 'Em execução':
        if not last:
            state = 'Aguardando execução'
        elif datetime.now(timezone.utc) - datetime.fromisoformat(last) > timedelta(minutes=2*int(cfg['monitor_interval_minutes'])):
            state = 'Execução atrasada'
    return {'opened': opened, 'monitor_state': state, 'last_run': last, 'health_count': failures + offline}


def dashboard_data(request):
    today = datetime.now(ZoneInfo(config.TIMEZONE)).replace(hour=0,minute=0,second=0,microsecond=0)
    utc = lambda day: day.astimezone(timezone.utc).isoformat()
    start, end = utc(today), utc(today + timedelta(days=1))
    active = ACTIVE
    resolved = "(a.status='resolved' AND a.resolved_at>=? AND a.resolved_at<?)"
    clauses = [COMMERCIAL, active]
    args = []
    filters = request.query_params
    for field, column in [('seller','a.instance_id'),('category','a.category'),('severity','a.severity'),('status','a.status')]:
        if value := filters.get(field):
            clauses.append(column+'=?')
            args.append(value)
    if (period := filters.get('period')) in ('1','7','30'):
        clauses.append('a.created_at>=?')
        args.append(utc(today - timedelta(days=int(period)-1)))
    if term := filters.get('q','').strip():
        clauses.append("instr(lower(coalesce(c.contact_name,'') || ' ' || coalesce(c.contact_phone,'')),lower(?))>0")
        args.append(term)
    with connect() as db:
        counts = dict(db.execute(f"""SELECT count(*) FILTER (WHERE {active}) opened,
            count(*) FILTER (WHERE {active} AND severity='critical') critical,
            count(*) FILTER (WHERE {resolved}) resolved,
            (SELECT count(*) FROM instances WHERE connection_status='connected') connected,
            (SELECT count(*) FROM conversations c JOIN instances i ON i.id=c.instance_id WHERE i.monitoring_enabled=1) conversations FROM alerts a WHERE {COMMERCIAL}""",(start,end)).fetchone())
        instances = db.execute('SELECT id,seller_name FROM instances ORDER BY seller_name').fetchall()
        rows = db.execute(SELECT+' WHERE '+' AND '.join(clauses)+"""
            ORDER BY CASE severity WHEN 'critical' THEN 0 WHEN 'high' THEN 1 ELSE 2 END,
            coalesce(x.waiting_since,a.created_at),a.id""",args)
        queue = [presentation(row) for row in rows]
        oldest = db.execute(SELECT+f" WHERE {COMMERCIAL} AND {active} ORDER BY coalesce(x.waiting_since,a.created_at),a.id LIMIT 1").fetchone()
    columns = {key: [] for key in ('critical','attention','following')}
    for alert in queue:
        key = 'following' if alert['status']=='following' else 'critical' if alert['severity']=='critical' else 'attention'
        columns[key].append(alert)
    return dict(counts=counts, instances=instances, columns=columns, queue=queue,
                oldest=presentation(oldest) if oldest else None)


def seller_rows(db):
    return db.execute(f"""
        WITH work AS (
            SELECT a.instance_id,a.id,a.severity,a.category,coalesce(x.waiting_since,a.created_at) since,
                   row_number() OVER (PARTITION BY a.instance_id ORDER BY coalesce(x.waiting_since,a.created_at),a.id) position
            FROM alerts a LEFT JOIN alert_context x ON x.alert_id=a.id
            WHERE {COMMERCIAL} AND {ACTIVE}
        ), totals AS (
            SELECT instance_id,count(*) opened,count(*) FILTER (WHERE severity='critical') critical,
                   min(since) oldest,max(id) FILTER (WHERE position=1) oldest_id,
                   max(category) FILTER (WHERE position=1) oldest_category FROM work GROUP BY instance_id
        )
        SELECT i.id,i.seller_name,i.connection_status,i.last_activity_at,
               (SELECT count(*) FROM conversations c WHERE c.instance_id=i.id AND i.monitoring_enabled=1) conversations,
               coalesce(t.opened,0) opened,coalesce(t.critical,0) critical,t.oldest,t.oldest_id,t.oldest_category
        FROM instances i LEFT JOIN totals t ON t.instance_id=i.id ORDER BY i.seller_name,i.id
    """).fetchall()
