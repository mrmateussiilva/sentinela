from datetime import datetime, timezone
import hmac
import json
import logging
from fastapi import BackgroundTasks, APIRouter, HTTPException, Request
import monitor
import config
from database import connect

router = APIRouter()
def now(): return datetime.now(timezone.utc).isoformat()

def ingest(db, payload, *, on_message=None):
    name = payload.get('instance') or payload.get('instanceName')
    if isinstance(name, dict): name = name.get('name')
    inst = db.execute('SELECT * FROM instances WHERE instance_name=?', (name,)).fetchone()
    if not inst: return False
    event = str(payload.get('event','')).upper().replace('.', '_')
    data = payload.get('data') or {}
    if event in ('CONNECTED','DISCONNECTED','LOGGED_OUT','LOGGEDOUT','CONNECTION_UPDATE'):
        state = 'connected' if event == 'CONNECTED' else 'disconnected'
        if event == 'CONNECTION_UPDATE':
            value = data.get('state') if isinstance(data, dict) else None
            if value not in ('open','connected','close','closed','disconnected'): return False
            state = 'connected' if value in ('open','connected') else 'disconnected'
        monitor.record_connection(db, inst['id'], state)
        return True
    if event not in ('MESSAGE','SENDMESSAGE','SEND_MESSAGE','MESSAGES_UPSERT'): return False
    if not isinstance(data, dict): return False
    info = data.get('Info') or {}
    if not isinstance(info, dict): return False
    if info.get('IsGroup'): return False
    key = data.get('key') or {'remoteJid': info.get('Chat', ''), 'id': info.get('ID'), 'fromMe': info.get('IsFromMe', False)}
    remote = key.get('remoteJid','')
    if not isinstance(remote,str) or not remote.endswith(('@s.whatsapp.net', '@lid')) or not key.get('id'): return False
    msg = data.get('message') or data.get('Message') or {}
    if not isinstance(msg,dict): return False
    content = msg.get('conversation') or (msg.get('extendedTextMessage') or {}).get('text')
    typ = 'text' if content else next((x for x in ('audioMessage','imageMessage','documentMessage','videoMessage') if x in msg), None)
    if not typ: return False
    try:
        raw_timestamp = data.get('messageTimestamp') or info.get('Timestamp')
        try:
            stamp = datetime.fromtimestamp(int(raw_timestamp), timezone.utc).isoformat()
        except (ValueError, TypeError):
            parsed = datetime.fromisoformat(str(raw_timestamp).replace('Z', '+00:00'))
            if parsed.tzinfo is None: return False
            stamp = parsed.astimezone(timezone.utc).isoformat()
    except (ValueError,TypeError,OverflowError,OSError): return False
    current = now()
    # SenderAlt refers to the customer only on inbound messages; RecipientAlt on outbound.
    alternate = info.get('RecipientAlt') if key.get('fromMe') else info.get('SenderAlt')
    valid = lambda value: isinstance(value, str) and value.endswith(('@s.whatsapp.net', '@lid'))
    addresses = [remote]
    if valid(alternate) and alternate != remote and alternate.rsplit('@', 1)[-1] != remote.rsplit('@', 1)[-1]:
        addresses.append(alternate)
    found = []
    for address in addresses:
        row = db.execute('SELECT conversation_id AS id FROM conversation_aliases WHERE instance_id=? AND remote_id=? UNION SELECT id FROM conversations WHERE instance_id=? AND remote_id=?', (inst['id'], address, inst['id'], address)).fetchone()
        if row and row['id'] not in found: found.append(row['id'])
    phone = next((a.split('@')[0] for a in addresses if a.endswith('@s.whatsapp.net')), None)
    if not found:
        db.execute('INSERT INTO conversations(instance_id,remote_id,contact_name,contact_phone,created_at,updated_at) VALUES(?,?,?,?,?,?)',(inst['id'],remote,(data.get('pushName') or info.get('PushName')) if not key.get('fromMe') else None,phone,current,current))
        found.append(db.execute('SELECT last_insert_rowid()').fetchone()[0])
    conv = found[0]
    for duplicate in found[1:]:
        db.execute('DELETE FROM messages WHERE conversation_id=? AND external_message_id IN (SELECT external_message_id FROM messages WHERE conversation_id=?)', (duplicate, conv))
        db.execute('UPDATE messages SET conversation_id=? WHERE conversation_id=?', (conv, duplicate))
        db.execute('UPDATE alerts SET conversation_id=? WHERE conversation_id=?', (conv, duplicate))
        db.execute('UPDATE conversation_aliases SET conversation_id=? WHERE conversation_id=?', (conv, duplicate))
        old = db.execute('SELECT remote_id, contact_name, contact_phone, last_message_at FROM conversations WHERE id=?', (duplicate,)).fetchone()
        db.execute("UPDATE conversations SET contact_name=COALESCE(contact_name,?),contact_phone=COALESCE(contact_phone,?),last_message_at=MAX(COALESCE(last_message_at,''),COALESCE(?,'')) WHERE id=?", (old['contact_name'], old['contact_phone'], old['last_message_at'], conv))
        db.execute('INSERT OR REPLACE INTO conversation_aliases(instance_id,remote_id,conversation_id) VALUES(?,?,?)', (inst['id'], old['remote_id'], conv))
        db.execute('DELETE FROM conversations WHERE id=?', (duplicate,))
    for address in addresses:
        db.execute('INSERT OR REPLACE INTO conversation_aliases(instance_id,remote_id,conversation_id) VALUES(?,?,?)', (inst['id'], address, conv))
    if phone: db.execute('UPDATE conversations SET contact_phone=COALESCE(contact_phone,?) WHERE id=?', (phone, conv))
    result = db.execute('INSERT OR IGNORE INTO messages(conversation_id,external_message_id,direction,message_type,content,timestamp,created_at) VALUES(?,?,?,?,?,?,?)',(conv,str(key['id']),'outbound' if key.get('fromMe') else 'inbound',typ,content,stamp,current))
    if result.rowcount:
        db.execute('UPDATE conversations SET last_message_at=MAX(COALESCE(last_message_at,?),?),updated_at=?,contact_name=COALESCE(?,contact_name) WHERE id=?',(stamp,stamp,current,(data.get('pushName') or info.get('PushName')) if not key.get('fromMe') else None,conv))
        db.execute('UPDATE instances SET last_activity_at=?,updated_at=? WHERE id=?',(current,current,inst['id']))
        if on_message is not None:
            on_message(conv)
    return bool(result.rowcount)

@router.post('/webhook/{secret}', include_in_schema=False)
async def webhook(secret: str, request: Request, background_tasks: BackgroundTasks):
    if not config.WEBHOOK_SECRET or not hmac.compare_digest(secret,config.WEBHOOK_SECRET): raise HTTPException(404)
    try: payload = await request.json()
    except ValueError: raise HTTPException(400)
    if not isinstance(payload,dict): raise HTTPException(400)
    data = payload.get('data')
    data = data if isinstance(data, dict) else {}
    key = data.get('key') or data.get('Info')
    key = key if isinstance(key, dict) else {}
    chat = key.get('remoteJid') or key.get('Chat') or ''
    domain = chat.rsplit('@', 1)[-1] if isinstance(chat, str) and '@' in chat else ''
    chat_kind = domain if domain in {'s.whatsapp.net', 'lid', 'g.us', 'broadcast'} else 'other'
    raw_event = str(payload.get('event', '')).upper().replace('.', '_')
    allowed = {'MESSAGE', 'MESSAGES_UPSERT', 'SENDMESSAGE', 'SEND_MESSAGE', 'CONNECTED', 'DISCONNECTED', 'LOGGEDOUT', 'LOGGED_OUT', 'CONNECTION_UPDATE'}
    event = raw_event if raw_event in allowed else 'other'
    with connect() as db:
        instance_name = payload.get('instance') or payload.get('instanceName')
        if isinstance(instance_name, dict): instance_name = instance_name.get('name')
        instance_row = db.execute('SELECT phone_number FROM instances WHERE instance_name=?', (instance_name,)).fetchone() if isinstance(instance_name, str) else None
        known = bool(instance_row)
        saved = ingest(db, payload, on_message=lambda cid: background_tasks.add_task(monitor.check_conversation, cid))
    logging.getLogger('sentinela').info(json.dumps({
        'event': 'webhook_received', 'type': event, 'known_instance': known,
        'has_data': bool(data), 'has_key': bool(key), 'has_remote': bool(key.get('remoteJid') or key.get('Chat')),
        'has_id': bool(key.get('id') or key.get('ID')), 'has_message': bool(data.get('message') or data.get('Message')),
        'has_timestamp': bool(data.get('messageTimestamp') or key.get('Timestamp')),
        'chat_kind': chat_kind, 'is_group': key.get('IsGroup') is True,
        'sender_present': bool(key.get('Sender')),
        'sender_matches_chat': key.get('Sender') == key.get('Chat') if key.get('Sender') and key.get('Chat') else None,
        'instance_phone_present': bool(instance_row and instance_row['phone_number']),
        'sender_matches_instance': str(key.get('Sender', '')).split('@')[0].split(':')[0] == instance_row['phone_number'] if instance_row and instance_row['phone_number'] and key.get('Sender') else None,
        'from_me_field_present': 'IsFromMe' in key or 'fromMe' in key,
        'from_me': key.get('IsFromMe', key.get('fromMe')) if isinstance(key.get('IsFromMe', key.get('fromMe')), bool) else None,
        'processed': saved,
    }))
    return {'ok':True}
