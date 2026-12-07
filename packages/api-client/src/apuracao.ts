/**
 * Apuração assistida IBS/CBS (cliente do painel). Configuração, cofre e vínculo à raiz ficam no core; consultas,
 * registros, conciliação, importação IBS e exportações na fiscal-api. Nada aqui é apuração oficial. Conexão real:
 * só a consulta de débitos e créditos da CBS em Produção, liberada na instalação E ativada explicitamente em cada
 * workspace (definirConexaoReal); pagamentos, recolhimentos, guias e IBS por API continuam indisponíveis.
 */
import type { DownloadTicket, JobStatusResponse } from './types.js';
import { submeterTicket } from './client.js';

export type AmbienteApuracao = 'mock' | 'restricted' | 'production';
export type OrgaoApuracao = 'CBS' | 'IBS';
export type ApiCbs = 'debitos' | 'creditos';
/** Pagamentos e recolhimentos: documentados pela RFB, liberação não confirmada (só o ambiente Simulação responde). */
export type ApiPagamento = 'pagamentos' | 'recolhimentos';
export type ApiConsulta = ApiCbs | ApiPagamento;
export type TerceirosConsomem = 'NAO_INFORMADO' | 'NAO_CONSOMEM' | 'CONSOMEM';

export interface BloqueioApuracao { code: string; message: string; escopo: string }

export type SituacaoValidade = 'NAO_INFORMADA' | 'VIGENTE' | 'VENCE_EM_BREVE' | 'VENCIDA';

/** Último teste de conexão DA CREDENCIAL ATUAL (trocar a credencial descarta o resultado). Nunca traz token. */
export interface ValidacaoCredencial { resultado: 'VALIDADA' | 'RECUSADA'; em: string; codigo: string | null; mensagem: string | null }

/** Só metadados: o client_id e o segredo nunca voltam do servidor. "presente" = Credencial cadastrada (não validada). */
export interface CredencialMeta {
  presente: boolean;
  impressao: string | null;
  kid: string | null;
  atualizada_em: string | null;
  nome?: string | null;
  raiz?: string | null;
  validade?: { validade: string | null; situacao: SituacaoValidade; dias: number | null };
  validacao?: ValidacaoCredencial | null;
}

export interface PortalCredencial { titulo: string; urls: string[]; api: string; orientacao: string[]; fonte: string }

export interface TesteCredencial {
  resultado: 'VALIDADA' | 'RECUSADA';
  mensagem: string;
  codigo: string | null;
  em: string;
  token_reaproveitado: boolean;
  token_obtido_em: string | null;
  config: ConfigApuracao;
}

export type SituacaoConsultaConexao = 'SEM_CREDENCIAL' | 'SEM_CONSULTA' | 'AUTORIZADA' | 'RECUSADA';

/** Estados 4 e 5: só o que o órgão respondeu a consultas reais da credencial atual. */
export interface ConexaoCbs {
  ambiente: AmbienteApuracao;
  credencial_desde: string | null;
  consulta: { situacao: SituacaoConsultaConexao; em: string | null; api: string | null; codigo: string | null; mensagem: string | null };
  sincronizacao: { situacao: 'SEM_CREDENCIAL' | 'SEM_SINCRONIZACAO' | 'CONCLUIDA'; em: string | null; api: string | null };
}

/** Ativação EXPLÍCITA da conexão real (CBS fora da Simulação). Nasce desativada; ativar não consulta nada. */
export interface ConexaoRealCbs { ativa: boolean; ativada_em: string | null; ativada_por: string | null }

export interface ModuloApuracao {
  orgao: OrgaoApuracao;
  orgao_nome: string;
  ambiente: AmbienteApuracao;
  ambiente_nome: string;
  habilitado: boolean;
  consulta_automatica: boolean;
  terceiros_consomem: TerceirosConsomem;
  version: number;
  credencial: CredencialMeta | null;
  importacao_arquivo: boolean;
  pronto_para_consultar: boolean;
  bloqueios: BloqueioApuracao[];
  /** Só CBS em Produção restrita e Produção (ausente na Simulação e no IBS). */
  conexao_real?: ConexaoRealCbs;
}

export interface VinculoRaiz {
  id: string;
  company_id: string;
  cnpj: string;
  cnpj_raiz: string;
  ambiente: AmbienteApuracao;
  status: 'PENDENTE' | 'ATIVO' | 'RECUSADO' | 'REVOGADO' | 'CANCELADO';
  solicitado_por: string | null;
  solicitado_em: string;
  decidido_por: string | null;
  decidido_em: string | null;
  motivo: string | null;
}

export interface FuncaoDesabilitada { funcao: string; titulo: string; motivo: string }

/** Identificação do workspace carregada pelo servidor (a tela não pede para redigitar nada disso). */
export interface IdentificacaoWorkspace {
  /** Nome de exibição do workspace (a razão social quando não há). */
  nome: string;
  razao_social: string;
  cnpj: string;
  cnpj_raiz: string;
  /** MATRIZ = ordem do estabelecimento 0001 no CNPJ. */
  estabelecimento: 'MATRIZ' | 'FILIAL';
}

/** Vínculo vigente da MESMA raiz em OUTRO workspace (só CNPJ e situação; nada da credencial de lá). */
export interface VinculoDeOutroWorkspace {
  cnpj: string;
  estabelecimento: 'MATRIZ' | 'FILIAL';
  status: 'PENDENTE' | 'ATIVO' | string;
}

export interface ConfigApuracao {
  company_id: string;
  cnpj: string;
  cnpj_raiz: string;
  workspace_status: string | null;
  /** Ausente em instalações anteriores a esta versão. */
  workspace?: IdentificacaoWorkspace;
  modulos: ModuloApuracao[];
  vinculos: Record<AmbienteApuracao, VinculoRaiz | null>;
  vinculos_de_outro_workspace?: Record<AmbienteApuracao, VinculoDeOutroWorkspace | null>;
  historico_vinculos: VinculoRaiz[];
  /** Estado do conector desta instalação; cofre_disponivel = o cofre tem chave (nunca a chave nem o identificador). */
  conector: { configurado?: boolean; disponivel?: boolean; cofre_disponivel?: boolean } | null;
  funcoes_desabilitadas: FuncaoDesabilitada[];
  portal_credencial?: PortalCredencial;
  aviso: string;
}

export interface ModuloInterno {
  orgao: OrgaoApuracao;
  ambiente: AmbienteApuracao;
  habilitado: boolean;
  consulta_automatica: boolean;
  bloqueios: string[];
  [k: string]: unknown;
}

export interface Lacuna { de: string | null; ate: string | null; motivo: string; texto: string; inferido: boolean; previsao?: boolean }

export interface CoberturaApi {
  estado: 'NAO_HABILITADA' | 'NAO_CONSULTADA' | 'AGUARDANDO' | 'COM_LACUNA' | 'SEM_REGISTROS' | 'COM_REGISTROS';
  carga_parcial: boolean;
  desde: string | null;
  ate: string | null;
  ultima_sincronizacao: string | null;
  cobertos: Array<{ de: string; ate: string; solicitacao_id: string }>;
  lacunas: Lacuna[];
  aguardando_carga: Array<{ de: string | null; ate: string | null; solicitacao_id: string }>;
  ultima_solicitacao: { id: string; status: string; codigo: string | null; mensagem: string | null; created_at: string } | null;
}

export interface Solicitacao {
  id: string;
  api: ApiConsulta;
  ambiente: AmbienteApuracao;
  origem: 'MANUAL' | 'AUTOMATICA';
  status: string;
  status_nome: string;
  tiquete: string | null;
  simulado: boolean | null;
  codigo: string | null;
  mensagem: string | null;
  verificacoes: number;
  cota: { dia: string | null; slot: number | null };
  solicitado_em: string | null;
  concluido_em: string | null;
  proxima_em: string | null;
  arquivo_id: string | null;
  created_at: string;
  finished_at: string | null;
}

/** Saldos IBS = soma das linhas VALIDO; valores null quando nada foi somado (nunca "0" presumido). */
export interface TotaisIbs {
  lancamentos_somados: number;
  operacoes: number;
  fora_dos_totais: Record<string, number>;
  valores: Record<string, string | null>;
  pendencias_contrato: string[];
}

export interface EstadoApuracao {
  ambiente: AmbienteApuracao;
  cnpj_raiz: string;
  modulos: { CBS: ModuloInterno; IBS: ModuloInterno };
  cobertura: { ambiente: string; apis: Record<ApiCbs, CoberturaApi>; inferido: boolean; aviso: string };
  cota: { dia: string; limite_por_api: number; usadas: Partial<Record<ApiConsulta, number>> & Record<ApiCbs, number>;
    restantes: Partial<Record<ApiConsulta, number>> & Record<ApiCbs, number> };
  ultimas_solicitacoes: Solicitacao[];
  periodos: string[];
  ibs: TotaisIbs;
  pode_consultar: boolean;
  pode_importar_ibs: boolean;
  pode_exportar: boolean;
  tabelas: { documentos: Record<string, string>; origens: Record<string, string> };
}

export interface RegistroCbs {
  id: string;
  api: ApiCbs;
  pa: string;
  origem: number;
  documento: number;
  documento_nome: string | null;
  chave: string;
  emissao: string | null;
  registro: string | null;
  atualizacao: string | null;
  situacao: 'ATUAL' | 'CONFLITO' | 'AMBIGUO';
  zeros_por_regra: string[];
  arquivo_id: string;
  valores: Record<string, string | null>;
}

export interface Pagina<T> { items: T[]; total: number; page: number; page_size: number }

export interface RegistrosCbs extends Pagina<RegistroCbs> {
  totais: { api: ApiCbs; pa: string | null; registros_somados: number; fora_dos_totais: Record<string, number>;
    registros_com_zero_por_regra: number; valores: Record<string, string | null> };
  nota: string;
}

export interface PagamentoCbs {
  id: string;
  api: ApiPagamento;
  numero_darf: string;
  tipo: 1 | 2;
  tipo_nome: string | null;
  data_arrecadacao: string;
  sequencial: number;
  pa: string;
  vencimento: string;
  ni_adquirente: string | null;
  ni_contribuinte: string | null;
  ni_fornecedor: string | null;
  chave_dfe: string | null;
  principal: string | null;
  multa: string | null;
  juros: string | null;
  total: string | null;
  situacao: 'ATUAL' | 'CONFLITO' | 'AMBIGUO';
  arquivo_id: string;
  /** O contrato não informa: sempre null (nunca estimado). */
  alocado: null;
  saldo_nao_utilizado: null;
}

export interface TotaisPagamentos {
  pa: string | null;
  fora_dos_totais: Record<string, number>;
  valores: { pcont: string | null; rad_recebido: string | null; rad_recolhido: string | null };
  itens: { pcont: number; rad_recebido: number; rad_recolhido: number };
  nao_informado: string[];
}

export interface PagamentosCbs extends Pagina<PagamentoCbs> {
  totais: TotaisPagamentos;
  somente_simulacao: boolean;
  liberacao: string;
  nao_informado: string[];
}

export interface RegistroDetalhe {
  registro: RegistroCbs;
  documento_ctrl: { id: string; numero: string | null; status: string; competencia: string | null; emissao: string | null; vcbs: string | null } | null;
  documento_ctrl_motivo: string | null;
  rad_vinculados: PagamentoCbs[];
  rad_vinculados_nota: string;
  nao_informado: string[];
}

export interface ResumoPeriodo {
  pa: string;
  ambiente: AmbienteApuracao;
  debitos: RegistrosCbs['totais'];
  creditos: RegistrosCbs['totais'];
  pagamentos: TotaisPagamentos;
  resultado_apuracao: { valor: null; situacao: 'NAO_INFORMADO'; motivo: string };
  avisos: string[];
}

export interface VersaoRegistro {
  id: string;
  resultado: string;
  atual: boolean;
  conflito: boolean;
  conteudo: unknown;
  posicao: number;
  arquivo: { id: string; sha256: string; recebido_em: string } | null;
}

export type SituacaoConciliacao = 'CASADO' | 'DIVERGENTE' | 'SO_NO_OFICIAL' | 'SO_NO_CTRL' | 'AGUARDANDO_CARGA' | 'AMBIGUO';

export interface LinhaConciliacao {
  chave: string;
  situacao: SituacaoConciliacao;
  motivo: string | null;
  diferenca?: string;
  documento: { id: string; numero: string | null; status: string; competencia: string | null; emissao: string | null; vcbs: string | null } | null;
  rtc: { situacao: string; valor: null; texto: string };
  oficial: { id: string; documento: number; apurado: string; saldo: string | null; atualizacao: string | null }
    | Array<{ id: string; situacao: string; documento: number; apurado: string | null }> | null;
  eventos: Array<{ origem: number; pa: string; apurado: string | null; situacao: string }>;
}

export interface Conciliacao {
  api: ApiCbs;
  pa: string;
  ambiente: string;
  total: number;
  pagina: number;
  tamanho: number;
  contagem: Partial<Record<SituacaoConciliacao, number>>;
  itens: LinhaConciliacao[];
  colunas: string[];
  rtc: { situacao: string; texto: string };
  [k: string]: unknown;
}

export interface ArquivoApuracao {
  id: string;
  orgao: OrgaoApuracao;
  api: string | null;
  origem: string;
  nome: string | null;
  sha256: string;
  tamanho: number;
  simulado: boolean;
  contrato: string | null;
  gerado_em: string | null;
  tipo_solicitacao: string | null;
  periodo_inicio: string | null;
  periodo_fim: string | null;
  status: 'INTEGRADO' | 'REJEITADO' | string;
  resumo: Record<string, number> | null;
  erros: Array<{ codigo?: string; code?: string; mensagem?: string; message?: string }> | null;
  recebido_em: string;
  solicitacao_id: string | null;
  novo?: boolean;
  pendencias_contrato?: string[];
}

export interface LancamentoIbs {
  id: string;
  operacao_id: number;
  lancamento_id: number;
  papel: 'FORNECEDOR' | 'ADQUIRENTE' | 'AMBOS' | string;
  chave_acesso: string;
  cnpj_fornecedor: string;
  cnpj_adquirente: string | null;
  dth_emissao: string | null;
  dth_lancto: string | null;
  mov: string | null;
  situacao: 'VALIDO' | 'CONFLITO' | 'AMBIGUO' | 'INVALIDO';
  zeros_por_regra: string[];
  arquivo_id: string;
  valores: Record<string, string | null>;
}

export interface DecisaoVinculo {
  decisao: 'APROVAR' | 'RECUSAR' | 'REVOGAR';
  motivo?: string | null;
  confirmation_cnpj_raiz: string;
  confirmation_ambiente: AmbienteApuracao;
}

export interface VinculoAdmin extends VinculoRaiz {
  company_name: string;
  solicitante: { id: string | null; name: string | null; email: string | null };
}

type CoreCall = <T>(path: string, options?: RequestInit) => Promise<T>;
type FiscalCall = <T>(companyId: string, path: string, options?: RequestInit) => Promise<T>;

const qs = (p: Record<string, string | number | null | undefined>) => {
  const q = new URLSearchParams();
  for (const [k, v] of Object.entries(p)) if (v !== null && v !== undefined && v !== '') q.set(k, String(v));
  const s = q.toString();
  return s ? `?${s}` : '';
};

const json = (method: string, body: unknown): RequestInit => ({ method, body: JSON.stringify(body) });

export class ApuracaoApi {
  constructor(private core: CoreCall, private fiscal: FiscalCall) {}

  // ---------------------------------------------------------------- core: configuração, cofre e vínculo
  getConfig(companyId: string): Promise<ConfigApuracao> {
    return this.core(`/companies/${companyId}/apuracao/config`);
  }

  salvarModulo(companyId: string, orgao: OrgaoApuracao, ambiente: AmbienteApuracao,
    body: { habilitado: boolean; consulta_automatica: boolean; terceiros_consomem: TerceirosConsomem; version: number }): Promise<ConfigApuracao> {
    return this.core(`/companies/${companyId}/apuracao/modulos/${orgao}/${ambiente}`, json('PUT', body));
  }

  /** Só escrita: o segredo vai ao conector, que devolve o envelope cifrado; a tela nunca relê o segredo.
   *  Salvar não testa a conexão nem inicia sincronização. */
  salvarCredencial(companyId: string, ambiente: AmbienteApuracao,
    body: { client_id: string; client_secret: string; confirmation_cnpj_raiz: string; nome?: string | null; validade?: string | null }): Promise<ConfigApuracao> {
    return this.core(`/companies/${companyId}/apuracao/modulos/CBS/${ambiente}/credencial`, json('PUT', body));
  }

  /** Só nome e validade informada (o segredo não muda). */
  atualizarCredencial(companyId: string, ambiente: AmbienteApuracao,
    body: { nome?: string | null; validade?: string | null; version: number }): Promise<ConfigApuracao> {
    return this.core(`/companies/${companyId}/apuracao/modulos/CBS/${ambiente}/credencial`, json('PATCH', body));
  }

  /** Testar conexão: o servidor obtém/reaproveita o token; nada de token chega aqui. Não consome a cota. */
  testarCredencial(companyId: string, ambiente: AmbienteApuracao): Promise<TesteCredencial> {
    return this.core(`/companies/${companyId}/apuracao/modulos/CBS/${ambiente}/credencial/testar`, { method: 'POST' });
  }

  /** Ativa (confirmação da raiz e do ambiente; consulta automática desligada) ou desativa a conexão real com a
   *  Receita Federal neste workspace e ambiente. Ativar não autentica nem consulta; desativar vale na hora. */
  definirConexaoReal(companyId: string, ambiente: Exclude<AmbienteApuracao, 'mock'>,
    body: { ativar: boolean; version: number; confirmation_cnpj_raiz?: string; confirmation_ambiente?: string }): Promise<ConfigApuracao> {
    return this.core(`/companies/${companyId}/apuracao/modulos/CBS/${ambiente}/conexao-real`, json('PUT', body));
  }

  removerCredencial(companyId: string, ambiente: AmbienteApuracao): Promise<ConfigApuracao> {
    return this.core(`/companies/${companyId}/apuracao/modulos/CBS/${ambiente}/credencial`, { method: 'DELETE' });
  }

  pedirVinculo(companyId: string, ambiente: AmbienteApuracao,
    confirmation: { company_id: string; cnpj: string; cnpj_raiz: string }): Promise<VinculoRaiz> {
    return this.core(`/companies/${companyId}/apuracao/vinculos`, json('POST', { ambiente, confirmation }));
  }

  encerrarVinculo(companyId: string, vinculoId: string, motivo: string): Promise<VinculoRaiz> {
    return this.core(`/companies/${companyId}/apuracao/vinculos/${vinculoId}/encerrar`, json('POST', { motivo }));
  }

  listarVinculosAdmin(status?: string): Promise<VinculoAdmin[]> {
    return this.core(`/admin/apuracao/vinculos${qs({ status })}`);
  }

  decidirVinculo(vinculoId: string, body: DecisaoVinculo): Promise<VinculoRaiz> {
    return this.core(`/admin/apuracao/vinculos/${vinculoId}/decisao`, json('POST', body));
  }

  // ---------------------------------------------------------------- fiscal-api: consultas e dados
  getEstado(companyId: string, ambiente?: AmbienteApuracao): Promise<EstadoApuracao> {
    return this.fiscal(companyId, `/apuracao/estado${qs({ ambiente })}`);
  }

  consultarCbs(companyId: string, api: ApiConsulta, ambiente: AmbienteApuracao, idempotencyKey: string): Promise<Solicitacao> {
    return this.fiscal(companyId, '/apuracao/cbs/consultas', {
      ...json('POST', { api, ambiente }), headers: { 'Idempotency-Key': idempotencyKey },
    });
  }

  listarSolicitacoes(companyId: string, f: { ambiente?: AmbienteApuracao; api?: ApiConsulta; page?: number; page_size?: number } = {}): Promise<Pagina<Solicitacao>> {
    return this.fiscal(companyId, `/apuracao/cbs/solicitacoes${qs(f)}`);
  }

  listarRegistros(companyId: string, f: { api: ApiCbs; ambiente?: AmbienteApuracao; pa?: string; situacao?: string; chave?: string; page?: number; page_size?: number }): Promise<RegistrosCbs> {
    return this.fiscal(companyId, `/apuracao/cbs/registros${qs(f)}`);
  }

  conexaoCbs(companyId: string, ambiente: AmbienteApuracao): Promise<ConexaoCbs> {
    return this.fiscal(companyId, `/apuracao/cbs/conexao${qs({ ambiente })}`);
  }

  registroDetalhe(companyId: string, registroId: string): Promise<RegistroDetalhe> {
    return this.fiscal(companyId, `/apuracao/cbs/registros/${registroId}`);
  }

  listarPagamentos(companyId: string, f: { api: ApiPagamento; ambiente?: AmbienteApuracao; pa?: string; tipo?: number; chave?: string; page?: number; page_size?: number }): Promise<PagamentosCbs> {
    return this.fiscal(companyId, `/apuracao/cbs/pagamentos${qs(f)}`);
  }

  resumo(companyId: string, pa: string, ambiente?: AmbienteApuracao): Promise<ResumoPeriodo> {
    return this.fiscal(companyId, `/apuracao/cbs/resumo${qs({ pa, ambiente })}`);
  }

  versoesRegistro(companyId: string, registroId: string): Promise<{ registro: RegistroCbs; versoes: VersaoRegistro[] }> {
    return this.fiscal(companyId, `/apuracao/cbs/registros/${registroId}/versoes`);
  }

  conciliacao(companyId: string, f: { pa: string; api: ApiCbs; ambiente?: AmbienteApuracao; situacao?: string; page?: number; page_size?: number }): Promise<Conciliacao> {
    return this.fiscal(companyId, `/apuracao/conciliacao${qs(f)}`);
  }

  listarArquivos(companyId: string, f: { ambiente?: AmbienteApuracao; orgao?: OrgaoApuracao; page?: number; page_size?: number } = {}): Promise<Pagina<ArquivoApuracao>> {
    return this.fiscal(companyId, `/apuracao/arquivos${qs(f)}`);
  }

  importarIbs(companyId: string, arquivo: File, ambiente: AmbienteApuracao): Promise<ArquivoApuracao> {
    const form = new FormData();
    form.append('arquivo', arquivo);
    form.append('ambiente', ambiente);
    return this.fiscal(companyId, '/apuracao/ibs/arquivos', { method: 'POST', body: form });
  }

  listarLancamentosIbs(companyId: string, f: { ambiente?: AmbienteApuracao; operacao_id?: number; situacao?: string; chave?: string; page?: number; page_size?: number } = {}): Promise<Pagina<LancamentoIbs> & { totais: TotaisIbs }> {
    return this.fiscal(companyId, `/apuracao/ibs/lancamentos${qs(f)}`);
  }

  exportar(companyId: string, body: { ambiente: AmbienteApuracao; formato: 'xlsx' | 'pdf'; pa?: string | null }): Promise<{ job_id: string; status: 'QUEUED' }> {
    return this.fiscal(companyId, '/apuracao/exportacoes', json('POST', body));
  }

  situacaoExportacao(companyId: string, jobId: string): Promise<JobStatusResponse> {
    return this.fiscal(companyId, `/apuracao/exportacoes/${jobId}`);
  }

  async baixarExportacao(companyId: string, jobId: string): Promise<void> {
    const t = await this.fiscal<DownloadTicket>(companyId, `/apuracao/exportacoes/${jobId}/download-ticket`, { method: 'POST' });
    submeterTicket(t);
  }
}

// ------------------------------------------------------------------------- rótulos e regras de exibição (puras)
export const NOME_AMBIENTE: Record<AmbienteApuracao, string> = {
  mock: 'Simulação', restricted: 'Produção restrita', production: 'Produção',
};

export const NOME_ESTADO_COBERTURA: Record<CoberturaApi['estado'], string> = {
  NAO_HABILITADA: 'Não habilitada',
  NAO_CONSULTADA: 'Ainda não consultada',
  AGUARDANDO: 'Aguardando a primeira carga',
  COM_LACUNA: 'Carga com lacunas',
  SEM_REGISTROS: 'Consultada, sem registros',
  COM_REGISTROS: 'Consultada, com registros',
};

export const NOME_SITUACAO_CONCILIACAO: Record<SituacaoConciliacao, string> = {
  CASADO: 'Casado',
  DIVERGENTE: 'Divergente',
  SO_NO_OFICIAL: 'Só na apuração oficial',
  SO_NO_CTRL: 'Só no CTRL Fiscal',
  AGUARDANDO_CARGA: 'Aguardando carga',
  AMBIGUO: 'Ambíguo',
};

/** Valor monetário vindo do backend como texto decimal ("1234.50"). null = não carregado (nunca exibido como 0). */
export function formatarValorApuracao(v: string | null | undefined): string {
  if (v === null || v === undefined || v === '') return '—';
  const n = Number(v);
  if (!Number.isFinite(n)) return v;
  return n.toLocaleString('pt-BR', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
}

/** O selo "carga parcial" aparece sempre que alguma API habilitada não está completamente carregada. */
export function cargaParcial(e: Pick<EstadoApuracao, 'cobertura'> | null | undefined): boolean {
  if (!e) return true;
  return Object.values(e.cobertura.apis).some((a) => a.carga_parcial);
}

/** Texto curto do porquê um módulo não consulta (primeiro bloqueio), ou null se está pronto. */
export function motivoBloqueio(m: Pick<ModuloApuracao, 'bloqueios'> | null | undefined): string | null {
  if (!m) return 'Configuração indisponível.';
  return m.bloqueios.length ? m.bloqueios[0].message : null;
}
