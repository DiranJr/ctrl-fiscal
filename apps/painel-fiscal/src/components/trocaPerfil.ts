import type { ServiceProfile } from '@ctrl-fiscal/api-client';

/**
 * Troca do perfil de serviço de um rascunho: decide, campo a campo, o que o novo perfil preenche, o que foi editado
 * por quem prepara a nota (e não é sobrescrito sem confirmação) e o que só existia por causa do perfil anterior.
 *
 * Um campo é considerado "do perfil" quando o valor atual ainda é o que o perfil anterior define (ou está vazio, ou é
 * o valor padrão do formulário). Qualquer outro valor foi digitado ou veio da nota de referência e é tratado como
 * edição: vira conflito, decidido explicitamente. Tomador, valores, datas, retenções e demais campos fora desta lista
 * nunca são tocados pela troca.
 */
export type CampoPerfil =
  | 'national_code' | 'municipal_code' | 'nbs_code' | 'description' | 'issqn_taxation' | 'pis_cofins_cst'
  | 'ibs.operation_indicator' | 'ibs.cst' | 'ibs.class_code' | 'ibs.personal_use';

export type ValoresServico = Record<CampoPerfil, string>;

export const CAMPOS_PERFIL: CampoPerfil[] = [
  'national_code', 'municipal_code', 'nbs_code', 'description', 'issqn_taxation', 'pis_cofins_cst',
  'ibs.operation_indicator', 'ibs.cst', 'ibs.class_code', 'ibs.personal_use',
];

export const ROTULO_CAMPO: Record<CampoPerfil, string> = {
  national_code: 'cTribNac',
  municipal_code: 'cTribMun',
  nbs_code: 'cNBS',
  description: 'Discriminação do serviço',
  issqn_taxation: 'Tributação do ISSQN',
  pis_cofins_cst: 'CST PIS/COFINS',
  'ibs.operation_indicator': 'cIndOp',
  'ibs.cst': 'CST IBS/CBS',
  'ibs.class_code': 'cClassTrib',
  'ibs.personal_use': 'Uso ou consumo pessoal',
};

/** Valores do formulário que não contam como edição (o que a tela já mostra antes de qualquer escolha). */
const PADRAO: Partial<ValoresServico> = { issqn_taxation: 'TAXABLE' };

/**
 * Campos ligados ao enquadramento do serviço: se vierem do perfil anterior e o novo não os definir, são limpos
 * (manter, por exemplo, o cTribMun ou o cClassTrib de outro serviço deixaria o rascunho incoerente). A discriminação
 * e a tributação do ISSQN ficam como estão: são exigidas no formulário e conferidas na validação.
 */
const LIMPA_SE_AUSENTE: CampoPerfil[] = [
  'municipal_code', 'nbs_code', 'pis_cofins_cst',
  'ibs.operation_indicator', 'ibs.cst', 'ibs.class_code', 'ibs.personal_use',
];

const IBS: CampoPerfil[] = ['ibs.operation_indicator', 'ibs.cst', 'ibs.class_code', 'ibs.personal_use'];

export function valoresVazios(): ValoresServico {
  return Object.fromEntries(CAMPOS_PERFIL.map((c) => [c, ''])) as ValoresServico;
}

/** Campos que o perfil define (o CST do IBS/CBS deriva do cClassTrib quando o perfil não o informa — regra E0959). */
export function valoresDoPerfil(p: ServiceProfile | null | undefined): Partial<ValoresServico> {
  if (!p) return {};
  const out: Partial<ValoresServico> = {};
  const put = (k: CampoPerfil, v: string | null | undefined) => { if (v) out[k] = v; };
  put('national_code', p.national_code);
  put('municipal_code', p.municipal_code);
  put('nbs_code', p.nbs_code);
  put('description', p.description);
  put('issqn_taxation', p.issqn_taxation);
  put('pis_cofins_cst', p.pis_cofins_cst);
  const i = p.ibs_cbs;
  if (i) {
    put('ibs.operation_indicator', i.operation_indicator);
    put('ibs.class_code', i.class_code);
    put('ibs.cst', i.cst || (i.class_code ? i.class_code.slice(0, 3) : null));
    put('ibs.personal_use', i.personal_use);
  }
  return out;
}

export interface ConflitoCampo { campo: CampoPerfil; rotulo: string; atual: string; perfil: string }
export interface MudancaCampo { campo: CampoPerfil; rotulo: string; de: string; para: string }

export interface PlanoTroca {
  /** Campos que recebem o valor do novo perfil sem perguntar (vazios, padrão ou ainda iguais ao perfil anterior). */
  aplicar: MudancaCampo[];
  /** Campos editados (diferentes do perfil anterior) que o novo perfil também define: exigem decisão. */
  conflitos: ConflitoCampo[];
  /** Campos que vinham do perfil anterior e que o novo não define: são limpos. */
  limpar: MudancaCampo[];
  /** Campos editados que o novo perfil não define: ficam como estão. */
  mantidos: CampoPerfil[];
  /** O grupo IBS/CBS deve ficar habilitado depois da troca (o novo perfil o define ou ainda há valores nele). */
  ibsHabilitado: boolean;
}

const norm = (v: string | null | undefined) => (v ?? '').trim();

export function planejarTroca(atual: ValoresServico, anterior: ServiceProfile | null | undefined,
  novo: ServiceProfile, ibsHabilitadoAtual: boolean): PlanoTroca {
  const doAnterior = valoresDoPerfil(anterior);
  const doNovo = valoresDoPerfil(novo);
  const plano: PlanoTroca = { aplicar: [], conflitos: [], limpar: [], mantidos: [], ibsHabilitado: ibsHabilitadoAtual };
  const final: ValoresServico = { ...atual };
  for (const campo of CAMPOS_PERFIL) {
    const valor = norm(atual[campo]);
    const antes = norm(doAnterior[campo]);
    const depois = norm(doNovo[campo]);
    const rotulo = ROTULO_CAMPO[campo];
    const doPerfil = !valor || valor === antes || (!antes && valor === PADRAO[campo]);
    if (depois) {
      if (valor === depois) continue;
      if (doPerfil) {
        plano.aplicar.push({ campo, rotulo, de: valor, para: depois });
        final[campo] = depois;
      } else {
        plano.conflitos.push({ campo, rotulo, atual: valor, perfil: depois });
      }
    } else if (valor) {
      if (antes && valor === antes && LIMPA_SE_AUSENTE.includes(campo)) {
        plano.limpar.push({ campo, rotulo, de: valor, para: '' });
        final[campo] = '';
      } else if (!(antes && valor === antes) && valor !== PADRAO[campo]) {
        plano.mantidos.push(campo);
      }
    }
  }
  const novoDefineIbs = IBS.some((c) => doNovo[c]);
  // Conflitos ainda não decididos mantêm o valor atual, que conta como "ainda há valores".
  const restaIbs = IBS.some((c) => norm(final[c]));
  plano.ibsHabilitado = novoDefineIbs || (ibsHabilitadoAtual && restaIbs);
  return plano;
}

/**
 * Valores finais do formulário depois da troca. `substituirEditados`: true aplica também os conflitos (decisão
 * explícita); false mantém os valores editados.
 */
export function resultadoTroca(atual: ValoresServico, plano: PlanoTroca, substituirEditados: boolean): ValoresServico {
  const out: ValoresServico = { ...atual };
  for (const m of plano.aplicar) out[m.campo] = m.para;
  for (const m of plano.limpar) out[m.campo] = '';
  if (substituirEditados) for (const c of plano.conflitos) out[c.campo] = c.perfil;
  return out;
}

export interface ResultadoRevalidacao {
  texto: string;
  tipo: 'success' | 'warning' | 'error';
  issues: { severity: string; message?: string }[] | null;
}

/**
 * Depois de salvar uma troca de serviço, refaz a validação da versão salva (regras do servidor: códigos, tributação,
 * grupos obrigatórios, compatibilidade com o perfil). Uma falha aqui não desfaz o salvamento: só é informada.
 */
export async function revalidarAposTroca(
  fiscal: { validateDraft(companyId: string, draftId: string): Promise<{ valid: boolean; issues: { severity: string; message?: string }[] }> },
  companyId: string, draftId: string,
): Promise<ResultadoRevalidacao> {
  try {
    const res = await fiscal.validateDraft(companyId, draftId);
    const erros = res.issues.filter((i) => i.severity === 'error').length;
    const avisos = res.issues.filter((i) => i.severity === 'warning').length;
    if (erros) {
      return { tipo: 'warning', issues: res.issues,
        texto: `Serviço trocado e validação refeita: ${erros} bloqueio(s) e ${avisos} aviso(s) para corrigir antes de agendar.` };
    }
    return { tipo: 'success', issues: res.issues,
      texto: avisos ? `Serviço trocado e validação refeita: sem bloqueios, ${avisos} aviso(s).`
        : 'Serviço trocado e validação refeita: sem pendências.' };
  } catch (err) {
    const msg = err instanceof Error ? err.message : '';
    return { tipo: 'error', issues: null,
      texto: `Rascunho salvo, mas a nova validação falhou${msg ? ` (${msg})` : ''}: valide de novo antes de agendar.` };
  }
}

/** Resumo legível do que a troca mudou (mostrado na tela: nada é alterado em silêncio). */
export function resumoTroca(plano: PlanoTroca, substituirEditados: boolean): string[] {
  const fmt = (v: string) => (v ? `“${v.length > 40 ? `${v.slice(0, 40)}…` : v}”` : 'vazio');
  const linhas = plano.aplicar.map((m) => `${m.rotulo}: ${fmt(m.de)} → ${fmt(m.para)}`);
  for (const c of plano.conflitos) {
    linhas.push(substituirEditados
      ? `${c.rotulo}: ${fmt(c.atual)} → ${fmt(c.perfil)} (valor editado substituído por decisão sua)`
      : `${c.rotulo}: mantido ${fmt(c.atual)} (editado; o perfil sugere ${fmt(c.perfil)})`);
  }
  for (const m of plano.limpar) linhas.push(`${m.rotulo}: ${fmt(m.de)} removido (vinha do perfil anterior)`);
  for (const c of plano.mantidos) linhas.push(`${ROTULO_CAMPO[c]}: mantido (editado; o novo perfil não define)`);
  return linhas;
}
