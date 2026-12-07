import React, { useCallback, useEffect, useState } from 'react';
import { Badge, Button, Input, Modal, Select } from '@ctrl-fiscal/ui';
import {
  AmbienteApuracao, ConexaoCbs, ConfigApuracao, IdentificacaoWorkspace, ModuloApuracao, NOME_AMBIENTE, TesteCredencial,
} from '@ctrl-fiscal/api-client';
import { useFiscal, logSafe } from '../../context/FiscalContext.js';
import { ScreenSection } from '../screen/ScreenSection.js';
import { Notice } from '../screen/Notice.js';
import { dataHora, LinhaRotulo, mensagemErro, Mono, moduloDe, SeloAmbiente } from './comum.js';
import {
  AVISO_CERTIFICADO, ConferenciaCertificado, conferirCertificado, EstadoEtapa, etapasConexao, formatarCnpj, motivoAcaoBloqueada,
  motivoNaoAtivar, podeAdministrarCredencial, podeConfigurar, tipoEstabelecimento,
} from './regras.js';

const AMBIENTES: AmbienteApuracao[] = ['mock', 'restricted', 'production'];

const SELO_ETAPA: Record<EstadoEtapa, { status: string; label: string }> = {
  OK: { status: 'AUTHORIZED', label: 'Sim' },
  PENDENTE: { status: 'DRAFT', label: 'Não' },
  FALHA: { status: 'REJECTED', label: 'Falhou' },
  ATENCAO: { status: 'WARNING', label: 'Atenção' },
  BLOQUEADA: { status: 'WARNING', label: 'Bloqueada' },
  NAO_SE_APLICA: { status: 'DRAFT', label: 'Não se aplica' },
};

const SELO_CERTIFICADO: Record<ConferenciaCertificado, { status: string; label: string }> = {
  CONFERE: { status: 'AUTHORIZED', label: 'Confere' },
  MESMA_RAIZ: { status: 'WARNING', label: 'Mesma raiz, outro estabelecimento' },
  DIVERGENTE: { status: 'REJECTED', label: 'Divergente' },
  SEM_CNPJ: { status: 'WARNING', label: 'Sem CNPJ no titular' },
  AUSENTE: { status: 'DRAFT', label: 'Sem certificado ativo' },
  NAO_SE_APLICA: { status: 'DRAFT', label: 'Não se aplica' },
  INDISPONIVEL: { status: 'DRAFT', label: 'Não conferido' },
};

const NOME_ESTABELECIMENTO = { MATRIZ: 'Matriz', FILIAL: 'Filial' } as const;

/** Empresa, CNPJ, raiz e ambiente: carregados do workspace selecionado (nunca digitados de novo). */
const Identificacao: React.FC<{ ident: IdentificacaoWorkspace; ambiente: AmbienteApuracao }> = ({ ident, ambiente }) => (
  <dl className="pf-stack" style={{ gap: '0.15rem', margin: 0, fontSize: '0.875rem' }} data-identificacao="workspace">
    <div><strong>{ident.nome}</strong>{ident.razao_social && ident.razao_social !== ident.nome ? ` · ${ident.razao_social}` : ''}</div>
    <div>CNPJ <Mono>{formatarCnpj(ident.cnpj)}</Mono> ({NOME_ESTABELECIMENTO[ident.estabelecimento]}) · raiz <Mono>{ident.cnpj_raiz}</Mono>
      {' · '}ambiente <strong>{NOME_AMBIENTE[ambiente]}</strong></div>
  </dl>
);

/** Estado do conector e do cofre desta instalação (texto, sem nenhum dado da chave). */
function textoConector(c: ConfigApuracao['conector']): string {
  if (!c || !c.configurado) return 'Não configurado nesta instalação';
  if (!c.disponivel) return 'Indisponível agora (o cadastro já salvo continua guardado)';
  if (!c.cofre_disponivel) return 'Em funcionamento, mas o cofre está sem chave';
  return 'Em funcionamento · cofre com chave';
}

const VALIDADE: Record<string, string> = {
  NAO_INFORMADA: 'Não informada (o portal pode não entregar a validade)',
  VIGENTE: 'Vigente',
  VENCE_EM_BREVE: 'Vence em breve',
  VENCIDA: 'Vencida',
};

function hojeIso(): string {
  return new Date().toLocaleDateString('sv-SE', { timeZone: 'America/Sao_Paulo' });
}

/** Configurações → Integrações fiscais → Apuração Assistida CBS. O segredo só vai ao servidor (que o cifra no cofre do
 *  conector); a tela nunca o relê, nunca recebe token e não guarda nada no navegador. Salvar não testa nem sincroniza. */
export const IntegracaoCbsSection: React.FC = () => {
  const { currentCompany, clients, showToast, certificateStatus, refreshCertificateStatus } = useFiscal();
  const api = clients.apuracao;
  const companyId = currentCompany?.id || '';
  const perms = currentCompany?.permissions || [];
  const admin = podeAdministrarCredencial(perms);
  const configurar = podeConfigurar(perms);
  const [ambiente, setAmbiente] = useState<AmbienteApuracao>(
    (AMBIENTES as string[]).includes(currentCompany?.environment || '') ? (currentCompany?.environment as AmbienteApuracao) : 'mock');
  const [config, setConfig] = useState<ConfigApuracao | null>(null);
  const [conexao, setConexao] = useState<ConexaoCbs | null>(null);
  const [erro, setErro] = useState<string | null>(null);
  const [ocupado, setOcupado] = useState(false);
  const [teste, setTeste] = useState<TesteCredencial | null>(null);
  const [falhaTeste, setFalhaTeste] = useState<string | null>(null);
  const [formAberto, setFormAberto] = useState(false);
  const [metaAberto, setMetaAberto] = useState(false);
  const [remover, setRemover] = useState(false);
  const [real, setReal] = useState<'ativar' | 'desativar' | null>(null);

  const carregar = useCallback(async () => {
    if (!api || !companyId) return;
    try {
      const [c, x] = await Promise.all([api.getConfig(companyId), api.conexaoCbs(companyId, ambiente).catch(() => null)]);
      setConfig(c);
      setConexao(x);
      setErro(null);
    } catch (err) {
      logSafe('integração CBS', err);
      setErro(mensagemErro(err, 'Não foi possível carregar a integração CBS.'));
    }
  }, [api, companyId, ambiente]);

  useEffect(() => {
    setTeste(null);
    setFalhaTeste(null);
    void carregar();
  }, [carregar]);

  // Certificado ativo do workspace (só metadados): o contexto descarta respostas de um workspace anterior.
  useEffect(() => {
    void refreshCertificateStatus();
  }, [refreshCertificateStatus]);

  if (!api) return null;

  const modulo = config ? moduloDe(config, 'CBS', ambiente) : undefined;
  const cred = modulo?.credencial;
  const portal = config?.portal_credencial;
  const etapas = etapasConexao(modulo, conexao);
  const bloqueioCadastro = motivoAcaoBloqueada(modulo, 'cadastrar');
  const bloqueioTeste = motivoAcaoBloqueada(modulo, 'testar');
  const bloqueioAtivar = motivoNaoAtivar(modulo);
  const ident: IdentificacaoWorkspace | null = config ? (config.workspace ?? {
    nome: currentCompany?.display_name || currentCompany?.name || '', razao_social: currentCompany?.name || '',
    cnpj: config.cnpj, cnpj_raiz: config.cnpj_raiz, estabelecimento: tipoEstabelecimento(config.cnpj) }) : null;
  const certificado = config ? conferirCertificado(certificateStatus, config.cnpj, ambiente) : null;
  const vinculo = config?.vinculos?.[ambiente] ?? null;
  const outro = config?.vinculos_de_outro_workspace?.[ambiente] ?? null;
  const motivoOutro = modulo?.bloqueios.find((b) => b.code === 'VINCULO_RAIZ_DE_OUTRO_WORKSPACE')?.message;

  const executar = async (fn: () => Promise<unknown>, ok: string) => {
    setOcupado(true);
    try {
      await fn();
      showToast(ok, 'success');
      await carregar();
      return true;
    } catch (err) {
      showToast(mensagemErro(err), 'error');
      await carregar();
      return false;
    } finally {
      setOcupado(false);
    }
  };

  const testar = async () => {
    if (!api) return;
    setOcupado(true);
    setFalhaTeste(null);
    try {
      const r = await api.testarCredencial(companyId, ambiente);
      setTeste(r);
      setConfig(r.config);
      showToast(r.resultado === 'VALIDADA' ? 'Autenticação validada.' : 'Autenticação recusada pelo órgão.',
        r.resultado === 'VALIDADA' ? 'success' : 'error');
      setConexao(await api.conexaoCbs(companyId, ambiente).catch(() => null));
    } catch (err) {
      setTeste(null);
      // O motivo fica na tela, junto da ação (não só no aviso passageiro); a credencial cadastrada não muda.
      const m = mensagemErro(err, 'Não foi possível testar a conexão.');
      setFalhaTeste(m);
      showToast(m, 'error');
      await carregar();
    } finally {
      setOcupado(false);
    }
  };

  return (
    <ScreenSection title="Integrações fiscais · Apuração Assistida CBS"
      description="Credencial da Receita Federal para consultar débitos e créditos da CBS deste workspace."
      actions={<Select aria-label="Ambiente da integração CBS" value={ambiente} onChange={(e) => setAmbiente(e.target.value as AmbienteApuracao)}
        options={AMBIENTES.map((a) => ({ value: a, label: NOME_AMBIENTE[a] }))} />}>
      <div className="pf-stack" style={{ gap: '1rem' }}>
        {ambiente === 'mock' && (
          <Notice variant="warning" title="Simulação">Governo simulado, sem valor fiscal. Use apenas credenciais fictícias neste ambiente.</Notice>
        )}
        {erro && <Notice variant="error" title="Erro">{erro}</Notice>}
        {ident && certificado && (
          <div className="pf-tile" data-variant="outline">
            <div style={{ display: 'flex', gap: '0.5rem', alignItems: 'center', flexWrap: 'wrap', justifyContent: 'space-between' }}>
              <div className="pf-tile-label">Empresa deste workspace</div>
              <SeloAmbiente ambiente={ambiente} />
            </div>
            <Identificacao ident={ident} ambiente={ambiente} />
            <div style={{ display: 'flex', gap: '0.5rem', alignItems: 'center', flexWrap: 'wrap', marginTop: '0.35rem', fontSize: '0.8125rem' }}
              data-certificado={certificado.estado}>
              <span>Certificado ativo:</span>
              <Badge status={SELO_CERTIFICADO[certificado.estado].status} customLabel={SELO_CERTIFICADO[certificado.estado].label} size="sm" />
              <span>{certificado.texto}</span>
            </div>
            <p className="pf-help" style={{ margin: '0.35rem 0 0' }}>{AVISO_CERTIFICADO}</p>
          </div>
        )}
        {!config ? <p className="pf-muted">Carregando…</p> : !modulo ? (
          <Notice variant="neutral">Módulo CBS indisponível neste ambiente.</Notice>
        ) : (
          <>
            <ol aria-label="Estados da integração CBS" style={{ listStyle: 'none', margin: 0, padding: 0, display: 'grid',
              gridTemplateColumns: 'repeat(auto-fit, minmax(11rem, 1fr))', gap: '0.5rem' }}>
              {etapas.map((e, i) => (
                <li key={e.etapa} className="pf-tile" data-variant="outline" data-etapa={e.etapa} data-estado={e.estado}>
                  <div className="pf-tile-label">{i + 1}. {e.titulo}</div>
                  <div className="pf-tile-value"><Badge status={SELO_ETAPA[e.estado].status} customLabel={SELO_ETAPA[e.estado].label} size="sm" /></div>
                  <div style={{ fontSize: '0.75rem', color: 'var(--color-text-muted)', marginTop: '0.25rem' }}>{e.texto}</div>
                </li>
              ))}
            </ol>

            <div className="pf-stack" style={{ gap: '0.35rem' }}>
              <LinhaRotulo rotulo="Integração">{portal?.api || 'Reforma Tributária CBS – Apuração Assistida e Devolução de CBS – v2'}</LinhaRotulo>
              <LinhaRotulo rotulo="Conector da apuração"><span data-conector="estado">{textoConector(config.conector)}</span></LinhaRotulo>
              <LinhaRotulo rotulo="Vínculo à raiz">
                <span data-vinculo={outro ? 'OUTRO_WORKSPACE' : vinculo?.status || 'AUSENTE'}>
                  {outro ? `Com outro workspace: ${NOME_ESTABELECIMENTO[outro.estabelecimento].toLowerCase()} ${formatarCnpj(outro.cnpj)} `
                    + `(${outro.status === 'ATIVO' ? 'vínculo ativo' : 'pedido aguardando o SUPER_ADMIN'})`
                    : vinculo?.status === 'ATIVO' ? `Ativo: este workspace consulta a raiz ${config.cnpj_raiz} neste ambiente`
                      : vinculo?.status === 'PENDENTE' ? 'Pedido aguardando a validação do SUPER_ADMIN'
                        : 'Não solicitado: peça em Apuração IBS/CBS › Configuração (o SUPER_ADMIN valida)'}
                </span>
              </LinhaRotulo>
              <LinhaRotulo rotulo="Credencial">
                {cred?.presente ? <>Credencial cadastrada · impressão <Mono>{cred.impressao}</Mono> · {dataHora(cred.atualizada_em)}</> : 'Nenhuma credencial cadastrada'}
              </LinhaRotulo>
              {cred?.presente && <LinhaRotulo rotulo="Nome de identificação">{cred.nome || '—'}</LinhaRotulo>}
              {cred?.presente && (
                <LinhaRotulo rotulo="Validade">
                  {cred.validade?.validade ? `${cred.validade.validade.split('-').reverse().join('/')} · ` : ''}
                  {VALIDADE[cred.validade?.situacao || 'NAO_INFORMADA']}
                  {cred.validade?.dias != null && cred.validade.dias >= 0 ? ` (${cred.validade.dias} dia(s))` : ''}
                </LinhaRotulo>
              )}
              {cred?.presente && (
                <LinhaRotulo rotulo="Última validação">
                  {cred.validacao ? `${cred.validacao.resultado === 'VALIDADA' ? 'Validada' : 'Recusada'} em ${dataHora(cred.validacao.em)}` : 'Nunca testada com esta credencial'}
                </LinhaRotulo>
              )}
              {conexao?.sincronizacao.em && <LinhaRotulo rotulo="Última sincronização">{dataHora(conexao.sincronizacao.em)}</LinhaRotulo>}
            </div>

            {motivoOutro && (
              <Notice variant="warning" title="Raiz com outro workspace">
                <span data-motivo="raiz-outro-workspace">{motivoOutro}</span>
              </Notice>
            )}

            {ambiente !== 'mock' && modulo.conexao_real && (
              <div className="pf-tile" data-variant="outline" data-conexao-real={modulo.conexao_real.ativa ? 'ativa' : 'desativada'}>
                <div className="pf-tile-label">Conexão real com a Receita Federal</div>
                <div style={{ display: 'flex', gap: '0.5rem', alignItems: 'center', flexWrap: 'wrap', marginTop: '0.25rem' }}>
                  <Badge status={modulo.conexao_real.ativa ? 'AUTHORIZED' : 'DRAFT'} customLabel={modulo.conexao_real.ativa ? 'Ativa' : 'Desativada'} size="sm" />
                  <span style={{ fontSize: '0.8125rem' }}>
                    {modulo.conexao_real.ativa
                      ? `Ativada em ${dataHora(modulo.conexao_real.ativada_em)}. Testar e consultar falam com a Receita Federal.`
                      : 'Nada é enviado à Receita Federal deste workspace neste ambiente enquanto estiver desativada.'}
                  </span>
                  {admin && (modulo.conexao_real.ativa
                    ? <Button size="sm" variant="outline" onClick={() => setReal('desativar')}>Desativar conexão real</Button>
                    : <Button size="sm" disabled={!!bloqueioAtivar} onClick={() => setReal('ativar')}>Ativar conexão real</Button>)}
                </div>
                {admin && !modulo.conexao_real.ativa && bloqueioAtivar && (
                  <p className="pf-help" style={{ margin: '0.35rem 0 0' }} data-motivo="ativar">
                    <strong>Ativar indisponível agora:</strong> {bloqueioAtivar}
                  </p>
                )}
                <p className="pf-help" style={{ margin: '0.35rem 0 0' }}>
                  Só consulta de débitos e créditos da CBS. Cada solicitação consome a cota da Receita (4 por API por dia) e lê dados fiscais
                  reais. Guias, pagamentos e recolhimentos não são liberados por esta ativação.
                </p>
              </div>
            )}

            {teste && (
              <Notice variant={teste.resultado === 'VALIDADA' ? 'success' : 'error'}
                title={teste.resultado === 'VALIDADA' ? 'Autenticação validada' : 'Autenticação recusada'}>{teste.mensagem}</Notice>
            )}
            {falhaTeste && (
              <Notice variant="warning" title="Teste de conexão não realizado">
                <span data-motivo="teste-resposta">{falhaTeste}</span> A credencial cadastrada foi mantida.
              </Notice>
            )}

            {modulo.bloqueios.length > 0 && (
              <details style={{ fontSize: '0.8125rem' }}>
                <summary>Por que ainda não consulta ({modulo.bloqueios.length})</summary>
                <ul style={{ margin: '0.25rem 0 0', paddingLeft: '1.25rem' }}>{modulo.bloqueios.map((b) => <li key={b.code}>{b.message}</li>)}</ul>
              </details>
            )}

            <div style={{ display: 'flex', gap: '0.5rem', flexWrap: 'wrap' }}>
              {configurar && (
                <Button size="sm" variant="outline" isLoading={ocupado} onClick={() => executar(() => api.salvarModulo(companyId, 'CBS', ambiente, {
                  habilitado: !modulo.habilitado, consulta_automatica: modulo.habilitado ? false : modulo.consulta_automatica,
                  terceiros_consomem: modulo.terceiros_consomem, version: modulo.version,
                }), modulo.habilitado ? 'Módulo desabilitado.' : 'Módulo habilitado.')}>
                  {modulo.habilitado ? 'Desabilitar módulo' : 'Habilitar módulo'}
                </Button>
              )}
              {admin && (
                <>
                  <Button size="sm" disabled={!!bloqueioCadastro} onClick={() => setFormAberto(true)}>{cred?.presente ? 'Substituir credencial' : 'Cadastrar credencial'}</Button>
                  {cred?.presente && <Button size="sm" variant="outline" isLoading={ocupado} disabled={!!bloqueioTeste} onClick={testar}>Testar conexão</Button>}
                  {cred?.presente && <Button size="sm" variant="ghost" onClick={() => setMetaAberto(true)}>Editar nome e validade</Button>}
                  {cred?.presente && <Button size="sm" variant="danger" onClick={() => setRemover(true)}>Remover credencial</Button>}
                </>
              )}
            </div>
            {admin && bloqueioCadastro && (
              <p className="pf-help" style={{ margin: 0 }} data-motivo="cadastrar">
                <strong>{cred?.presente ? 'Substituir' : 'Cadastrar'} indisponível nesta instalação:</strong> {bloqueioCadastro}
                {cred?.presente ? ' A credencial já cadastrada continua guardada.' : ''}
              </p>
            )}
            {admin && cred?.presente && bloqueioTeste && (
              <p className="pf-help" style={{ margin: 0 }} data-motivo="testar">
                <strong>Testar conexão indisponível agora:</strong> {bloqueioTeste} Nada é enviado ao órgão; a credencial
                cadastrada, o nome e a validade continuam guardados e podem ser editados ou removidos.
              </p>
            )}
            {!admin && (
              <p className="pf-help" style={{ margin: 0 }}>
                Cadastrar, substituir, testar ou remover a credencial exige as permissões "Administrar" e "Configurar apuração" neste workspace.
              </p>
            )}
            <p className="pf-help" style={{ margin: 0 }}>
              Salvar a credencial não testa a conexão e não inicia sincronização. A credencial não libera geração de guias nem outras
              operações: o CTRL só consulta, e cada ação continua limitada pelas permissões do CTRL.
            </p>
          </>
        )}

        {portal && (
          <details style={{ fontSize: '0.8125rem' }}>
            <summary>Onde obter a credencial ({portal.titulo})</summary>
            <ul style={{ margin: '0.5rem 0 0', paddingLeft: '1.25rem' }}>
              {portal.orientacao.map((o) => <li key={o} style={{ marginBottom: '0.35rem' }}>{o}</li>)}
            </ul>
            <p style={{ margin: '0.5rem 0 0' }}>
              Portal oficial:{' '}
              {portal.urls.map((u, i) => (
                <React.Fragment key={u}>{i > 0 && ' · '}<a href={u} target="_blank" rel="noopener noreferrer">{u.replace('https://', '')}</a></React.Fragment>
              ))}
            </p>
            <p className="pf-help" style={{ margin: '0.35rem 0 0' }}>Fonte: {portal.fonte}</p>
          </details>
        )}
      </div>

      {config && modulo && (
        <FormCredencial aberto={formAberto} fechar={() => setFormAberto(false)} ident={ident!} substituir={!!cred?.presente}
          ambiente={ambiente} ocupado={ocupado} certificado={certificado?.estado || 'INDISPONIVEL'}
          salvar={(b) => executar(() => api.salvarCredencial(companyId, ambiente, b),
            'Credencial cadastrada (cifrada; não é exibida de volta). Use "Testar conexão" para validar.')} />
      )}
      {config && modulo && cred?.presente && (
        <FormMeta aberto={metaAberto} fechar={() => setMetaAberto(false)} modulo={modulo} ocupado={ocupado}
          salvar={(b) => executar(() => api.atualizarCredencial(companyId, ambiente, b), 'Nome e validade atualizados.')} />
      )}
      {config && modulo?.conexao_real && ambiente !== 'mock' && (
        <ConexaoRealModal acao={real} fechar={() => setReal(null)} ident={ident!} ambiente={ambiente} ocupado={ocupado}
          automatica={modulo.consulta_automatica}
          enviar={(b) => executar(() => api.definirConexaoReal(companyId, ambiente, { ...b, version: modulo.version }),
            b.ativar ? 'Conexão real ativada. Nada foi consultado; use "Testar conexão" para autenticar.' : 'Conexão real desativada.')} />
      )}
      <Modal isOpen={remover} onClose={() => setRemover(false)} title="Remover credencial do CTRL"
        description="Apaga só a cópia cifrada guardada no CTRL. A credencial continua válida na Receita Federal: para revogá-la, use o portal oficial."
        footer={<>
          <Button variant="ghost" onClick={() => setRemover(false)}>Voltar</Button>
          <Button variant="danger" isLoading={ocupado} onClick={async () => {
            if (await executar(() => api.removerCredencial(companyId, ambiente), 'Credencial removida do CTRL (não revogada no portal).')) {
              setRemover(false);
              setTeste(null);
            }
          }}>Remover do CTRL</Button>
        </>}>
        <p style={{ fontSize: '0.875rem', margin: 0 }}>
          Depois de remover, as consultas automáticas deste ambiente param. Os dados já carregados ficam preservados.
        </p>
      </Modal>
    </ScreenSection>
  );
};

/** Ativar: a empresa, a raiz e o ambiente vêm do workspace (mostrados, não digitados) e a confirmação é marcada; o
 *  servidor confere a raiz e o ambiente de novo. Desativar: sempre aceito (vale na hora). */
const ConexaoRealModal: React.FC<{
  acao: 'ativar' | 'desativar' | null; fechar: () => void; ident: IdentificacaoWorkspace; ambiente: Exclude<AmbienteApuracao, 'mock'>;
  ocupado: boolean; automatica: boolean;
  enviar: (b: { ativar: boolean; confirmation_cnpj_raiz?: string; confirmation_ambiente?: string }) => Promise<boolean>;
}> = ({ acao, fechar, ident, ambiente, ocupado, automatica, enviar }) => {
  const [ciente, setCiente] = useState(false);
  const raiz = ident.cnpj_raiz;
  const sair = () => {
    setCiente(false);
    fechar();
  };
  const ativar = acao === 'ativar';
  return (
    <Modal isOpen={acao !== null} onClose={sair} maxWidth="600px"
      title={ativar ? 'Ativar conexão real com a Receita Federal' : 'Desativar conexão real'}
      description={ativar
        ? `Ambiente ${NOME_AMBIENTE[ambiente]}. Depois de ativada, "Testar conexão" pede um token à Receita e "Consultar" solicita débitos ou créditos reais da CBS desta raiz.`
        : 'Testes e novas consultas deste workspace neste ambiente deixam de ser enviados à Receita. Os dados já recebidos ficam preservados.'}
      footer={<>
        <Button variant="ghost" onClick={sair}>Voltar</Button>
        <Button variant={ativar ? 'primary' : 'danger'} isLoading={ocupado}
          disabled={ativar && (!ciente || automatica)}
          onClick={async () => {
            const ok = await enviar(ativar
              ? { ativar: true, confirmation_cnpj_raiz: raiz, confirmation_ambiente: ambiente }
              : { ativar: false });
            if (ok) sair();
          }}>{ativar ? 'Ativar' : 'Desativar'}</Button>
      </>}>
      {ativar ? (
        <div className="pf-stack" style={{ gap: '0.75rem' }}>
          <ul style={{ margin: 0, paddingLeft: '1.25rem', fontSize: '0.875rem' }}>
            <li>Ativar não autentica nem consulta: nada é enviado agora.</li>
            <li>Cada solicitação consome a cota da Receita (4 por API por dia) e o arquivo fica disponível por 48 horas.</li>
            <li>Só débitos e créditos da CBS. Guias, pagamentos, recolhimentos e IBS continuam indisponíveis.</li>
          </ul>
          {automatica && (
            <Notice variant="warning" title="Consulta automática ligada">Desligue a consulta automática antes: a primeira consulta real deve ser pedida na tela.</Notice>
          )}
          <Identificacao ident={ident} ambiente={ambiente} />
          <label className="pf-check">
            <input type="checkbox" checked={ciente} onChange={(e) => setCiente(e.target.checked)} />
            <span>Confirmo ativar a conexão real em <strong>{NOME_AMBIENTE[ambiente]}</strong> para {ident.nome}, raiz {raiz}.</span>
          </label>
        </div>
      ) : (
        <p style={{ fontSize: '0.875rem', margin: 0 }}>
          Nada mais é enviado, nem o acompanhamento de uma consulta já solicitada: ela fica aguardando. Se a conexão for reativada
          em até 48 horas, o resultado ainda pode ser baixado sem nova solicitação.
        </p>
      )}
    </Modal>
  );
};

/** Cadastrar/substituir: empresa, CNPJ, raiz e ambiente vêm do workspace selecionado (mostrados, não digitados). A raiz
 *  segue junto e o servidor confere com o workspace da rota; os campos secretos são limpos ao fechar e ao trocar de
 *  workspace (a seção é recriada por workspace). Salvar só cifra e guarda: não testa nem consulta. */
const FormCredencial: React.FC<{
  aberto: boolean; fechar: () => void; ident: IdentificacaoWorkspace; substituir: boolean; ambiente: AmbienteApuracao; ocupado: boolean;
  certificado: ConferenciaCertificado;
  salvar: (b: { client_id: string; client_secret: string; confirmation_cnpj_raiz: string; nome: string | null; validade: string | null }) => Promise<boolean>;
}> = ({ aberto, fechar, ident, substituir, ambiente, ocupado, certificado, salvar }) => {
  const [nome, setNome] = useState('');
  const [cid, setCid] = useState('');
  const [seg, setSeg] = useState('');
  const [validade, setValidade] = useState('');
  const [ciente, setCiente] = useState(false);
  const raiz = ident.cnpj_raiz;
  const limpar = () => {
    setNome('');
    setCid('');
    setSeg('');
    setValidade('');
    setCiente(false);
  };
  const sair = () => {
    limpar();
    fechar();
  };
  const validadeOk = !validade || validade >= hojeIso();
  return (
    <Modal isOpen={aberto} onClose={sair} title={substituir ? 'Substituir credencial CBS' : 'Cadastrar credencial CBS'} maxWidth="600px"
      description={`Ambiente ${NOME_AMBIENTE[ambiente]}. Informe o client_id e o client_secret entregues pelo portal da Receita Federal (modalidade "Chaves Secretas"). O CTRL nunca pede senha gov.br.`}
      footer={<>
        <Button variant="ghost" onClick={sair}>Cancelar</Button>
        <Button disabled={!cid.trim() || !seg || !ciente || !validadeOk} isLoading={ocupado} onClick={async () => {
          if (await salvar({ client_id: cid.trim(), client_secret: seg, confirmation_cnpj_raiz: raiz,
            nome: nome.trim() || null, validade: validade || null })) sair();
        }}>{substituir ? 'Substituir' : 'Cadastrar'}</Button>
      </>}>
      <form className="pf-stack" style={{ gap: '0.75rem' }} autoComplete="off" onSubmit={(e) => e.preventDefault()}>
        <Identificacao ident={ident} ambiente={ambiente} />
        {certificado === 'DIVERGENTE' && (
          <Notice variant="warning" title="Certificado de outra raiz">
            O certificado ativo deste workspace é de outra raiz. Confira se o workspace selecionado é a empresa da credencial.
          </Notice>
        )}
        <Input label="Nome de identificação (opcional)" value={nome} onChange={(e) => setNome(e.target.value)} maxLength={80}
          helperText="Só para reconhecer a credencial no CTRL. Não coloque segredos aqui." />
        <Input label="client_id" value={cid} onChange={(e) => setCid(e.target.value)} autoComplete="off" maxLength={200} spellCheck={false} />
        <Input label="client_secret" type="password" value={seg} onChange={(e) => setSeg(e.target.value)} autoComplete="new-password" maxLength={500}
          helperText="Enviado só ao servidor e cifrado no cofre. Depois de salvo não é exibido de volta." />
        <Input label="Validade informada pelo portal (opcional)" type="date" value={validade} min={hojeIso()} onChange={(e) => setValidade(e.target.value)}
          error={validadeOk ? undefined : 'A validade não pode estar no passado.'}
          helperText="Deixe em branco se o portal não informar." />
        <label className="pf-check">
          <input type="checkbox" checked={ciente} onChange={(e) => setCiente(e.target.checked)} />
          <span>Confirmo que esta credencial foi gerada no portal para a raiz <strong>{raiz}</strong> ({ident.nome}) e será guardada
            em <strong>{NOME_AMBIENTE[ambiente]}</strong>. Salvar não testa a conexão nem consulta a Receita.</span>
        </label>
        {substituir && <Notice variant="info">A credencial atual será substituída e o resultado do último teste será descartado.</Notice>}
      </form>
    </Modal>
  );
};

const FormMeta: React.FC<{
  aberto: boolean; fechar: () => void; modulo: ModuloApuracao; ocupado: boolean;
  salvar: (b: { nome: string | null; validade: string | null; version: number }) => Promise<boolean>;
}> = ({ aberto, fechar, modulo, ocupado, salvar }) => {
  const [nome, setNome] = useState(modulo.credencial?.nome || '');
  const [validade, setValidade] = useState(modulo.credencial?.validade?.validade || '');
  useEffect(() => {
    if (aberto) {
      setNome(modulo.credencial?.nome || '');
      setValidade(modulo.credencial?.validade?.validade || '');
    }
  }, [aberto, modulo.credencial?.nome, modulo.credencial?.validade?.validade]);
  const validadeOk = !validade || validade >= hojeIso();
  return (
    <Modal isOpen={aberto} onClose={fechar} title="Editar nome e validade" description="O segredo não muda. Para trocar a credencial, use Substituir."
      footer={<>
        <Button variant="ghost" onClick={fechar}>Cancelar</Button>
        <Button disabled={!validadeOk} isLoading={ocupado} onClick={async () => {
          if (await salvar({ nome: nome.trim() || null, validade: validade || null, version: modulo.version })) fechar();
        }}>Salvar</Button>
      </>}>
      <div className="pf-stack" style={{ gap: '0.75rem' }}>
        <Input label="Nome de identificação" value={nome} onChange={(e) => setNome(e.target.value)} maxLength={80} />
        <Input label="Validade informada pelo portal" type="date" value={validade} min={hojeIso()} onChange={(e) => setValidade(e.target.value)}
          error={validadeOk ? undefined : 'A validade não pode estar no passado.'} helperText="Deixe em branco se o portal não informar." />
      </div>
    </Modal>
  );
};
