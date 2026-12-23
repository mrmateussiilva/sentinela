from pathlib import Path
import asyncio
import json
import logging
import os
import secrets
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from urllib.parse import urlencode
from fastapi import FastAPI, Request, Form, HTTPException
from fastapi.responses import RedirectResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.middleware.sessions import SessionMiddleware
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from pwdlib import PasswordHash
import inference
import board
import config, evolution, monitor
from database import connect, init_db, settings
from webhook import router

logging.basicConfig(level=logging.INFO, format='%(message)s')
scheduler=AsyncIOScheduler(timezone=config.TIMEZONE)
password_hash=PasswordHash.recommended()
admin_hash=None

def redirect(path): return RedirectResponse(path,status_code=303)
def timestamp(): return datetime.now(timezone.utc).isoformat()

def schedule():
    with connect() as db: minutes=int(settings(db)['monitor_interval_minutes'])
    scheduler.add_job(monitor.run_monitor,'interval',minutes=minutes,id='monitor',replace_existing=True,max_instances=1,coalesce=True)

@asynccontextmanager
async def lifespan(app):
    global admin_hash
    if not config.ADMIN_PASSWORD or len(config.SECRET_KEY)<32 or len(config.WEBHOOK_SECRET)<24:
        raise RuntimeError('Configure ADMIN_PASSWORD, SECRET_KEY (mínimo 32 caracteres) e WEBHOOK_SECRET (mínimo 24 caracteres).')
    admin_hash=password_hash.hash(config.ADMIN_PASSWORD)
    init_db()
    async def start_when_active():
        if os.getenv('SENTINELA_SLOT'):
            while not Path('/app/.active').exists():
                await asyncio.sleep(1)
        schedule()
        scheduler.start()

    activation = asyncio.create_task(start_when_active())
    try:
        yield
    finally:
        activation.cancel()
        await asyncio.gather(activation, return_exceptions=True)
        if scheduler.running:
            scheduler.shutdown(wait=False)

app=FastAPI(lifespan=lifespan,docs_url=None,redoc_url=None,openapi_url=None)
app.mount('/static',StaticFiles(directory='static'),name='static')
app.include_router(router)
templates=Jinja2Templates(directory='templates')
templates.env.globals['app_version'] = os.getenv('APP_VERSION') or 'desenvolvimento'

from zoneinfo import ZoneInfo

def display_local_time(value):
    if not value:
        return '—'
    return datetime.fromisoformat(value).astimezone(ZoneInfo(config.TIMEZONE)).strftime('%d/%m/%Y %H:%M')

templates.env.filters['localtime'] = display_local_time
templates.env.filters['brdate'] = lambda value: datetime.fromisoformat(value).strftime('%d/%m/%Y')

@app.middleware('http')
async def protect(request, call_next):
    path=request.url.path
    if path.startswith('/webhook/') or path.startswith('/static/') or path in ('/health','/login'):
        return await call_next(request)
    if not request.session.get('authenticated'): return redirect('/login')
    if request.method not in ('GET','HEAD','OPTIONS'):
        origin=request.headers.get('origin')
        if not origin or origin.rstrip('/') != (config.WEBHOOK_BASE_URL or str(request.base_url).rstrip('/')):
            # Proxy deployments must set forwarded headers correctly.
            return HTMLResponse('Origem inválida', status_code=403)
    return await call_next(request)

app.add_middleware(SessionMiddleware,secret_key=config.SECRET_KEY or 'not-configured',https_only=config.env('APP_ENV','production')=='production',same_site='strict',max_age=28800)

@app.get('/health')
def health():
    with connect() as db: db.execute('SELECT 1').fetchone()
    result = {'status':'ok'}
    if slot := os.getenv('SENTINELA_SLOT'):
        result.update(slot=slot, scheduler=scheduler.running)
    return result

@app.get('/login',response_class=HTMLResponse)
def login_page(request:Request): return templates.TemplateResponse(request,'login.html',{'error':False})
@app.post('/login',response_class=HTMLResponse)
def login(request:Request,username:str=Form(),password:str=Form()):
    if secrets.compare_digest(username,config.ADMIN_USERNAME) and admin_hash and password_hash.verify(password,admin_hash):
        request.session.clear(); request.session['authenticated']=True; return redirect('/')
    return templates.TemplateResponse(request,'login.html',{'error':True},status_code=401)
@app.post('/logout')
def logout(request:Request): request.session.clear(); return redirect('/login')

app.state.scheduler = scheduler
templates.env.globals.update(categories=board.CATEGORIES, sources=board.SOURCES, sidebar_state=board.sidebar_state)

@app.get('/pending',response_class=HTMLResponse)
@app.get('/',response_class=HTMLResponse)
def dashboard(request:Request):
    return templates.TemplateResponse(request,'dashboard.html',board.dashboard_data(request))

@app.get('/dashboard/partial',response_class=HTMLResponse)
def dashboard_partial(request:Request):
    return templates.TemplateResponse(request,'partials/dashboard_content.html',
                                     dict(board.dashboard_data(request), refresh=True))

CONVERSATION_STATUS = {
    'awaiting_seller': 'Vendedor deve retornar', 'awaiting_customer': 'Aguardando cliente',
    'closed': 'Conversa encerrada', 'unknown': 'Requer leitura',
}


def conversation_view(row):
    item = dict(row)
    item['analysis'] = None
    if item['last_analysis_at'] and item['updated_at'] <= item['last_analysis_at']:
        try:
            analysis = json.loads(item['analysis_state'] or 'null')
        except ValueError:
            analysis = None
        if isinstance(analysis, dict) and analysis.get('status') in CONVERSATION_STATUS:
            item['analysis'] = analysis
    return item


@app.get('/sellers',response_class=HTMLResponse)
def sellers(request: Request):
    with connect() as db:
        rows = board.seller_rows(db)
    return templates.TemplateResponse(request,'sellers.html',{'rows': rows})


@app.get('/reports',response_class=HTMLResponse)
def reports(request: Request):
    with connect() as db:
        rows = db.execute(f"""SELECT a.category,count(*) total,
            count(*) FILTER (WHERE {board.ACTIVE}) opened,
            count(*) FILTER (WHERE a.status='resolved') resolved,
            count(*) FILTER (WHERE a.status='false_positive') discarded
            FROM alerts a WHERE {board.COMMERCIAL} GROUP BY a.category ORDER BY total DESC,a.category""").fetchall()
    return templates.TemplateResponse(request,'reports.html',{'rows':rows})


def render_conversations(request, ident, q, list_page, message_page):
    list_page = max(1, min(list_page, 100000000))
    message_page = max(1, min(message_page, 100000000))
    term = q.strip()
    query = "SELECT c.*,i.seller_name,i.monitoring_enabled FROM conversations c JOIN instances i ON i.id=c.instance_id"
    with connect() as db:
        rows = db.execute(query+""" WHERE instr(lower(coalesce(c.contact_name,'')),lower(?)) > 0
                OR instr(coalesce(c.contact_phone,''),?) > 0 OR instr(lower(i.seller_name),lower(?)) > 0
            ORDER BY c.last_message_at DESC,c.id DESC LIMIT 51 OFFSET ?""",
            (term,term,term,(list_page-1)*50)).fetchall()
        selected = (db.execute(query+' WHERE c.id=?',(ident,)).fetchone() if ident is not None
                    else rows[0] if rows else None)
        if ident is not None and not selected:
            raise HTTPException(404)
        messages = db.execute("""SELECT * FROM messages WHERE conversation_id=?
            ORDER BY timestamp DESC,id DESC LIMIT 51 OFFSET ?""",
            (selected['id'],(message_page-1)*50)).fetchall() if selected else []
    return templates.TemplateResponse(request,'conversations.html', {
        'rows':[conversation_view(row) for row in rows[:50]], 'statuses':CONVERSATION_STATUS,
        'c':conversation_view(selected) if selected else None, 'messages':messages[:50][::-1],
        'list_page':list_page,'more_rows':len(rows)>50,'page':message_page,'more':len(messages)>50,'q':term,
    })


@app.get('/conversations', response_class=HTMLResponse)
def conversations(request: Request, q: str = '', page: int = 1):
    return render_conversations(request,None,q,page,1)


@app.get('/conversations/{ident}', response_class=HTMLResponse)
def conversation_detail(request: Request, ident: int, page: int = 1, q: str = '', list_page: int = 1):
    return render_conversations(request,ident,q,list_page,page)


@app.get('/history',response_class=HTMLResponse)
def history(request: Request, page: int = 1, q: str = '', status: str = ''):
    page = max(1, min(page, 100000000))
    term = q.strip()
    conditions = []
    params = []
    if term:
        conditions.append("""(instr(lower(i.seller_name), lower(?)) > 0
            OR instr(lower(coalesce(c.contact_name,'')), lower(?)) > 0
            OR instr(coalesce(c.contact_phone,''), ?) > 0)""")
        params.extend([term] * 3)
    if status:
        conditions.append('a.status = ?')
        params.append(status)
    where = ' WHERE ' + ' AND '.join(conditions) if conditions else ''
    with connect() as db:
        rows = db.execute(board.SELECT + where + ' ORDER BY a.updated_at DESC,a.id DESC LIMIT 51 OFFSET ?',
                          [*params, (page - 1) * 50]).fetchall()
    return templates.TemplateResponse(request, 'history.html', {
        'alerts': rows[:50], 'more': len(rows) > 50, 'page': page, 'q': term, 'status': status,
    })

def render_alert(request, alert_id, partial):
    with connect() as db:
        row=db.execute(board.SELECT+' WHERE a.id=?',(alert_id,)).fetchone()
        if not row: raise HTTPException(404)
        keys=row['evidence_key'].split(',')
        messages=db.execute('SELECT * FROM messages WHERE conversation_id=? AND external_message_id IN ('+
                            ','.join('?' for _ in keys)+') ORDER BY timestamp,id',(row['conversation_id'],*keys)).fetchall()
        updates=db.execute('SELECT status,changed_at FROM alert_updates WHERE alert_id=? ORDER BY id',(alert_id,)).fetchall()
    return templates.TemplateResponse(request,'partials/alert_detail.html' if partial else 'alert.html',
        {'alert':board.presentation(row),'messages':messages,'updates':updates,'in_drawer':partial})

@app.get('/alerts/{alert_id}',response_class=HTMLResponse)
def alert_detail(request:Request,alert_id:int):
    return render_alert(request,alert_id,request.headers.get('HX-Target')=='drawer-content')

@app.post('/alerts/{alert_id}/{status}')
def set_alert(request:Request,alert_id:int,status:str):
    if status not in ('resolved','false_positive','following'): raise HTTPException(400)
    stamp=timestamp()
    with connect() as db:
        if not db.execute('SELECT id FROM alerts WHERE id=?',(alert_id,)).fetchone(): raise HTTPException(404)
        db.execute('UPDATE alerts SET status=?,updated_at=?,resolved_at=? WHERE id=? AND status!=?',
                   (status,stamp,stamp if status!='following' else None,alert_id,status))
    if request.headers.get('HX-Request'):
        response = (render_alert(request,alert_id,True) if request.headers.get('HX-Target')=='drawer-content'
                    else HTMLResponse('',status_code=204))
        response.headers['HX-Trigger']='boardChanged'
        return response
    return redirect('/')

@app.get('/connections',response_class=HTMLResponse)
def connections(request:Request):
    with connect() as db:
        instances=db.execute('SELECT * FROM instances ORDER BY created_at DESC').fetchall()
        events=db.execute("""SELECT e.*,i.seller_name FROM operational_events e
            LEFT JOIN conversations c ON e.source='conversation' AND c.id=e.scope
            LEFT JOIN instances i ON i.id=CASE WHEN e.source='conversation' THEN c.instance_id ELSE e.scope END
            ORDER BY recovered_at IS NOT NULL,started_at DESC""").fetchall()
        outages=db.execute(board.SELECT+" WHERE a.rule_code='R006' ORDER BY a.updated_at DESC").fetchall()
    return templates.TemplateResponse(request,'connections.html',{'instances':instances,'events':events,'outages':outages,'error':request.query_params.get('error')})
@app.post('/connections')
async def create_connection(seller_name:str=Form()):
    seller_name=seller_name.strip()
    if not seller_name or len(seller_name)>100: raise HTTPException(400)
    name='sentinela-'+uuid.uuid4().hex[:16]; token=secrets.token_urlsafe(32)
    try: result=await evolution.create(name,token)
    except evolution.EvolutionError: return redirect('/connections?'+urlencode({'error':'Não foi possível criar a instância no Evolution Go.'}))
    gateway_id=result.get('instanceId') or result.get('id') or name
    with connect() as db:
        db.execute('INSERT INTO instances(seller_name,instance_name,token,gateway_id,created_at,updated_at) VALUES(?,?,?,?,?,?)',(seller_name,name,token,gateway_id,timestamp(),timestamp()))
        ident=db.execute('SELECT last_insert_rowid()').fetchone()[0]
    return redirect(f'/connections/{ident}/connect')

def instance(ident):
    with connect() as db: row=db.execute('SELECT * FROM instances WHERE id=?',(ident,)).fetchone()
    if not row or not row['instance_name'].startswith('sentinela-'): raise HTTPException(404)
    return row
@app.get('/connections/{ident}/connect',response_class=HTMLResponse)
async def connection_qr(request:Request,ident:int):
    row=instance(ident)
    try:
        try:
            state = await evolution.status(row['token'])
            if state.get('connected') and state.get('loggedIn'):
                with connect() as db:
                    monitor.record_connection(db, ident, 'connected')
                return templates.TemplateResponse(request,'qr.html',{'instance':row,'qr':None,'error':'Esta instância já está conectada ao WhatsApp.'})
        except evolution.EvolutionError:
            pass
        try:
            await evolution.connect(row['token'])
        except evolution.EvolutionError as exc:
            logging.getLogger('sentinela').warning('gateway_connect_failed: %s', exc)
            return templates.TemplateResponse(request,'qr.html',{'instance':row,'qr':None,'error':f'Falha ao iniciar conexão: {exc}. Verifique os logs do Evolution Go.'})
        try:
            data=await evolution.qr(row['token'])
        except evolution.EvolutionError as exc:
            logging.getLogger('sentinela').warning('gateway_qr_failed: %s', exc)
            return templates.TemplateResponse(request,'qr.html',{'instance':row,'qr':None,'error':f'Falha ao consultar QR Code: {exc}.'})
        qr = data.get('Qrcode') or data.get('qrcode') or data.get('code')
        if isinstance(qr, str) and qr.startswith('iVBORw0KGgo'):
            qr = 'data:image/png;base64,' + qr
        if not isinstance(qr, str) or not qr.startswith('data:image/png;base64,'):
            logging.getLogger('sentinela').warning('gateway_qr_format_unknown: fields=%s', sorted(data.keys()) if isinstance(data, dict) else [])
            qr = None
        with connect() as db: db.execute("UPDATE instances SET connection_status='waiting_qr',updated_at=? WHERE id=?",(timestamp(),ident))
        return templates.TemplateResponse(request,'qr.html',{'instance':row,'qr':qr,'error':None})
    except evolution.EvolutionError:
        return templates.TemplateResponse(request,'qr.html',{'instance':row,'qr':None,'error':'Não foi possível obter o QR Code. Verifique o gateway e o webhook.'})
@app.post('/connections/{ident}/reconnect')
async def reconnect(ident:int):
    row=instance(ident)
    try: await evolution.reconnect(row['token'])
    except evolution.EvolutionError: return redirect('/connections?error=Falha+ao+reconectar')
    return redirect(f'/connections/{ident}/connect')
@app.post('/connections/{ident}/toggle')
def toggle(ident:int):
    instance(ident)
    with connect() as db: db.execute('UPDATE instances SET monitoring_enabled=1-monitoring_enabled,updated_at=? WHERE id=?',(timestamp(),ident))
    return redirect('/connections')
@app.post('/connections/{ident}/delete')
async def delete(ident:int):
    row=instance(ident)
    try: await evolution.delete(row['gateway_id'])
    except evolution.EvolutionError: return redirect('/connections?error=Falha+ao+remover+no+gateway')
    with connect() as db: db.execute('DELETE FROM instances WHERE id=?',(ident,))
    return redirect('/connections')
@app.get('/engine',response_class=HTMLResponse)
@app.get('/settings',response_class=HTMLResponse)
def settings_page(request:Request):
    with connect() as db:
        cfg = settings(db)
        ai = inference.dashboard(db)
    return templates.TemplateResponse(request,'engine.html' if request.url.path=='/engine' else 'settings.html',{'cfg':cfg,'ai':ai,
        'probe':inference.LABELS.get(request.query_params.get('probe')), 'error':request.query_params.get('error')})

@app.post('/settings/ai/test')
async def test_ai_connection():
    items = [dict(id='1',direction='inbound',text='Ainda aguardo a proposta prometida.')]
    with connect() as db:
        _, status = await inference.infer(db, items)
    return redirect('/settings?'+urlencode({'probe':status}))
@app.post('/settings')
async def save_settings(request:Request):
    form=await request.form()
    try:
        values={k:str(form.get(k,'')) for k in ('monitor_interval_minutes','response_timeout_minutes','business_start','business_end','message_limit','message_retention_days')}
        for k,low,high in [('monitor_interval_minutes',1,1440),('response_timeout_minutes',1,10080),('message_limit',1,200),('message_retention_days',1,3650)]:
            if not low<=int(values[k])<=high: raise ValueError()
        if datetime.strptime(values['business_start'],'%H:%M').time()>=datetime.strptime(values['business_end'],'%H:%M').time(): raise ValueError()
        days=form.getlist('business_days')
        if not days or any(d not in '0123456' or len(d)!=1 for d in days): raise ValueError()
        values['business_days']=','.join(sorted(set(days)))
        for i in range(1,8): values[f'rule_R{i:03d}']='1' if form.get(f'rule_R{i:03d}') else '0'
    except (ValueError,TypeError): return redirect('/settings?error=Configura%C3%A7%C3%A3o+inv%C3%A1lida')
    with connect() as db: db.executemany('INSERT OR REPLACE INTO settings VALUES(?,?)',values.items())
    schedule(); return redirect('/settings')
