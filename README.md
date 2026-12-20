# Sentinela

Monitoramento passivo de contas corporativas autorizadas, com ciência dos funcionários. Não envia mensagens. Execute uma única réplica e um único worker para evitar schedulers concorrentes.

## Executar

Copie `.env.example` para `.env`, preencha `ADMIN_PASSWORD`, `SECRET_KEY` (32 caracteres ou mais), `WEBHOOK_SECRET` (24 caracteres ou mais), `EVOLUTION_API_KEY` e `WEBHOOK_BASE_URL` (URL HTTPS pública do Sentinela). Configure opcionalmente `LLM_BASE_URL` (incluindo `/v1` se aplicável), `LLM_API_KEY` e `LLM_MODEL`. Gere segredos com `python -c 'import secrets; print(secrets.token_urlsafe(48))'`. Em produção use HTTPS; em desenvolvimento local configure `APP_ENV=development`. Inicie com `docker compose up -d --build`. O volume persiste o SQLite. Configure o proxy reverso para não registrar URLs do webhook, que contém um segredo. Proteja o acesso externo ao painel, configure cabeçalhos de proxy confiáveis e backups protegidos.

Instâncias são criadas com prefixo `sentinela-` e token individual. A API usa os contratos descritos na [documentação pública Evolution Go](https://github.com/evolution-foundation/evolution-go/blob/main/docs/wiki/guias-api/api-instances.md). A documentação da versão da VPS e o gateway real não foram acessíveis, nem foram fornecidas credenciais: **integração real, payloads e eventos não foram validados**. Não conecte contas de produção antes de validar a versão, webhook, recebimento e reconexão com uma conta de teste. A URL de webhook é um segredo portador; use HTTPS e não registre URLs em proxies. A retenção apaga mensagens; evidências textuais de ocorrências permanecem até a exclusão da conexão.

As regras R001 e R002 são determinísticas; R003, R004, R005 e R007 dependem da IA e de categorias exatas. R006 depende de transição de estado observada. A IA usa contexto limitado e pode falhar; a ausência de alertas não garante que não haja pendências. A detecção de mensagens finais é heurística. Feriados não são considerados. As chamadas externas têm timeout; falhas não apagam mensagens.
