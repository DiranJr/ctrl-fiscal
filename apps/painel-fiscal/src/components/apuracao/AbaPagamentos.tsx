import React, { useState } from 'react';
import { Badge, Button, Input, Select, Table } from '@ctrl-fiscal/ui';
import { ApiPagamento, PagamentoCbs, ResumoPeriodo } from '@ctrl-fiscal/api-client';
import { ScreenSection, InfoTile } from '../screen/ScreenSection.js';
import { Notice } from '../screen/Notice.js';
import { AbaProps, mensagemErro, moduloDe, Mono, useCarga, Valor } from './comum.js';
import { motivoNaoConsultar, paValido } from './regras.js';

const PAGINA = 50;
const NOME_API: Record<ApiPagamento, string> = { pagamentos: 'Pagamentos (PCONT e RAD recebidos)', recolhimentos: 'Recolhimentos como adquirente (RAD)' };
const NAO_INFORMADO = <span title="O contrato das APIs não traz este valor; o CTRL não o estima." style={{ color: 'var(--color-text-muted)' }}>não informado pelo contrato</span>;

/** Pagamentos arrecadados (como vieram do órgão), separados do saldo devedor e do resultado da apuração.
 *  Nesta versão só o governo simulado responde: a liberação dessas APIs pela RFB não foi confirmada. */
export const AbaPagamentos: React.FC<AbaProps> = ({ api, companyId, ambiente, estado, config, perms, recarregarEstado, showToast }) => {
  const [tipoApi, setTipoApi] = useState<ApiPagamento>('pagamentos');
  const [pa, setPa] = useState('');
  const [tipo, setTipo] = useState('');
  const [chave, setChave] = useState('');
  const [pagina, setPagina] = useState(1);
  const [enviando, setEnviando] = useState(false);
  const { dados, erro, carregando, recarregar } = useCarga(`apuracao ${tipoApi}`, () => api.listarPagamentos(companyId, {
    api: tipoApi, ambiente, pa: pa || undefined, tipo: tipo ? Number(tipo) : undefined, chave: chave.trim() || undefined, page: pagina, page_size: PAGINA,
  }), [api, companyId, ambiente, tipoApi, pa, tipo, chave, pagina]);
  const resumo = useCarga<ResumoPeriodo | null>('apuracao resumo', () => (paValido(pa) ? api.resumo(companyId, pa, ambiente) : Promise.resolve(null)),
    [api, companyId, ambiente, pa]);

  const simulado = ambiente === 'mock';
  const motivo = simulado
    ? motivoNaoConsultar(moduloDe(config, 'CBS', ambiente), perms, estado.cota.restantes[tipoApi])
    : 'Disponível só no ambiente Simulação: a RFB documentou estas APIs, mas a liberação não foi confirmada.';

  const consultar = async () => {
    setEnviando(true);
    try {
      await api.consultarCbs(companyId, tipoApi, ambiente, `apuracao-${companyId}-${tipoApi}-${Date.now()}`);
      showToast('Consulta agendada no governo simulado.', 'success');
      await recarregarEstado();
      await recarregar();
    } catch (err) {
      showToast(mensagemErro(err), 'error');
    } finally {
      setEnviando(false);
    }
  };

  const t = dados?.totais;
  const r = resumo.dados;

  return (
    <div className="pf-stack">
      <Notice variant="warning" title={simulado ? 'Somente simulação' : 'Indisponível neste ambiente'}>
        {dados?.liberacao || 'Documentada pela RFB; liberação não confirmada: só o governo simulado responde nesta versão.'}
      </Notice>

      <ScreenSection title="Resumo do período em blocos separados"
        description="Resultado da apuração, saldo devedor e pagamentos são grandezas diferentes: não se somam nem se substituem.">
        <Select label="Período de apuração" value={pa} onChange={(e) => { setPa(e.target.value); setPagina(1); }}
          options={[{ value: '', label: 'Escolha um período' }, ...estado.periodos.map((p) => ({ value: p, label: p }))]} />
        {resumo.erro && <Notice variant="error" title="Erro">{resumo.erro}</Notice>}
        {r && (
          <div className="pf-stack" style={{ marginTop: '1rem' }}>
            <div>
              <strong style={{ fontSize: '0.875rem' }}>Resultado da apuração</strong>
              <div className="pf-grid-tiles"><InfoTile label="Resultado" hint={r.resultado_apuracao.motivo}>{NAO_INFORMADO}</InfoTile></div>
            </div>
            <div>
              <strong style={{ fontSize: '0.875rem' }}>Débitos (registros oficiais)</strong>
              <div className="pf-grid-tiles">
                <InfoTile label="Apurado"><Valor v={r.debitos.valores.apurado} /></InfoTile>
                <InfoTile label="Extinto"><Valor v={r.debitos.valores.extinto} /></InfoTile>
                <InfoTile label="Saldo devedor"><Valor v={r.debitos.valores.saldo} /></InfoTile>
                <InfoTile label="Registros somados">{r.debitos.registros_somados}</InfoTile>
              </div>
            </div>
            <div>
              <strong style={{ fontSize: '0.875rem' }}>Créditos (registros oficiais)</strong>
              <div className="pf-grid-tiles">
                <InfoTile label="A apropriar"><Valor v={r.creditos.valores.a_apropriar} /></InfoTile>
                <InfoTile label="Apropriado"><Valor v={r.creditos.valores.apropriado} /></InfoTile>
                <InfoTile label="Utilizado"><Valor v={r.creditos.valores.utilizado} /></InfoTile>
                <InfoTile label="Saldo credor"><Valor v={r.creditos.valores.saldo} /></InfoTile>
              </div>
            </div>
            <div>
              <strong style={{ fontSize: '0.875rem' }}>Pagamentos arrecadados</strong>
              <div className="pf-grid-tiles">
                <InfoTile label="PCONT (pelo contribuinte)"><Valor v={r.pagamentos.valores.pcont} /></InfoTile>
                <InfoTile label="RAD recebidos"><Valor v={r.pagamentos.valores.rad_recebido} /></InfoTile>
                <InfoTile label="RAD recolhidos como adquirente"><Valor v={r.pagamentos.valores.rad_recolhido} /></InfoTile>
                <InfoTile label="Alocado / saldo não utilizado">{NAO_INFORMADO}</InfoTile>
              </div>
            </div>
            <ul style={{ margin: 0, paddingLeft: '1.25rem', fontSize: '0.8125rem' }}>{r.avisos.map((a) => <li key={a}>{a}</li>)}</ul>
          </div>
        )}
      </ScreenSection>

      <ScreenSection title={NOME_API[tipoApi]}
        actions={motivo ? undefined : <Button size="sm" isLoading={enviando} onClick={consultar}>Consultar agora (simulação)</Button>}>
        <div style={{ display: 'flex', gap: '0.75rem', flexWrap: 'wrap', alignItems: 'flex-end' }}>
          <Select label="API" value={tipoApi} onChange={(e) => { setTipoApi(e.target.value as ApiPagamento); setPagina(1); }}
            options={[{ value: 'pagamentos', label: 'Pagamentos' }, { value: 'recolhimentos', label: 'Recolhimentos (adquirente)' }]} />
          {tipoApi === 'pagamentos' && (
            <Select label="Tipo" value={tipo} onChange={(e) => { setTipo(e.target.value); setPagina(1); }}
              options={[{ value: '', label: 'PCONT e RAD' }, { value: '2', label: 'PCONT' }, { value: '1', label: 'RAD' }]} />
          )}
          <Input label="Chave do documento" value={chave} onChange={(e) => { setChave(e.target.value); setPagina(1); }} maxLength={100} />
        </div>
        {motivo && <p className="pf-help" style={{ margin: '0.5rem 0 0' }}>{motivo}</p>}
        {t && (
          <div className="pf-grid-tiles" style={{ marginTop: '1rem' }}>
            {tipoApi === 'pagamentos' ? (
              <>
                <InfoTile label="PCONT arrecadado" hint={`${t.itens.pcont} item(ns), só ATUAL`}><Valor v={t.valores.pcont} /></InfoTile>
                <InfoTile label="RAD recebido" hint={`${t.itens.rad_recebido} item(ns), só ATUAL`}><Valor v={t.valores.rad_recebido} /></InfoTile>
              </>
            ) : <InfoTile label="RAD recolhido como adquirente" hint={`${t.itens.rad_recolhido} item(ns), só ATUAL`}><Valor v={t.valores.rad_recolhido} /></InfoTile>}
            {Object.entries(t.fora_dos_totais).map(([k, n]) => <InfoTile key={k} label={`Fora dos totais: ${k.toLowerCase()}`}>{n}</InfoTile>)}
          </div>
        )}
      </ScreenSection>
      {erro && <Notice variant="error" title="Erro">{erro}</Notice>}
      <Table<PagamentoCbs>
        caption={NOME_API[tipoApi]}
        data={dados?.items || []}
        isLoading={carregando}
        keyExtractor={(p) => p.id}
        page={pagina}
        pageSize={PAGINA}
        total={dados?.total}
        onPageChange={setPagina}
        emptyMessage="Nenhum item carregado com esses filtros."
        columns={[
          { key: 'numero_darf', header: 'DARF', render: (p) => <Mono>{p.numero_darf}</Mono> },
          { key: 'sequencial', header: 'Item' },
          { key: 'tipo', header: 'Tipo', render: (p) => (p.tipo === 1 ? 'RAD' : 'PCONT') },
          { key: 'data_arrecadacao', header: 'Arrecadação' },
          { key: 'pa', header: 'PA' },
          { key: 'chave_dfe', header: tipoApi === 'recolhimentos' ? 'Chave / fornecedor' : 'Chave', render: (p) => (
            p.chave_dfe ? <><Mono>{p.chave_dfe}</Mono>{p.ni_fornecedor ? <> · <Mono>{p.ni_fornecedor}</Mono></> : null}</> : '—') },
          { key: 'total', header: 'Total arrecadado', numeric: true, render: (p) => <Valor v={p.total} /> },
          { key: 'alocado', header: 'Alocado', render: () => NAO_INFORMADO },
          { key: 'situacao', header: 'Situação', render: (p) => (
            <Badge status={p.situacao === 'ATUAL' ? 'AUTHORIZED' : 'REJECTED'} customLabel={p.situacao === 'ATUAL' ? 'Atual' : p.situacao === 'CONFLITO' ? 'Conflito' : 'Ambíguo'} size="sm" />) },
        ]}
      />
      {dados && dados.nao_informado.length > 0 && (
        <details style={{ fontSize: '0.8125rem' }}>
          <summary>Não informado pelo contrato ({dados.nao_informado.length})</summary>
          <ul style={{ margin: '0.25rem 0 0', paddingLeft: '1.25rem' }}>{dados.nao_informado.map((x) => <li key={x}>{x}</li>)}</ul>
        </details>
      )}
    </div>
  );
};
