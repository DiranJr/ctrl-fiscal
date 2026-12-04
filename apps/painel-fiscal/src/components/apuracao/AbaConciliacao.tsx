import React, { useState } from 'react';
import { Badge, Select, Table } from '@ctrl-fiscal/ui';
import { ApiCbs, LinhaConciliacao, NOME_SITUACAO_CONCILIACAO, SituacaoConciliacao } from '@ctrl-fiscal/api-client';
import { ScreenSection, InfoTile } from '../screen/ScreenSection.js';
import { Notice } from '../screen/Notice.js';
import { AbaProps, Mono, useCarga, Valor } from './comum.js';
import { tomConciliacao } from './regras.js';

const PAGINA = 100;
const SITUACOES = Object.keys(NOME_SITUACAO_CONCILIACAO) as SituacaoConciliacao[];

/** Documento (vCBS do XML autorizado) x conferência RTC salva x apuração oficial, pela chave. */
export const AbaConciliacao: React.FC<AbaProps> = ({ api, companyId, ambiente, estado }) => {
  const [pa, setPa] = useState<string>(estado.periodos[0] || '');
  const [tipo, setTipo] = useState<ApiCbs>('debitos');
  const [situacao, setSituacao] = useState<string>('');
  const [pagina, setPagina] = useState(1);
  const { dados, erro, carregando } = useCarga('apuracao conciliação', async () => (pa ? api.conciliacao(companyId, {
    pa, api: tipo, ambiente, situacao: situacao || undefined, page: pagina, page_size: PAGINA,
  }) : null), [api, companyId, ambiente, pa, tipo, situacao, pagina]);
  const parcial = estado.cobertura.apis[tipo].carga_parcial;

  return (
    <div className="pf-stack">
      <Notice variant="info" title="Como ler">
        Débitos são comparados com as notas emitidas; créditos com as recebidas. Só NFS-e pode casar (NF-e, CT-e e notas de filiais não
        são importadas aqui). A coluna "Conferência RTC salva" fica vazia: esta versão não guarda conferências RTC e nada é presumido a
        partir da prévia local.
      </Notice>
      {parcial && <Notice variant="warning" title="CARGA PARCIAL">Notas sem registro oficial podem só estar aguardando carga.</Notice>}
      <ScreenSection title="Conciliação CBS">
        <div style={{ display: 'flex', gap: '0.75rem', flexWrap: 'wrap', alignItems: 'flex-end' }}>
          <Select label="Período de apuração" value={pa} onChange={(e) => { setPa(e.target.value); setPagina(1); }}
            options={estado.periodos.length ? estado.periodos.map((p) => ({ value: p, label: p })) : [{ value: '', label: 'Nenhum período carregado' }]} />
          <Select label="Lado" value={tipo} onChange={(e) => { setTipo(e.target.value as ApiCbs); setPagina(1); }}
            options={[{ value: 'debitos', label: 'Débitos x notas emitidas' }, { value: 'creditos', label: 'Créditos x notas recebidas' }]} />
          <Select label="Situação" value={situacao} onChange={(e) => { setSituacao(e.target.value); setPagina(1); }}
            options={[{ value: '', label: 'Todas' }, ...SITUACOES.map((s) => ({ value: s, label: NOME_SITUACAO_CONCILIACAO[s] }))]} />
        </div>
        {dados && (
          <div className="pf-grid-tiles" style={{ marginTop: '1rem' }}>
            {SITUACOES.map((s) => <InfoTile key={s} label={NOME_SITUACAO_CONCILIACAO[s]}>{dados.contagem[s] || 0}</InfoTile>)}
          </div>
        )}
      </ScreenSection>
      {erro && <Notice variant="error" title="Erro">{erro}</Notice>}
      {!pa ? <Notice variant="neutral">Faça uma consulta CBS para ter um período a conciliar.</Notice> : (
        <Table<LinhaConciliacao>
          caption="Conciliação por chave"
          data={dados?.itens || []}
          isLoading={carregando}
          keyExtractor={(l) => l.chave}
          page={pagina}
          pageSize={PAGINA}
          total={dados?.total}
          onPageChange={setPagina}
          emptyMessage="Nada a conciliar com esses filtros."
          columns={[
            { key: 'chave', header: 'Chave', render: (l) => <Mono>{l.chave}</Mono> },
            { key: 'doc', header: 'Documento (vCBS do XML)', numeric: true,
              render: (l) => (l.documento ? <>{l.documento.numero ? `Nº ${l.documento.numero} · ` : ''}<Valor v={l.documento.vcbs} /></> : '—') },
            { key: 'rtc', header: 'Conferência RTC salva', render: () => <span style={{ color: 'var(--color-text-muted)' }}>sem conferência salva</span> },
            { key: 'oficial', header: 'Apuração oficial (apurado)', numeric: true, render: (l) => {
              if (!l.oficial) return '—';
              if (Array.isArray(l.oficial)) return `${l.oficial.length} registros`;
              return <Valor v={l.oficial.apurado} />;
            } },
            { key: 'situacao', header: 'Situação', render: (l) => (
              <div>
                <Badge status={tomConciliacao(l.situacao)} customLabel={NOME_SITUACAO_CONCILIACAO[l.situacao]} size="sm" />
                {l.diferenca && <div style={{ fontSize: '0.75rem' }}>Diferença: <Valor v={l.diferenca} /></div>}
                {l.motivo && <div style={{ fontSize: '0.75rem', color: 'var(--color-text-muted)' }}>{l.motivo}</div>}
                {l.eventos.length > 0 && <div style={{ fontSize: '0.75rem' }}>{l.eventos.length} evento(s) de outra origem (não comparados)</div>}
              </div>
            ) },
          ]}
        />
      )}
    </div>
  );
};
