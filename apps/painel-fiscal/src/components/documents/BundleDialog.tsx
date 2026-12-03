import React, { useEffect, useRef, useState } from 'react';
import type { BundleFormat, BundleRequest, JobStatusResponse } from '@ctrl-fiscal/api-client';
import { Alert, Badge, Button, Modal, ProgressBar } from '@ctrl-fiscal/ui';
import { useFiscal, logSafe } from '../../context/FiscalContext.js';
import { Indisponivel, NotaSelecionada, conferirDisponibilidade, rotuloNota } from './selecaoNotas.js';

export interface BundleScope {
  /** 'selection' = notas marcadas; 'all' = TODOS os resultados do filtro atual (além da página exibida). */
  kind: 'selection' | 'all';
  /** Workspace fixado ao abrir: trocar de workspace fecha o diálogo e nada é enviado para o outro. */
  companyId: string;
  count: number;
  ids?: string[];
  /** Identificação das notas selecionadas (para avisos e para nomear pendências). */
  itens?: NotaSelecionada[];
  filters?: BundleRequest['filters'];
  environment?: string;
}

// Mesmos limites do servidor (bundles.limit_for).
export const LIMITS: Record<BundleFormat, number> = { PDF: 1000, PDF_MERGED: 500, XLSX: 5000, FULL: 1000, XML: 5000, PDF_XML: 1000 };
export const FORMAT_LABEL: Record<BundleFormat, string> = {
  PDF_MERGED: 'PDF único', PDF: 'PDF individual por nota', XLSX: 'Planilha Excel consolidada', FULL: 'Pacote completo (ZIP)',
  XML: 'Somente XML original', PDF_XML: 'PDF + XML',
};
const FORMAT_HELP: Record<BundleFormat, string> = {
  PDF_MERGED: 'Um arquivo PDF: primeiro o resumo do CTRL Fiscal (lista das notas e totais), depois o DANFSe de cada nota, na mesma página do PDF individual.',
  PDF: 'ZIP com um PDF (DANFSe) por nota, uma pasta por nota, e o manifesto.',
  XLSX: 'Uma linha por nota com número, chave, prestador, tomador, emissão, competência, situação, valores, ISS apurado e retido, retenções federais, IBS/CBS e totais.',
  FULL: 'ZIP com os PDFs individuais, os XMLs originais, a planilha consolidada e o manifesto (com valor bruto, retenções e líquido).',
  XML: 'ZIP somente com os XMLs originais, como recebidos do Sistema Nacional, e o manifesto.',
  PDF_XML: 'ZIP com PDF e XML de cada nota.',
};
const OPCOES: BundleFormat[] = ['PDF_MERGED', 'PDF', 'XLSX', 'FULL', 'XML'];
const COM_PDF: BundleFormat[] = ['PDF', 'PDF_MERGED', 'FULL', 'PDF_XML'];
const COM_XML: BundleFormat[] = ['XML', 'XLSX', 'FULL', 'PDF_XML', 'PDF_MERGED'];
const EXTENSAO: Partial<Record<BundleFormat, string>> = { PDF_MERGED: 'PDF', XLSX: 'XLSX' };

export const BundleDialog: React.FC<{ scope: BundleScope; onClose: () => void; onRemover?: (ids: string[]) => void }> = ({
  scope, onClose, onRemover,
}) => {
  const { clients, showToast } = useFiscal();
  const companyId = scope.companyId;
  const [indisponiveis, setIndisponiveis] = useState<Indisponivel[] | null>(null);
  const [conferindo, setConferindo] = useState(false);
  const porId = new Map((scope.itens || []).map((n) => [n.id, n] as const));
  const porChave = new Map((scope.itens || []).filter((n) => n.access_key).map((n) => [n.access_key!, n] as const));
  const [format, setFormat] = useState<BundleFormat>('FULL');
  const [job, setJob] = useState<JobStatusResponse | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [starting, setStarting] = useState(false);
  const timer = useRef<number | null>(null);

  useEffect(() => () => {
    if (timer.current) window.clearTimeout(timer.current);
  }, []);

  const poll = (jobId: string, delay = 1000) => {
    timer.current = window.setTimeout(async () => {
      try {
        const j = await clients.fiscal.getJobStatus(companyId, jobId);
        setJob(j);
        if (j.status === 'QUEUED' || j.status === 'RUNNING') poll(jobId, Math.min(delay * 1.4, 5000));
      } catch (err) {
        logSafe('lote', err);
        setError('Não foi possível acompanhar o processamento. Tente novamente em instantes.');
      }
    }, delay);
  };

  const start = async () => {
    setStarting(true);
    setError(null);
    setIndisponiveis(null);
    try {
      const req: BundleRequest = scope.kind === 'selection'
        ? { format, document_ids: scope.ids, environment: scope.environment }
        : { format, filters: scope.filters, environment: scope.environment };
      const r = await clients.fiscal.createBundle(companyId, req);
      setJob({ id: r.job_id, status: 'QUEUED', processed_count: 0, error_count: 0, errors: [] } as JobStatusResponse);
      poll(r.job_id, 600);
    } catch (err) {
      logSafe('lote', err);
      const p = (err as { problem?: { detail?: string; code?: string } })?.problem;
      setError(p?.detail || 'Não foi possível iniciar o download em lote.');
      // O servidor só informa QUANTAS notas não estão disponíveis: confere uma a uma para mostrar quais e por quê.
      if (p?.code === 'BUNDLE_DOCUMENTS_NOT_FOUND' && scope.ids?.length) {
        setConferindo(true);
        try {
          setIndisponiveis(await conferirDisponibilidade(scope.ids, (id) => clients.fiscal.getDocument(companyId, id),
            (id) => porId.get(id)?.environment ?? null));
        } finally {
          setConferindo(false);
        }
      }
    } finally {
      setStarting(false);
    }
  };

  const download = async () => {
    if (!job) return;
    try {
      await clients.fiscal.saveJobFileToDisk(companyId, job.id);
      showToast('Download iniciado. O arquivo será salvo pelo navegador.', 'success');
    } catch (err) {
      logSafe('lote', err);
      const p = (err as { problem?: { status?: number; detail?: string } })?.problem;
      setError(p?.status === 410 ? 'O arquivo expirou e foi removido. Gere novamente.' : p?.detail || 'Falha ao iniciar o download.');
    }
  };

  const running = job && (job.status === 'QUEUED' || job.status === 'RUNNING');
  const done = job && !running;
  const res = (job?.result || {}) as {
    documents?: number; pdf_files?: number; xml_files?: number; xlsx_files?: number; merged_pdf?: boolean; errors?: number; format?: BundleFormat;
  };
  const tipoArquivo = EXTENSAO[(res.format as BundleFormat) || format] || 'ZIP';
  const total = res.documents ?? scope.count;
  const pct = job && total ? (job.processed_count / total) * 100 : null;
  const overLimit = scope.count > LIMITS[format];
  const itens = scope.itens || [];
  const semXml = COM_XML.includes(format) ? itens.filter((n) => !n.xml_available) : [];
  const semPdf = COM_PDF.includes(format) ? itens.filter((n) => !n.danfse_available) : [];
  const removiveis = (indisponiveis || []).filter((i) => i.definitivo).map((i) => i.id);
  const nomeDoErro = (file?: string | null) => {
    const n = (file && (porId.get(file) || porChave.get(file))) || null;
    return n ? rotuloNota(n) : (file || '').slice(-12);
  };

  return (
    <Modal isOpen onClose={onClose} title={scope.kind === 'selection' && scope.count === 1 ? 'Baixar a nota' : 'Baixar notas'} maxWidth="600px"
      description={scope.kind === 'all'
        ? `Todos os ${scope.count} resultados do filtro atual (todas as páginas).`
        : `${scope.count} ${scope.count === 1 ? 'nota selecionada' : 'notas selecionadas'}.`}
      footer={
        !job ? (
          <>
            <Button variant="outline" onClick={onClose}>Cancelar</Button>
            <Button variant="primary" onClick={start} isLoading={starting} disabled={overLimit || scope.count === 0}>
              Gerar {FORMAT_LABEL[format]} ({scope.count} {scope.count === 1 ? 'nota' : 'notas'})
            </Button>
          </>
        ) : (
          <>
            <Button variant="outline" onClick={onClose}>{running ? 'Fechar (continua em segundo plano)' : 'Fechar'}</Button>
            {done && job.download_available && <Button variant="primary" onClick={download}>Baixar {tipoArquivo}</Button>}
          </>
        )
      }>
      {job && (job.stale_documents ?? 0) > 0 && (
        <Alert variant="warning" title="Arquivo desatualizado">
          {job.stale_documents} nota(s) foram canceladas ou substituídas depois da geração. O download foi bloqueado:
          gere o lote novamente para obter os arquivos com a situação atual.
        </Alert>
      )}
      {!job && (
        <fieldset style={{ border: 'none', display: 'flex', flexDirection: 'column', gap: '0.5rem' }}>
          <legend style={{ fontSize: '0.875rem', fontWeight: 600, marginBottom: '0.5rem' }}>Formato</legend>
          {OPCOES.map((f) => (
            <label key={f} style={{ display: 'flex', gap: '0.5rem', alignItems: 'flex-start', fontSize: '0.875rem' }}>
              <input type="radio" name="bundle-format" value={f} checked={format === f} onChange={() => setFormat(f)}
                aria-describedby={`bundle-format-${f}`} style={{ marginTop: '0.2rem' }} />
              <span>
                {FORMAT_LABEL[f]} <span style={{ color: 'var(--color-text-subtle)' }}>(até {LIMITS[f].toLocaleString('pt-BR')} notas)</span>
                <span id={`bundle-format-${f}`} style={{ display: 'block', fontSize: '0.8125rem', color: 'var(--color-text-muted)' }}>{FORMAT_HELP[f]}</span>
              </span>
            </label>
          ))}
          <p style={{ fontSize: '0.8125rem', color: 'var(--color-text-muted)', marginTop: '0.5rem' }}>
            Os valores vêm dos campos estruturados do XML oficial de cada nota: campo ausente fica vazio (não vira zero),
            ISS apurado e ISS retido ficam separados, e a retenção consolidada de PIS/COFINS/CSLL não é rateada. O PDF é o
            DANFSe gerado pela plataforma a partir do XML oficial; o resumo e a planilha são identificados como resumo do
            CTRL Fiscal. O conjunto de notas é fixado ao iniciar. O arquivo fica disponível por 24 horas.
          </p>
          {overLimit && <Alert variant="warning">Acima do limite deste formato. Refine os filtros ou escolha outro formato.</Alert>}
          {(semXml.length > 0 || semPdf.length > 0) && (
            <Alert variant="warning" title="Arquivos indisponíveis em parte das notas">
              {semXml.length > 0 && <div>{semXml.length} sem XML original: {semXml.slice(0, 5).map(rotuloNota).join(', ')}{semXml.length > 5 ? '…' : ''}.</div>}
              {semPdf.length > 0 && <div>{semPdf.length} sem DANFSe (PDF): {semPdf.slice(0, 5).map(rotuloNota).join(', ')}{semPdf.length > 5 ? '…' : ''}.</div>}
              <div>Elas entram como pendência, com o motivo (na planilha, sem valores); as demais são incluídas.</div>
            </Alert>
          )}
        </fieldset>
      )}
      {job && (
        <div style={{ display: 'flex', flexDirection: 'column', gap: '0.75rem' }}>
          {running && <ProgressBar value={pct} label={`Processando ${job.processed_count} de ${total} notas…`} />}
          {done && (
            <div aria-live="polite" style={{ display: 'flex', flexDirection: 'column', gap: '0.5rem', fontSize: '0.875rem' }}>
              <div>
                <Badge status={job.status} customLabel={job.status === 'SUCCEEDED' ? 'Concluído' : job.status === 'PARTIAL' ? 'Concluído com pendências' : 'Falhou'} />
              </div>
              <div>
                {res.merged_pdf ? `1 PDF com ${res.pdf_files ?? 0} DANFSe` : `${res.pdf_files ?? 0} PDF`} · {res.xml_files ?? 0} XML
                {res.xlsx_files ? ' · planilha' : ''} · {res.errors ?? job.error_count} pendência(s)
              </div>
              {job.output_expires_at && (
                <div style={{ color: 'var(--color-text-muted)' }}>Disponível até {new Date(job.output_expires_at).toLocaleString('pt-BR')}.</div>
              )}
              {job.status === 'PARTIAL' && (
                <Alert variant="warning" title="Resultado parcial">
                  Os arquivos disponíveis foram incluídos (um PDF com falha não descarta o XML da nota). As pendências estão listadas abaixo.
                </Alert>
              )}
              {job.errors.length > 0 && (
                <ul style={{ paddingLeft: '1.25rem', maxHeight: '10rem', overflow: 'auto', fontSize: '0.8125rem' }}>
                  {job.errors.slice(0, 20).map((e, i) => (
                    <li key={i}><span className="ui-mono">{nomeDoErro(e.file)}</span> — {e.message}</li>
                  ))}
                </ul>
              )}
            </div>
          )}
        </div>
      )}
      {error && <div style={{ marginTop: '0.75rem' }}><Alert variant="error">{error} A seleção foi mantida.</Alert></div>}
      {conferindo && <p role="status" style={{ marginTop: '0.5rem', fontSize: '0.8125rem' }}>Conferindo quais notas estão indisponíveis…</p>}
      {indisponiveis && (
        <div role="region" aria-label="Notas indisponíveis" style={{ marginTop: '0.75rem', fontSize: '0.8125rem' }}>
          {indisponiveis.length === 0 ? (
            <p>Todas as notas estão disponíveis agora. Tente gerar novamente.</p>
          ) : (
            <>
              <p style={{ fontWeight: 600 }}>Notas que não podem entrar no lote:</p>
              <ul style={{ paddingLeft: '1.25rem', maxHeight: '10rem', overflow: 'auto' }}>
                {indisponiveis.map((i) => (
                  <li key={i.id}>{porId.get(i.id) ? rotuloNota(porId.get(i.id)!) : `Documento ${i.id.slice(0, 8)}`} — {i.motivo}</li>
                ))}
              </ul>
              {removiveis.length > 0 && onRemover && (
                <Button variant="outline" size="sm" onClick={() => { onRemover(removiveis); onClose(); }}>
                  Remover {removiveis.length} da seleção
                </Button>
              )}
            </>
          )}
        </div>
      )}
    </Modal>
  );
};
