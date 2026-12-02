import React, { useRef, useState, useEffect } from 'react';
import { Button, Card, Alert } from '@ctrl-fiscal/ui';
import type { RtcResponse } from '@ctrl-fiscal/api-client';
import { useFiscal } from '../context/FiscalContext.js';

function DataTable({ value }: { value: unknown }) {
  const data = value as { data?: Record<string, unknown>[] } | undefined;
  if (!Array.isArray(data?.data)) return null;
  if (!data.data.length) return <p>Nenhum resultado para a NBS e a data informadas.</p>;
  return <div style={{ overflowX: 'auto' }}><table className="pf-table"><tbody>
    {data.data.map((row, i) => <tr key={i}>{Object.entries(row).map(([key, v]) =>
      <td key={key}><small>{key}</small><br />{String(v ?? '—')}</td>)}</tr>)}
  </tbody></table></div>;
}

export const RtcPage: React.FC = () => {
  const { currentCompany, clients } = useFiscal();
  const [on, setOn] = useState('');
  const [nbs, setNbs] = useState('');
  const [indOp, setIndOp] = useState('');
  const [classification, setClassification] = useState('');
  const [national, setNational] = useState('');
  const [cst, setCst] = useState('');
  const [occurred, setOccurred] = useState('');
  const [municipality, setMunicipality] = useState('');
  const [uf, setUf] = useState('PA');
  const [base, setBase] = useState('');
  const [rates, setRates] = useState(['', '', '']);
  const [result, setResult] = useState<RtcResponse | null>(null);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const generation = useRef(0);
  useEffect(() => () => { generation.current++; }, [currentCompany?.id]);
  const canView = currentCompany?.permissions?.includes('view');
  const consult = async (event: React.FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (!currentCompany || !canView) return;
    const action = (event.nativeEvent as SubmitEvent).submitter?.getAttribute('value');
    const gen = ++generation.current;
    setBusy(true); setError(''); setResult(null);
    try {
      let response: RtcResponse;
      if (action === 'calculate') {
        // Validação sem converter valores monetários para Number.
        if (!/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(Z|[+-]\d{2}:\d{2})$/.test(occurred))
          throw new Error('Informe data e hora com fuso: 2026-12-02T12:00:00-03:00.');
        if (occurred.slice(0, 10) !== on) throw new Error('A data do cálculo deve ser a mesma da consulta.');
        if (!/^[0-9]{7}$/.test(municipality) || !/^[0-9]{3}$/.test(cst) || !/^[0-9]{6}$/.test(classification))
          throw new Error('Confira município IBGE (7 dígitos), CST (3) e classificação tributária (6).');
        if (!/^\d{1,13}(\.\d{1,2})?$/.test(base)) throw new Error('Informe a base em reais com ponto decimal, sem separador de milhar.');
        const simulated = Number(occurred.slice(0, 4)) >= 2027;
        if (simulated && rates.some(v => !/^\d{1,3}(\.\d{1,6})?$/.test(v)))
          throw new Error('Informe as três alíquotas nominais para simular a partir de 2027.');
        response = await clients.fiscal.rtcCalculate(currentCompany.id, {
          occurred_at: occurred, municipality: Number(municipality), uf,
          nbs, cst, cClassTrib: classification, base,
          ...(simulated ? { nominal_rates: { cbs: rates[0], ibsEstadual: rates[1], ibsMunicipal: rates[2] } } : {}),
        });
      } else {
        response = await clients.fiscal.rtcClassifications(currentCompany.id, {
          on, nbs, ...(indOp ? { cIndOp: indOp } : {}),
          ...(classification ? { cClassTrib: classification } : {}),
          ...(national ? { cTribNac: national } : {}),
        });
      }
      if (generation.current === gen) setResult(response);
    } catch (e) {
      if (generation.current === gen) setError(e instanceof Error ? e.message : 'Falha na consulta RTC.');
    } finally { if (generation.current === gen) setBusy(false); }
  };
  return <div className="pf-stack">
    <header><h1>Calculadora IBS/CBS</h1><p>Consulte classificações e confira o cálculo pelo motor da Receita Federal.</p></header>
    <Alert variant="warning" title="Conferência — NFS-e beta">
      O resultado não aprova perfis nem altera rascunhos. A autorização e os valores finais da nota continuam com a Sefin.
      A consulta RTC não substitui as regras de aceitação do Anexo C. Alíquotas informadas para 2027 em diante geram simulação.
    </Alert>
    {!canView ? <Alert variant="error" title="Sem permissão">É necessária a permissão Consultar neste workspace.</Alert> :
    <Card title="Dados da operação"><form onSubmit={consult} className="pf-stack" onChange={() => {
      generation.current++; setResult(null); setError(''); setBusy(false);
    }}>
      <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(190px, 1fr))', gap: '1rem' }}>
        <label>Data do fato gerador<input className="pf-input" type="date" required value={on} onChange={e => setOn(e.target.value)} /></label>
        <label>NBS (9 dígitos)<input className="pf-input" required pattern="[0-9]{9}" value={nbs} onChange={e => setNbs(e.target.value)} /></label>
        <label>Indicador de operação<input className="pf-input" pattern="[0-9]{6}" value={indOp} onChange={e => setIndOp(e.target.value)} /></label>
        <label>Classificação tributária<input className="pf-input" pattern="[0-9]{6}" value={classification} onChange={e => setClassification(e.target.value)} /></label>
        <label>Código nacional (opcional)<input className="pf-input" pattern="([0-9]{4}|[0-9]{6})" value={national} onChange={e => setNational(e.target.value)} /></label>
      </div>
      <p>Para conferir uma combinação, preencha indicador e classificação juntos. Use os códigos sem pontuação.</p>
      <Button type="submit" value="consult" disabled={busy}>Consultar códigos e compatibilidade</Button>
      <details><summary>Calcular IBS/CBS sobre uma base informada</summary>
        <p>Informe a base já conferida em reais. Não é o valor bruto nem necessariamente o líquido do serviço. Esta opção não calcula deduções da NFS-e.</p>
        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(190px, 1fr))', gap: '1rem' }}>
          <label>Data/hora com fuso<input className="pf-input" placeholder="2026-12-02T12:00:00-03:00" value={occurred} onChange={e => setOccurred(e.target.value)} /></label>
          <label>Município IBGE<input className="pf-input" value={municipality} onChange={e => setMunicipality(e.target.value)} /></label>
          <label>UF<input className="pf-input" maxLength={2} value={uf} onChange={e => setUf(e.target.value.toUpperCase())} /></label>
          <label>CST<input className="pf-input" value={cst} onChange={e => setCst(e.target.value)} /></label>
          <label>Base de cálculo (R$)<input className="pf-input" placeholder="1000.00" value={base} onChange={e => setBase(e.target.value)} /></label>
          {Number(occurred.slice(0, 4)) >= 2027 && ['CBS (%)', 'IBS estadual (%)', 'IBS municipal (%)'].map((label, i) =>
            <label key={label}>{label}<input className="pf-input" value={rates[i]} onChange={e => setRates(rates.map((v, j) => i === j ? e.target.value : v))} /></label>)}
        </div>
        <Button type="submit" value="calculate" disabled={busy}>Calcular para conferência</Button>
      </details>
    </form></Card>}
    {busy && <p role="status">Consultando a calculadora…</p>}
    {error && <Alert variant="error" title="Consulta não concluída">{error}</Alert>}
    {result && <Card title="Resultado da conferência">
      <p>{result.notice}</p>
      <DataTable value={result.result.indicators} />
      <DataTable value={result.result.classifications} />
      {result.result.validation != null && <p>Compatibilidade: {
        (result.result.validation as {data?: {valido?: boolean}}).data?.valido === true ? 'confirmada pela calculadora' : 'não confirmada'
      }. Isso não confirma a aceitação da DPS.</p>}
      <details open={!result.result.indicators}><summary>Memória e detalhes retornados</summary>
        <pre style={{ whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' }}>{JSON.stringify(result.result, null, 2)}</pre>
      </details>
      <small>Fonte: Receita Federal · revisão {result.revision}</small>
    </Card>}
  </div>;
};
