import React, { useState } from 'react';
import { Badge, Drawer, Input, Select, Table } from '@ctrl-fiscal/ui';
import { ApiCbs, RegistroCbs, RegistroDetalhe, VersaoRegistro } from '@ctrl-fiscal/api-client';
import { ScreenSection, InfoTile } from '../screen/ScreenSection.js';
import { Notice } from '../screen/Notice.js';
import { AbaProps, dataHora, LinhaRotulo, Mono, useCarga, Valor } from './comum.js';
import { rotuloCampo } from './regras.js';

const PAGINA = 50;

/** Débitos ou créditos CBS como vieram do órgão (estado atual por identidade candidata) e o histórico de versões. */
export const AbaRegistros: React.FC<AbaProps & { tipo: ApiCbs }> = ({ api, companyId, ambiente, estado, tipo }) => {
  const [pa, setPa] = useState<string>('');
  const [situacao, setSituacao] = useState<string>('');
  const [chave, setChave] = useState<string>('');
  const [pagina, setPagina] = useState(1);
  const [aberto, setAberto] = useState<RegistroCbs | null>(null);
  const [versoes, setVersoes] = useState<VersaoRegistro[] | null>(null);
  const [detalhe, setDetalhe] = useState<RegistroDetalhe | null | 'erro'>(null);
  const { dados, erro, carregando } = useCarga(`apuracao ${tipo}`, () => api.listarRegistros(companyId, {
    api: tipo, ambiente, pa: pa || undefined, situacao: situacao || undefined, chave: chave.trim() || undefined, page: pagina, page_size: PAGINA,
  }), [api, companyId, ambiente, tipo, pa, situacao, chave, pagina]);
  const cobertura = estado.cobertura.apis[tipo];

  const abrir = async (r: RegistroCbs) => {
    setAberto(r);
    setVersoes(null);
    setDetalhe(null);
    const [v, d] = await Promise.allSettled([api.versoesRegistro(companyId, r.id), api.registroDetalhe(companyId, r.id)]);
    setVersoes(v.status === 'fulfilled' ? v.value.versoes : []);
    setDetalhe(d.status === 'fulfilled' ? d.value : 'erro');
  };
  const det = detalhe && detalhe !== 'erro' ? detalhe : null;

  const campos = dados?.items[0] ? Object.keys(dados.items[0].valores) : Object.keys(dados?.totais.valores || {});
  const principais = campos.filter((c) => ['apurado', 'saldo', 'extinto', 'apropriado', 'utilizado'].includes(c)).slice(0, 3);

  return (
    <div className="pf-stack">
      {cobertura.carga_parcial && (
        <Notice variant="warning" title="CARGA PARCIAL">Os totais abaixo somam só o que já foi carregado. Período ou API não carregado não aparece como 0.</Notice>
      )}
      <ScreenSection title={tipo === 'debitos' ? 'Débitos CBS' : 'Créditos CBS'} description={dados?.nota}>
        <div style={{ display: 'flex', gap: '0.75rem', flexWrap: 'wrap', alignItems: 'flex-end' }}>
          <Select label="Período de apuração" value={pa} onChange={(e) => { setPa(e.target.value); setPagina(1); }}
            options={[{ value: '', label: 'Todos os carregados' }, ...estado.periodos.map((p) => ({ value: p, label: p }))]} />
          <Select label="Situação" value={situacao} onChange={(e) => { setSituacao(e.target.value); setPagina(1); }}
            options={[{ value: '', label: 'Todas' }, { value: 'ATUAL', label: 'Atual (entra nos totais)' },
              { value: 'CONFLITO', label: 'Conflito (fora dos totais)' }, { value: 'AMBIGUO', label: 'Ambíguo (fora dos totais)' }]} />
          <Input label="Chave do documento" value={chave} onChange={(e) => { setChave(e.target.value); setPagina(1); }} maxLength={100} />
        </div>
        {dados && (
          <div className="pf-grid-tiles" style={{ marginTop: '1rem' }}>
            <InfoTile label="Registros somados" hint="Só ATUAL; conflitos e ambíguos ficam fora.">{dados.totais.registros_somados}</InfoTile>
            {principais.map((c) => (
              <InfoTile key={c} label={`Total ${rotuloCampo(c).toLowerCase()}`}><Valor v={dados.totais.valores[c]} /></InfoTile>
            ))}
            {Object.entries(dados.totais.fora_dos_totais).map(([k, n]) => (
              <InfoTile key={k} label={`Fora dos totais: ${k.toLowerCase()}`}>{n}</InfoTile>
            ))}
          </div>
        )}
      </ScreenSection>
      {erro && <Notice variant="error" title="Erro">{erro}</Notice>}
      <Table<RegistroCbs>
        caption={`Registros de ${tipo}`}
        data={dados?.items || []}
        isLoading={carregando}
        keyExtractor={(r) => r.id}
        page={pagina}
        pageSize={PAGINA}
        total={dados?.total}
        onPageChange={setPagina}
        onRowClick={abrir}
        emptyMessage="Nenhum registro carregado com esses filtros."
        columns={[
          { key: 'pa', header: 'PA' },
          { key: 'documento', header: 'Documento', render: (r) => r.documento_nome || String(r.documento) },
          { key: 'chave', header: 'Chave', render: (r) => <Mono>{r.chave}</Mono> },
          { key: 'origem', header: 'Origem', render: (r) => estado.tabelas.origens[String(r.origem)] || String(r.origem) },
          ...principais.map((c) => ({ key: c, header: rotuloCampo(c), numeric: true,
            render: (r: RegistroCbs) => <Valor v={r.valores[c]} zeroPorRegra={r.zeros_por_regra.includes(c)} /> })),
          { key: 'situacao', header: 'Situação', render: (r) => (
            <Badge status={r.situacao === 'ATUAL' ? 'AUTHORIZED' : 'REJECTED'} customLabel={r.situacao === 'ATUAL' ? 'Atual' : r.situacao === 'CONFLITO' ? 'Conflito' : 'Ambíguo'} size="sm" />) },
        ]}
      />
      <p style={{ fontSize: '0.75rem', color: 'var(--color-text-muted)', margin: 0 }}>R = campo omitido no arquivo recebido, 0 por regra do contrato.</p>
      <Drawer isOpen={!!aberto} onClose={() => setAberto(null)} title="Registro CBS" subtitle={aberto?.chave} width="560px">
        {aberto && (
          <div className="pf-stack">
            <LinhaRotulo rotulo="Período">{aberto.pa}</LinhaRotulo>
            <LinhaRotulo rotulo="Documento">{aberto.documento_nome || aberto.documento}</LinhaRotulo>
            <LinhaRotulo rotulo="Emissão">{dataHora(aberto.emissao)}</LinhaRotulo>
            <LinhaRotulo rotulo="Atualização no órgão">{dataHora(aberto.atualizacao)}</LinhaRotulo>
            <LinhaRotulo rotulo="Situação">{aberto.situacao}</LinhaRotulo>
            <h3 style={{ fontSize: '0.9375rem', margin: '0.5rem 0 0' }}>
              {tipo === 'debitos' ? 'Valores oficiais do débito' : 'Valores oficiais do crédito'}
            </h3>
            <p className="pf-help" style={{ margin: 0 }}>
              {tipo === 'debitos'
                ? 'Extinto e saldo devedor vêm só deste registro do órgão. Guia gerada ou pagamento arrecadado não extinguem o débito por conta própria.'
                : 'A apropriar, apropriado e utilizado vêm só deste registro do órgão. Nota de compra no CTRL não libera crédito.'}
            </p>
            {Object.entries(aberto.valores).map(([c, v]) => (
              <LinhaRotulo key={c} rotulo={rotuloCampo(c)}><Valor v={v} zeroPorRegra={aberto.zeros_por_regra.includes(c)} /></LinhaRotulo>
            ))}
            <h3 style={{ fontSize: '0.9375rem', margin: '0.5rem 0 0' }}>Documento de origem no CTRL</h3>
            {detalhe === null ? <p>Carregando…</p> : detalhe === 'erro' ? <p>Detalhe indisponível.</p> : det?.documento_ctrl ? (
              <>
                <LinhaRotulo rotulo="Número">{det.documento_ctrl.numero || '—'}</LinhaRotulo>
                <LinhaRotulo rotulo="Situação no CTRL">{det.documento_ctrl.status}</LinhaRotulo>
                <LinhaRotulo rotulo="Competência">{det.documento_ctrl.competencia || '—'}</LinhaRotulo>
                <LinhaRotulo rotulo="CBS destacada na nota"><Valor v={det.documento_ctrl.vcbs} /></LinhaRotulo>
              </>
            ) : <p style={{ fontSize: '0.8125rem', margin: 0 }}>{det?.documento_ctrl_motivo}</p>}
            {det && (
              <>
                <h3 style={{ fontSize: '0.9375rem', margin: '0.5rem 0 0' }}>
                  {tipo === 'debitos' ? 'RAD recebidos vinculados à operação' : 'RAD recolhidos como adquirente (fornecedor)'}
                </h3>
                {det.rad_vinculados.length === 0 ? <p style={{ fontSize: '0.8125rem', margin: 0 }}>Nenhum RAD carregado com a chave deste documento.</p> : (
                  <ul style={{ margin: 0, paddingLeft: '1.25rem', fontSize: '0.8125rem' }}>
                    {det.rad_vinculados.map((p) => (
                      <li key={p.id} style={{ marginBottom: '0.35rem' }}>
                        DARF <Mono>{p.numero_darf}</Mono> · item {p.sequencial} · arrecadado em {p.data_arrecadacao}
                        {p.ni_fornecedor ? <> · fornecedor <Mono>{p.ni_fornecedor}</Mono></> : null} · total <Valor v={p.total} />
                        {p.situacao !== 'ATUAL' ? ` · ${p.situacao.toLowerCase()}` : ''}
                      </li>
                    ))}
                  </ul>
                )}
                <p className="pf-help" style={{ margin: 0 }}>{det.rad_vinculados_nota}</p>
                <details style={{ fontSize: '0.8125rem' }}>
                  <summary>Não informado pelo contrato ({det.nao_informado.length})</summary>
                  <ul style={{ margin: '0.25rem 0 0', paddingLeft: '1.25rem' }}>{det.nao_informado.map((t) => <li key={t}>{t}</li>)}</ul>
                </details>
              </>
            )}
            <h3 style={{ fontSize: '0.9375rem', margin: '0.5rem 0 0' }}>Versões recebidas</h3>
            {versoes === null ? <p>Carregando…</p> : versoes.length === 0 ? <p>Sem histórico disponível.</p> : (
              <ol style={{ margin: 0, paddingLeft: '1.25rem', fontSize: '0.8125rem' }}>
                {versoes.map((v) => (
                  <li key={v.id} style={{ marginBottom: '0.5rem' }}>
                    <strong>{v.resultado}</strong>{v.atual ? ' · atual' : ''}{v.conflito ? ' · em conflito' : ''}
                    {v.arquivo && <> · arquivo {dataHora(v.arquivo.recebido_em)} · <Mono>sha256 {v.arquivo.sha256.slice(0, 16)}…</Mono></>}
                  </li>
                ))}
              </ol>
            )}
            <Notice variant="info">Conflitos não são resolvidos manualmente nesta versão: uma nova consulta com atualização mais recente substitui o registro.</Notice>
          </div>
        )}
      </Drawer>
    </div>
  );
};
