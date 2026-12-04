import React, { useCallback, useEffect, useRef, useState } from 'react';
import { Badge } from '@ctrl-fiscal/ui';
import {
  ApuracaoApi, AmbienteApuracao, ConfigApuracao, EstadoApuracao, formatarValorApuracao, ModuloApuracao, NOME_AMBIENTE,
} from '@ctrl-fiscal/api-client';
import { logSafe } from '../../context/FiscalContext.js';

/** Contexto de cada aba: cliente, empresa, ambiente escolhido, estado consolidado e permissões do workspace. */
export interface AbaProps {
  api: ApuracaoApi;
  companyId: string;
  ambiente: AmbienteApuracao;
  estado: EstadoApuracao;
  /** Configuração do core (bloqueios com mensagem, inclusive os do conector). */
  config: ConfigApuracao;
  perms: string[];
  recarregarEstado: () => Promise<void>;
  showToast: (m: string, t?: 'success' | 'error' | 'info' | 'warning') => void;
}

export function moduloDe(config: ConfigApuracao, orgao: 'CBS' | 'IBS', ambiente: AmbienteApuracao): ModuloApuracao | undefined {
  return config.modulos.find((m) => m.orgao === orgao && m.ambiente === ambiente);
}

/** Mensagem do problema devolvido pelo backend (nunca corpo bruto, segredo ou CNPJ em log). */
export function mensagemErro(err: unknown, padrao = 'Não foi possível concluir a operação.'): string {
  const e = err as { problem?: { detail?: string; title?: string; errors?: Array<{ message?: string }> }; message?: string } | null;
  const extra = e?.problem?.errors?.map((x) => x.message).filter(Boolean).join(' ');
  const base = e?.problem?.detail || e?.problem?.title || e?.message || padrao;
  return extra && !base.includes(extra) ? `${base} ${extra}` : base;
}

/** Carrega dados de uma aba; respostas atrasadas de uma chamada anterior são descartadas. */
export function useCarga<T>(rotulo: string, carregar: () => Promise<T>, deps: React.DependencyList) {
  const [dados, setDados] = useState<T | null>(null);
  const [erro, setErro] = useState<string | null>(null);
  const [carregando, setCarregando] = useState(true);
  const geracao = useRef(0);
  // eslint-disable-next-line react-hooks/exhaustive-deps
  const fn = useCallback(carregar, deps);
  const recarregar = useCallback(async () => {
    const g = ++geracao.current;
    setCarregando(true);
    try {
      const r = await fn();
      if (g === geracao.current) {
        setDados(r);
        setErro(null);
      }
    } catch (err) {
      logSafe(rotulo, err);
      if (g === geracao.current) setErro(mensagemErro(err, 'Não foi possível carregar os dados.'));
    } finally {
      if (g === geracao.current) setCarregando(false);
    }
  }, [fn, rotulo]);
  useEffect(() => {
    void recarregar();
  }, [recarregar]);
  return { dados, erro, carregando, recarregar };
}

export const Valor: React.FC<{ v: string | null | undefined; zeroPorRegra?: boolean }> = ({ v, zeroPorRegra }) => (
  <span style={{ fontVariantNumeric: 'tabular-nums' }} title={zeroPorRegra ? 'Campo omitido no arquivo recebido: 0 por regra do contrato.' : undefined}>
    {formatarValorApuracao(v)}{zeroPorRegra ? <sup aria-label="zero por regra do contrato"> R</sup> : null}
  </span>
);

/** Selo do ambiente: Simulação nunca passa por dado oficial. */
export const SeloAmbiente: React.FC<{ ambiente: AmbienteApuracao }> = ({ ambiente }) => (
  <Badge status={ambiente === 'mock' ? 'WARNING' : 'INFO'}
    customLabel={ambiente === 'mock' ? 'SIMULAÇÃO — governo simulado, sem valor fiscal' : NOME_AMBIENTE[ambiente]} size="sm" />
);

export const SeloCargaParcial: React.FC<{ parcial: boolean }> = ({ parcial }) => (
  parcial ? <Badge status="PARTIAL" customLabel="CARGA PARCIAL" size="sm" /> : <Badge status="AUTHORIZED" customLabel="Carga sem lacuna conhecida" size="sm" />
);

export function dataHora(v: string | null | undefined): string {
  if (!v) return '—';
  const d = new Date(v);
  return Number.isNaN(d.getTime()) ? v : d.toLocaleString('pt-BR', { timeZone: 'America/Sao_Paulo' });
}

export const LinhaRotulo: React.FC<{ rotulo: string; children: React.ReactNode }> = ({ rotulo, children }) => (
  <div style={{ display: 'flex', gap: '0.5rem', fontSize: '0.8125rem', flexWrap: 'wrap' }}>
    <span style={{ color: 'var(--color-text-muted)', minWidth: '9rem' }}>{rotulo}</span>
    <span style={{ color: 'var(--color-text-main)' }}>{children}</span>
  </div>
);

export const Mono: React.FC<{ children: React.ReactNode }> = ({ children }) => (
  <span style={{ fontFamily: 'var(--font-mono, monospace)', fontSize: '0.75rem', wordBreak: 'break-all' }}>{children}</span>
);
