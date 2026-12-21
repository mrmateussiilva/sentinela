# Sentinela

Monitoramento passivo de contas corporativas autorizadas, com ciência dos funcionários. Não envia mensagens. Execute uma única réplica e um único worker para evitar schedulers concorrentes.

## Executar

Copie `.env.example` para `.env`, preencha `ADMIN_PASSWORD`, `SECRET_KEY` (32 caracteres ou mais), `WEBHOOK_SECRET` (24 caracteres ou mais), `EVOLUTION_API_KEY` e `WEBHOOK_BASE_URL` (URL HTTPS pública do Sentinela). Configure opcionalmente `LLM_BASE_URL` (incluindo `/v1` se aplicável), `LLM_API_KEY` e `LLM_MODEL`. Gere segredos com `python -c 'import secrets; print(secrets.token_urlsafe(48))'`. Em produção use HTTPS; em desenvolvimento local configure `APP_ENV=development`. Inicie com `docker compose up -d --build`. O volume persiste o SQLite. Configure o proxy reverso para não registrar URLs do webhook, que contém um segredo. Proteja o acesso externo ao painel, configure cabeçalhos de proxy confiáveis e backups protegidos.

Instâncias são criadas com prefixo `sentinela-` e token individual. A API usa os contratos descritos na [documentação pública Evolution Go](https://github.com/evolution-foundation/evolution-go/blob/main/docs/wiki/guias-api/api-instances.md). A documentação da versão da VPS e o gateway real não foram acessíveis, nem foram fornecidas credenciais: **integração real, payloads e eventos não foram validados**. Não conecte contas de produção antes de validar a versão, webhook, recebimento e reconexão com uma conta de teste. A URL de webhook é um segredo portador; use HTTPS e não registre URLs em proxies. A retenção apaga mensagens; evidências textuais de ocorrências permanecem até a exclusão da conexão.

As regras R001 e R002 são determinísticas; R003, R004, R005 e R007 dependem da IA e de categorias exatas. R006 depende de transição de estado observada. A IA usa contexto limitado e pode falhar; a ausência de alertas não garante que não haja pendências. A detecção de mensagens finais é heurística. Feriados não são considerados. As chamadas externas têm timeout; falhas não apagam mensagens.

## Deploy blue/green

Em cada push e pull request, o GitHub Actions executa os testes em Python 3.12 e, se passarem, constrói a imagem Linux amd64. Um push em main publica no GHCR e entrega o digest testado ao deploy por SSH. A VPS continua usando o Caddy do host, o arquivo /opt/sentinela/.env e o volume SQLite descoberto na montagem /app/data do container ativo. Reserve as portas locais 18081 e 18082. O primeiro deploy migra do Compose na porta 8080. Depois, os containers são sentinela-blue e sentinela-green, gerenciados pelo script. Para logs use docker logs no slot ativo.

Antes do primeiro push:

1. No GitHub, habilite Actions e crie o environment production com DEPLOY_HOST, DEPLOY_USER, DEPLOY_KEY (chave privada dedicada) e DEPLOY_KNOWN_HOSTS (linha de known_hosts da VPS, conferida pelo console do provedor). Instale a chave pública correspondente no usuário SSH da VPS. O script assume porta SSH 22022 e permissões para Docker, edição de /etc/caddy/sentinela.caddy e reload do serviço Caddy.
2. O workflow publica e baixa a imagem por digest usando o token temporário do Actions. A autenticação no GHCR na VPS usa uma configuração temporária do Docker. Guarde o .env exclusivamente na VPS, no formato CHAVE=valor literal aceito por docker run --env-file.
3. Confira se o banco está em /app/data e se há backup consistente. O arquivo /etc/caddy/sentinela.caddy deve ter uma linha reverse_proxy 127.0.0.1:8080 para a migração inicial. Não altere a configuração do proxy durante um deploy.
4. Acompanhe os jobs test, image e deploy. O candidato sobe sem scheduler. A troca valida o slot em /health diretamente e via HTTPS, encerra o anterior e ativa o scheduler do novo. Em falhas tratadas durante a troca, o script tenta restaurar o proxy e o container anterior. A reversão de código exige esquema SQLite compatível entre versões e não reverte dados. Não use docker compose up para atualizar a produção após a migração.

Para republicar uma versão conhecida, execute na VPS: bash deploy/switch.sh 'ghcr.io/mrmateussiilva/sentinela@sha256:DIGEST_ANTERIOR'. Mantenha uma cópia atual do script para essa operação manual.
