import React, { useEffect, useState } from 'react';
import { Badge, Button, Select } from '@ctrl-fiscal/ui';
import { JobStatusResponse } from '@ctrl-fiscal/api-client';
import { ScreenSection } from '../screen/ScreenSection.js';
import { Notice } from '../screen/Notice.js';
import { AbaProps, mensagemErro } from './comum.js';

/** "Resumo do CTRL Fiscal" em Excel ou PDF (cobertura no cabeçalho; CARGA PARCIAL e SIMULAÇÃO marcados). */
export const AbaExportar: React.FC<AbaProps> = ({ api, companyId, ambiente, estado, showToast }) => {
  const [formato, setFormato] = useState<'xlsx' | 'pdf'>('xlsx');
  const [pa, setPa] = useState<string>('');
  const [jobId, setJobId] = useState<string | null>(null);
  const [job, setJob] = useState<JobStatusResponse | null>(null);
  const [pedindo, setPedindo] = useState(false);

  useEffect(() => {
    if (!jobId) return;
    let vivo = true;
    let n = 0;
    const t = setInterval(async () => {
      n += 1;
      try {
        const j = await api.situacaoExportacao(companyId, jobId);
        if (!vivo) return;
        setJob(j);
        if (['SUCCEEDED', 'FAILED', 'PARTIAL'].includes(j.status) || n > 120) clearInterval(t);
      } catch {
        if (n > 120) clearInterval(t);
      }
    }, 1500);
    return () => {
      vivo = false;
      clearInterval(t);
    };
  }, [api, companyId, jobId]);

  const gerar = async () => {
    setPedindo(true);
    try {
      const r = await api.exportar(companyId, { ambiente, formato, pa: pa || null });
      setJob(null);
      setJobId(r.job_id);
    } catch (err) {
      showToast(mensagemErro(err), 'error');
    } finally {
      setPedindo(false);
    }
  };

  const baixar = async () => {
    if (!jobId) return;
    try {
      await api.baixarExportacao(companyId, jobId);
    } catch (err) {
      showToast(mensagemErro(err), 'error');
    }
  };

  const resultado = (job?.result || {}) as { carga_parcial?: boolean; simulado?: boolean };

  return (
    <div className="pf-stack">
      <Notice variant="info">O arquivo é um resumo do CTRL Fiscal, não uma guia nem uma apuração oficial. Credenciais nunca entram na exportação.</Notice>
      <ScreenSection title="Gerar exportação">
        <div style={{ display: 'flex', gap: '0.75rem', flexWrap: 'wrap', alignItems: 'flex-end' }}>
          <Select label="Formato" value={formato} onChange={(e) => setFormato(e.target.value as 'xlsx' | 'pdf')}
            options={[{ value: 'xlsx', label: 'Excel (todas as abas)' }, { value: 'pdf', label: 'PDF (resumo)' }]} />
          <Select label="Período" value={pa} onChange={(e) => setPa(e.target.value)}
            options={[{ value: '', label: 'Todos os carregados' }, ...estado.periodos.map((p) => ({ value: p, label: p }))]} />
          <Button onClick={gerar} isLoading={pedindo}>Gerar</Button>
        </div>
        {jobId && (
          <div style={{ marginTop: '1rem', display: 'flex', gap: '0.75rem', alignItems: 'center', flexWrap: 'wrap', fontSize: '0.875rem' }}>
            <span>Exportação #{jobId.slice(0, 8)}:</span>
            <Badge status={job?.status || 'QUEUED'} size="sm" />
            {resultado.carga_parcial && <Badge status="PARTIAL" customLabel="CARGA PARCIAL" size="sm" />}
            {resultado.simulado && <Badge status="WARNING" customLabel="SIMULAÇÃO" size="sm" />}
            {job?.status === 'SUCCEEDED' && job.download_available !== false && <Button size="sm" onClick={baixar}>Baixar</Button>}
            {job?.status === 'FAILED' && <span>{job.errors?.[0]?.message || 'Falha ao gerar.'}</span>}
          </div>
        )}
      </ScreenSection>
    </div>
  );
};
