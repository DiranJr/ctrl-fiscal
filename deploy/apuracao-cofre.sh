#!/usr/bin/env bash
# =============================================================================================================
# CTRL Fiscal — cofre das credenciais da apuração assistida (CBS): conferência, recuperação e troca de chave.
#
# Uso:  sudo deploy/apuracao-cofre.sh estado            identificadores das chaves (nunca os valores) e conferência
#       sudo deploy/apuracao-cofre.sh verificar         cada credencial cifrada abre no conector? (sem chamar o órgão)
#       sudo deploy/apuracao-cofre.sh recarregar        recria o conector (depois de restaurar o arquivo da custódia)
#       sudo deploy/apuracao-cofre.sh nova-chave        troca SEM PARADA: chave nova na frente, recifra, confere
#       sudo deploy/apuracao-cofre.sh aposentar <kid>   remove uma chave antiga que nenhuma credencial usa mais
#
# Onde fica o cofre (duas metades, guardadas em lugares DIFERENTES de propósito):
#   - envelopes cifrados: ctrl_core.apuracao_modulos (entram no backup cifrado: deploy/backup-criptografado.sh);
#   - chaves: $SECRETS_DIR/apuracao_cofre_chaves.txt ("kid:base64" separados por vírgula; a PRIMEIRA cifra, todas
#     decifram), lidas só pelo container apuracao-conector. A chave NÃO entra no backup do banco.
#
# Custódia (obrigatória, como a nfse_vault_key): depois de instalar ou trocar a chave, guarde uma cópia do arquivo
# fora da VPS, por canal separado do backup do banco (ex.: cofre de senhas da empresa). Backup do banco sem a chave
# = credenciais CBS ilegíveis; chave sem o banco = nada a abrir. As duas juntas restauram tudo.
#
# Recuperação:
#   - banco restaurado (mesma VPS ou outra): o arquivo de chaves precisa ser o da custódia (mesmos kid e valor):
#       install -m 440 -o 10001 -g 999 <cópia> $SECRETS_DIR/apuracao_cofre_chaves.txt
#       deploy/apuracao-cofre.sh recarregar && deploy/apuracao-cofre.sh verificar     (esperado: todas OK)
#   - chave perdida sem cópia: deploy/gerar-segredos.sh --nova-chave-apuracao (depois de remover o arquivo) e
#     recadastre as credenciais na tela (Configurações → Integrações fiscais). Nada é recuperável sem a chave.
#
# Nada aqui chama a Receita Federal nem imprime client_id, segredo, envelope, token ou valor de chave. Credencial
# ausente, cofre sem chave ou conector parado não derrubam os demais serviços (ninguém depende do conector).
# =============================================================================================================
set -euo pipefail
# shellcheck source=deploy/comum.sh
source "$(dirname "${BASH_SOURCE[0]}")/comum.sh"

CONECTOR="${PROJETO}-apuracao-conector-1"
CORE="${PROJETO}-core-api-1"
SECRETS_DIR="$(env_valor SECRETS_DIR /opt/ctrlfiscal/segredos)"
ARQ="$SECRETS_DIR/apuracao_cofre_chaves.txt"
UID_APP=10001
GID_APP=999

uso() { sed -n '2,31p' "$0"; exit "${1:-0}"; }
[[ "$(id -u)" -eq 0 || -n "${CTRL_VALIDACAO_ISOLADA:-}" ]] || morrer "execute como root (sudo)"
exigir_comando docker openssl

# Identificadores (kid) do arquivo, na ordem: o primeiro é a chave atual. Nunca imprime os valores.
kids() { tr ',\r' '\n\n' < "$ARQ" | sed -n 's/^[[:space:]]*\([A-Za-z0-9_.-]\{1,32\}\):.*$/\1/p'; }

exigir_arquivo() {
  [[ -s "$ARQ" ]] || morrer "$ARQ ausente ou vazio: restaure a cópia da custódia ou rode deploy/gerar-segredos.sh"
}

# Grava o novo conteúdo do arquivo de chaves (temporário + mv, mesmo dono e modo dos demais segredos).
gravar_chaves() {
  local tmp; tmp="$(mktemp "$SECRETS_DIR/.cofre.XXXXXX")"
  printf '%s' "$1" > "$tmp"
  chown "$UID_APP:$GID_APP" "$tmp" 2>/dev/null || [[ -n "${CTRL_VALIDACAO_ISOLADA:-}" ]] || morrer "chown falhou"
  chmod 440 "$tmp"
  mv "$tmp" "$ARQ"
}

recarregar() {
  # O segredo é montado no container na criação: arquivo trocado = container recriado (só o conector).
  msg "recriando só o conector da apuração (os demais serviços não param)"
  dc up -d --no-deps --no-build --force-recreate apuracao-conector
  esperar_saudavel "$CONECTOR" 90 || morrer "conector não ficou saudável: docker logs --tail 50 $CONECTOR (cofre com chave inválida?)"
  msg "conector saudável"
}

verificar() {
  container_rodando "$CORE" || morrer "core-api parado: nada a conferir"
  docker exec "$CORE" python -m core_api.apuracao_cofre verificar
}

usos_da_chave() {  # credenciais ainda cifradas com o kid informado
  printf "SELECT COUNT(*) FROM ctrl_core.apuracao_modulos WHERE credencial_envelope IS NOT NULL AND credencial_kid='%s';\n" "$1" \
    | mysql_exec "$MYSQL_CONTAINER" "$PW_SEGREDO"
}

cmd="${1:-}"; [[ $# -gt 0 ]] && shift
case "$cmd" in
  estado)
    exigir_arquivo
    mapfile -t K < <(kids)
    msg "arquivo: $ARQ ($(stat -c '%a %u:%g' "$ARQ" 2>/dev/null || echo '?')); chaves: ${#K[@]}"
    for i in "${!K[@]}"; do
      if [[ $i -eq 0 ]]; then msg "  ${K[$i]}  (ATUAL: cifra as novas credenciais)"; else msg "  ${K[$i]}  (só decifra)"; fi
    done
    msg "conector: $(docker inspect -f '{{.State.Status}} {{if .State.Health}}{{.State.Health.Status}}{{end}}' "$CONECTOR" 2>/dev/null || echo 'sem container')"
    verificar
    ;;
  verificar) verificar ;;
  recarregar) exigir_arquivo; recarregar ;;
  nova-chave)
    exigir_arquivo
    container_rodando "$CORE" || morrer "core-api parado: a recifragem precisa dele"
    kid="k$(date -u +%Y%m%d%H%M%S)"
    kids | grep -qx "$kid" && morrer "identificador $kid já existe; tente de novo em um segundo"
    if [[ "${1:-}" != "--confirmar" ]]; then
      read -r -p "Criar a chave $kid (passa a cifrar; as antigas continuam abrindo) e recifrar as credenciais? Digite TROCAR: " resp
      [[ "$resp" == "TROCAR" ]] || morrer "cancelado pelo operador"
    fi
    cp -p "$ARQ" "$ARQ.antes-$kid"   # cópia local até a custódia receber o arquivo novo
    gravar_chaves "$kid:$(openssl rand -base64 32 | tr -d '\r\n'),$(tr -d '\r\n' < "$ARQ")"
    recarregar
    docker exec "$CORE" python -m core_api.apuracao_cofre recifrar || morrer "recifragem incompleta: rode de novo deploy/apuracao-cofre.sh verificar"
    msg "chave $kid ativa. AGORA: copie $ARQ para a custódia (substitui a cópia anterior) e apague $ARQ.antes-$kid"
    msg "as chaves antigas continuam no arquivo; depois de conferir, aposente-as: deploy/apuracao-cofre.sh aposentar <kid>"
    ;;
  aposentar)
    exigir_arquivo
    alvo="${1:?informe o identificador (deploy/apuracao-cofre.sh estado)}"
    mapfile -t K < <(kids)
    [[ " ${K[*]} " == *" $alvo "* ]] || morrer "chave $alvo não está no arquivo"
    [[ "${K[0]}" != "$alvo" ]] || morrer "$alvo é a chave ATUAL: crie outra antes (nova-chave)"
    container_rodando "$MYSQL_CONTAINER" || morrer "MySQL parado: não há como conferir o uso da chave"
    n="$(usos_da_chave "$alvo")"
    [[ "$n" == "0" ]] || morrer "$n credencial(is) ainda cifrada(s) com $alvo: rode 'nova-chave' ou 'recifrar' antes"
    novo="$(tr -d '\r\n' < "$ARQ" | tr ',' '\n' | grep -v "^[[:space:]]*$alvo:" | paste -sd, -)"
    [[ -n "$novo" ]] || morrer "o arquivo ficaria vazio"
    gravar_chaves "$novo"
    recarregar
    verificar
    msg "chave $alvo aposentada. Atualize a cópia da custódia."
    ;;
  -h|--help|"") uso ;;
  *) erro "comando desconhecido: $cmd"; uso 1 ;;
esac
