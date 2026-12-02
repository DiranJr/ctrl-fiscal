#!/usr/bin/env bash
# =============================================================================================================
# CTRL Fiscal — rollback POR SERVIÇO para as imagens que estavam instaladas antes (manual).
#
# Uso:  sudo deploy/rollback.sh [--registro <registro>] [serviço ...] [--aceitar-banco-a-frente] [--confirmar]
#       sem --registro: o registro "antes-<versão>" da última implantação (gravado pelo implantar.sh antes de
#       trocar qualquer imagem). Registros: deploy/versoes.sh listar | deploy/versoes.sh mostrar <registro>.
#       Sem serviços: todos os serviços ctrlfiscal/* do registro. Ex.: deploy/rollback.sh fiscal-api painel-fiscal
#
# O QUE ESTE SCRIPT FAZ: chama "deploy/versoes.sh restaurar", que volta CADA serviço à imagem que ele usava no
# registro, pelo ID da imagem (não por uma VERSAO única: a VPS pode ter serviços em versões diferentes). As
# imagens continuam carregadas (o implantar.sh não apaga imagens e o registro as fixa em ctrlfiscal/<svc>:id-<12
# hex>); se faltar alguma, carregue o pacote daquela versão (gunzip -c ctrlfiscal-imagens-<V>.tar.gz | docker
# load). Grava VERSAO_<SERVIÇO> no .env, recria só os serviços escolhidos e confere o ID em execução. Se o registro
# tinha a calculadora RTC desligada e ela está ligada, ela é desligada antes (503 RTC_DISABLED, explícito).
# Não reinicia o Docker nem o Nginx do host. O estado anterior à restauração também é registrado.
#
# O QUE ELE NÃO FAZ (e por quê):
#   - NÃO desfaz migrações. Para cada serviço com banco, a restauração só é aceita se o banco estiver na cabeça
#     conhecida pela imagem, ou na mesma revisão do registro com essa imagem em execução (estado que já
#     funcionava). Caso contrário é RECUSADA para todos (nada muda): código antigo sobre esquema novo pode falhar
#     ou corromper dados. A correção para frente é o caminho normal.
#   - NÃO restaura backup. Restaurar um backup por cima do banco em uso é PROIBIDO quando já existem documentos
#     fiscais novos (notas sincronizadas do ADN, rascunhos, pedidos de cancelamento, eventos, auditoria): eles se
#     perderiam e o sistema ficaria divergente do Sistema Nacional. Rollback de banco só com análise caso a caso,
#     restaurando primeiro num MySQL temporário (deploy/restaurar-verificado.sh) e reconciliando o que for novo.
# =============================================================================================================
set -euo pipefail
# shellcheck source=deploy/comum.sh
source "$(dirname "${BASH_SOURCE[0]}")/comum.sh"

REG=""; ARGS=()
while [[ $# -gt 0 ]]; do
  case "$1" in
    --registro) REG="${2:?informe o registro}"; shift 2 ;;
    --confirmar|--aceitar-banco-a-frente) ARGS+=("$1"); shift ;;
    -h|--help) sed -n '2,28p' "$0"; exit 0 ;;
    -*) morrer "opção desconhecida: $1" ;;
    *)
      [[ "$1" =~ ^[0-9a-f]{7,40}$ ]] && morrer "rollback por VERSAO única foi substituído pelo rollback por serviço: use --registro (deploy/versoes.sh listar)"
      ARGS+=("$1"); shift ;;
  esac
done
[[ "$(id -u)" -eq 0 || -n "${CTRL_VALIDACAO_ISOLADA:-}" ]] || morrer "execute como root (sudo)"
exigir_comando docker

if [[ -z "$REG" ]]; then
  [[ -s "$ESTADO_DIR/historico-implantacoes.tsv" ]] || morrer "sem histórico de implantação; informe --registro"
  REG="$(awk -F'\t' 'NF >= 5 && $5 ~ /Z-antes-/ {r = $5} END {print r}' "$ESTADO_DIR/historico-implantacoes.tsv")"
  [[ -n "$REG" ]] || morrer "o histórico não aponta um registro anterior a uma implantação; informe --registro"
  msg "registro anterior à última implantação: $REG"
fi
exec "$RAIZ/deploy/versoes.sh" restaurar "$REG" "${ARGS[@]}"
