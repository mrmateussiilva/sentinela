# Sentinela

Monitoramento passivo de contas corporativas autorizadas, com ciência dos funcionários. Não envia mensagens. Execute uma única réplica e um único worker para evitar schedulers concorrentes.

## Executar

Copie `.env.example` para `.env`, preencha `ADMIN_PASSWORD`, `SECRET_KEY` (32 caracteres ou mais), `WEBHOOK_SECRET` (24 caracteres ou mais), `EVOLUTION_API_KEY` e `WEBHOOK_BASE_URL` (URL HTTPS pública do Sentinela). Configure opcionalmente `LLM_BASE_URL` (incluindo `/v1` se aplicável), `LLM_API_KEY` e `LLM_MODEL`. Gere segredos com `python -c 'import secrets; print(secrets.token_urlsafe(48))'`. Em produção use HTTPS; em desenvolvimento local configure `APP_ENV=development`. Inicie com `docker compose up -d --build`. O volume persiste o SQLite. Configure o proxy reverso para não registrar URLs do webhook, que contém um segredo. Proteja o acesso externo ao painel, configure cabeçalhos de proxy confiáveis e backups protegidos.

Instâncias são criadas com prefixo `sentinela-` e token individual. A API usa os contratos descritos na [documentação pública Evolution Go](https://github.com/evolution-foundation/evolution-go/blob/main/docs/wiki/guias-api/api-instances.md). A documentação da versão da VPS e o gateway real não foram acessíveis, nem foram fornecidas credenciais: **integração real, payloads e eventos não foram validados**. Não conecte contas de produção antes de validar a versão, webhook, recebimento e reconexão com uma conta de teste. A URL de webhook é um segredo portador; use HTTPS e não registre URLs em proxies. A retenção apaga mensagens; evidências textuais de ocorrências permanecem até a exclusão da conexão.

As regras R001 e R002 usam a leitura local. A R004 também reconhece promessas explícitas localmente. A análise semântica pode identificar orçamento, compromisso, evento, cobrança repetida e pagamento. R006 depende de transição de estado observada. A IA usa contexto limitado e pode falhar; a ausência de alertas não garante que não haja pendências. A detecção de mensagens finais é heurística. Feriados não são considerados. As chamadas externas têm timeout; falhas não apagam mensagens.

## Inferência durante a validação comercial

Use uma conta **Workers Free** e um token restrito à conta com permissão de executar Workers AI. Em `.env`, copie as variáveis de IA de `.env.example`, substitua `ACCOUNT_ID` no endereço por seu identificador e preencha `LLM_API_KEY`. Reinicie o processo para carregar a configuração. O modo `AI_FREE_ONLY=true` aceita exclusivamente o endpoint oficial e o modelo Granite indicado. Para migrar, configure explicitamente outro endpoint/modelo e `AI_FREE_ONLY=false`. Outros modelos não possuem tarifa de Neurons cadastrada.

Em **Configurações → Inteligência artificial**, use **Testar conexão com mensagem sintética**. O teste solicita `response_format={"type":"json_object"}`, valida o esquema e as evidências, e usa o mesmo orçamento das conversas. “Operacional” indica que essa chamada devolveu uma classificação válida. Após recusa explícita do formato, a classificação normal solicita JSON por instrução no mesmo endpoint e continua validando a resposta. Um novo teste volta a experimentar JSON Mode.

A franquia é de 10.000 Neurons por conta e por dia UTC. O Sentinela admite até 8.000 no seu SQLite, usando 1.542 Neurons por milhão de tokens de entrada e 10.158 por milhão de saída no Granite. Antes de cada chamada, reserva a saída máxima e uma estimativa conservadora da entrada. Após a resposta, usa os tokens informados pelo provedor. Chamadas sem métricas, inclusive timeouts, mantêm a reserva. Os totais de tokens mostram apenas uso informado. O limite local cobre as aplicações que compartilham este banco. Outras aplicações com a mesma conta também consomem a franquia da Cloudflare. [Preços e renovação do Workers AI](https://developers.cloudflare.com/workers-ai/platform/pricing/)

O provedor recebe papéis, datas e fragmentos de vocabulário comercial em português com IDs temporários. Mídias, mensagens com indícios de documentos ou dados bancários e textos longos são omitidos. A minimização pode eliminar nuances. O monitor preserva pendências em SQLite, retenta falhas temporárias e reavalia prazos de compromissos abertos localmente. Uma resposta inválida mantém a leitura local até que haja novo contexto. Compromissos abertos podem ser concluídos pelo gestor no quadro.

## Deploy blue/green

A barra lateral exibe a versão incorporada à imagem pelo GitHub Actions. Use tags como `v0.3.0` no commit da versão. Em commits posteriores, a identificação inclui a distância desde a tag e o hash curto. Sem tags de versão, é exibido o hash. Para incorporar uma tag criada depois da publicação, execute novamente o workflow pela opção **Run workflow** na `main` enquanto ela apontar para esse commit.

Em cada push e pull request, o GitHub Actions executa os testes em Python 3.12 e, se passarem, constrói a imagem Linux amd64. Um push em main publica no GHCR e entrega o digest testado ao deploy por SSH. A VPS continua usando o Caddy do host, o arquivo /opt/sentinela/.env e o volume SQLite descoberto na montagem /app/data do container ativo. Reserve as portas locais 18081 e 18082. O primeiro deploy migra do Compose na porta 8080. Depois, os containers são sentinela-blue e sentinela-green, gerenciados pelo script. Para logs use docker logs no slot ativo.

Antes do primeiro push:

1. No GitHub, habilite Actions e crie o environment production com DEPLOY_HOST, DEPLOY_USER, DEPLOY_KEY (chave privada dedicada) e DEPLOY_KNOWN_HOSTS (linha de known_hosts da VPS, conferida pelo console do provedor). Instale a chave pública correspondente no usuário SSH da VPS. O script assume porta SSH 22022 e permissões para Docker, edição de /etc/caddy/sentinela.caddy e reload do serviço Caddy.
2. O workflow publica e baixa a imagem por digest usando o token temporário do Actions. A autenticação no GHCR na VPS usa uma configuração temporária do Docker. Guarde o .env exclusivamente na VPS, no formato CHAVE=valor literal aceito por docker run --env-file.
3. Confira se o banco está em /app/data e se há backup consistente. O arquivo /etc/caddy/sentinela.caddy deve ter uma linha reverse_proxy 127.0.0.1:8080 para a migração inicial. Não altere a configuração do proxy durante um deploy.
4. Acompanhe os jobs test, image e deploy. O candidato sobe sem scheduler. A troca valida o slot em /health diretamente e via HTTPS, encerra o anterior e ativa o scheduler do novo. Em falhas tratadas durante a troca, o script tenta restaurar o proxy e o container anterior. A reversão de código exige esquema SQLite compatível entre versões e não reverte dados. Não use docker compose up para atualizar a produção após a migração.

Para republicar uma versão conhecida, execute na VPS: bash deploy/switch.sh 'ghcr.io/mrmateussiilva/sentinela@sha256:DIGEST_ANTERIOR'. Mantenha uma cópia atual do script para essa operação manual.

## Design da interface

A skill local [UI UX Pro Max](https://github.com/nextlevelbuilder/ui-ux-pro-max-skill/tree/96cb393334889490f551333ebbc0257852df712e/.claude/skills/ui-ux-pro-max) está em `.agents/skills/ui-ux-pro-max`. Para consultar as diretrizes de acessibilidade durante o desenvolvimento, execute `python3 .agents/skills/ui-ux-pro-max/scripts/search.py "keyboard focus" --domain ux`. Use descrições genéricas da interface nas consultas.
