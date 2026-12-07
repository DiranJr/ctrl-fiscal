import React, { useCallback, useEffect, useMemo, useState } from 'react';
import { ErrorState, PageHeader, Select, Skeleton } from '@ctrl-fiscal/ui';
import { AmbienteApuracao, cargaParcial, ConfigApuracao, EstadoApuracao, NOME_AMBIENTE } from '@ctrl-fiscal/api-client';
import { useFiscal, logSafe } from '../context/FiscalContext.js';
import { Notice } from '../components/screen/Notice.js';
import { AbaProps, mensagemErro, SeloAmbiente, SeloCargaParcial } from '../components/apuracao/comum.js';
import { AbaApuracao, abasVisiveis, ROTULO_ABA } from '../components/apuracao/regras.js';
import { AbaCobertura } from '../components/apuracao/AbaCobertura.js';
import { AbaRegistros } from '../components/apuracao/AbaRegistros.js';
import { AbaPagamentos } from '../components/apuracao/AbaPagamentos.js';
import { AbaConciliacao } from '../components/apuracao/AbaConciliacao.js';
import { AbaSincronizacoes } from '../components/apuracao/AbaSincronizacoes.js';
import { AbaIbs } from '../components/apuracao/AbaIbs.js';
import { AbaConfiguracao } from '../components/apuracao/AbaConfiguracao.js';
import { AbaExportar } from '../components/apuracao/AbaExportar.js';

const AMBIENTES: AmbienteApuracao[] = ['mock', 'restricted', 'production'];

function ambienteInicial(env: string | undefined): AmbienteApuracao {
  return (AMBIENTES as string[]).includes(env || '') ? (env as AmbienteApuracao) : 'mock';
}

/** Apuração assistida IBS/CBS do workspace ativo. Nada aqui é apuração oficial nem guia de pagamento. */
export const ApuracaoPage: React.FC = () => {
  const { currentCompany, clients, showToast } = useFiscal();
  const api = clients.apuracao;
  const perms = useMemo(() => currentCompany?.permissions || [], [currentCompany?.permissions]);
  const abas = abasVisiveis(perms);
  const [aba, setAba] = useState<AbaApuracao>(abas[0] || 'cobertura');
  const [ambiente, setAmbiente] = useState<AmbienteApuracao>(ambienteInicial(currentCompany?.environment));
  const [config, setConfig] = useState<ConfigApuracao | null>(null);
  const [estado, setEstado] = useState<EstadoApuracao | null>(null);
  const [erro, setErro] = useState<string | null>(null);

  const companyId = currentCompany?.id || '';
  const recarregarEstado = useCallback(async () => {
    if (!api || !companyId) return;
    try {
      const [c, e] = await Promise.all([api.getConfig(companyId), api.getEstado(companyId, ambiente)]);
      setConfig(c);
      setEstado(e);
      setErro(null);
    } catch (err) {
      logSafe('apuração', err);
      setErro(mensagemErro(err, 'Não foi possível carregar a apuração.'));
    }
  }, [api, companyId, ambiente]);

  useEffect(() => {
    setEstado(null);
    void recarregarEstado();
  }, [recarregarEstado]);

  if (!api) {
    return <Notice variant="neutral" title="Indisponível no modo demonstração">A apuração assistida só funciona com o backend real.</Notice>;
  }
  if (!abas.length) {
    return <ErrorState title="Sem acesso" message='Sua conta não tem permissões da apuração ("Ver apuração", "Configurar apuração" ou "Exportar apuração") neste workspace.' />;
  }

  const props: AbaProps | null = estado && config ? {
    api, companyId, ambiente, estado, config, perms, recarregarEstado, showToast,
  } : null;

  return (
    <div className="pf-stack">
      <PageHeader title="Apuração IBS/CBS"
        description="Débitos e créditos da CBS e arquivos do IBS, com cobertura, lacunas e conciliação com as notas do CTRL Fiscal."
        secondaryActions={
          <Select aria-label="Ambiente" value={ambiente} onChange={(e) => setAmbiente(e.target.value as AmbienteApuracao)}
            options={AMBIENTES.map((a) => ({ value: a, label: NOME_AMBIENTE[a] }))} />
        } />
      <div style={{ display: 'flex', gap: '0.5rem', flexWrap: 'wrap' }}>
        <SeloAmbiente ambiente={ambiente} />
        {estado && <SeloCargaParcial parcial={cargaParcial(estado)} />}
      </div>
      <Notice variant="warning" title="Não é apuração oficial">
        Os dados vêm do que foi consultado ou importado e a cobertura é inferida. A consulta real à Receita Federal cobre só débitos e
        créditos da CBS em Produção, e só depois que o administrador ativar a conexão real neste workspace. Pagamentos, recolhimentos
        e IBS por API continuam indisponíveis; guias de pagamento não são geradas.
      </Notice>
      <div className="pf-tabs" role="tablist" aria-label="Seções da apuração">
        {abas.map((a) => (
          <button key={a} type="button" role="tab" className="pf-tab" aria-selected={aba === a} onClick={() => setAba(a)}>{ROTULO_ABA[a]}</button>
        ))}
      </div>
      {erro && !props ? <ErrorState title="Apuração indisponível" message={erro} onRetry={() => void recarregarEstado()} /> : !props ? (
        <div aria-busy="true" aria-label="Carregando apuração" className="pf-stack"><Skeleton height="6rem" /><Skeleton height="12rem" /></div>
      ) : (
        <div role="tabpanel" aria-label={ROTULO_ABA[aba]} key={`${aba}:${ambiente}`}>
          {erro && <Notice variant="error" title="Falha ao atualizar">{erro}</Notice>}
          {aba === 'cobertura' && <AbaCobertura {...props} />}
          {aba === 'debitos' && <AbaRegistros {...props} tipo="debitos" />}
          {aba === 'creditos' && <AbaRegistros {...props} tipo="creditos" />}
          {aba === 'pagamentos' && <AbaPagamentos {...props} />}
          {aba === 'conciliacao' && <AbaConciliacao {...props} />}
          {aba === 'sincronizacoes' && <AbaSincronizacoes {...props} />}
          {aba === 'ibs' && <AbaIbs {...props} />}
          {aba === 'configuracao' && <AbaConfiguracao {...props} onConfig={setConfig} />}
          {aba === 'exportar' && <AbaExportar {...props} />}
        </div>
      )}
    </div>
  );
};
