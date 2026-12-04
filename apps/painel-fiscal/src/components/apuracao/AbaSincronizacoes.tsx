import React, { useState } from 'react';
import { Badge, Select, Table } from '@ctrl-fiscal/ui';
import { ApiConsulta, ArquivoApuracao, Solicitacao } from '@ctrl-fiscal/api-client';
import { ScreenSection } from '../screen/ScreenSection.js';
import { Notice } from '../screen/Notice.js';
import { AbaProps, dataHora, Mono, useCarga } from './comum.js';

const PAGINA = 50;
const NOME_API: Record<string, string> = { debitos: 'Débitos', creditos: 'Créditos', pagamentos: 'Pagamentos (simulação)', recolhimentos: 'Recolhimentos (simulação)' };

/** Histórico completo das consultas CBS e dos arquivos brutos recebidos (consulta ou upload IBS), com sha256. */
export const AbaSincronizacoes: React.FC<AbaProps> = ({ api, companyId, ambiente }) => {
  const [tipo, setTipo] = useState<string>('');
  const [pagS, setPagS] = useState(1);
  const [pagA, setPagA] = useState(1);
  const sols = useCarga('apuracao solicitações', () => api.listarSolicitacoes(companyId, {
    ambiente, api: (tipo || undefined) as ApiConsulta | undefined, page: pagS, page_size: PAGINA,
  }), [api, companyId, ambiente, tipo, pagS]);
  const arqs = useCarga('apuracao arquivos', () => api.listarArquivos(companyId, { ambiente, page: pagA, page_size: PAGINA }),
    [api, companyId, ambiente, pagA]);

  return (
    <div className="pf-stack">
      <ScreenSection title="Consultas CBS" actions={
        <Select aria-label="API" value={tipo} onChange={(e) => { setTipo(e.target.value); setPagS(1); }}
          options={[{ value: '', label: 'Todas as APIs' }, { value: 'debitos', label: 'Débitos' }, { value: 'creditos', label: 'Créditos' },
            { value: 'pagamentos', label: 'Pagamentos (simulação)' }, { value: 'recolhimentos', label: 'Recolhimentos (simulação)' }]} />
      }>
        {sols.erro && <Notice variant="error" title="Erro">{sols.erro}</Notice>}
        <Table<Solicitacao>
          caption="Consultas CBS"
          data={sols.dados?.items || []}
          isLoading={sols.carregando}
          keyExtractor={(s) => s.id}
          page={pagS}
          pageSize={PAGINA}
          total={sols.dados?.total}
          onPageChange={setPagS}
          emptyMessage="Nenhuma consulta neste ambiente."
          columns={[
            { key: 'created_at', header: 'Pedida em', render: (s) => dataHora(s.created_at) },
            { key: 'api', header: 'API', render: (s) => NOME_API[s.api] || s.api },
            { key: 'origem', header: 'Origem', render: (s) => (s.origem === 'AUTOMATICA' ? 'Automática' : 'Manual') },
            { key: 'status', header: 'Situação', render: (s) => (
              <>{s.status_nome}{s.simulado ? <> <Badge status="WARNING" customLabel="simulado" size="sm" /></> : null}</>) },
            { key: 'tiquete', header: 'Tíquete', render: (s) => (s.tiquete ? <Mono>{s.tiquete}</Mono> : '—') },
            { key: 'cota', header: 'Cota', render: (s) => (s.cota.slot ? `${s.cota.slot}ª de ${s.cota.dia}` : '—') },
            { key: 'motivo', header: 'Motivo', render: (s) => s.mensagem || s.codigo || '—' },
          ]}
        />
      </ScreenSection>
      <ScreenSection title="Arquivos recebidos" description="O arquivo bruto é guardado como veio; o mesmo arquivo de novo não duplica registros.">
        {arqs.erro && <Notice variant="error" title="Erro">{arqs.erro}</Notice>}
        <Table<ArquivoApuracao>
          caption="Arquivos recebidos"
          data={arqs.dados?.items || []}
          isLoading={arqs.carregando}
          keyExtractor={(a) => a.id}
          page={pagA}
          pageSize={PAGINA}
          total={arqs.dados?.total}
          onPageChange={setPagA}
          emptyMessage="Nenhum arquivo neste ambiente."
          columns={[
            { key: 'recebido_em', header: 'Recebido em', render: (a) => dataHora(a.recebido_em) },
            { key: 'orgao', header: 'Órgão', render: (a) => `${a.orgao}${a.api ? ` · ${a.api}` : ''}` },
            { key: 'origem', header: 'Origem', render: (a) => a.origem },
            { key: 'status', header: 'Situação', render: (a) => (
              <>
                <Badge status={a.status === 'REJEITADO' ? 'REJECTED' : 'AUTHORIZED'} customLabel={a.status === 'REJEITADO' ? 'Rejeitado' : 'Integrado'} size="sm" />
                {a.simulado && <> <Badge status="WARNING" customLabel="simulado" size="sm" /></>}
                {a.erros?.length ? <div style={{ fontSize: '0.75rem' }}>{a.erros.map((e) => e.mensagem || e.message || e.codigo || e.code).join('; ')}</div> : null}
              </>) },
            { key: 'resumo', header: 'Resumo', render: (a) => (a.resumo ? Object.entries(a.resumo).filter(([, n]) => n).map(([k, n]) => `${k.toLowerCase()}: ${n}`).join(' · ') : '—') },
            { key: 'sha256', header: 'sha256', render: (a) => <Mono>{a.sha256.slice(0, 16)}…</Mono> },
          ]}
        />
      </ScreenSection>
    </div>
  );
};
