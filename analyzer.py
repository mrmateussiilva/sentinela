from datetime import date
from typing import Literal
import re
from pydantic import BaseModel, Field

class Classification(BaseModel):
    status: Literal['awaiting_seller','awaiting_customer','closed','unknown']
    pending: bool
    severity: Literal['medium','high','critical']
    category: Literal['general','quote_pending','commitment_pending','event_pending','repeated_request','payment_pending']
    summary: str = Field(min_length=1, max_length=600)
    expected_action: str = Field(min_length=1, max_length=600)
    event_date: date | None = None
    delivery_deadline: date | None = None
    payment_reported: bool = False
    evidence_message_ids: list[str] = Field(default_factory=list)
    confidence: float = Field(ge=0,le=1)

# Scan the current turn so a follow-up does not erase the subject of the request.
def local_analysis(messages):
    last = messages[-1]
    turn = []
    for message in reversed(messages):
        if message['direction'] != last['direction']:
            break
        turn.append(message)

    def result(status, summary, action, evidence, category='general'):
        return dict(source='local', status=status, summary=summary, expected_action=action,
                    category=category, evidence_message_ids=list(dict.fromkeys(
                        [evidence['external_message_id'], last['external_message_id']])))

    if last['direction'] == 'inbound':
        payment = re.compile(r'\b(paguei|(?:fiz|enviei|realizei) (?:o )?(?:pix|pagamento|transferência)|pagamento (?:feito|realizado|efetuado)|(?:segue|enviei|aqui está) (?:o )?comprovante)\b', re.I)
        for message in turn:
            content = message['content'] or ''
            match = payment.search(content)
            if match and not re.search(r'\b(não|nao|nunca|se)\b[^.!?]*$', content[:match.start()], re.I) and not content[match.end():].lstrip().startswith('?'):
                return result('awaiting_seller', 'O cliente informou um pagamento e ainda não recebeu resposta.',
                              'Conferir o pagamento e retornar ao cliente.', message, 'payment_pending')
        if re.fullmatch(r'\s*(obrigad[oa]|valeu|tchau|até logo|até mais)[!.\s🙏👍]*', last['content'] or '', re.I):
            return result('closed', 'O cliente encerrou a troca com um agradecimento ou despedida.',
                          'Nenhuma ação identificada.', last)
        for message in turn:
            if re.search(r'\b(orçamento|orcamento|cotação|cotacao|preço|preco)\b', message['content'] or '', re.I):
                return result('awaiting_seller', 'O cliente mencionou preço ou orçamento e aguarda retorno.',
                              'Revisar a solicitação e responder ao cliente.', message)
        if last['message_type'] == 'text' and '?' in (last['content'] or ''):
            return result('awaiting_seller', 'A última pergunta do cliente está sem resposta.',
                          'Responder à pergunta do cliente.', last)
    else:
        if re.search(r'\b(vou|iremos|vamos) (?:te |lhe )?(enviar|mandar|verificar|confirmar|retornar)\b', last['content'] or '', re.I):
            return result('awaiting_seller', 'O vendedor assumiu um compromisso na última mensagem.',
                          'Acompanhar o retorno prometido.', last, 'commitment_pending')
        if '?' in (last['content'] or ''):
            return result('awaiting_customer', 'O vendedor fez uma pergunta ao cliente.',
                          'Aguardar a resposta do cliente.', last)
    return result('unknown', 'As mensagens não indicam com clareza quem precisa agir.',
                  'Consultar a conversa para avaliar o próximo passo.', last)
