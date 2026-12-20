"""Evolution Go integration, based on its published instance API documentation."""
import secrets
from urllib.parse import quote
import httpx
import config

class EvolutionError(Exception): pass

async def request(method, path, token=None, body=None):
    if not config.EVOLUTION_BASE_URL or not (token or config.EVOLUTION_API_KEY):
        raise EvolutionError('Evolution Go não configurado')
    try:
        async with httpx.AsyncClient(timeout=12, follow_redirects=False) as client:
            r = await client.request(method, config.EVOLUTION_BASE_URL + path, headers={'apikey': token or config.EVOLUTION_API_KEY}, json=body)
            r.raise_for_status()
            return r.json().get('data', {})
    except httpx.HTTPStatusError as exc:
        raise EvolutionError(f'Gateway retornou HTTP {exc.response.status_code}') from exc
    except (httpx.HTTPError, ValueError, AttributeError) as exc:
        raise EvolutionError('Gateway indisponível ou resposta inválida') from exc

async def list_instances(): return await request('GET','/instance/all')
async def info(gateway_id): return await request('GET','/instance/info/'+quote(gateway_id,safe=''))
async def create(name, token):
    return await request('POST','/instance/create',body={'name':name,'token':token})
async def connect(token):
    if not config.WEBHOOK_BASE_URL or not config.WEBHOOK_SECRET: raise EvolutionError('Webhook não configurado')
    url = config.WEBHOOK_BASE_URL + '/webhook/' + quote(config.WEBHOOK_SECRET, safe='')
    return await request('POST','/instance/connect',token,{'webhookUrl':url,'subscribe':['MESSAGE','SEND_MESSAGE','CONNECTION']})
async def qr(token): return await request('GET','/instance/qr',token)
async def status(token):
    data = await request('GET','/instance/status',token)
    if isinstance(data, dict):
        return {**data, 'connected': data.get('connected', data.get('Connected', False)), 'loggedIn': data.get('loggedIn', data.get('LoggedIn', False)), 'myJid': data.get('myJid', data.get('MyJid'))}
    raise EvolutionError('Gateway retornou status inválido')
async def reconnect(token): return await request('POST','/instance/reconnect',token,{})
async def delete(gateway_id): return await request('DELETE','/instance/delete/'+quote(gateway_id,safe=''))
