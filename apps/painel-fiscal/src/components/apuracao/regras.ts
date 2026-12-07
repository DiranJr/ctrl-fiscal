// Regras de exibição da Apuração assistida (puras, testadas em test/apuracao.test.ts). Ocultar é cosmético: o
// backend confere cada permissão e cada bloqueio de novo.
import type {
  AmbienteApuracao, CertificateStatus, CoberturaApi, ConexaoCbs, ModuloApuracao, SituacaoConciliacao,
} from '@ctrl-fiscal/api-client';

export const PERMISSOES_APURACAO = ['apuracao_config', 'apuracao_view', 'apuracao_export'] as const;

export type AbaApuracao = 'cobertura' | 'debitos' | 'creditos' | 'pagamentos' | 'conciliacao' | 'sincronizacoes' | 'ibs' | 'configuracao' | 'exportar';

export const ROTULO_ABA: Record<AbaApuracao, string> = {
  cobertura: 'Cobertura',
  debitos: 'Débitos CBS',
  creditos: 'Créditos CBS',
  pagamentos: 'Pagamentos CBS',
  conciliacao: 'Conciliação',
  sincronizacoes: 'Sincronizações',
  ibs: 'IBS (arquivo)',
  configuracao: 'Configuração',
  exportar: 'Exportar',
};

const tem = (perms: readonly string[] | null | undefined, p: string) => !!perms?.includes(p);

/** O menu "Apuração IBS/CBS" só aparece para quem tem alguma permissão da apuração no workspace. */
export function podeVerApuracao(perms: readonly string[] | null | undefined): boolean {
  return PERMISSOES_APURACAO.some((p) => tem(perms, p));
}

/** Abas por permissão. Dados (cobertura, registros, conciliação, sincronizações, IBS) exigem apuracao_view ou
 *  apuracao_config; Configuração aparece para os dois (só apuracao_config altera); Exportar só com apuracao_export. */
export function abasVisiveis(perms: readonly string[] | null | undefined): AbaApuracao[] {
  const ver = tem(perms, 'apuracao_view') || tem(perms, 'apuracao_config');
  const abas: AbaApuracao[] = [];
  if (ver) abas.push('cobertura', 'debitos', 'creditos', 'pagamentos', 'conciliacao', 'sincronizacoes', 'ibs', 'configuracao');
  if (tem(perms, 'apuracao_export')) abas.push('exportar');
  return abas;
}

export function podeConfigurar(perms: readonly string[] | null | undefined): boolean {
  return tem(perms, 'apuracao_config');
}

/** Pedir vínculo à raiz exige, além de apuracao_config, ser admin do workspace (o backend confere os dois). */
export function podePedirVinculo(perms: readonly string[] | null | undefined): boolean {
  return tem(perms, 'apuracao_config') && tem(perms, 'admin');
}

/** Raiz digitada na confirmação: só dígitos/letras, maiúsculas, comparação exata com os 8 primeiros caracteres. */
export function normalizarRaiz(v: string): string {
  return (v || '').replace(/[^0-9A-Za-z]/g, '').toUpperCase();
}

export function confirmacaoRaizOk(digitado: string, raiz: string): boolean {
  const d = normalizarRaiz(digitado);
  return d.length === 8 && d === normalizarRaiz(raiz);
}

/** Mensagem mostrada no lugar do botão "Consultar" quando a consulta não pode ser feita. null = pode consultar. */
export function motivoNaoConsultar(modulo: Pick<ModuloApuracao, 'bloqueios' | 'pronto_para_consultar'> | null | undefined,
  perms: readonly string[] | null | undefined, restantes: number | undefined): string | null {
  if (!podeConfigurar(perms)) return 'Sua conta não tem a permissão "Configurar apuração" neste workspace.';
  if (!modulo) return 'Configuração da apuração indisponível.';
  if (modulo.bloqueios.length) return modulo.bloqueios.map((b) => b.message).join(' ');
  if (restantes !== undefined && restantes <= 0) return 'As 4 consultas de hoje para esta API já foram usadas.';
  return null;
}

/** Tom do selo por estado da cobertura (texto sempre acompanha: a cor nunca é a única informação). */
export function tomCobertura(estado: CoberturaApi['estado']): 'AUTHORIZED' | 'PROCESSING' | 'WARNING' | 'DRAFT' {
  if (estado === 'COM_REGISTROS' || estado === 'SEM_REGISTROS') return 'AUTHORIZED';
  if (estado === 'AGUARDANDO') return 'PROCESSING';
  if (estado === 'COM_LACUNA') return 'WARNING';
  return 'DRAFT';
}

export function tomConciliacao(s: SituacaoConciliacao): 'AUTHORIZED' | 'REJECTED' | 'PROCESSING' | 'WARNING' | 'INFO' {
  if (s === 'CASADO') return 'AUTHORIZED';
  if (s === 'DIVERGENTE' || s === 'AMBIGUO') return 'REJECTED';
  if (s === 'AGUARDANDO_CARGA') return 'PROCESSING';
  if (s === 'SO_NO_CTRL') return 'WARNING';
  return 'INFO';
}

/** Período AAAA-MM válido (o backend confere de novo). */
export function paValido(pa: string): boolean {
  return /^[0-9]{4}-(0[1-9]|1[0-2])$/.test(pa);
}

/** Rótulo de um campo de valor do contrato: "pgto_antecipado" -> "Pgto antecipado". */
export function rotuloCampo(c: string): string {
  const t = c.replace(/_/g, ' ').toLowerCase();
  return t.charAt(0).toUpperCase() + t.slice(1);
}

/** Cadastrar, trocar, remover e testar a credencial CBS: admin do workspace E "Configurar apuração" (o core confere). */
export function podeAdministrarCredencial(perms: readonly string[] | null | undefined): boolean {
  return tem(perms, 'admin') && tem(perms, 'apuracao_config');
}

export type EstadoEtapa = 'OK' | 'PENDENTE' | 'FALHA' | 'ATENCAO' | 'BLOQUEADA' | 'NAO_SE_APLICA';
export type EtapaConexao = 'modulo' | 'credencial' | 'conexao_real' | 'autenticacao' | 'sincronizacao';
export interface Etapa { etapa: EtapaConexao; titulo: string; estado: EstadoEtapa; texto: string }

/** Ações da credencial que dependem do conector (editar nome/validade e remover nunca dependem). */
export type AcaoCredencial = 'cadastrar' | 'testar';
// Cadastrar só CIFRA e guarda (não chama o órgão): depende apenas do conector e do cofre da instalação. Testar e
// consultar chamam o órgão: dependem também do contrato liberado (real) ou do governo simulado ligado (Simulação).
const BLOQUEIA_CADASTRO = ['CONECTOR_NAO_CONFIGURADO', 'CONECTOR_INDISPONIVEL', 'COFRE_INDISPONIVEL'];
// Do workspace, impedem o TESTE (ele fala com a Receita): a conexão real desativada e a raiz com OUTRO workspace (não
// gasta os tokens da mesma raiz). Módulo, vínculo ainda não pedido e terceiros não impedem.
const BLOQUEIA_TESTE_NO_WORKSPACE = ['CONEXAO_REAL_DESATIVADA', 'VINCULO_RAIZ_DE_OUTRO_WORKSPACE'];
// Ativar a conexão real: o servidor recusa com a raiz em outro workspace e em empresa de demonstração.
const BLOQUEIA_ATIVACAO = ['VINCULO_RAIZ_DE_OUTRO_WORKSPACE', 'DEMO_OFICIAL'];

/** Por que "Ativar conexão real" não pode ser usado agora. null = pode (a confirmação ainda é pedida). */
export function motivoNaoAtivar(modulo: Pick<ModuloApuracao, 'bloqueios' | 'consulta_automatica'> | null | undefined): string | null {
  if (!modulo) return 'Configuração da apuração indisponível.';
  const b = modulo.bloqueios.filter((x) => BLOQUEIA_ATIVACAO.includes(x.code)).map((x) => x.message);
  if (b.length) return b.join(' ');
  if (modulo.consulta_automatica) return 'Desligue a consulta automática antes: a primeira consulta real deve ser pedida na tela.';
  return null;
}

/** Por que a ação não pode ser feita AGORA (bloqueios da instalação ou do órgão, que não se resolvem no workspace, e
 *  a conexão real ainda não ativada). null = disponível. O cadastro existente é preservado em qualquer caso. */
export function motivoAcaoBloqueada(modulo: Pick<ModuloApuracao, 'bloqueios'> | null | undefined,
  acao: AcaoCredencial): string | null {
  const externos = (modulo?.bloqueios || []).filter((b) => b.escopo === 'instalacao' || b.escopo === 'orgao'
    || (acao === 'testar' && BLOQUEIA_TESTE_NO_WORKSPACE.includes(b.code)));
  const pesam = acao === 'cadastrar' ? externos.filter((b) => BLOQUEIA_CADASTRO.includes(b.code)) : externos;
  if (!pesam.length) return null;
  return Array.from(new Set(pesam.map((b) => b.message))).join(' ');
}

/** Os cinco estados da integração CBS, separados e nunca deduzidos um do outro: módulo habilitado não é credencial;
 *  credencial cadastrada não é conexão real; conexão real ativada não é autenticação validada; autenticação validada
 *  não é sincronização. "Bloqueada" = a instalação, o órgão ou a raiz com outro workspace impedem a etapa agora (o
 *  motivo vem no texto); o cadastro continua salvo. Em Simulação a conexão real não se aplica. */
export function etapasConexao(
  modulo: (Pick<ModuloApuracao, 'habilitado' | 'credencial'> & Partial<Pick<ModuloApuracao, 'bloqueios' | 'conexao_real' | 'ambiente'>>) | null | undefined,
  conexao: Pick<ConexaoCbs, 'consulta' | 'sincronizacao'> | null | undefined): Etapa[] {
  const cred = modulo?.credencial;
  const presente = !!cred?.presente;
  const validacao = presente ? cred?.validacao ?? null : null;
  const vencida = cred?.validade?.situacao === 'VENCIDA';
  const cons = presente ? conexao?.consulta : undefined;
  const sinc = presente ? conexao?.sincronizacao : undefined;
  const bloqueios = modulo?.bloqueios || [];
  const bloqueio = presente ? motivoAcaoBloqueada({ bloqueios }, 'testar') : null;
  const simulacao = modulo?.ambiente === 'mock';
  const real = modulo?.conexao_real;
  // Conexão real: bloqueios da instalação/órgão e a raiz com outro workspace pesam; a própria desativação não (é o estado).
  const impede = bloqueios.filter((b) => b.code !== 'CONEXAO_REAL_DESATIVADA'
    && (b.escopo === 'instalacao' || b.escopo === 'orgao' || b.code === 'VINCULO_RAIZ_DE_OUTRO_WORKSPACE'));
  const motivoReal = impede.length ? Array.from(new Set(impede.map((b) => b.message))).join(' ') : null;
  return [
    { etapa: 'modulo', titulo: 'Módulo habilitado',
      estado: modulo?.habilitado ? 'OK' : 'PENDENTE',
      texto: modulo?.habilitado ? 'Habilitado neste workspace e ambiente.' : 'Desabilitado neste workspace e ambiente.' },
    { etapa: 'credencial', titulo: 'Credencial cadastrada',
      estado: !presente ? 'PENDENTE' : vencida ? 'FALHA' : cred?.validade?.situacao === 'VENCE_EM_BREVE' ? 'ATENCAO' : 'OK',
      texto: !presente ? 'Nenhuma credencial cadastrada.'
        : vencida ? 'Credencial cadastrada, mas a validade informada já venceu.'
          : 'Credencial cadastrada (cifrada). Salvar não testa a conexão nem consulta.' },
    simulacao || !real
      ? { etapa: 'conexao_real', titulo: 'Conexão real habilitada', estado: 'NAO_SE_APLICA',
        texto: 'Simulação: governo simulado, nunca fala com a Receita Federal.' }
      : { etapa: 'conexao_real', titulo: 'Conexão real habilitada',
        estado: real.ativa ? (motivoReal ? 'BLOQUEADA' : 'OK') : motivoReal ? 'BLOQUEADA' : 'PENDENTE',
        texto: real.ativa
          ? (motivoReal ? `Ativada no workspace, mas impedida agora: ${motivoReal}` : 'Ativada neste workspace e ambiente (ação explícita do administrador).')
          : motivoReal ? `Indisponível agora: ${motivoReal}` : 'Desativada: nada é enviado à Receita até o administrador ativar.' },
    { etapa: 'autenticacao', titulo: 'Autenticação validada',
      estado: !validacao ? (bloqueio ? 'BLOQUEADA' : 'PENDENTE') : validacao.resultado === 'VALIDADA' ? 'OK' : 'FALHA',
      texto: !presente ? 'Depende da credencial.'
        : !validacao ? (bloqueio ? `Teste indisponível agora: ${bloqueio}` : 'Ainda não testada com esta credencial. Use "Testar conexão".')
          : validacao.resultado === 'VALIDADA' ? 'O órgão emitiu token para esta credencial.' : (validacao.mensagem || 'Autenticação recusada pelo órgão.') },
    { etapa: 'sincronizacao', titulo: 'Última sincronização',
      estado: sinc?.situacao === 'CONCLUIDA' ? 'OK' : cons?.situacao === 'RECUSADA' ? 'FALHA' : 'PENDENTE',
      texto: !presente ? 'Depende da credencial.'
        : sinc?.situacao === 'CONCLUIDA' ? `Arquivo do órgão recebido e processado${sinc.em ? ` em ${dataCurta(sinc.em)}` : ''}.`
          : cons?.situacao === 'RECUSADA' ? (cons.mensagem || 'O órgão recusou a consulta (sem autorização ou escopo).')
            : 'Nenhuma sincronização concluída com esta credencial. Salvar a credencial não sincroniza.' },
  ];
}

function dataCurta(iso: string): string {
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? iso : d.toLocaleString('pt-BR', { timeZone: 'America/Sao_Paulo', dateStyle: 'short', timeStyle: 'short' });
}

/** CNPJ com máscara (14 caracteres; alfanumérico aceito). Outro tamanho volta como veio. */
export function formatarCnpj(v: string | null | undefined): string {
  const s = (v || '').toUpperCase();
  return s.length === 14 ? `${s.slice(0, 2)}.${s.slice(2, 5)}.${s.slice(5, 8)}/${s.slice(8, 12)}-${s.slice(12)}` : s;
}

export function tipoEstabelecimento(cnpj: string | null | undefined): 'MATRIZ' | 'FILIAL' {
  return (cnpj || '').slice(8, 12) === '0001' ? 'MATRIZ' : 'FILIAL';
}

export type ConferenciaCertificado = 'CONFERE' | 'MESMA_RAIZ' | 'DIVERGENTE' | 'SEM_CNPJ' | 'AUSENTE' | 'NAO_SE_APLICA' | 'INDISPONIVEL';

export const AVISO_CERTIFICADO = 'O certificado ajuda a conferir a identidade da empresa, mas não comprova que a credencial CBS foi '
  + 'autorizada para esta raiz e não substitui o client_id e o client_secret.';

/** Confere o certificado ATIVO do ambiente com o CNPJ do workspace. Só exibição: não bloqueia nada nem autoriza nada. */
export function conferirCertificado(st: Pick<CertificateStatus, 'history'> | null | undefined, cnpj: string,
  ambiente: AmbienteApuracao, hoje: Date = new Date()): { estado: ConferenciaCertificado; texto: string } {
  if (ambiente === 'mock') return { estado: 'NAO_SE_APLICA', texto: 'Simulação: o certificado não é usado neste ambiente.' };
  if (!st) return { estado: 'INDISPONIVEL', texto: 'Não foi possível consultar o certificado agora; confira em Certificado digital.' };
  const ativo = (st.history || []).find((h) => h.is_active && h.environment === ambiente);
  if (!ativo) return { estado: 'AUSENTE', texto: 'Nenhum certificado ativo neste ambiente: a identidade não foi conferida pelo certificado.' };
  const fim = new Date(ativo.not_after);
  const vencido = !Number.isNaN(fim.getTime()) && fim.getTime() <= hoje.getTime();
  const sufixo = vencido ? ` Certificado vencido em ${fim.toLocaleDateString('pt-BR', { timeZone: 'America/Sao_Paulo' })}.` : '';
  const titular = (ativo.subject_cnpj || '').toUpperCase();
  const proprio = (cnpj || '').toUpperCase();
  if (!titular) return { estado: 'SEM_CNPJ', texto: `Certificado ativo sem CNPJ identificável no titular: confira manualmente.${sufixo}` };
  if (titular === proprio) return { estado: 'CONFERE', texto: `Certificado ativo do mesmo CNPJ do workspace (${formatarCnpj(titular)}).${sufixo}` };
  if (titular.slice(0, 8) === proprio.slice(0, 8)) {
    const tipo = tipoEstabelecimento(titular) === 'MATRIZ' ? 'da matriz' : 'de uma filial';
    return { estado: 'MESMA_RAIZ', texto: `Certificado ativo ${tipo} da mesma raiz (${formatarCnpj(titular)}), não deste `
      + `estabelecimento. Confere a raiz, mas não dá acesso, sozinho, à apuração dos outros estabelecimentos.${sufixo}` };
  }
  return { estado: 'DIVERGENTE', texto: `Certificado ativo de outra raiz (${formatarCnpj(titular)}): não corresponde a esta `
    + `empresa. Confira o workspace selecionado e o certificado antes de cadastrar a credencial.${sufixo}` };
}
