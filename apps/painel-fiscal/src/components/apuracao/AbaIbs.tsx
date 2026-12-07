import React, { useRef, useState } from 'react';
import { Badge, Button, Input, Select, Table } from '@ctrl-fiscal/ui';
import { ArquivoApuracao, LancamentoIbs } from '@ctrl-fiscal/api-client';
import { ScreenSection, InfoTile } from '../screen/ScreenSection.js';
import { Notice } from '../screen/Notice.js';
import { AbaProps, dataHora, mensagemErro, moduloDe, Mono, useCarga, Valor } from './comum.js';
import { podeConfigurar, rotuloCampo } from './regras.js';

const PAGINA = 50;
const LIMITE_BYTES = 20 * 1024 * 1024;

/** IBS nesta versão: só importação do arquivo JSON baixado no portal do CGIBS (a API não tem rota publicada). */
export const AbaIbs: React.FC<AbaProps> = ({ api, companyId, ambiente, estado, config, perms, recarregarEstado, showToast }) => {
  const [arquivo, setArquivo] = useState<File | null>(null);
  const [enviando, setEnviando] = useState(false);
  const [ultimo, setUltimo] = useState<ArquivoApuracao | null>(null);
  const [situacao, setSituacao] = useState('');
  const [chave, setChave] = useState('');
  const [pagina, setPagina] = useState(1);
  const [versao, setVersao] = useState(0);
  const input = useRef<HTMLInputElement>(null);
  const modulo = moduloDe(config, 'IBS', ambiente);
  const lan = useCarga('apuracao ibs', () => api.listarLancamentosIbs(companyId, {
    ambiente, situacao: situacao || undefined, chave: chave.trim() || undefined, page: pagina, page_size: PAGINA,
  }), [api, companyId, ambiente, situacao, chave, pagina, versao]);
  const bloqueioImport = !podeConfigurar(perms) ? 'Sua conta não tem a permissão "Configurar apuração" neste workspace.'
    : !estado.pode_importar_ibs ? (modulo?.bloqueios.filter((b) => ['MODULO_DESABILITADO', 'VINCULO_RAIZ_AUSENTE',
      'VINCULO_RAIZ_DE_OUTRO_WORKSPACE', 'VINCULO_RAIZ_PENDENTE', 'WORKSPACE_INATIVO', 'DEMO_OFICIAL'].includes(b.code)).map((b) => b.message).join(' ') || 'Importação indisponível.') : null;

  const importar = async () => {
    if (!arquivo) return;
    if (arquivo.size > LIMITE_BYTES) {
      showToast('Arquivo maior que 20 MB.', 'error');
      return;
    }
    setEnviando(true);
    try {
      const r = await api.importarIbs(companyId, arquivo, ambiente);
      setUltimo(r);
      showToast(r.status === 'REJEITADO' ? 'Arquivo rejeitado: veja os erros.' : r.novo === false ? 'Este arquivo já tinha sido importado: nada duplicado.' : 'Arquivo IBS importado.',
        r.status === 'REJEITADO' ? 'error' : 'success');
      setArquivo(null);
      if (input.current) input.current.value = '';
      setVersao((v) => v + 1);
      await recarregarEstado();
    } catch (err) {
      showToast(mensagemErro(err), 'error');
    } finally {
      setEnviando(false);
    }
  };

  const tot = lan.dados?.totais || estado.ibs;
  const colunas = Object.keys(tot.valores);

  return (
    <div className="pf-stack">
      <Notice variant="warning" title="Pendências do contrato do CGIBS (MOC v1.10)">
        <ul style={{ margin: 0, paddingLeft: '1.25rem' }}>{tot.pendencias_contrato.map((p) => <li key={p}>{p}</li>)}</ul>
      </Notice>
      <ScreenSection title="Importar arquivo IBS" description="JSON da Apuração Assistida do IBS baixado no portal do CGIBS. O bruto fica guardado; operações de outra raiz são recusadas.">
        {bloqueioImport ? <Notice variant="neutral">{bloqueioImport}</Notice> : (
          <div style={{ display: 'flex', gap: '0.75rem', alignItems: 'center', flexWrap: 'wrap' }}>
            <input ref={input} type="file" accept="application/json,.json" aria-label="Arquivo IBS (JSON)"
              onChange={(e) => setArquivo(e.target.files?.[0] || null)} />
            <Button onClick={importar} disabled={!arquivo} isLoading={enviando}>Importar</Button>
          </div>
        )}
        {ultimo && (
          <div style={{ marginTop: '0.75rem', fontSize: '0.8125rem' }}>
            <Badge status={ultimo.status === 'REJEITADO' ? 'REJECTED' : 'AUTHORIZED'} customLabel={ultimo.status === 'REJEITADO' ? 'Rejeitado' : 'Integrado'} size="sm" />{' '}
            <Mono>sha256 {ultimo.sha256.slice(0, 16)}…</Mono>
            {ultimo.resumo && <div>{Object.entries(ultimo.resumo).filter(([, n]) => n).map(([k, n]) => `${k.toLowerCase()}: ${n}`).join(' · ')}</div>}
            {ultimo.erros?.length ? <ul>{ultimo.erros.map((e, i) => <li key={i}>{e.mensagem || e.message || e.codigo || e.code}</li>)}</ul> : null}
          </div>
        )}
      </ScreenSection>
      <ScreenSection title="Saldos IBS" description="Soma das linhas válidas (únicas e sem conflito). Nada somado = traço, nunca 0.">
        <div className="pf-grid-tiles">
          <InfoTile label="Lançamentos somados">{tot.lancamentos_somados}</InfoTile>
          <InfoTile label="Operações">{tot.operacoes}</InfoTile>
          {Object.entries(tot.fora_dos_totais).map(([k, n]) => <InfoTile key={k} label={`Fora dos totais: ${k.toLowerCase()}`}>{n}</InfoTile>)}
          {colunas.map((c) => <InfoTile key={c} label={rotuloCampo(c)}><Valor v={tot.valores[c]} /></InfoTile>)}
        </div>
      </ScreenSection>
      <ScreenSection title="Lançamentos IBS">
        <div style={{ display: 'flex', gap: '0.75rem', flexWrap: 'wrap', alignItems: 'flex-end', marginBottom: '0.75rem' }}>
          <Select label="Situação" value={situacao} onChange={(e) => { setSituacao(e.target.value); setPagina(1); }}
            options={[{ value: '', label: 'Todas' }, { value: 'VALIDO', label: 'Válido' }, { value: 'CONFLITO', label: 'Conflito' }, { value: 'AMBIGUO', label: 'Ambíguo' }]} />
          <Input label="Chave de acesso" value={chave} onChange={(e) => { setChave(e.target.value); setPagina(1); }} maxLength={60} />
        </div>
        {lan.erro && <Notice variant="error" title="Erro">{lan.erro}</Notice>}
        <Table<LancamentoIbs>
          caption="Lançamentos IBS"
          data={lan.dados?.items || []}
          isLoading={lan.carregando}
          keyExtractor={(l) => l.id}
          page={pagina}
          pageSize={PAGINA}
          total={lan.dados?.total}
          onPageChange={setPagina}
          emptyMessage="Nenhum lançamento importado neste ambiente."
          columns={[
            { key: 'op', header: 'Operação / lançamento', render: (l) => `${l.operacao_id} / ${l.lancamento_id}` },
            { key: 'chave', header: 'Chave de acesso', render: (l) => <Mono>{l.chave_acesso}</Mono> },
            { key: 'papel', header: 'Papel', render: (l) => l.papel.toLowerCase() },
            { key: 'dth', header: 'Lançamento', render: (l) => dataHora(l.dth_lancto) },
            { key: 'mov', header: 'MOV (como veio)', render: (l) => l.mov || '—' },
            { key: 'situacao', header: 'Situação', render: (l) => (
              <Badge status={l.situacao === 'VALIDO' ? 'AUTHORIZED' : 'REJECTED'} customLabel={l.situacao.toLowerCase()} size="sm" />) },
          ]}
        />
      </ScreenSection>
    </div>
  );
};
