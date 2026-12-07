// Regras de exibição da Apuração assistida (puras, testadas em test/apuracao.test.ts). Ocultar é cosmético: o
// backend confere cada permissão e cada bloqueio de novo.
import type { CoberturaApi, ConexaoCbs, ModuloApuracao, SituacaoConciliacao } from '@ctrl-fiscal/api-client';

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

export type EstadoEtapa = 'OK' | 'PENDENTE' | 'FALHA' | 'ATENCAO' | 'BLOQUEADA';
export type EtapaConexao = 'modulo' | 'credencial' | 'autenticacao' | 'consulta' | 'sincronizacao';
export interface Etapa { etapa: EtapaConexao; titulo: string; estado: EstadoEtapa; texto: string }

/** Ações da credencial que dependem do conector (editar nome/validade e remover nunca dependem). */
export type AcaoCredencial = 'cadastrar' | 'testar';
// Cadastrar só CIFRA e guarda (não chama o órgão): depende apenas do conector e do cofre da instalação. Testar e
// consultar chamam o órgão: dependem também do contrato liberado (real) ou do governo simulado ligado (Simulação).
const BLOQUEIA_CADASTRO = ['CONECTOR_NAO_CONFIGURADO', 'CONECTOR_INDISPONIVEL', 'COFRE_INDISPONIVEL'];
// Do workspace, só a conexão real desativada impede o TESTE (ele fala com a Receita); módulo, vínculo e terceiros não.
const BLOQUEIA_TESTE_NO_WORKSPACE = ['CONEXAO_REAL_DESATIVADA'];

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

/** Os cinco estados da integração CBS, nunca deduzidos um do outro: credencial preenchida não é autenticação
 *  validada; autenticação validada não é consulta autorizada; consulta autorizada não é sincronização concluída.
 *  "Bloqueada" = a instalação ou o órgão impedem a etapa agora (o motivo vem no texto); o cadastro continua salvo. */
export function etapasConexao(modulo: (Pick<ModuloApuracao, 'habilitado' | 'credencial'> & Partial<Pick<ModuloApuracao, 'bloqueios'>>) | null | undefined,
  conexao: Pick<ConexaoCbs, 'consulta' | 'sincronizacao'> | null | undefined): Etapa[] {
  const cred = modulo?.credencial;
  const presente = !!cred?.presente;
  const validacao = presente ? cred?.validacao ?? null : null;
  const vencida = cred?.validade?.situacao === 'VENCIDA';
  const cons = presente ? conexao?.consulta : undefined;
  const sinc = presente ? conexao?.sincronizacao : undefined;
  const bloqueio = presente ? motivoAcaoBloqueada(modulo as Pick<ModuloApuracao, 'bloqueios'>, 'testar') : null;
  const consultaDecidida = cons?.situacao === 'AUTORIZADA' || cons?.situacao === 'RECUSADA';
  return [
    { etapa: 'modulo', titulo: 'Módulo habilitado',
      estado: modulo?.habilitado ? 'OK' : 'PENDENTE',
      texto: modulo?.habilitado ? 'Habilitado neste workspace e ambiente.' : 'Desabilitado neste workspace e ambiente.' },
    { etapa: 'credencial', titulo: 'Credencial cadastrada',
      estado: !presente ? 'PENDENTE' : vencida ? 'FALHA' : cred?.validade?.situacao === 'VENCE_EM_BREVE' ? 'ATENCAO' : 'OK',
      texto: !presente ? 'Nenhuma credencial cadastrada.'
        : vencida ? 'Credencial cadastrada, mas a validade informada já venceu.'
          : 'Credencial cadastrada (cifrada). Preencher os campos não valida a conexão.' },
    { etapa: 'autenticacao', titulo: 'Autenticação validada',
      estado: !validacao ? (bloqueio ? 'BLOQUEADA' : 'PENDENTE') : validacao.resultado === 'VALIDADA' ? 'OK' : 'FALHA',
      texto: !presente ? 'Depende da credencial.'
        : !validacao ? (bloqueio ? `Teste indisponível agora: ${bloqueio}` : 'Ainda não testada com esta credencial. Use "Testar conexão".')
          : validacao.resultado === 'VALIDADA' ? 'O órgão emitiu token para esta credencial.' : (validacao.mensagem || 'Autenticação recusada pelo órgão.') },
    { etapa: 'consulta', titulo: 'Consulta autorizada',
      estado: cons?.situacao === 'AUTORIZADA' ? 'OK' : cons?.situacao === 'RECUSADA' ? 'FALHA' : bloqueio ? 'BLOQUEADA' : 'PENDENTE',
      texto: !presente ? 'Depende da credencial.'
        : cons?.situacao === 'AUTORIZADA' ? 'O órgão aceitou uma consulta desta credencial.'
          : cons?.situacao === 'RECUSADA' ? (cons.mensagem || 'O órgão recusou a consulta (sem autorização ou escopo).')
            : !consultaDecidida && bloqueio ? `Consulta indisponível agora: ${bloqueio}`
              : 'Só se confirma quando o órgão aceitar uma consulta real; autenticar não basta.' },
    { etapa: 'sincronizacao', titulo: 'Sincronização concluída',
      estado: sinc?.situacao === 'CONCLUIDA' ? 'OK' : 'PENDENTE',
      texto: !presente ? 'Depende da credencial.'
        : sinc?.situacao === 'CONCLUIDA' ? 'Ao menos um arquivo do órgão foi recebido e processado.'
          : 'Nenhuma sincronização concluída com esta credencial. Salvar a credencial não sincroniza.' },
  ];
}
