// Regras de exibição da Apuração assistida (puras, testadas em test/apuracao.test.ts). Ocultar é cosmético: o
// backend confere cada permissão e cada bloqueio de novo.
import type { CoberturaApi, ModuloApuracao, SituacaoConciliacao } from '@ctrl-fiscal/api-client';

export const PERMISSOES_APURACAO = ['apuracao_config', 'apuracao_view', 'apuracao_export'] as const;

export type AbaApuracao = 'cobertura' | 'debitos' | 'creditos' | 'conciliacao' | 'sincronizacoes' | 'ibs' | 'configuracao' | 'exportar';

export const ROTULO_ABA: Record<AbaApuracao, string> = {
  cobertura: 'Cobertura',
  debitos: 'Débitos CBS',
  creditos: 'Créditos CBS',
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
  if (ver) abas.push('cobertura', 'debitos', 'creditos', 'conciliacao', 'sincronizacoes', 'ibs', 'configuracao');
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
