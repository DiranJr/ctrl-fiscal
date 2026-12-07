#!/usr/bin/env bash
# =============================================================================================================
# CTRL Fiscal — implantação MANUAL de uma versão na VPS. Nada aqui roda sozinho (o CI não implanta).
#
# Uso:  sudo deploy/implantar.sh <VERSAO> [--pacote /opt/ctrlfiscal/pacotes/ctrlfiscal-imagens-<VERSAO>.tar.gz]
#                                         [--sem-backup] [--confirmar]
#   VERSAO     SHA curto do commit. As imagens são ctrlfiscal/<svc>:<VERSAO>, geradas FORA da VPS por
#              deploy/empacotar-imagens.sh. Não há build na VPS.
#   --pacote   arquivo do docker save; o .SHA256SUMS ao lado é conferido antes do "docker load".
#              Dispensável se as imagens da versão já estiverem carregadas.
#   --sem-backup  só na PRIMEIRA instalação (banco vazio). Em qualquer outra, o backup cifrado é obrigatório.
#   --confirmar   não pergunta (use só depois de revisar o plano impresso).
#
# Regras de convivência com os outros sistemas da VPS:
#   - todos os comandos usam o projeto Compose "ctrlfiscal" explícito (-p ctrlfiscal); nenhum container, rede,
#     volume ou imagem de outro projeto é tocado; nunca "docker system prune" nem "systemctl restart docker";
#   - a pilha publica SÓ 127.0.0.1:${HTTP_PORT}; a porta precisa estar livre (ou já ser do gateway do CTRL
#     Fiscal) e nunca ser 3001 (outro sistema); o HTTPS é do Nginx do host (deploy/nginx/*.conf).
#
# Passos: pré-checagens -> REGISTRO do que está instalado (deploy/versoes.sh; antes de qualquer ação) -> pacote
#         de imagens (sha256 + docker load) -> conferência das migrações (banco x imagens em execução x versão
#         nova; recusa se o banco estiver à frente da versão nova) -> plano e confirmação -> calculadora RTC
#         verificada (só se RTC_CALCULATOR_ENABLED=true) -> backup cifrado -> MySQL -> migrações (credenciais DDL)
#         -> gatilhos de auditoria imutável -> serviços -> saúde (e prontidão RTC) -> novo registro e histórico.
# Todos os serviços passam para a VERSAO nova: as variáveis VERSAO_<SERVIÇO> (rollback por serviço) são removidas.
# Se a verificação falhar, NADA é desfeito automaticamente: avalie e use deploy/rollback.sh, que volta CADA
# serviço à imagem do registro gravado antes desta implantação (leia o cabeçalho).
# Ambiente em espera (COMPOSE_PROFILES sem "ativo"): o fiscal-worker é mantido PARADO.
# =============================================================================================================
set -euo pipefail
# shellcheck source=deploy/comum.sh
source "$(dirname "${BASH_SOURCE[0]}")/comum.sh"

VERSAO_NOVA=""; PACOTE=""; SEM_BACKUP=false; CONFIRMAR=false
while [[ $# -gt 0 ]]; do
  case "$1" in
    --pacote) PACOTE="${2:?informe o arquivo do pacote}"; shift 2 ;;
    --sem-backup) SEM_BACKUP=true; shift ;;
    --confirmar) CONFIRMAR=true; shift ;;
    -h|--help) sed -n '2,29p' "$0"; exit 0 ;;
    -*) morrer "opção desconhecida: $1" ;;
    *) [[ -z "$VERSAO_NOVA" ]] || morrer "versão informada duas vezes"; VERSAO_NOVA="$1"; shift ;;
  esac
done
[[ "$VERSAO_NOVA" =~ ^[0-9a-f]{7,40}$ ]] || morrer "informe VERSAO = SHA curto do commit (7 a 40 caracteres hexadecimais)"

# ---------------------------------------------------------------------------------------------- pré-checagens
exigir_comando docker curl awk sed ss sha256sum gunzip
[[ "$(id -u)" -eq 0 ]] || morrer "execute como root (sudo)"
[[ -f "$ENV_FILE" ]] || morrer "$ENV_FILE ausente (copie deploy/env.producao.exemplo e ajuste)"
if grep -v '^[[:space:]]*#' "$ENV_FILE" | grep -q 'TROQUE-ME'; then morrer "$ENV_FILE ainda contém valores TROQUE-ME"; fi
[[ "$(stat -c %a "$ENV_FILE")" == "600" ]] || aviso "$ENV_FILE deveria ter modo 600"

v="$(docker compose version --short 2>/dev/null || echo 0)"
awk -v v="$v" 'BEGIN{split(v,a,"."); exit !((a[1]>2)||(a[1]==2&&a[2]>=24))}' || morrer "Docker Compose >= 2.24 necessário (atual: $v)"

# Nginx do host: é ele quem termina o HTTPS. Só verifica; nunca é reiniciado por este script.
command -v nginx >/dev/null 2>&1 || morrer "Nginx do host não encontrado: instale/configure deploy/nginx/*.conf antes"
systemctl is-active --quiet nginx 2>/dev/null || aviso "Nginx do host não está ativo (systemctl status nginx)"

# Porta do gateway: só loopback, livre ou já do gateway do CTRL Fiscal, nunca 3001.
PORTA="$(env_valor HTTP_PORT 8088)"
[[ "$PORTA" =~ ^[0-9]+$ ]] || morrer "HTTP_PORT inválida: $PORTA"
[[ "$PORTA" != "3001" ]] || morrer "HTTP_PORT=3001 é usada por outro sistema; escolha outra porta"
if ss -ltnH "( sport = :$PORTA )" | grep . >/dev/null; then
  dono="$(docker port "${PROJETO}-gateway-1" 80/tcp 2>/dev/null || true)"
  [[ "$dono" == "127.0.0.1:$PORTA" ]] || morrer "127.0.0.1:$PORTA já está em uso por outro processo (ss -ltnp); ajuste HTTP_PORT"
fi
[[ "$(env_valor TRUSTED_PROXY_IP)" =~ ^[0-9.]+$ ]] || morrer "defina TRUSTED_PROXY_IP (10.250.250.1) no .env"

SECRETS_DIR="$(env_valor SECRETS_DIR)"
for s in mysql_root_password.txt core_db_password.txt jwt_private_key.pem jwt_public_key.pem csrf_secret.txt nfse_vault_key.txt; do
  [[ -s "$SECRETS_DIR/$s" ]] || morrer "segredo ausente: $SECRETS_DIR/$s (rode deploy/gerar-segredos.sh)"
done
# Conector da apuração assistida (desde a versão que o inclui na instalação): cofre e chaves de serviço próprias.
# O gerar-segredos.sh cria SÓ os que faltam e não toca nos demais.
for s in apuracao_cofre_chaves.txt internal_core_to_apuracao.txt internal_fiscal_worker_to_apuracao.txt; do
  [[ -s "$SECRETS_DIR/$s" ]] || morrer "segredo da apuração ausente: $SECRETS_DIR/$s. Rode: deploy/gerar-segredos.sh (cria só os que faltam; nada é sobrescrito)"
done
[[ "$(stat -c %a "$SECRETS_DIR")" == "700" ]] || morrer "$SECRETS_DIR precisa de modo 700"

[[ "$(env_valor NFSE_MOCK_ENABLED false)" == "false" ]] || morrer "NFSE_MOCK_ENABLED precisa ser false em produção"
[[ "$(env_valor ALLOW_INSECURE_DEV_COOKIE false)" == "false" ]] || morrer "ALLOW_INSECURE_DEV_COOKIE precisa ser false"
# A sobreposição de produção já fixa o valor em false; a recusa explícita evita a impressão de que ele valeria.
[[ "$(env_valor APURACAO_SIMULADO_ENABLED false)" == "false" ]] || morrer "APURACAO_SIMULADO_ENABLED precisa ser false em produção (governo simulado só em teste)"
# Conexão real da apuração: só vazio ou "production" (o conector também recusa iniciar com outro valor).
APURACAO_REAL="$(env_valor APURACAO_CBS_REAL_AMBIENTES "")"
[[ -z "$APURACAO_REAL" || "$APURACAO_REAL" == "production" ]] || morrer "APURACAO_CBS_REAL_AMBIENTES aceita só vazio ou production (valor atual: $APURACAO_REAL)"

# ---------------------------------------------------------------------------------------------- registro
# Antes de qualquer ação: o que está instalado AGORA (ID de cada imagem em execução, revisões dos bancos, VERSAO*
# do .env). Somente leitura, mais as etiquetas id-<12 hex> que preservam as imagens para o rollback por serviço.
REGISTRO_ANTES="$("$RAIZ/deploy/versoes.sh" registrar "antes-$VERSAO_NOVA")" || morrer "não foi possível registrar as versões instaladas"

# ---------------------------------------------------------------------------------------------- imagens
imagens_presentes() {
  local s ok=0
  for s in "${SERVICOS_IMAGEM[@]}"; do
    docker image inspect "ctrlfiscal/$s:$VERSAO_NOVA" >/dev/null 2>&1 || { erro "imagem ausente: ctrlfiscal/$s:$VERSAO_NOVA"; ok=1; }
  done
  return $ok
}
if [[ -n "$PACOTE" ]]; then
  [[ -f "$PACOTE" ]] || morrer "pacote não encontrado: $PACOTE"
  SOMAS="${PACOTE%.tar.gz}.SHA256SUMS"
  [[ -f "$SOMAS" ]] || morrer "arquivo de checksums ausente: $SOMAS"
  (cd "$(dirname "$PACOTE")" && sha256sum --quiet -c "$(basename "$SOMAS")") || morrer "sha256 do pacote NÃO confere"
  grep -q "^versao=$VERSAO_NOVA\$" "${PACOTE%.tar.gz}.txt" || morrer "o manifesto do pacote não é da versão $VERSAO_NOVA"
  msg "carregando imagens (docker load) de $PACOTE"
  gunzip -c "$PACOTE" | docker load
fi
imagens_presentes || morrer "imagens da versão $VERSAO_NOVA incompletas (use --pacote)"
for s in "${SERVICOS_IMAGEM[@]}" rtc-calculator; do
  docker image inspect "ctrlfiscal/$s:$VERSAO_NOVA" >/dev/null 2>&1 || continue
  arq_img="$(docker image inspect -f '{{.Architecture}}' "ctrlfiscal/$s:$VERSAO_NOVA")"
  [[ "$arq_img" == "$(arquitetura_vps)" ]] || \
    morrer "ctrlfiscal/$s:$VERSAO_NOVA é $arq_img e a VPS é $(arquitetura_vps); reempacote com PLATAFORMA"
done
if [[ "$(env_valor RTC_CALCULATOR_ENABLED false)" == "true" ]]; then
  docker image inspect "ctrlfiscal/rtc-calculator:$VERSAO_NOVA" >/dev/null 2>&1 || \
    morrer "RTC_CALCULATOR_ENABLED=true e falta ctrlfiscal/rtc-calculator:$VERSAO_NOVA (pacote com INCLUDE_RTC=true), ou desabilite antes: deploy/rtc.sh desabilitar"
fi
docker image inspect "$IMAGEM_MYSQL" >/dev/null 2>&1 || aviso "imagem do MySQL por digest não está local: o Compose fará pull do Docker Hub (mesmo digest)"

# Permissões dos segredos dependem destes ids (ver deploy/gerar-segredos.sh).
gid_app="$(docker run --rm --network none --entrypoint id "ctrlfiscal/core-api:$VERSAO_NOVA" -g)"
[[ "$gid_app" == "999" ]] || morrer "gid inesperado na imagem da aplicação ($gid_app); ajuste o grupo dos segredos"

# ---------------------------------------------------------------------------------------------- migrações (conferência)
msg "conferência das migrações (nada é alterado)"
"$RAIZ/deploy/versoes.sh" migracoes "$VERSAO_NOVA" || morrer "a versão $VERSAO_NOVA não é compatível com o banco atual; nada foi alterado"

VERSAO_ATUAL="$(env_valor VERSAO)"
PERFIS="$(env_valor COMPOSE_PROFILES)"

cat <<PLANO
-------------------------------------------------------------------------------
Plano de implantação do CTRL Fiscal (projeto Compose: $PROJETO)
  versão atual : ${VERSAO_ATUAL:-nenhuma}
  versão nova  : $VERSAO_NOVA
  pacote       : ${PACOTE:-(imagens já carregadas)}
  perfis       : ${PERFIS:-nenhum} $(perfil_ativo && echo '(AMBIENTE ATIVO: worker ligado)' || echo '(EM ESPERA: worker parado)')
  gateway      : 127.0.0.1:$PORTA  <-  Nginx do host  <-  https://$(env_valor DOMINIO)
  backup antes : $($SEM_BACKUP && echo 'NÃO (primeira instalação)' || echo 'sim, cifrado')
  registro     : $REGISTRO_ANTES
                 (rollback por serviço: deploy/rollback.sh --registro $(basename "$REGISTRO_ANTES"))
  por serviço  : $(POR_SERVICO="$(grep -E '^VERSAO_[A-Z_]+=' "$ENV_FILE" | tr '\n' ' ' || true)"; [[ -n "$POR_SERVICO" ]] && echo "$POR_SERVICO(serão REMOVIDAS: todos vão para $VERSAO_NOVA)" || echo 'nenhuma VERSAO_<SERVIÇO> no .env')
  apuração     : conector ctrlfiscal/apuracao-conector:$VERSAO_NOVA só em redes internas; sem governo simulado;
                 saída só pelo apuracao-saida (hosts da Receita); conexão real na instalação: $([[ -n "$APURACAO_REAL" ]] && echo "PERMITIDA em $APURACAO_REAL (vale só nos workspaces que a ativarem)" || echo 'DESLIGADA')
                 ninguém recebe permissão apuracao_* (concessão manual do SUPER_ADMIN); workspaces nascem desativados
  calculadora  : $([[ "$(env_valor RTC_CALCULATOR_ENABLED false)" == "true" ]] && echo "LIGADA: ctrlfiscal/rtc-calculator:$VERSAO_NOVA verificada antes de qualquer mudança" || echo 'desligada (para ligar depois: deploy/rtc.sh habilitar)')
-------------------------------------------------------------------------------
PLANO
if ! $CONFIRMAR; then
  read -r -p "Digite IMPLANTAR para continuar: " resp
  [[ "$resp" == "IMPLANTAR" ]] || morrer "cancelado pelo operador"
fi

# ---------------------------------------------------------------------------------------------- calculadora
if [[ "$(env_valor RTC_CALCULATOR_ENABLED false)" == "true" ]]; then
  msg "calculadora RTC ligada: verificando a versão nova antes de qualquer mudança"
  "$RAIZ/deploy/rtc.sh" verificar "$VERSAO_NOVA" --fiscal-api "ctrlfiscal/fiscal-api:$VERSAO_NOVA" || \
    morrer "calculadora RTC da versão $VERSAO_NOVA reprovada; nada foi alterado. Desabilite (deploy/rtc.sh desabilitar) ou corrija o pacote"
fi

# ---------------------------------------------------------------------------------------------- backup
if container_rodando "$MYSQL_CONTAINER"; then
  if $SEM_BACKUP; then
    n="$(printf "SELECT COUNT(*) FROM information_schema.tables WHERE table_schema='ctrl_fiscal';\n" | mysql_exec "$MYSQL_CONTAINER" "$PW_SEGREDO")"
    [[ "$n" -eq 0 ]] || morrer "--sem-backup recusado: o banco já tem tabelas ($n em ctrl_fiscal)"
  else
    msg "backup cifrado antes da implantação"
    "$RAIZ/deploy/backup-criptografado.sh" "antes-${VERSAO_NOVA}" || morrer "backup falhou; implantação abortada"
  fi
elif ! $SEM_BACKUP; then
  aviso "MySQL parado: sem backup possível agora. Se já houver dados, suba o MySQL e repita (ou use --sem-backup na 1ª instalação)."
  morrer "implantação abortada por falta de backup"
fi

# ---------------------------------------------------------------------------------------------- aplicação
install -d -m 700 "$ESTADO_DIR"
# Daqui em diante a instalação muda. Toda saída (sucesso, falha de saúde, erro ou interrupção) grava UMA linha no
# histórico com o registro "antes" DESTA implantação: é por ele que o rollback.sh sem --registro se guia; sem a
# linha, ele voltaria ao registro de uma implantação mais antiga.
HISTORICO_GRAVADO=false
gravar_historico() {
  printf '%s\t%s\t%s\t%s\t%s\n' "$(date -Is)" "${VERSAO_ATUAL:-nenhuma}" "$VERSAO_NOVA" "$1" \
    "$(basename "$REGISTRO_ANTES")" >> "$ESTADO_DIR/historico-implantacoes.tsv"
  HISTORICO_GRAVADO=true
}
interrompida() {
  local rc=$?
  $HISTORICO_GRAVADO && return 0
  gravar_historico INTERROMPIDA
  erro "implantação de $VERSAO_NOVA INTERROMPIDA (código $rc). Avalie; rollback por serviço: deploy/rollback.sh --registro $(basename "$REGISTRO_ANTES")"
}
trap interrompida EXIT
# A variável de ambiente tem precedência sobre o .env no Compose: a nova versão só é gravada no .env depois
# que as migrações passarem (se falharem, os serviços em execução e o .env continuam na versão anterior).
export VERSAO="$VERSAO_NOVA"
# VERSAO_<SERVIÇO> do .env (restauração por serviço) manteriam serviços na versão antiga: ficam vazias no
# ambiente (que tem precedência sobre o .env) e são removidas do .env depois das migrações.
for s in "${SERVICOS_VERSIONADOS[@]}"; do export "$(var_versao "$s")="; done
dc config --quiet || morrer "configuração do Compose inválida"

msg "MySQL"
dc up -d --no-build mysql
esperar_saudavel "$MYSQL_CONTAINER" 300

msg "migrações (Alembic, credenciais *_migrate)"
for m in core-migrate fiscal-migrate nfse-migrate; do
  dc run --rm --no-deps "$m" || morrer "migração $m falhou; serviços e .env NÃO foram atualizados. Avalie antes de qualquer rollback."
done
env_definir VERSAO "$VERSAO_NOVA"
for s in "${SERVICOS_VERSIONADOS[@]}"; do env_remover "$(var_versao "$s")"; done

msg "gatilhos de auditoria imutável (idempotente)"
if command -v python3 >/dev/null 2>&1; then
  python3 -I "$RAIZ/scripts/endurecer_mysql.py" "$MYSQL_CONTAINER" >/dev/null || morrer "falha ao aplicar gatilhos de auditoria"
else
  aviso "python3 ausente: rode scripts/endurecer_mysql.py manualmente (auditoria imutável)"
fi

msg "subindo serviços da versão $VERSAO_NOVA (somente projeto $PROJETO)"
falhou=0
if ! dc up -d --no-build; then
  # O Compose desiste quando uma dependência não fica saudável no prazo dele (partida lenta com pouca CPU) e deixa
  # os dependentes em "Created". Espera a saúde das APIs com o prazo deste script e repete o "up" uma vez.
  aviso "docker compose up não concluiu; aguardando a saúde das APIs e repetindo uma vez"
  for s in core-api fiscal-api nfse-api apuracao-conector apuracao-saida; do esperar_saudavel "${PROJETO}-${s}-1" 240 || true; done
  dc up -d --no-build || { erro "docker compose up falhou de novo"; falhou=1; }
fi
if ! perfil_ativo; then
  # Em espera: garante o worker parado mesmo que tenha sido iniciado antes (o "up" não para serviços de perfil).
  dc stop fiscal-worker >/dev/null 2>&1 || true
fi

# ---------------------------------------------------------------------------------------------- saúde
msg "verificando saúde"
servicos=(core-api fiscal-api nfse-api web painel-fiscal gateway apuracao-conector apuracao-saida)
perfil_ativo && servicos+=(fiscal-worker)
for s in "${servicos[@]}"; do
  esperar_saudavel "${PROJETO}-${s}-1" 240 || falhou=1
done
if ! perfil_ativo && container_rodando "${PROJETO}-fiscal-worker-1"; then
  erro "worker em execução num ambiente EM ESPERA"; falhou=1
fi
if [[ "$(env_valor RTC_CALCULATOR_ENABLED false)" == "true" ]]; then
  esperar_saudavel "${PROJETO}-rtc-calculator-1" 120 || falhou=1
  msg "prontidão da calculadora RTC vista de dentro do fiscal-api"
  docker exec -i -e RTC_SONDA_PRAZO=240 -e PYTHONDONTWRITEBYTECODE=1 "${PROJETO}-fiscal-api-1" python - < "$RAIZ/deploy/rtc-sonda.py" || {
    erro "calculadora RTC não respondeu ao fiscal-api; para indisponibilidade explícita: deploy/rtc.sh desabilitar"; falhou=1; }
fi
codigo="$(curl -s -o /dev/null -w '%{http_code}' "http://127.0.0.1:${PORTA}/api/" || true)"
[[ "$codigo" == "404" ]] || { erro "gateway em 127.0.0.1:$PORTA respondeu $codigo (esperado 404 em /api/)"; falhou=1; }
codigo="$(curl -s -o /dev/null -w '%{http_code}' "http://127.0.0.1:${PORTA}/login" || true)"
[[ "$codigo" =~ ^(200|30[0-9])$ ]] || { erro "portal (/login) respondeu $codigo"; falhou=1; }
codigo="$(curl -s -o /dev/null -w '%{http_code}' --max-time 15 "https://$(env_valor DOMINIO)/login" || true)"
if [[ "$codigo" == "200" ]]; then
  # Prova empírica do TRUSTED_PROXY_IP: pedido pelo Nginx do host; o gateway deve registrar o IP do CLIENTE
  # (repassado em X-Forwarded-For), e não o endereço da bridge. Se registrar TRUSTED_PROXY_IP, o realip não
  # está aceitando o Nginx do host (confira a sub-rede "publico" e o gateway dela: docker network inspect).
  curl -s -o /dev/null --max-time 15 "https://$(env_valor DOMINIO)/api/?verificacao-proxy" || true
  ip_log="$(docker logs --tail 20 "${PROJETO}-gateway-1" 2>/dev/null | grep 'verificacao-proxy' | tail -n 1 | cut -d' ' -f1 || true)"
  if [[ -z "$ip_log" ]]; then aviso "não foi possível conferir o IP registrado pelo gateway"
  elif [[ "$ip_log" == "$(env_valor TRUSTED_PROXY_IP)" ]]; then aviso "gateway registrou $ip_log: X-Forwarded-For do Nginx do host NÃO está sendo aceito"
  else msg "gateway registrou o IP do cliente ($ip_log) para um pedido vindo do Nginx do host: TRUSTED_PROXY_IP correto"
  fi
else
  aviso "https://$(env_valor DOMINIO)/login respondeu '$codigo' (site do Nginx do host instalado? deploy/nginx/)"
fi

REGISTRO_DEPOIS="$("$RAIZ/deploy/versoes.sh" registrar "depois-$VERSAO_NOVA" 2>/dev/null || echo '(falhou)')"
gravar_historico "$([[ $falhou -eq 0 ]] && echo ok || echo FALHA)"
msg "registro depois da implantação: $REGISTRO_DEPOIS"
if [[ $falhou -ne 0 ]]; then
  erro "implantação de $VERSAO_NOVA com falha de saúde. Veja: docker compose -p $PROJETO logs --tail 200 <serviço>"
  erro "rollback por serviço: deploy/rollback.sh --registro $(basename "$REGISTRO_ANTES") (leia as restrições sobre migrações)"
  exit 1
fi
msg "implantação concluída: versão $VERSAO_NOVA saudável ($(perfil_ativo && echo 'ATIVA' || echo 'EM ESPERA'))"
