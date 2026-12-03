#!/usr/bin/env bash
# =============================================================================================================
# CTRL Fiscal — conferência SOMENTE LEITURA da fila de emissão e dos envios pendentes, para a troca manual da
# estrutura da DPS (NT 009) e para o rollback. Não altera nada: todas as leituras numa transação READ ONLY.
#
# Uso:  sudo deploy/conferir-fila.sh [ambiente]        ambiente: production (padrão) | restricted
#
# Rode com o fiscal-worker PARADO (docker stop -t 120 <projeto>-fiscal-worker-1), para que a foto não mude durante
# a leitura; o worker é o único que despacha emissões e cancelamentos. Seções:
#   1. fila ativa por situação. Nenhum lote é cancelado por este procedimento;
#   2. itens em processamento ou com resultado incerto (PROCESSING, AWAITING_CONFIRMATION ou fase SUBMITTING):
#      PODEM ter sido transmitidos; só a consulta oficial da DPS decide. Nunca reenvie nem emita de novo à mão;
#   3. agendamentos futuros: preservados como estão; cada um usa a estrutura em vigor no instante do envio;
#   4. agendamentos já vencidos: serão despachados quando o worker voltar, na estrutura em vigor nesse instante;
#   5. cancelamentos/análises ativos;
#   6. envios no nfse-api sem resultado final e com transmissão: tentativas registradas, estrutura de cada uma,
#      quantas sem resultado conhecido e o último código. ANTERIOR_A_0005 = transmissão feita antes da migração
#      0005 (estrutura ANTIGO, XML não guardado). LEIAUTE_MUDOU_ENVIO_INCERTO = travado: só consulta, sem
#      remontagem nem reenvio. SEM_REGISTRO = há transmissões sem linha de tentativa (ex.: feitas pela imagem
#      anterior durante um rollback, ou interrompidas antes de o XML ser montado): trate como incerto.
# Saída 0 quando a leitura funciona (mesmo com itens a acompanhar); "ATENÇÃO" marca o que exige acompanhamento.
# =============================================================================================================
# shellcheck source=deploy/comum.sh
source "$(dirname "${BASH_SOURCE[0]}")/comum.sh"

AMB="${1:-production}"
[[ "$AMB" =~ ^(production|restricted)$ ]] || morrer "uso: $0 [production|restricted]"
exigir_comando docker
container_rodando "$MYSQL_CONTAINER" || morrer "MySQL ($MYSQL_CONTAINER) não está rodando"
WK="${PROJETO}-fiscal-worker-1"
if container_rodando "$WK"; then
  aviso "$WK está RODANDO: a fila pode mudar durante a leitura. Para a troca: docker stop -t 120 $WK"
else
  msg "$WK parado: nenhum despacho novo durante a conferência"
fi

ler() { mysql_exec "$MYSQL_CONTAINER" "$PW_SEGREDO" --column-names --table; }
consulta() {  # $1 = título; SQL na entrada padrão
  printf '\n== %s\n' "$1"
  local saida
  saida="$({ echo "SET SESSION TRANSACTION READ ONLY; START TRANSACTION READ ONLY;"; cat; echo "COMMIT;"; } | ler)" \
    || morrer "falha na leitura"
  printf '%s\n' "${saida:-(nenhum)}"
}
contar() { { echo "SET SESSION TRANSACTION READ ONLY;"; cat; } | mysql_exec "$MYSQL_CONTAINER" "$PW_SEGREDO"; }

msg "ambiente: $AMB | horários em UTC | somente leitura"

consulta "1. fila ativa por situação" <<SQL
SELECT status, submit_phase, COUNT(*) AS itens, MIN(next_attempt_at) AS proxima_utc
  FROM ctrl_fiscal.batch_items
 WHERE environment = '$AMB' AND status IN ('SCHEDULED', 'PROCESSING', 'AWAITING_CONFIRMATION')
 GROUP BY status, submit_phase ORDER BY status, submit_phase;
SQL

consulta "2. em processamento ou com resultado incerto (podem ter sido transmitidos)" <<SQL
SELECT i.id AS item, i.batch_id AS lote, i.status, i.submit_phase AS fase, i.dps_series AS serie,
       i.dps_number AS numero, i.dps_id, i.submission_id AS envio, i.attempts AS tentativas,
       i.last_error_code AS ultimo_codigo, i.next_attempt_at AS proxima_utc
  FROM ctrl_fiscal.batch_items i
 WHERE i.environment = '$AMB'
   AND (i.status IN ('PROCESSING', 'AWAITING_CONFIRMATION')
        OR (i.status = 'SCHEDULED' AND i.submit_phase = 'SUBMITTING'))
 ORDER BY i.next_attempt_at;
SQL

consulta "3. agendamentos futuros (preservados)" <<SQL
SELECT COUNT(*) AS itens, COUNT(DISTINCT batch_id) AS lotes, MIN(next_attempt_at) AS primeiro_utc,
       MAX(next_attempt_at) AS ultimo_utc
  FROM ctrl_fiscal.batch_items
 WHERE environment = '$AMB' AND status = 'SCHEDULED' AND submit_phase = 'NONE' AND next_attempt_at > UTC_TIMESTAMP();
SQL

consulta "4. agendamentos vencidos (saem quando o worker voltar)" <<SQL
SELECT COUNT(*) AS itens, COUNT(DISTINCT batch_id) AS lotes, MIN(next_attempt_at) AS mais_antigo_utc
  FROM ctrl_fiscal.batch_items
 WHERE environment = '$AMB' AND status = 'SCHEDULED' AND submit_phase = 'NONE' AND next_attempt_at <= UTC_TIMESTAMP();
SQL

consulta "5. cancelamentos/análises ativos" <<SQL
SELECT kind AS tipo, status, submit_phase AS fase, COUNT(*) AS pedidos
  FROM ctrl_fiscal.cancellation_requests
 WHERE environment = '$AMB' AND status IN ('QUEUED', 'PROCESSING', 'AWAITING_CONFIRMATION')
 GROUP BY kind, status, submit_phase;
SQL

consulta "6. envios no nfse-api sem resultado final e com transmissão" <<SQL
SELECT s.id AS envio, s.state AS estado, s.transmissions AS transmissoes,
       COUNT(a.id) AS registradas,
       COALESCE(GROUP_CONCAT(DISTINCT a.leiaute ORDER BY a.leiaute), '-') AS estruturas,
       SUM(a.id IS NOT NULL AND (a.outcome IS NULL OR a.outcome = 'UNCERTAIN')) AS sem_resultado,
       IF(s.transmissions > COUNT(a.id), 'SEM_REGISTRO', '') AS alerta,
       s.last_error_code AS ultimo_codigo, s.dps_id, i.batch_id AS lote, s.updated_at AS atualizado_utc
  FROM ctrl_nfse.submissions s
  LEFT JOIN ctrl_nfse.submission_attempts a ON a.submission_id = s.id
  LEFT JOIN ctrl_fiscal.batch_items i ON i.submission_id = s.id
 WHERE s.environment = '$AMB' AND s.state NOT IN ('AUTHORIZED', 'REJECTED')
   AND (s.transmissions > 0 OR s.state IN ('SENDING', 'UNCERTAIN'))
 GROUP BY s.id, s.state, s.transmissions, s.last_error_code, s.dps_id, i.batch_id, s.updated_at
 ORDER BY s.updated_at;
SQL

INCERTOS="$(contar <<SQL
SELECT (SELECT COUNT(*) FROM ctrl_fiscal.batch_items WHERE environment = '$AMB'
          AND (status IN ('PROCESSING', 'AWAITING_CONFIRMATION') OR (status = 'SCHEDULED' AND submit_phase = 'SUBMITTING')))
     + (SELECT COUNT(*) FROM ctrl_fiscal.cancellation_requests WHERE environment = '$AMB'
          AND status IN ('PROCESSING', 'AWAITING_CONFIRMATION'))
     + (SELECT COUNT(*) FROM ctrl_nfse.submissions WHERE environment = '$AMB' AND state NOT IN ('AUTHORIZED', 'REJECTED')
          AND (transmissions > 0 OR state IN ('SENDING', 'UNCERTAIN')));
SQL
)" || morrer "falha na leitura"
echo
if [[ "${INCERTOS:-0}" -gt 0 ]]; then
  aviso "ATENÇÃO: $INCERTOS ocorrência(s) nas seções 2, 5 ou 6 (o mesmo envio pode aparecer em 2 e em 6) podem ter" \
        "sido transmitidas. Não cancele lotes, não reenvie e não emita de novo o mesmo serviço: a reconciliação por" \
        "consulta da DPS decide. Acompanhe pelo painel" \
        "(Emissões e agendamentos → lote → 'Resultado incerto') e rodando este script de novo."
else
  msg "nenhum item em processamento ou com resultado incerto em $AMB"
fi
