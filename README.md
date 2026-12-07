# CTRL Fiscal

Plataforma web para gestão de **NFS-e no padrão nacional** (Sistema Nacional da NFS-e / ADN): consulta e
sincronização das notas emitidas e recebidas, importação de XML, geração do DANFSe, rascunhos de DPS,
agendamento de lotes e, de forma controlada, emissão e cancelamento.

Cada empresa (CNPJ) é um **workspace** isolado, com um único certificado digital A1 ativo e permissões por
usuário. A plataforma foi construída para uso interno e está em evolução; a seção
[Limitações atuais](#limitações-atuais-e-requisitos-para-emissão-e-cancelamento) descreve com precisão o que está
liberado e o que continua bloqueado.

> **Importante:** a **emissão** em produção está implementada atrás de uma chave própria
> (`NFSE_PRODUCTION_EMISSION_ENABLED`, desligada por padrão) e exige, em cada lote, perfil de serviço aprovado e
> confirmação individual. O **cancelamento** em produção foi habilitado pelo titular com confirmação individual de
> cada pedido. Emissão, consulta e cancelamento foram **validados tecnicamente na Produção Restrita** oficial em
> 09/10/2026 (cenário de teste, sem validade fiscal); **nenhuma DPS nem evento foi transmitido à produção** pela
> plataforma. Os testes automatizados usam um governo simulado e não substituem essa validação oficial.

---

## Sumário

- [Funcionalidades e estado](#funcionalidades-e-estado)
- [Arquitetura](#arquitetura)
- [Organização: workspaces, certificados e permissões](#organização-workspaces-certificados-e-permissões)
- [Controles de segurança](#controles-de-segurança)
- [Instalação local](#instalação-local)
- [Configuração](#configuração)
- [Migrações do banco](#migrações-do-banco)
- [Testes](#testes)
- [Implantação em VPS Linux](#implantação-em-vps-linux)
- [Migração dos dados de uma instalação local para a VPS](#migração-dos-dados-de-uma-instalação-local-para-a-vps)
- [Backup e restauração](#backup-e-restauração)
- [Integração contínua](#integração-contínua)
- [Limitações atuais e requisitos para emissão e cancelamento](#limitações-atuais-e-requisitos-para-emissão-e-cancelamento)
- [Estrutura do repositório](#estrutura-do-repositório)
- [Licença](#licença)

---

## Funcionalidades e estado

| Funcionalidade | Estado |
|---|---|
| **Sincronização ADN** (distribuição de DF-e por NSU, por empresa/CNPJ e ambiente) | Em uso, **somente leitura** em produção. Executada pelo `fiscal-worker` a cada 12 h ou sob demanda; cursor NSU persistido na mesma transação da gravação; XML que falha no parse vai para quarentena reprocessável. |
| **Consulta de notas** emitidas e recebidas, com filtros, detalhe, XML original e eventos | Em uso. |
| **Importação de XML/ZIP** de NFS-e | Em uso (job assíncrono, limites de tamanho e de XML, `defusedxml`). |
| **DANFSe** (PDF conforme NT SE/CGNFS-e 008) individual e **download em lote** (PDF, XML ou ambos em ZIP) | Em uso. Sem as fontes Microsoft licenciadas usa Liberation Sans e declara o desvio no PDF. Seleção acumulada nas notas recebidas e emitidas: marcações por ID preservadas entre pesquisas, filtros e páginas, "Ver selecionadas" com remoção individual e notas indisponíveis apontadas com o motivo; trocar workspace, ambiente ou recebidas/emitidas começa uma seleção nova. |
| **Exportação XLSX** da consulta | Em uso. |
| **Clientes (tomadores)**, perfis fiscais e **perfis de serviço** por workspace (inclusive preparados a partir das notas emitidas, com revisão e aprovação) | Em uso. |
| **Propostas de revisão dos perfis** (análise das notas e das tabelas oficiais com alternativas condicionais, fundamento e perguntas) | Em uso. A proposta não altera o perfil e, enquanto aberta, impede a aprovação. Quem administra o workspace aplica uma alternativa confirmada (o perfil continua pendente de revisão) ou a descarta com justificativa; aprovar é um passo separado. Grupos de notas emitidas sem perfil aparecem como pendência, sem configuração criada. Validado no navegador em ambiente descartável com dados fictícios. |
| **Rascunhos de DPS**: "Nova NFS-e do zero" e "usar nota como referência" (lida do XML oficial de nota emitida pela própria empresa, sem copiar a identidade fiscal), validação (XSD oficial + regras do Anexo I), prévia de IBS/CBS 2026, retenções | Em uso (nada é transmitido ao salvar ou validar). Pendências específicas para códigos ausentes, inválidos ou fora de vigência na competência nova; nada é preenchido por maioria de notas. |
| **Pendências da validação** (lista, editor, Nova NFS-e e revisão de "Emitir ou agendar") | Em uso. Painel com todas as pendências devolvidas pelo servidor, separando bloqueios (impedem emitir/agendar), avisos e informações: seção e campo, mensagem, motivo (texto oficial do Anexo I quando há código de regra; sem código, indicado como validação local), como corrigir e detalhes técnicos (código, regra, caminho XML). "Ir ao campo" no editor; cliente, perfil, empresa e certificado abrem o cadastro em nova aba, sem perder o que não foi salvo. Mostra a versão validada e pede nova validação após editar. Regras e bloqueios fiscais inalterados. |
| **Rascunhos: Pendentes, Emitidos e Todos** | Em uso. Filtro e contagens no servidor antes da paginação. Emitido = autorizado após confirmação oficial: mostra "Emitida", a situação atual da NFS-e (cancelada ou substituída) e "Ver nota", sem seleção, edição, exclusão ou novo envio. Em processamento, aguardando confirmação e rejeitados continuam nos pendentes. Registros antigos classificados pela situação gravada, sem alterar o banco. |
| **Tributos aproximados** (editor de rascunhos e Nova NFS-e) | Em uso. "Valores em moeda (R$)" com três valores (vTotTribFed/Est/Mun) e "Percentuais (%)" com Federal, Estadual e Municipal (pTotTribFed/Est/Mun), pelo contrato existente. Zero explícito preservado; campo vazio continua vazio. Trocar entre R$ e % apaga os números e pede novo preenchimento. Dados existentes e notas emitidas não são convertidos. |
| **Emissões e agendamentos** (antes "Lotes Agendados") | Em uso. Em andamento, Exigem atenção, Histórico e Todos pelos estados reais dos itens; emissão imediata ou agendada pelo modo registrado (horário no fuso do workspace ou momento da solicitação). Mesma classificação nos indicadores do painel; atualização automática enquanto há processamento, somente leitura. |
| **Detalhe dos lotes** | Em uso. Lido sempre do servidor (falha de leitura aparece como erro, nunca como lista vazia). Todos os itens — autorizados, rejeitados, retirados, pendentes, bloqueados e com resultado incerto — com tomador, competência, valor, etapa, se houve transmissão, códigos e mensagens com a origem (validação local antes do envio ou rejeição oficial da Sefin), datas, referências de DPS e submissão, rascunho de origem e orientação. Resultado incerto só é resolvido pela reconciliação oficial (consulta da DPS); somente leitura. |
| **Criar workspace** (Administração → Workspaces) | Em uso. Nome, razão social e CNPJ (validado; único entre workspaces, inclusive em requisições concorrentes). Cria empresa, workspace e vínculos numa única transação, em preparação, sem certificado, perfis aprovados ou transmissão; nada é copiado de outros workspaces. Pode criar o SUPER_ADMIN ou quem tem a permissão global `create_workspace` (migração core 0007), concedida e revogada só pelo SUPER_ADMIN em Administração → Usuários, conferida no servidor a cada criação (revogação vale em sessões abertas). O criador autorizado vira administrador só do novo workspace; ativar e suspender continuam exclusivos do SUPER_ADMIN. |
| **Excluir rascunho** (na lista e no editor) | Em uso. Confirmação com tomador, serviço e valor; exclusão **lógica** (migração fiscal 0012: `drafts.deleted_at`/`deleted_by`), preservando identidade, versões, origem e auditoria. Só rascunho sem transmissão e sem vínculo com processamento fiscal, com permissão `prepare`: agendado, em fila, em transmissão, com resultado a confirmar, emitido ou rejeitado é recusado (agendamento se cancela antes). Conferência com a linha travada contra editar, emitir agora e agendar; repetir a exclusão devolve o mesmo resultado. Notas, XMLs, eventos e documentos de referência não são tocados. |
| **Configuração tributária por operação** (cTribNac, NBS, tribISSQN, PIS/COFINS, cIndOp, CST, cClassTrib) | Em uso. Operação equivalente reutiliza a configuração aprovada; tratamento diferente vira variante pendente de revisão, sem alterar o perfil aprovado nem os dados do rascunho. Aprovação explícita por quem administra o workspace, com origem dos campos, versões e auditoria. |
| **"Emitir agora" e "Agendar emissão"** | Implementados, como opções separadas. Emitir agora começa o processamento no instante do servidor; agendar transmite na data escolhida. Um rascunho entra na fila uma vez só (clique repetido devolve o mesmo lote; agendar o que já está emitindo é recusado). Em produção exige a chave `NFSE_PRODUCTION_EMISSION_ENABLED`, permissão `emit`, perfil de serviço aprovado (mesma versão aplicada ao rascunho) e a confirmação individual do lote (empresa, ambiente, documentos com versão e valor, quantidade, total e a ação escolhida), conferida no servidor; sem ela o lote é recusado. |
| **Prestação futura (dCompet) e regra E0015** | Em uso. O rascunho com prestação futura é salvo e só gera aviso. Ao emitir ou agendar, a prestação é comparada com a data efetiva de emissão no fuso da empresa: "Emitir agora" e agendamento anterior à prestação são recusados com a data mínima. O worker revalida antes de transmitir e só envia a partir das 00:02 do dia da prestação; o dhEmi é o instante real da transmissão, alinhado ao relógio da Sefin. |
| **Emissão** (montagem e assinatura XMLDSig da DPS, fila com leases e idempotência, reconciliação antes de reenviar, envio à Sefin Nacional) | Implementada para **Produção Restrita** (`NFSE_RESTRICTED_ENABLED`) e **produção** (`NFSE_PRODUCTION_EMISSION_ENABLED`), chaves independentes e desligadas por padrão. Antes de transmitir, o worker reconfere permissão, workspace ativo, ambiente e perfil. Validada na **Produção Restrita** oficial em 09/10/2026 (autorizada, consultada e cancelada); **nenhuma DPS transmitida à produção** pela plataforma. |
| **Cancelamento** (eventos 101101 e 101103, pedido com confirmação individual e acompanhamento da análise fiscal) | Implementado e testado com governo simulado. Em produção depende de `NFSE_PRODUCTION_CANCELLATION_ENABLED`, **habilitado pelo titular** na configuração da VPS; cada pedido exige confirmação explícita de um usuário com a permissão `cancel`. **Não foi homologado** oficialmente. |
| **Administração**: usuários, vínculos por empresa, SUPER_ADMIN, link de ativação de uso único, revogação de sessões | Em uso. |
| **Certificado A1** por workspace: upload do PFX, validação da cadeia ICP-Brasil e LCR, cofre cifrado | Em uso (um certificado ativo por workspace). |
| **Apuração assistida IBS/CBS** (débitos e créditos CBS, arquivo IBS, cobertura, lacunas, conciliação, exportação) | Implementada e testada com o governo simulado e com a Receita simulada por HTTP. **Conexão real só para consultar débitos e créditos da CBS em produção**, liberada na instalação (`APURACAO_CBS_REAL_AMBIENTES`) e **ativada explicitamente em cada workspace**; pagamentos, recolhimentos, guias e IBS por API **bloqueados em código**; importação do arquivo IBS (upload) disponível. **Ainda não testada contra a Receita real.** Ver [Apuração assistida IBS/CBS](#apuração-assistida-ibscbs). |

Até o momento a plataforma foi utilizada com **uma única empresa real**.

## Arquitetura

```
                    Internet (HTTPS)
                          │
                 ┌────────▼────────┐   só na VPS: Nginx DO HOST (certificado do Certbot,
                 │ Nginx do host   │   HTTP→HTTPS) → 127.0.0.1:${HTTP_PORT}
                 └────────┬────────┘
                 ┌────────▼────────┐   nginx: CSP por área, limites de corpo e de requisição,
                 │     gateway     │   roteamento /api/core, /api/fiscal, /fiscal/, /
                 └─┬──────┬──────┬─┘
        ┌──────────┘      │      └───────────────┐
 ┌──────▼──────┐   ┌──────▼──────┐   ┌───────────▼──────┐   ┌──────────────┐
 │ web (Next)  │   │ painel-     │   │ core-api         │   │ fiscal-api   │
 │ login/portal│   │ fiscal (SPA)│   │ (FastAPI)        │   │ (FastAPI)    │
 └─────────────┘   └─────────────┘   └────────┬─────────┘   └──────┬───────┘
                                              │   rede interna     │
                         ┌────────────────────┼────────────────────┤
                  ┌──────▼──────┐     ┌───────▼───────┐     ┌──────▼───────┐
                  │  nfse-api   │◄────│ fiscal-worker │     │  MySQL 8.4   │
                  │ (conector)  │     │ (filas/sync)  │     │ 3 bancos     │
                  └──────┬──────┘     └───────────────┘     └──────────────┘
                         │ única saída de rede (egress-oficial)
                  APIs oficiais (Sefin Nacional / ADN) e LCR ICP-Brasil
```

| Componente | Tecnologia | Papel |
|---|---|---|
| `services/core-api` | Python 3.13, FastAPI, SQLAlchemy 2, Alembic | Autenticação (JWT Ed25519 + refresh em cookie), usuários, empresas/workspaces, clientes, permissões, auditoria; banco `ctrl_core`. |
| `services/fiscal-api` | FastAPI | Documentos, importação, exportação, DANFSe (ReportLab), rascunhos, lotes, cancelamentos; banco `ctrl_fiscal`. |
| `services/fiscal-worker` | Python | Filas persistentes (emissão, cancelamento, importação, exportação, lotes) e sincronização ADN, com exclusividade por leases no banco. |
| `services/nfse-api` | FastAPI, `cryptography`, `lxml` | Conector com o Sistema Nacional: cofre do certificado (AES-256-GCM), validação ICP-Brasil/LCR, assinatura XMLDSig, transporte mTLS com lista de hosts permitidos; banco `ctrl_nfse`. |
| `services/shared/ctrl_common` | Python | Configuração por arquivos de segredo, relógio injetável (UTC), problemas RFC 7807, autenticação entre serviços, domínios oficiais. |
| `apps/web` | Next.js 14 (pages router) | Login, ativação de conta e seleção de empresa. |
| `apps/painel-fiscal` | React 18 + Vite | Painel fiscal (`/fiscal/`), servido por nginx sem privilégios. |
| `packages/ui`, `packages/api-client` | TypeScript | Componentes visuais e cliente tipado das APIs (contratos em `contracts/`). |
| `infra/gateway` | nginx | Gateway único; as rotas `/internal` das APIs não são expostas. |
| MySQL 8.4 | — | Um banco por serviço; usuários de runtime só com DML e usuários `*_migrate` com DDL. |

## Organização: workspaces, certificados e permissões

- **Um workspace por empresa (CNPJ).** Todos os dados fiscais carregam `company_id`; cada consulta é filtrada
  pelo workspace e pelo ambiente (produção ou Produção Restrita).
- **Um certificado A1 ativo por workspace.** O PFX é validado (CNPJ do e-CNPJ igual ao da empresa, validade,
  usos, cadeia ICP-Brasil e LCR); o PFX e a sua senha ficam cifrados (AES-256-GCM, chave `nfse_vault_key` fora
  do banco) no banco do conector, e o upload não passa por arquivo temporário no gateway.
- **Permissões por vínculo** usuário ↔ empresa: `view`, `import`, `sync`, `review`, `prepare`, `schedule`, `emit`,
  `cancel`, `certificates`, `admin`, e as da apuração assistida `apuracao_config`, `apuracao_view`,
  `apuracao_export` e `apuracao_guia` (reservada; guias desabilitadas). Cada operação exige a sua; `cancel` e as
  permissões da apuração nunca são concedidas automaticamente (nem a quem cria um workspace).
  `SUPER_ADMIN` gerencia usuários, mas não ganha acesso a documentos.
- Série da DPS e prontidão (certificado, cadastro, parâmetros) são exibidas por workspace.

## Controles de segurança

- Somente o gateway publica porta, e só em `127.0.0.1`; na VPS o HTTPS é terminado pelo Nginx do host, que
  sobrescreve `X-Forwarded-For` (o cliente não consegue forjar o IP). O gateway só aceita `X-Forwarded-For` e
  `X-Forwarded-Proto` vindos do endereço confiável `TRUSTED_PROXY_IP`.
- Redes Docker internas: MySQL, worker e conector da apuração sem acesso externo. Só dois serviços têm saída: o
  `nfse-api` (`egress-oficial`), só para hosts oficiais permitidos, e o `apuracao-saida` (`egress-apuracao`), proxy
  CONNECT só para os hosts da Receita, por onde o conector abre o túnel TLS da consulta CBS.
- Containers `read_only`, `cap_drop: ALL`, `no-new-privileges`, usuários não-root, imagens base fixadas por digest.
- Segredos somente como arquivos (`*_FILE` / Docker secrets), nunca em variáveis de ambiente ou no repositório.
- Senhas com Argon2id; tokens de acesso curtos; refresh em cookie `HttpOnly` `__Secure-` com rotação e detecção
  de reuso; CSRF por token; verificação de `Origin`; limites de tentativa de login por e-mail e por IP.
- `APP_ENV=production` recusa iniciar com cookie sem `Secure`, origem não-HTTPS ou documentação interativa ligada.
- CSP por área, `X-Frame-Options: DENY`, `nosniff`, `Referrer-Policy`, HSTS (na VPS) e limites de corpo por rota.
- Auditoria imutável: gatilhos recusam `UPDATE`/`DELETE` em `audit_events` (`scripts/endurecer_mysql.py`).
- Logs sem CNPJ, chaves, senhas ou XML; chamadas oficiais registradas com caminho mascarado.

## Instalação local

Requisitos: Docker com Compose v2 (Docker Desktop no Windows; Docker Engine no Linux), Git, Python 3.13+
(para scripts e testes) e Node.js 20+ (para desenvolvimento do frontend).

**Windows (PowerShell):**

```powershell
git clone <url-do-repositorio> ctrl-fiscal
cd ctrl-fiscal
powershell -ExecutionPolicy Bypass -File scripts\gerar-segredos.ps1   # cria .env e ./secrets (valores não exibidos)
docker compose up -d --build
# http://127.0.0.1:8088
```

**Linux (desenvolvimento):** copie `.env.example` para `.env`, defina `SECRETS_DIR` com um caminho absoluto
**fora** do repositório (ex.: `/opt/ctrlfiscal/segredos`) e rode `sudo deploy/gerar-segredos.sh --nova-chave-cofre`.
O script exige root porque ajusta dono e grupo dos arquivos para os usuários dos containers (no Linux o Compose
monta cada segredo preservando dono e modo do host). Depois, `docker compose up -d --build`.

Primeiro acesso: não há usuário padrão nem senha embutida. Para explorar com dados **fictícios**, use o ambiente
descartável (abaixo), que cria empresas de demonstração e contas de teste. Numa instalação nova real ainda não
existe um assistente de criação do primeiro administrador (ver [Limitações](#limitações-atuais-e-requisitos-para-emissão-e-cancelamento));
contas existentes podem receber `SUPER_ADMIN` com `python -m core_api.super_admin --email <email>` dentro da
imagem do `core-api`.

## Configuração

Variáveis não secretas ficam em `.env` (modelo: `.env.example`; na VPS: `deploy/env.producao.exemplo`).
As principais:

| Variável | Uso |
|---|---|
| `HTTP_PORT` | Porta do gateway em `127.0.0.1` (padrão 8088). |
| `APP_ENV` | `development`, `test` ou `production`. |
| `ALLOWED_ORIGINS` | Origens aceitas pelo core-api (na VPS é derivada de `DOMINIO`). |
| `ALLOW_INSECURE_DEV_COOKIE` | Só para HTTP local; proibido em produção. |
| `NFSE_RESTRICTED_ENABLED` | Liga a emissão em Produção Restrita (padrão `false`). |
| `NFSE_PRODUCTION_DISTRIBUTION_ENABLED` | Leitura da distribuição ADN de produção. |
| `NFSE_PRODUCTION_CANCELLATION_ENABLED` | Cancelamento em produção (padrão do Compose `false`; `true` nos exemplos, conforme decisão do titular; não homologado). |
| `NFSE_PRODUCTION_EMISSION_ENABLED` | Emissão em produção, independente do cancelamento (padrão `false`, também nos exemplos); ligada explicitamente só na instalação operacional autorizada. |
| `TRUSTED_PROXY_IP` | Único endereço cujo `X-Forwarded-For`/`X-Forwarded-Proto` o gateway aceita (`0.0.0.0` = nenhum; na VPS `10.250.250.1`). |
| `NFSE_MOCK_ENABLED` | Governo simulado; somente testes. |
| `NFSE_LEIAUTE_RESTRICTED`, `NFSE_LEIAUTE_PRODUCTION` | Estrutura da DPS por ambiente: `ANTIGO` ou `NT009` (NT SE/CGNFS-e 009, mesma `versao="1.01"`). Padrões: Produção Restrita `NT009`, produção `ANTIGO`. Escolhida no instante do envio, nunca pela competência. |
| `NFSE_LEIAUTE_PRODUCTION_NT009_DESDE` | Instante ISO-8601 com fuso (ex.: `2026-12-07T00:00:00-03:00`) a partir do qual a produção usa `NT009`, com `NFSE_LEIAUTE_PRODUCTION=ANTIGO`. Vazio = sem troca agendada. |
| `DANFSE_FONT_DIR` | Pasta com fontes licenciadas do DANFSe (opcional). |
| `SECRETS_DIR` | Pasta dos arquivos de segredo. |
| `VERSAO`, `DOMINIO`, `COMPOSE_PROFILES`, `DB_POOL_*` | Somente VPS (ver abaixo). |

Segredos (arquivos em `SECRETS_DIR`): senhas do MySQL (root, runtime e migração de cada banco), par Ed25519 do
JWT, segredo de CSRF, chaves internas entre serviços e `nfse_vault_key` (chave do cofre dos certificados).
Gere-os com `scripts/gerar-segredos.ps1` (Windows) ou `deploy/gerar-segredos.sh` (Linux). Nenhum deles é versionado.

## Migrações do banco

Cada serviço tem suas migrações Alembic (`services/*/migrations`), executadas pelos serviços `core-migrate`,
`fiscal-migrate` e `nfse-migrate` do Compose, com credenciais DDL próprias, antes de as APIs subirem
(`docker compose up` já as executa). Depois das migrações, aplique os gatilhos de auditoria imutável:

```bash
python -I scripts/endurecer_mysql.py ctrlfiscal-mysql-1
```

## Testes

```bash
python -m venv .venv && . .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r tests/requirements.txt
python -m pytest tests -q -p no:cacheprovider -W ignore      # SQLite em arquivo temporário
python -I scripts/pytest_mysql.py                             # mesma suíte num MySQL 8.4 temporário (Docker)
```

- `tests/conftest.py` sobe core-api, fiscal-api, nfse-api e worker em processo, com migrações reais e governo
  simulado. Com `CTRL_TEST_MYSQL_URL` (ou `CTRL_TEST_MYSQL_URL_FILE`) usa MySQL; senão, SQLite.
- `scripts/pytest_mysql.py` cria um container MySQL com senha aleatória, roda a suíte e remove tudo ao final.
- Frontend: `npm ci`, build de `packages/api-client` e `packages/ui`, `tsc --noEmit` nos apps e
  `node --test --import tsx packages/api-client/test/*.test.ts`.
- **Ambiente descartável** (`scripts/ambiente_descartavel.py preparar|subir|semear|destruir`): pilha completa em
  projeto Compose separado (porta 8098), segredos próprios, integrações oficiais desligadas e governo simulado;
  `scripts/validar_descartavel.py`, `scripts/smoke_gateway.py` e `scripts/ui_validacao_descartavel.py` exercitam
  a pilha real com contas fictícias. Resultados vão para `docs/evidencias/` (ignorada pelo Git).

## Implantação em VPS Linux

Tudo fica em `deploy/` (explicações nos comentários de cada arquivo). Nada é implantado automaticamente e nada é
construído na VPS: as imagens são geradas e empacotadas na máquina de build.

**Topologia na VPS** (Debian 13, 4 vCPU, 16 GB, compartilhada com outros sistemas): o **Nginx do host**, que já
ocupa 80/443 e já tem o certificado do Certbot para o domínio, termina o HTTPS e encaminha para o gateway do
CTRL Fiscal em `127.0.0.1:${HTTP_PORT}` (padrão 8088; **nunca 3001**, usada por outro sistema). A pilha não
publica nenhuma outra porta e todos os comandos usam o projeto Compose `ctrlfiscal` explícito: nenhum container,
rede, volume ou imagem de outro sistema é tocado, e os scripts nunca reiniciam o Docker nem o Nginx (só `reload`
manual do Nginx, depois de `nginx -t`).

| Arquivo | Função |
|---|---|
| `compose.prod.yaml` | Sobreposição de produção: imagens `ctrlfiscal/<serviço>:${VERSAO}` com rótulos OCI do commit, `APP_ENV=production`, perfil `ativo` (worker), orçamento de CPU/memória, MySQL dimensionado, pool de conexões, healthchecks, logs com rotação, `TZ=America/Sao_Paulo` (MySQL segue em UTC). |
| `nginx/fiscal.grupoaelengenharia.com.br.conf` | Site do Nginx do host: 80 → 301 HTTPS, 443 com o certificado do Certbot, HSTS só deste host, `client_max_body_size 26m`, `proxy_pass` para o gateway e `X-Forwarded-For` sobrescrito. Instruções de instalação segura no próprio arquivo. |
| `gateway/00-realip.conf.template` | O gateway passa a usar o IP real informado pelo Nginx do host, aceitando-o só de `TRUSTED_PROXY_IP`. |
| `env.producao.exemplo` | Modelo do `.env` da VPS (sem segredos). |
| `empacotar-imagens.sh` | Na máquina de build: constrói as 6 imagens da `VERSAO`, salva com as imagens base fixadas por digest num `.tar.gz` com manifesto e SHA-256. |
| `gerar-segredos.sh` | Gera ou importa os segredos (pasta 700/root; arquivos 440 com dono 10001 e grupo 999, lidos pelos containers). |
| `inventario-vps.sh` | Inventário **somente leitura** do servidor (recursos, Docker, portas, sites do Nginx, redes, firewall). |
| `implantar.sh` | Implantação manual: confere porta/Nginx/segredos, **registra as versões instaladas**, confere o SHA-256 e carrega o pacote, **confere as migrações antes de agir**, verifica a calculadora RTC (se ligada), faz backup cifrado, migrações, gatilhos de auditoria, sobe e verifica a saúde. |
| `versoes.sh` | Registro do que está **efetivamente** em execução (ID de cada imagem, revisão, arquitetura, revisão Alembic de cada banco, `VERSAO*` do `.env`), conferência de migrações e restauração de **cada serviço à sua própria imagem anterior**. |
| `rollback.sh` | Rollback por serviço a partir do registro gravado antes da última implantação (`versoes.sh restaurar`); recusa se o banco tiver migrações que a imagem antiga não conhece. |
| `conferir-fila.sh` | Conferência **somente leitura** da fila e dos envios pendentes (em processamento, com resultado incerto, agendados, transmissões anteriores à nfse 0005), para a troca manual da estrutura da DPS e para o rollback. Não cancela nem reenvia nada. |
| `rtc.sh` / `rtc-sonda.py` | Calculadora RTC: `verificar` (imagem, arquitetura, revisões e prontidão, sem tocar nos serviços), `habilitar` e `desabilitar`. |
| `empacotar-arquivos.sh` / `instalar-arquivos.sh` | Pacote dos arquivos de implantação de um commit (com somas e versões conhecidas) e instalador que confere cada arquivo antes de substituir, guarda os originais e permite desfazer. |
| `backup-criptografado.sh` / `restaurar-verificado.sh` | Backup cifrado com chave pública e restauração verificada em MySQL temporário. |
| `migracao-dados.sh` | Migração dos dados da instalação atual para a VPS, com ensaio, corte, ativação e retorno. |
| `firewall-ufw.sh` | Exemplo de firewall que preserva o SSH e os serviços existentes (simulação por padrão). |

**Orçamento de recursos** (tetos por serviço; detalhes em `compose.prod.yaml`): MySQL 1,0 vCPU/1536 MB
(`innodb_buffer_pool_size=1G`, `max_connections=120`), fiscal-api e fiscal-worker 0,5/640 MB, core-api 0,4/384 MB,
nfse-api 0,2/256 MB, web 0,2/320 MB, gateway 0,2/128 MB, painel 0,1/64 MB — total ≈ 3,1 vCPU e 3,9 GB, deixando
folga para o host e os demais sistemas. Pool de 5+5 conexões por serviço; worker com `EMISSION_MAX_IN_FLIGHT=5`,
`EMISSION_BATCH_SIZE=5` e `SYNC_MAX_PAGES_PER_CYCLE=10`.

### Instalação do zero até o modo espera

Na **máquina de build** (com Docker; a árvore no commit a implantar):

```bash
V=$(git rev-parse --short=12 HEAD)
PLATAFORMA=linux/amd64 deploy/empacotar-imagens.sh "$V"        # use linux/arm64 se a VPS for ARM
git archive --format=tar.gz -o "pacotes/ctrlfiscal-codigo-$V.tar.gz" HEAD
scp pacotes/ctrlfiscal-imagens-$V.* pacotes/ctrlfiscal-codigo-$V.tar.gz usuario@vps:/opt/ctrlfiscal/pacotes/
```

Na **VPS** (como root):

```bash
install -d -m 755 /opt/ctrlfiscal/app && cd /opt/ctrlfiscal/app
tar -xzf /opt/ctrlfiscal/pacotes/ctrlfiscal-codigo-<V>.tar.gz                # código da MESMA versão das imagens
bash deploy/inventario-vps.sh > /root/inventario-$(date +%Y%m%d).txt        # somente leitura; revise antes de seguir
cp deploy/env.producao.exemplo .env && chmod 600 .env                        # ajuste HTTP_PORT (≠ 3001) e BACKUP_AGE_RECIPIENT
deploy/gerar-segredos.sh --nova-chave-cofre        # instalação nova; numa migração use --importar-de (ver abaixo)
deploy/implantar.sh <V> --pacote /opt/ctrlfiscal/pacotes/ctrlfiscal-imagens-<V>.tar.gz --sem-backup
# Site do Nginx do host (siga o cabeçalho do arquivo: backup do site atual, nginx -t, reload):
install -m 644 deploy/nginx/fiscal.grupoaelengenharia.com.br.conf /etc/nginx/sites-available/
ln -sfn /etc/nginx/sites-available/fiscal.grupoaelengenharia.com.br.conf /etc/nginx/sites-enabled/
nginx -t && systemctl reload nginx
```

O resultado é o ambiente **em espera** (`COMPOSE_PROFILES` vazio): aplicação acessível em
`https://${DOMINIO}`, sem worker. Atualizações seguem o mesmo caminho
(`empacotar-imagens.sh` → `implantar.sh <V> --pacote ...`, agora com backup automático antes).

**Versões por serviço e rollback:** os serviços podem estar em versões diferentes (`VERSAO_<SERVIÇO>` no `.env`,
senão `VERSAO`). Antes de qualquer ação o `implantar.sh` grava um registro do que está em execução
(`deploy/versoes.sh registrar`; `/opt/ctrlfiscal/estado/versoes/`, modo 400, com soma) e fixa cada imagem em
`ctrlfiscal/<serviço>:id-<12 hex>`. `deploy/rollback.sh` (ou `--registro <registro> [serviço ...]`) volta cada
serviço à **sua** imagem registrada, pelo ID, e confere o ID em execução. Migrações não são desfeitas: para cada
serviço com banco a restauração só é aceita se o banco estiver na cabeça conhecida pela imagem, ou na mesma
revisão do registro com essa imagem em execução; senão é recusada (nada muda). Restaurar backup por cima de
documentos fiscais novos é proibido — rollback de banco só com análise. Não use `VERSAO=<x> docker compose ...`
direto: o `.env` deixaria de dizer o que está em execução.

Migração fiscal **0012** (exclusão lógica de rascunhos) só acrescenta colunas que aceitam nulo e a core **0007**
(permissão `create_workspace`) só acrescenta uma coluna com padrão `false`: a versão anterior funciona com o banco
migrado. Para voltar `fiscal-api`/`painel-fiscal` ou `core-api` a uma imagem anterior a elas, use
`deploy/rollback.sh --registro <registro> <serviços> --aceitar-banco-a-frente`, que só aceita se a revisão do banco
descende da cabeça da imagem e lista as migrações à frente antes da confirmação. Enquanto a versão anterior estiver
em uso, rascunhos excluídos voltam a aparecer e só o SUPER_ADMIN cria workspaces. Não use `alembic downgrade`.

Migração nfse **0005** (NT 009: tentativas de envio com o XML assinado de cada transmissão) só cria a tabela
`submission_attempts` e nela registra, para cada envio ainda sem resultado final que já tinha sido transmitido,
uma linha por transmissão (estrutura ANTIGO, resultado desconhecido, `ANTERIOR_A_0005`, sem XML, que a versão
anterior não guardava): depois da troca para NT009 esses envios só são consultados, nunca remontados nem reenviados.
As tabelas existentes não mudam; a versão anterior do `nfse-api` não conhece a tabela nova e funciona com o banco
migrado. Confirme isso antes de voltar com `--aceitar-banco-a-frente` (as tentativas gravadas ficam preservadas,
mas transmissões feitas pela imagem anterior nesse intervalo não ganham linha; `deploy/conferir-fila.sh` as
mostra como `SEM_REGISTRO`). A opção só trata da compatibilidade do banco. Voltar a imagem **não** volta o leiaute
aceito pelo Sistema Nacional: depois que o órgão implantar a NT 009 em produção, a imagem anterior só monta a
estrutura antiga, que o servidor provavelmente recusará por esquema (E1235; inferido do XSD, ainda não
confirmado no servidor oficial). Nesse caso o caminho é corrigir para frente.

**Atualizar só os arquivos de implantação** (sem copiar a árvore): na máquina de build,
`deploy/empacotar-arquivos.sh <commit>`; na VPS, extraia o pacote e rode `./instalar-arquivos.sh` (só confere e
mostra NOVO/SUBSTITUIR/IGUAL/DIVERGENTE) e depois `./instalar-arquivos.sh --aplicar`. Arquivo com alteração local
(DIVERGENTE) interrompe tudo; `.env`, segredos, certificados e dados nunca são tocados.

**Ambiente ativo:** o perfil Compose `ativo` liga o `fiscal-worker` (sincronização ADN, filas de emissão e
cancelamento, importações, exportações e limpezas). **Só um ambiente pode ter worker ativo** (a VPS ou a
instalação atual): dois workers com o mesmo certificado e bancos diferentes duplicariam consultas ao ADN e
pedidos de cancelamento, e os bancos divergiriam.

**Fontes do DANFSe:** a imagem inclui só Liberation Sans (SIL OFL). Arial e Microsoft Sans Serif não são
distribuídas nem instaladas; quem tiver licença pode montar uma pasta somente leitura e definir `DANFSE_FONT_DIR`
(exemplo comentado em `compose.prod.yaml`).

## Migração dos dados de uma instalação local para a VPS

Roteiro completo, com todos os comandos, no cabeçalho de `deploy/migracao-dados.sh`. Em resumo:

1. **Preparação** (a instalação atual continua ativa): `origem-ensaio` gera um backup cifrado com `age` sem parar
   nada; `origem-segredos` gera, **em arquivo separado e cifrado**, os segredos necessários — senhas do banco,
   JWT, CSRF, chaves internas e, principalmente, `nfse_vault_key` (o PFX do certificado está cifrado no banco com
   ela; **sem a mesma chave o certificado não abre**). Transfira os dois por SSH (`rsync`/`scp`), em comandos
   separados. Na VPS (em espera): `destino-segredos` instala os segredos e `destino-verificar` restaura o ensaio
   num MySQL temporário e confere as contagens.
2. **Corte:** `origem-exportar` para **primeiro o worker local** (`docker compose -p ctrlfiscal stop fiscal-worker`)
   e os serviços de aplicação, e gera o backup final com contagens e checksums por tabela. Na VPS:
   `destino-verificar` (contagens **e** checksums iguais aos da origem), `destino-importar` (só aceita banco vazio e
   VPS em espera; confere de novo), `implantar.sh <V>` e validação pelo domínio (login, workspaces, notas, DANFSe,
   prontidão do certificado).
3. **Ativação:** `destino-ativar` (`COMPOSE_PROFILES=ativo`, sobe o worker da VPS). Só então troque o acesso dos
   usuários.
4. **Retorno:** se a VPS falhar **antes de qualquer operação nova nela**, `destino-desativar` na VPS e
   `origem-reativar` na instalação local (religa serviços e worker). Depois de operações novas na VPS, voltar exige
   migrar os dados de volta pelo mesmo procedimento.

## Backup e restauração

- `deploy/backup-criptografado.sh [rótulo]`: `mysqldump --single-transaction` dos três bancos e do volume de
  exportações, cifrados em fluxo com `age` (ou GPG) usando chave **pública**; checksums, manifesto, contagens e
  retenção configurável. A chave privada fica fora da VPS.
- `deploy/restaurar-verificado.sh <pasta> <identidade>`: restaura num MySQL temporário isolado e compara as
  contagens de todas as tabelas antes de qualquer uso do backup.
- Restaurar um backup por cima do banco em uso **não** é rollback: com documentos fiscais novos isso perde dados
  e diverge do Sistema Nacional. Rollback de banco só com análise.
- Na instalação local (Windows) há `scripts/backup_verificado.py`.

## Integração contínua

`.github/workflows/ci.yml` (sem segredos e sem implantação): checagem de arquivos proibidos e de chaves privadas,
`bash -n`/`shellcheck` dos scripts, pytest com SQLite, pytest com MySQL 8.4 efêmero (opcional: push na `main` ou
execução manual), typecheck e testes TypeScript, build das imagens Docker sem push e validação do Compose de
produção com valores fictícios.

## Limitações atuais e requisitos para emissão e cancelamento

- **Emissão em produção:** implementada e autorizada pelo titular atrás de `NFSE_PRODUCTION_EMISSION_ENABLED`
  (padrão `false`). Funcionalidade habilitada não significa empresa pronta: a tela de prontidão mostra as duas
  coisas separadamente. Cada lote exige permissão `emit`, perfil de serviço **aprovado** e confirmação individual da
  versão revisada; nenhum perfil é aprovado automaticamente. **Não homologada** oficialmente e nunca exercitada contra
  a Sefin de produção: a primeira nota transmitida terá efeito fiscal real.
- **Produção Restrita — validação técnica oficial (09/10/2026):** em ambiente temporário isolado
  (`scripts/ambiente_producao_restrita.py` e `scripts/validacao_producao_restrita.py`), com um **cenário de teste
  declarado** (R$ 1,00, série exclusiva de teste), a Sefin de testes **autorizou** a NFS-e emitida por "Emitir agora",
  a nota foi consultada (valores, IBS/CBS calculado pela Sefin, XML e DANFSe) e **cancelada** (evento 101101
  consultado). Os defeitos encontrados — assinatura (E0714, canonicalização) e relógio (E0008) — foram corrigidos.
  A evidência fica fora do repositório (`docs/evidencias/` é local). O cenário de teste não
  é a classificação fiscal das operações reais: cada operação real continua exigindo revisão e aprovação próprias.
- **Cancelamento em produção:** habilitado pelo titular (`NFSE_PRODUCTION_CANCELLATION_ENABLED=true` na VPS), com
  confirmação individual de cada pedido por usuário com a permissão `cancel`; **não homologado** oficialmente e com
  efeito fiscal real.
- **Testes simulados não equivalem à homologação oficial.** O governo simulado reproduz contratos documentados,
  não o comportamento real do Sistema Nacional.
- Uso real até agora: uma única empresa. Não há assistente para criar o primeiro administrador numa instalação nova.
- Documentos oficiais: `docs/oficial/` traz cópias integrais de manuais, notas técnicas, anexos, páginas e pacotes
  XSD do portal gov.br/nfse (licença CC BY-ND 3.0 declarada pelo portal). As especificações OpenAPI/Swagger das
  APIs da Sefin/ADN, obtidas com certificado digital, **não** são publicadas: `docs/oficial/fontes.json` lista URL,
  versão, data e SHA-256 de cada arquivo, inclusive dos retirados, e os scripts de obtenção. Mudanças publicadas
  depois das datas indicadas exigem revisão.
- O DANFSe sem as fontes Microsoft usa Liberation Sans (equivalência métrica, não conformidade integral).

## Estrutura do repositório

```
apps/            web (Next.js) e painel-fiscal (React/Vite)
packages/        ui e api-client (TypeScript)
services/        core-api, fiscal-api, fiscal-worker, nfse-api e shared (Python)
infra/           gateway nginx e inicialização do MySQL
contracts/       OpenAPI exportados das APIs
deploy/          implantação em VPS Linux (Compose de produção, site do Nginx do host, scripts)
docs/oficial/    documentação e esquemas oficiais da NFS-e (fontes.json: origem e SHA-256 de cada arquivo)
scripts/         utilitários de desenvolvimento, validação e operação local
tests/           testes integrados (pytest)
```

## Licença

O código do CTRL Fiscal é distribuído sob a **licença MIT** — veja o arquivo [`LICENSE`](LICENSE)
(Copyright (c) 2026 Diran Lima Santos Junior).

A licença MIT vale para o código deste projeto. Materiais de terceiros incluídos ou usados por ele **continuam
sujeitos às respectivas licenças e atribuições**, que a MIT do projeto não substitui:

- **Dependências** (pacotes Python e npm, imagens base de contêiner como MySQL e Nginx): cada uma segue a licença
  declarada pelo seu autor, conforme os respectivos repositórios e metadados dos pacotes.
- **Fontes do DANFSe:** Liberation Sans, incluída nas imagens, segue a SIL Open Font License; as fontes Microsoft
  (Arial, Microsoft Sans Serif) não são distribuídas e só podem ser usadas por quem tiver licença própria.
- **Documentos oficiais** em `docs/oficial/` (manuais, notas técnicas, anexos, páginas e esquemas XSD do portal
  gov.br/nfse): cópias integrais, sem modificação, sob a licença declarada pelo portal (CC BY-ND 3.0), com origem,
  versão, data e SHA-256 registrados em `docs/oficial/fontes.json`. As especificações obtidas com certificado
  digital não são publicadas.
- **Tabelas oficiais** (lista de serviços, NBS, municípios, cIndOp, cClassTrib) usadas pelo código mantêm a fonte
  e as condições de uso do órgão que as publica.


## Calculadora RTC da Receita Federal (integração opcional)

A tela **Calculadora IBS/CBS** (também pelo botão "Conferir IBS/CBS" da nota e do rascunho) consulta
indicadores, CST/classificações por NBS e competência, confere uma combinação de códigos, calcula a base
IBS/CBS da NFS-e pela calculadora (componente ausente é recusado, nunca vira zero) e calcula a operação sobre a
base informada. Não aprova perfis, não altera rascunhos, não envia DPS e não substitui o Anexo C nem os valores
finais da Sefin. O módulo NFS-e do projeto de origem é beta.
Operações específicas não cobertas pelo formulário devem ser conferidas no fluxo fiscal próprio;
o resultado RTC não autoriza aplicar um tratamento tributário.

Fonte: https://github.com/ReceitaFederal/calculadora-rtc-regime-regular
Revisão fixada: `0d4b073da96db8d015e50736d1552bbc7623224e` (pom: 1.7.3).
A licença MIT da Receita está em `deploy/rtc/LICENSE.receitafederal` e na imagem.
O motor usa Java 25 e sua própria base SQLite gerada via Flyway no build e aberta somente para leitura.
O MySQL dos workspaces não muda; nenhuma migração foi adicionada.

A feature é desligada por padrão. Para ambiente de desenvolvimento/testes, gere a imagem usando a
sobreposição `deploy/compose.rtc.yaml`, que também configura a fiscal-api. Exemplo, da raiz:

```bash
docker compose -p ctrlfiscal -f compose.yaml -f deploy/compose.rtc.yaml build rtc-calculator
docker compose -p ctrlfiscal -f compose.yaml -f deploy/compose.rtc.yaml up -d --no-deps rtc-calculator fiscal-api
```

A sobreposição precisa ser mantida nos comandos subsequentes; em produção ela entra **depois** de
`deploy/compose.prod.yaml`. A rede RTC é interna e não publica a porta 8080. Apenas a fiscal-api
acessa o motor; o navegador usa os endpoints autenticados por empresa com permissão `view`:
`POST /api/fiscal/v1/companies/{company_id}/rtc/classifications` e `/rtc/calculate`.
Certificados, cookies e tokens não são repassados ao motor. Não há cache compartilhado ou gravação
fiscal. Tempo limite e indisponibilidade aparecem como falha de consulta, nunca como resultado zero.
Valores decimais retornam como texto; respostas registram revisão e, no cálculo, versões de aplicação
/base e aviso de simulação enviados pelo motor. Em 2027+ as três alíquotas nominais precisam ser
informadas para simulação; em 2026 não são enviadas. Não extrapolar alíquotas de 2026.

**Pacote VPS:** execute `INCLUDE_RTC=true deploy/empacotar-imagens.sh <VERSAO>` na máquina de build.
Isso testa/compila o motor e inclui `ctrlfiscal/rtc-calculator:<VERSAO>` no pacote com checksums e licença
(o manifesto traz o ID, a revisão do commit e a revisão do código da Receita). Os arquivos de implantação vão
pelo pacote de `deploy/empacotar-arquivos.sh` (sobreposição, `comum.sh`, `rtc.sh`, `rtc-sonda.py` e os demais).

Na VPS, **não edite `RTC_CALCULATOR_ENABLED` à mão**: `deploy/rtc.sh verificar` confere a imagem (e o ID do
manifesto), a arquitetura, a revisão (mesmo commit do fiscal-api) e o código da Receita, e a prontidão numa
calculadora temporária isolada, chamada com o cliente do próprio fiscal-api, sem tocar nos serviços.
`deploy/rtc.sh habilitar` faz essa verificação e só então liga a calculadora e recria o fiscal-api, conferindo a
sonda de dentro dele (se falhar, desliga sozinho). `deploy/rtc.sh desabilitar` recria o fiscal-api sem a
sobreposição e remove o container: a tela responde "Calculadora indisponível — não habilitada" (503
`RTC_DISABLED`) e descarta resultados anteriores. Nenhum dado de nota depende dela. Não executar downgrade de banco.

## Apuração assistida IBS/CBS

Tela **Apuração IBS/CBS** (menu visível só com alguma permissão da apuração) e **Administração → Vínculos da
apuração** (SUPER_ADMIN). Nada nela é apuração oficial nem guia de pagamento.

- **Habilitação por workspace e ambiente** (core, migração 0008): módulos CBS e IBS desligados por padrão,
  consulta automática opcional, declaração de que nenhum outro sistema (ERP, contador) consome a cota da raiz.
  Cada workspace pede o **vínculo à raiz do CNPJ** (admin + `apuracao_config`, confirmando a raiz); o SUPER_ADMIN
  aprova, recusa ou revoga. Uma raiz tem no máximo um workspace vinculado por ambiente: a consulta da CBS cobre a
  raiz inteira, então matriz e filiais não consultam em duplicidade. Se a raiz estiver com outro workspace, a tela
  mostra qual (CNPJ e situação) e o motivo; teste e ativação são recusados ali e nada da credencial é copiado ou
  compartilhado. Um certificado de filial não dá, sozinho, acesso à apuração dos outros estabelecimentos.
- **Cofre de credenciais**: `client_id`/`client_secret` da RFB são só de gravação; o conector `apuracao-conector`
  cifra (AES-256-GCM, AAD amarrada a empresa, órgão, ambiente e raiz) e o core guarda só o envelope. Segredo,
  token e URL assinada nunca voltam à tela, a logs ou a exportações.
- **Conexão real com a Receita Federal** (core, migração 0010): nasce **desativada** em todo workspace e ambiente.
  Quem administra a credencial a ativa no bloco "Conexão real com a Receita Federal" (mesma tela da credencial),
  marcando a confirmação com a empresa, a raiz e o ambiente mostrados (vêm do workspace; o servidor confere de
  novo), com a consulta automática desligada. Ativar não autentica nem
  consulta; desativar vale na hora (nem o acompanhamento de uma consulta já pedida é enviado; ela espera e, se a
  conexão voltar em até 48 h, o resultado ainda é baixado). Ativação e desativação ficam na auditoria.
- **Credencial CBS** em **Configurações → Integrações fiscais → Apuração Assistida CBS** (core, migração 0009):
  é o fluxo principal. A tela carrega do workspace selecionado o nome, a razão social, o CNPJ (matriz ou filial),
  a raiz e o ambiente, e confere o certificado ativo (mesmo CNPJ, mesma raiz de outro estabelecimento, outra raiz
  ou ausente); o certificado ajuda a conferir a identidade, mas não comprova a autorização da credencial nem
  substitui `client_id` e `client_secret`. Cadastrar, substituir, editar nome e validade informada, **Testar
  conexão** (ação explícita) e remover, só com `admin` + `apuracao_config`, sem redigitar CNPJ ou raiz. Trocar de
  workspace recria a seção e limpa os campos secretos. Cinco estados separados: módulo habilitado, credencial
  cadastrada, conexão real habilitada, autenticação validada e última sincronização. O importador
  `scripts/importar_credencial_cbs.py` (arquivo local temporário) continua como alternativa. O token é
  obtido, reaproveitado e renovado no servidor e nunca chega ao navegador. Remover apaga só a cópia local: para
  revogar, use o portal da Receita Federal. Salvar não testa nem sincroniza; a credencial não libera guias.
- **Consulta CBS** (fiscal-api + worker, migração fiscal 0013): débitos e créditos, 4 chamadas por API, dia e
  raiz (slot único no banco: nunca passa do limite, mesmo com vários workers), tíquete acompanhado com espera,
  arquivo baixado em até 48 h, sha256 conferido e bruto guardado. Pedido com resultado incerto não é reenviado.
- **Persistência e totais**: registros por identidade candidata com versões (novo, atualizado, igual, conflito,
  ambíguo); conflitos e ambíguos ficam fora dos totais; campo omitido = 0 por regra do contrato, marcado.
- **Cobertura e lacunas**: inferidas pelo recorte publicado (8 dias / 3 meses); "carga parcial" sempre que
  houver trecho não carregado. Período não carregado nunca aparece como 0.
- **Conciliação** pela chave: documento (vCBS do XML autorizado) × conferência RTC salva × apuração oficial
  (origem NORMAL). Esta versão não guarda conferências RTC: a coluna fica "sem conferência salva".
- **IBS**: importação do JSON baixado no portal do CGIBS (MOC v1.10, Anexo I), com operações de outra raiz
  recusadas. Pendências do CGIBS (hash do extrato, tabela MOV, escopo do ID) exibidas e não presumidas.
- **Exportação** Excel ou PDF (permissão `apuracao_export`), com cobertura no cabeçalho e marcas "CARGA PARCIAL"
  e "SIMULAÇÃO".
- **Detalhe e resumo** (confronto com o manual "Primeiros Passos 1", 07/07/2025): detalhe do débito ou crédito com
  documento de origem e RAD ligados pela chave; resumo do período em blocos separados (débitos, créditos,
  pagamentos arrecadados). Resultado da apuração, alocação de pagamento e saldo não utilizado não vêm no contrato
  e aparecem como "não informado", nunca calculados. Pagamento não extingue débito; nota de compra não libera
  crédito: só o registro oficial.

**Contrato da consulta real** (Receita Integra v1.4 e o exemplo do manual do desenvolvedor do CGIBS): `POST
https://api.receitafederal.gov.br/token` com HTTP Basic (`client_id:client_secret`) e corpo
`grant_type=client_credentials`; token de 60 min reaproveitado (no máximo 2 pedidos por hora e credencial, com
guarda local); `POST /apuracao-cbs/v2/{debitos|creditos}/{raiz}`, `GET /situacao/{tíquete}`, `GET
/download/{tíquete}` e o arquivo pela `urlAssinada`, **sem** o Bearer, sem seguir redirecionamento, só `https:443`
em host da lista `APURACAO_CBS_HOSTS_DOWNLOAD` (padrão `*.receitafederal.gov.br,*.serpro.gov.br`; host fora dela
é recusado com o nome na mensagem, para o administrador decidir incluí-lo). Sem conexão antes do envio, nada é
contado; sem resposta depois do envio, o pedido fica incerto e não é reenviado.

**Desabilitado nesta versão** (contratos externos incompletos ou não autorizados): produção restrita da CBS (URL não
publicada), pagamentos e recolhimentos CBS fora da Simulação (aba e tabela da migração fiscal 0014 prontas,
liberação pela RFB não confirmada), consulta IBS por API e webhook (rota e segurança não especificadas), guias
RAD/PCONT. Nenhuma variável libera esses itens. O governo simulado é recusado com `APP_ENV=production`.

**Implantação:** o conector `apuracao-conector` faz parte da instalação (serviço do `compose.yaml`, imagem no
pacote, `deploy/implantar.sh` confere a saúde). Ele fica só nas redes internas `backend` e `apuracao-interna`, sem
rota para a internet, sem banco e sem porta. A saída para a Receita é o serviço `apuracao-saida` (mesma base de
código, imagem própria): proxy CONNECT que aceita só os hosts da lista, só a porta 443, nunca IP literal nem nome
que resolva para rede interna; não vê o conteúdo (TLS de ponta a ponta), registra só host e bytes, sem portas e sem
segredos. A conexão real só existe com `APURACAO_CBS_REAL_AMBIENTES=production` no `.env` (vazio por padrão; o
`implantar.sh` recusa outro valor) **e** a ativação no workspace. Nenhum serviço depende do conector nem da saída
para subir, então conector parado, cofre sem chave, credencial
ausente ou órgão indisponível aparecem na tela como motivo da ação bloqueada e não derrubam nada. Em produção o
governo simulado é proibido três vezes: valor fixo `false` na sobreposição de produção, recusa do `implantar.sh` se
o `.env` pedir outro e recusa do próprio conector com `APP_ENV=production`. Segredos novos (criados só se faltarem por
`deploy/gerar-segredos.sh` na VPS, `scripts/gerar-segredos.ps1` na instalação local): `apuracao_cofre_chaves.txt`,
`internal_core_to_apuracao.txt`, `internal_fiscal_worker_to_apuracao.txt`. Em desenvolvimento, o governo simulado
liga com `APURACAO_SIMULADO_ENABLED=true` no `.env` (nunca com `APP_ENV=production`).
A ativação da NT 009 não depende da apuração.

**Cofre, backup e recuperação:** os envelopes cifrados ficam em `ctrl_core.apuracao_modulos` (entram no backup
cifrado do banco); as chaves ficam só no arquivo `apuracao_cofre_chaves.txt` (`kid:base64`, a primeira cifra, todas
decifram), que **não** entra no backup: guarde uma cópia em custódia separada, como a `nfse_vault_key`. Sem a chave,
as credenciais CBS não abrem (recadastre-as na tela); sem o banco, não há o que abrir. `deploy/apuracao-cofre.sh`:
`estado` (identificadores, nunca valores), `verificar` (cada credencial abre? sem chamar o órgão), `recarregar`
(depois de restaurar a cópia da custódia), `nova-chave` (troca sem parada: chave nova na frente, recifragem
auditada, a validação da conexão é mantida) e `aposentar <kid>` (só se nenhuma credencial usa a chave).
`deploy/gerar-segredos.sh` recusa criar outra chave se o banco já tem credenciais cifradas e a chave sumiu
(`--nova-chave-apuracao` só quando não há cópia).

**Quem configura (permissões):** a instalação não concede nada. O SUPER_ADMIN, em **Administração → Usuários**,
marca no workspace da empresa, só para o administrador autorizado, `admin` + `apuracao_config` (cadastrar,
substituir, testar e remover a credencial; pedir o vínculo à raiz). Quem só acompanha recebe `apuracao_view`;
exportar exige `apuracao_export`; `apuracao_guia` fica reservada. Cada alteração de permissão fica na auditoria.
Depois, o próprio SUPER_ADMIN aprova o vínculo à raiz em **Administração → Vínculos da apuração**.
