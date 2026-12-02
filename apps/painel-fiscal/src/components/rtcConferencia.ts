// Conferência IBS/CBS pela calculadora oficial (RTC): lógica pura da tela, sem React.
// Regras: ausente nunca vira zero; valor bruto/líquido nunca vira base sozinho; hora do fato gerador nunca é
// inventada; o fuso é o do workspace (não o do navegador); ajuste feito aqui é marcado e nunca altera a origem.
import type {
  RtcBaseRequest, RtcCalculationRequest, RtcClassificationRequest, RtcFieldOriginKind, RtcSource,
} from '@ctrl-fiscal/api-client';

export type OrigemKind = RtcFieldOriginKind | 'MANUAL' | 'ADJUSTED' | 'CALC' | 'ENGINE';
export interface Origem { kind: OrigemKind; detail: string }

export const CHAVES = [
  'data', 'hora', 'nbs', 'ctribnac', 'cindop', 'cst', 'cclasstrib', 'municipio', 'uf',
  'vserv', 'vdescincond', 'vissqn', 'vpis', 'vcofins', 'opsimpnac', 'regapibscbssn', 'situacao',
  'base', 'p_cbs', 'p_ibs_uf', 'p_ibs_mun',
] as const;
export type Chave = typeof CHAVES[number];
export type Erros = Partial<Record<Chave | 'ajustes' | 'geral', string>>;

export interface Ajuste { tipo: string; valor: string; descricao: string }
export interface Campo { valor: string; origem: Origem; fonte: { valor: string; origem: Origem } | null }
export interface Estado {
  campos: Record<Chave, Campo>;
  /** null = não informado (a base não é calculada); [] = confirmado que não há ajuste. */
  ajustes: Ajuste[] | null;
  ajustesOrigem: Origem;
  ajustesFonte: { lista: Ajuste[] | null; origem: Origem } | null;
}

export const ROTULOS: Record<Chave, string> = {
  data: 'Data do fato gerador', hora: 'Hora do fato gerador', nbs: 'NBS',
  ctribnac: 'Código de tributação nacional (cTribNac)', cindop: 'Indicador da operação (cIndOp)',
  cst: 'CST IBS/CBS', cclasstrib: 'Classificação tributária (cClassTrib)',
  municipio: 'Município do local da operação (IBGE)', uf: 'UF do local da operação',
  vserv: 'Valor do serviço', vdescincond: 'Desconto incondicional', vissqn: 'ISSQN',
  vpis: 'PIS (débito próprio)', vcofins: 'COFINS (débito próprio)',
  opsimpnac: 'Opção pelo Simples Nacional', regapibscbssn: 'Regime de apuração IBS/CBS no Simples',
  situacao: 'Situação da operação', base: 'Base de cálculo IBS/CBS',
  p_cbs: 'Alíquota nominal CBS (%)', p_ibs_uf: 'Alíquota nominal IBS estadual (%)',
  p_ibs_mun: 'Alíquota nominal IBS municipal (%)',
};

export const ORIGEM_ROTULO: Record<OrigemKind, string> = {
  XML: 'XML oficial', RECORD: 'Registro da nota', DRAFT: 'Rascunho (versão salva)',
  DRAFT_ESTIMATE: 'Estimativa do rascunho', PROFILE: 'Perfil fiscal', DERIVED: 'Derivado', MISSING: 'Ausente',
  MANUAL: 'Informado aqui', ADJUSTED: 'Ajuste de simulação', CALC: 'Calculadora (base)', ENGINE: 'Lista da calculadora',
};

export const UF_IBGE: Record<string, string> = {
  '11': 'RO', '12': 'AC', '13': 'AM', '14': 'RR', '15': 'PA', '16': 'AP', '17': 'TO', '21': 'MA', '22': 'PI',
  '23': 'CE', '24': 'RN', '25': 'PB', '26': 'PE', '27': 'AL', '28': 'SE', '29': 'BA', '31': 'MG', '32': 'ES',
  '33': 'RJ', '35': 'SP', '41': 'PR', '42': 'SC', '43': 'RS', '50': 'MS', '51': 'MT', '52': 'GO', '53': 'DF',
};
export const UFS = Object.values(UF_IBGE).sort();

const MANUAL: Origem = { kind: 'MANUAL', detail: '' };
/** Texto da origem sem repetir o rótulo ("XML oficial · infDPS/dCompet", não "XML oficial — XML oficial · …"). */
export function textoOrigem(o: Origem): string {
  const rotulo = ORIGEM_ROTULO[o.kind];
  const d = o.detail.trim();
  if (!d) return rotulo;
  return d.toLowerCase().startsWith(rotulo.toLowerCase()) ? d : `${rotulo} — ${d}`;
}
const AUSENTE = (detail = 'Não informado.'): Origem => ({ kind: 'MISSING', detail });

// ------------------------------------------------------------------ máscaras BR (texto ↔ API, sem Number)
/** "1234.5" → "1.234,50". Texto da API (ponto decimal) para exibição; nunca passa por float. */
export function moedaBr(api: string | null | undefined): string {
  if (api == null || api === '') return '';
  const m = /^(-?)(\d+)(?:\.(\d+))?$/.exec(String(api).trim());
  if (!m) return String(api);
  const dec = ((m[3] ?? '') + '00').slice(0, Math.max(2, (m[3] ?? '').length));
  return `${m[1]}${m[2].replace(/\B(?=(\d{3})+(?!\d))/g, '.')},${dec}`;
}
/** "1.234,56" | "1234,5" | "1234" → "1234.56" | "1234.50" | "1234.00"; inválido → null. */
export function moedaApi(br: string): string | null {
  const t = br.trim();
  if (!/^(\d{1,3}(\.\d{3})+|\d+)(,\d{1,2})?$/.test(t)) return null;
  const [int, dec = ''] = t.split(',');
  const inteiro = int.replace(/\./g, '').replace(/^0+(?=\d)/, '');
  if (inteiro.length > 13) return null;
  return `${inteiro}.${(dec + '00').slice(0, 2)}`;
}
/** Alíquota em % com até 4 casas (leiaute): "0,9" → "0.9000"; fora de 0–100 ou mais casas → null. */
export function aliquotaApi(br: string): string | null {
  const t = br.trim();
  if (!/^\d{1,3}(,\d{1,4})?$/.test(t)) return null;
  const [int, dec = ''] = t.split(',');
  const out = `${Number(int)}.${(dec + '0000').slice(0, 4)}`;
  return Number(int) > 100 || (Number(int) === 100 && /[1-9]/.test(dec)) ? null : out;
}
export function aliquotaBr(api: string | null | undefined): string {
  if (api == null || api === '') return '';
  return String(api).replace('.', ',');
}
/** "2026-10-08" → "08/10/2026". */
export const dataBr = (iso: string | null | undefined) => (iso && /^\d{4}-\d{2}-\d{2}/.test(iso) ? iso.slice(0, 10).split('-').reverse().join('/') : '');
/** "08/10/2026" → "2026-10-08"; data inexistente → null. */
export function dataApi(br: string): string | null {
  const m = /^(\d{2})\/(\d{2})\/(\d{4})$/.exec(br.trim());
  if (!m) return null;
  const [d, mo, y] = [Number(m[1]), Number(m[2]), Number(m[3])];
  const dt = new Date(Date.UTC(y, mo - 1, d));
  if (dt.getUTCFullYear() !== y || dt.getUTCMonth() !== mo - 1 || dt.getUTCDate() !== d) return null;
  return `${m[3]}-${m[2]}-${m[1]}`;
}
/** "9:05" | "09:05" | "09:05:30" → "09:05:00" | "09:05:30"; sem fração de segundo (leiaute). */
export function horaApi(h: string): string | null {
  const m = /^(\d{1,2}):(\d{2})(?::(\d{2}))?$/.exec(h.trim());
  if (!m || Number(m[1]) > 23 || Number(m[2]) > 59 || Number(m[3] ?? 0) > 59) return null;
  return `${m[1].padStart(2, '0')}:${m[2]}:${m[3] ?? '00'}`;
}
/** Máscara de digitação para datas: mantém dígitos e insere as barras. */
export function mascaraData(v: string): string {
  const d = v.replace(/\D/g, '').slice(0, 8);
  return [d.slice(0, 2), d.slice(2, 4), d.slice(4)].filter(Boolean).join('/');
}
export function mascaraHora(v: string): string {
  const d = v.replace(/\D/g, '').slice(0, 6);
  return [d.slice(0, 2), d.slice(2, 4), d.slice(4)].filter(Boolean).join(':');
}

// ------------------------------------------------------------------ fuso do workspace
function deslocamentoMin(instante: number, fuso: string): number {
  const partes = new Intl.DateTimeFormat('en-US', {
    timeZone: fuso, hourCycle: 'h23', year: 'numeric', month: '2-digit', day: '2-digit',
    hour: '2-digit', minute: '2-digit', second: '2-digit',
  }).formatToParts(new Date(instante));
  const g = (t: string) => Number(partes.find(p => p.type === t)?.value);
  return Math.round((Date.UTC(g('year'), g('month') - 1, g('day'), g('hour'), g('minute'), g('second')) - instante) / 60000);
}
/** Deslocamento "±hh:mm" do relógio local `data hora` no fuso IANA do workspace (considera horário de verão). */
export function deslocamentoNoFuso(dataIso: string, hora: string, fuso: string): string {
  const [y, mo, d] = dataIso.split('-').map(Number);
  const [h, mi, s] = hora.split(':').map(Number);
  const local = Date.UTC(y, mo - 1, d, h, mi, s);
  let off = deslocamentoMin(local, fuso);
  off = deslocamentoMin(local - off * 60000, fuso);
  const sinal = off < 0 ? '-' : '+';
  const abs = Math.abs(off);
  return `${sinal}${String(Math.floor(abs / 60)).padStart(2, '0')}:${String(abs % 60).padStart(2, '0')}`;
}
/** dhFatoGerador AAAA-MM-DDThh:mm:ss±hh:mm, sem fração de segundo. */
export const dhFatoGerador = (dataIso: string, hora: string, fuso: string) =>
  `${dataIso}T${hora}${deslocamentoNoFuso(dataIso, hora, fuso)}`;

// ------------------------------------------------------------------ estado e origem
export function estadoVazio(): Estado {
  const campos = {} as Record<Chave, Campo>;
  for (const k of CHAVES) campos[k] = { valor: '', origem: AUSENTE(), fonte: null };
  return { campos, ajustes: null, ajustesOrigem: AUSENTE('Informe se há documentos de ajuste da base.'), ajustesFonte: null };
}

const MAPA_FONTE: Partial<Record<string, Chave>> = {
  data_fato_gerador: 'data', hora_fato_gerador: 'hora', nbs: 'nbs', ctribnac: 'ctribnac', cindop: 'cindop',
  cst: 'cst', cclasstrib: 'cclasstrib', municipio: 'municipio', uf: 'uf', vserv: 'vserv',
  vdescincond: 'vdescincond', vissqn: 'vissqn', vpis: 'vpis', vcofins: 'vcofins', opsimpnac: 'opsimpnac',
  regapibscbssn: 'regapibscbssn', situacao: 'situacao',
};
const MOEDA: ReadonlySet<Chave> = new Set(['vserv', 'vdescincond', 'vissqn', 'vpis', 'vcofins', 'base']);
const ALIQUOTA: ReadonlySet<Chave> = new Set(['p_cbs', 'p_ibs_uf', 'p_ibs_mun']);

function exibir(chave: Chave, valor: string | null): string {
  if (valor == null) return '';
  if (MOEDA.has(chave)) return moedaBr(valor);
  if (chave === 'data') return dataBr(valor);
  return valor;
}

/** Preenche a partir da origem (nota ou versão salva do rascunho). Campo ausente fica vazio e marcado. */
export function preencher(fonte: RtcSource): Estado {
  const e = estadoVazio();
  for (const f of fonte.fields) {
    if (f.key === 'ajustes') {
      const lista = Array.isArray(f.value)
        ? f.value.map(a => ({ tipo: a.tipo, valor: moedaBr(a.valor), descricao: a.descricao ?? '' })) : null;
      e.ajustes = lista;
      e.ajustesOrigem = { kind: f.origin.kind, detail: f.origin.detail };
      e.ajustesFonte = { lista, origem: e.ajustesOrigem };
      continue;
    }
    const chave = MAPA_FONTE[f.key];
    if (!chave) continue;
    const origem: Origem = { kind: f.origin.kind, detail: f.origin.detail };
    const valor = exibir(chave, typeof f.value === 'string' ? f.value : null);
    e.campos[chave] = { valor, origem, fonte: { valor, origem } };
  }
  return e;
}

/** Edição de um campo: valor de origem alterado vira "ajuste de simulação" (com o original); voltar restaura. */
export function editar(e: Estado, chave: Chave, valor: string, origemNova: Origem = MANUAL): Estado {
  const atual = e.campos[chave];
  let origem: Origem;
  const daFonte = atual.fonte && atual.fonte.origem.kind !== 'MISSING';
  if (daFonte && valor === atual.fonte!.valor) origem = atual.fonte!.origem;
  else if (daFonte) {
    origem = { kind: 'ADJUSTED', detail: `Ajuste da simulação. Na origem: ${atual.fonte!.valor || '(vazio)'} — ${ORIGEM_ROTULO[atual.fonte!.origem.kind]}; a origem não é alterada.` };
  } else if (valor === '') origem = atual.fonte?.origem ?? AUSENTE();
  else origem = origemNova;
  return { ...e, campos: { ...e.campos, [chave]: { ...atual, valor, origem } } };
}

export function editarAjustes(e: Estado, ajustes: Ajuste[] | null): Estado {
  const f = e.ajustesFonte;
  let origem: Origem;
  if (f && f.origem.kind !== 'MISSING') {
    origem = JSON.stringify(ajustes) === JSON.stringify(f.lista) ? f.origem
      : { kind: 'ADJUSTED', detail: 'Ajuste da simulação nos documentos de ajuste; a origem não é alterada.' };
  } else origem = ajustes === null ? (f?.origem ?? AUSENTE('Informe se há documentos de ajuste da base.')) : MANUAL;
  return { ...e, ajustes, ajustesOrigem: origem };
}

export const ajustado = (e: Estado) =>
  CHAVES.some(k => e.campos[k].origem.kind === 'ADJUSTED') || e.ajustesOrigem.kind === 'ADJUSTED';
export const faltantes = (e: Estado, chaves: readonly Chave[]) => chaves.filter(k => e.campos[k].valor.trim() === '');

// ------------------------------------------------------------------ montagem das requisições
const ano = (e: Estado) => { const iso = dataApi(e.campos.data.valor); return iso ? Number(iso.slice(0, 4)) : null; };

function exigirData(e: Estado, erros: Erros): string | null {
  const v = e.campos.data.valor.trim();
  if (!v) { erros.data = 'Informe a data do fato gerador (dd/mm/aaaa). A data de emissão não é usada no lugar dela.'; return null; }
  const iso = dataApi(v);
  if (!iso) erros.data = 'Data inválida. Use dd/mm/aaaa.';
  return iso;
}
function codigo(e: Estado, k: Chave, re: RegExp, msgFalta: string, msgFormato: string, erros: Erros, exigido = true) {
  const v = e.campos[k].valor.trim();
  if (!v) { if (exigido) erros[k] = msgFalta; return null; }
  if (!re.test(v)) { erros[k] = msgFormato; return null; }
  return v;
}

export function montarConsulta(e: Estado): { body: RtcClassificationRequest | null; erros: Erros } {
  const erros: Erros = {};
  const on = exigirData(e, erros);
  const nbs = codigo(e, 'nbs', /^\d{9}$/, 'Informe a NBS.', 'NBS com 9 dígitos, sem pontuação.', erros);
  const ind = codigo(e, 'cindop', /^\d{6}$/, '', 'Indicador com 6 dígitos.', erros, false);
  const cls = codigo(e, 'cclasstrib', /^\d{6}$/, '', 'Classificação com 6 dígitos.', erros, false);
  const nac = codigo(e, 'ctribnac', /^(\d{4}|\d{6})$/, '', 'Código nacional com 4 ou 6 dígitos.', erros, false);
  if (ind && !e.campos.cclasstrib.valor.trim()) erros.cclasstrib = 'Para conferir a combinação, informe também a classificação.';
  if (cls && !e.campos.cindop.valor.trim()) erros.cindop = 'Para conferir a combinação, informe também o indicador.';
  if (Object.keys(erros).length || !on || !nbs) return { body: null, erros };
  return {
    body: { on, nbs, ...(ind && cls ? { cIndOp: ind, cClassTrib: cls } : {}), ...(nac ? { cTribNac: nac } : {}) },
    erros,
  };
}

function dinheiro(e: Estado, k: Chave, msgFalta: string, erros: Erros, exigido: boolean): string | null {
  const v = e.campos[k].valor.trim();
  if (!v) { if (exigido) erros[k] = msgFalta; return null; }
  const api = moedaApi(v);
  if (api === null) erros[k] = 'Valor inválido. Use 1.234,56.';
  return api;
}

export function montarBase(e: Estado): { body: RtcBaseRequest | null; erros: Erros } {
  const erros: Erros = {};
  const iso = exigirData(e, erros);
  const y = iso ? Number(iso.slice(0, 4)) : null;
  if (y !== null && (y < 2026 || y > 2099)) erros.data = 'A base IBS/CBS pela calculadora vale para fato gerador de 2026 em diante.';
  const op = e.campos.opsimpnac.valor;
  if (!/^[1-4]$/.test(op)) erros.opsimpnac = 'Informe a opção pelo Simples Nacional.';
  const sit = e.campos.situacao.valor;
  if (!sit) erros.situacao = 'Informe a situação da operação.';
  else if (sit === 'locacao9903') erros.situacao = 'Locação de imóveis (99.03) usa componentes próprios que esta tela não monta: informe a base conferida na seção 4.';
  let reg: string | null = null;
  if (op === '3' || op === '4') {
    reg = e.campos.regapibscbssn.valor;
    if (!/^[1-3]$/.test(reg)) erros.regapibscbssn = 'Optante do Simples: informe o regime de apuração IBS/CBS.';
  }
  const ano2033 = y !== null && y < 2033;
  const ano2027 = y !== null && y < 2027;
  const zero = ' Ausente não é zero: informe 0,00 se não houver.';
  const vServ = dinheiro(e, 'vserv', 'Informe o valor do serviço.', erros, true);
  const vDescIncond = dinheiro(e, 'vdescincond', 'Informe o desconto incondicional.' + zero, erros, true);
  const vISSQN = dinheiro(e, 'vissqn', 'Informe o ISSQN (deduzido até 2032).' + zero, erros, ano2033);
  const vPIS = dinheiro(e, 'vpis', 'Informe o PIS (deduzido até 2026).' + zero, erros, ano2027);
  const vCOFINS = dinheiro(e, 'vcofins', 'Informe a COFINS (deduzida até 2026).' + zero, erros, ano2027);
  if (e.ajustes === null) erros.ajustes = 'Informe os documentos de ajuste ou confirme que não há.';
  const ajustes = (e.ajustes ?? []).map((a, i) => {
    const valor = moedaApi(a.valor);
    if (!a.tipo) erros.ajustes = `Ajuste ${i + 1}: informe o tipo.`;
    else if (valor === null) erros.ajustes = `Ajuste ${i + 1}: valor inválido.`;
    else if (a.tipo === '199' && !a.descricao.trim()) erros.ajustes = `Ajuste ${i + 1}: o tipo 199 (outros) exige descrição.`;
    return { tipo: a.tipo, valor: valor ?? '', ...(a.descricao.trim() ? { descricao: a.descricao.trim() } : {}) };
  });
  if (Object.keys(erros).length || y === null) return { body: null, erros };
  return {
    body: {
      year: y, opSimpNac: op as RtcBaseRequest['opSimpNac'], situacao: sit as RtcBaseRequest['situacao'],
      ...(reg ? { regApIBSCBSSN: reg as '1' | '2' | '3' } : {}),
      vServ, vDescIncond, vISSQN, vPIS, vCOFINS, ajustes,
    },
    erros,
  };
}

export function exigeAliquotas(e: Estado): boolean { const y = ano(e); return y !== null && y >= 2027; }

export function montarCalculo(e: Estado, fuso: string): { body: RtcCalculationRequest | null; erros: Erros } {
  const erros: Erros = {};
  const iso = exigirData(e, erros);
  const hv = e.campos.hora.valor.trim();
  const hora = hv ? horaApi(hv) : null;
  if (!hv) erros.hora = 'Informe a hora do fato gerador; ela não é deduzida da nota nem do rascunho.';
  else if (!hora) erros.hora = 'Hora inválida. Use hh:mm:ss, sem fração de segundo.';
  const nbs = codigo(e, 'nbs', /^\d{9}$/, 'Informe a NBS.', 'NBS com 9 dígitos, sem pontuação.', erros);
  const cst = codigo(e, 'cst', /^\d{3}$/, 'Informe o CST.', 'CST com 3 dígitos.', erros);
  const cls = codigo(e, 'cclasstrib', /^\d{6}$/, 'Informe a classificação tributária.', 'Classificação com 6 dígitos.', erros);
  const mun = codigo(e, 'municipio', /^\d{7}$/, 'Informe o município do local da operação (não o do prestador).', 'Código IBGE com 7 dígitos.', erros);
  const uf = e.campos.uf.valor;
  if (!uf) erros.uf = 'Informe a UF do local da operação.';
  else if (!UFS.includes(uf)) erros.uf = 'UF inválida.';
  else if (mun && UF_IBGE[mun.slice(0, 2)] !== uf) erros.uf = `O município ${mun} é de ${UF_IBGE[mun.slice(0, 2)] ?? 'UF desconhecida'}, não de ${uf}.`;
  const base = dinheiro(e, 'base', 'Informe a base: use a base calculada na seção 3 ou digite uma base conferida. Valor bruto ou líquido não é usado automaticamente.', erros, true);
  let rates: RtcCalculationRequest['nominal_rates'];
  if (exigeAliquotas(e)) {
    const r = (['p_cbs', 'p_ibs_uf', 'p_ibs_mun'] as const).map(k => {
      const v = e.campos[k].valor.trim();
      if (!v) { erros[k] = 'A partir de 2027 informe a alíquota para simular (não é extrapolada de outro ano).'; return null; }
      const a = aliquotaApi(v);
      if (a === null) erros[k] = 'Alíquota de 0 a 100 com até 4 casas (ex.: 0,9000).';
      return a;
    });
    if (r.every(Boolean)) rates = { cbs: r[0]!, ibsEstadual: r[1]!, ibsMunicipal: r[2]! };
  }
  if (Object.keys(erros).length || !iso || !hora || !nbs || !cst || !cls || !mun || !base) return { body: null, erros };
  return {
    body: {
      occurred_at: dhFatoGerador(iso, hora, fuso), municipality: Number(mun), uf, nbs, cst, cClassTrib: cls, base,
      ...(rates ? { nominal_rates: rates } : {}),
    },
    erros,
  };
}

// ------------------------------------------------------------------ leitura do resultado
export interface Tributo { nominal: string | null; reducao: string | null; efetiva: string | null; valor: string | null }
export interface ResultadoCalculo {
  base: string | null; cst: string | null; cClassTrib: string | null;
  ibsUf: Tributo; ibsMun: Tributo; cbs: Tributo;
  ibs: string | null; total: string | null;
  memoria: { rotulo: string; texto: string }[];
  simulado: boolean; avisoSimulacao: string | null; appVersion: string | null; dbVersion: string | null;
}
type J = Record<string, unknown>;
const obj = (v: unknown): J | null => (v && typeof v === 'object' && !Array.isArray(v) ? v as J : null);
const txt = (v: unknown): string | null => (typeof v === 'string' || typeof v === 'number' ? String(v) : null);

function tributo(g: J | null, pk: string, vk: string): Tributo {
  const nominal = txt(g?.[pk]);
  const red = obj(g?.gRed);
  return {
    nominal, valor: txt(g?.[vk]),
    reducao: red ? txt(red.pRedAliq) : null,
    efetiva: red ? txt(red.pAliqEfet) : nominal,  // sem gRed a efetiva é a nominal
  };
}

/** Soma exata de decimais em texto (sem float). */
export function somar(a: string | null, b: string | null): string | null {
  if (a == null || b == null) return null;
  const casas = Math.max((a.split('.')[1] ?? '').length, (b.split('.')[1] ?? '').length);
  const n = (s: string) => BigInt(s.replace('.', '') + '0'.repeat(casas - (s.split('.')[1] ?? '').length));
  const t = (n(a) + n(b)).toString().padStart(casas + 1, '0');
  return casas ? `${t.slice(0, -casas)}.${t.slice(-casas)}` : t;
}

export function lerCalculo(result: Record<string, unknown>): ResultadoCalculo | null {
  const data = obj(result.data);
  const item = obj((Array.isArray(data?.objetos) ? data!.objetos : [])[0]);
  const ib = obj(obj(item?.tribCalc)?.IBSCBS);
  const g = obj(ib?.gIBSCBS);
  if (!g) return null;
  const ibsUf = tributo(obj(g.gIBSUF), 'pIBSUF', 'vIBSUF');
  const ibsMun = tributo(obj(g.gIBSMun), 'pIBSMun', 'vIBSMun');
  const cbs = tributo(obj(g.gCBS), 'pCBS', 'vCBS');
  const ibs = txt(g.vIBS);
  const mem = obj(ib?.memoriaCalculo) ?? {};
  return {
    base: txt(g.vBC), cst: txt(ib?.CST), cClassTrib: txt(ib?.cClassTrib), ibsUf, ibsMun, cbs, ibs,
    total: somar(ibs, cbs.valor),
    memoria: ([['cbs', 'CBS'], ['ibsUF', 'IBS estadual'], ['ibsMun', 'IBS municipal']] as const)
      .filter(([k]) => typeof mem[k] === 'string').map(([k, rotulo]) => ({ rotulo, texto: String(mem[k]) })),
    simulado: item?.calculoSimulado === true,
    avisoSimulacao: txt(result.simulation_warning),
    appVersion: txt(result.app_version), dbVersion: txt(result.db_version),
  };
}

export interface ResultadoBase {
  baseRG: string | null; baseSN: string | null; avisos: string[]; erros: string[];
  memoria: { label: string; value: string | null; op: string; note?: string | null }[];
  appVersion: string | null; dbVersion: string | null;
}
export function lerBase(result: Record<string, unknown>): ResultadoBase {
  const data = obj(result.data) ?? {};
  const lista = (v: unknown) => (Array.isArray(v) ? v.map(x => txt(obj(x)?.mensagem) ?? txt(x) ?? JSON.stringify(x)) : []);
  return {
    baseRG: txt(data.baseRG), baseSN: txt(data.baseSN), avisos: lista(data.avisos), erros: lista(data.erros),
    memoria: Array.isArray(result.memory) ? result.memory as ResultadoBase['memoria'] : [],
    appVersion: txt(result.app_version), dbVersion: txt(result.db_version),
  };
}
/** Base da calculadora em texto com 2 casas ("883.5" → "883.50"), para o campo da seção 4. */
export function baseParaCampo(v: string): string | null {
  const m = /^(\d+)(?:\.(\d{1,2}))?$/.exec(v);
  return m ? moedaBr(`${m[1]}.${((m[2] ?? '') + '00').slice(0, 2)}`) : null;
}

// ------------------------------------------------------------------ comparação com a nota
export interface LinhaComparacao { rotulo: string; calculado: string | null; oficial: string | null; igual: boolean | null; percentual: boolean }
const norm = (v: string) => { const [i, d = ''] = v.split('.'); const dd = d.replace(/0+$/, ''); return `${BigInt(i)}${dd ? '.' + dd : ''}`; };
export function iguais(a: string | null, b: string | null): boolean | null {
  if (a == null || b == null) return null;
  if (!/^\d+(\.\d+)?$/.test(a) || !/^\d+(\.\d+)?$/.test(b)) return a === b;
  return norm(a) === norm(b);
}
export function comparar(r: ResultadoCalculo, oficial: Record<string, string | null> | null): LinhaComparacao[] {
  if (!oficial) return [];
  const red = (t: Tributo) => t.reducao ?? '0';
  const linhas: [string, string | null, string, boolean][] = [
    ['Base de cálculo', r.base, 'vbc', false],
    ['IBS estadual — alíquota nominal', r.ibsUf.nominal, 'p_ibs_uf', true],
    ['IBS estadual — redução', red(r.ibsUf), 'p_red_ibs_uf', true],
    ['IBS estadual — alíquota efetiva', r.ibsUf.efetiva, 'p_efet_ibs_uf', true],
    ['IBS estadual — valor', r.ibsUf.valor, 'v_ibs_uf', false],
    ['IBS municipal — alíquota nominal', r.ibsMun.nominal, 'p_ibs_mun', true],
    ['IBS municipal — redução', red(r.ibsMun), 'p_red_ibs_mun', true],
    ['IBS municipal — alíquota efetiva', r.ibsMun.efetiva, 'p_efet_ibs_mun', true],
    ['IBS municipal — valor', r.ibsMun.valor, 'v_ibs_mun', false],
    ['IBS total', r.ibs, 'v_ibs', false],
    ['CBS — alíquota nominal', r.cbs.nominal, 'p_cbs', true],
    ['CBS — redução', red(r.cbs), 'p_red_cbs', true],
    ['CBS — alíquota efetiva', r.cbs.efetiva, 'p_efet_cbs', true],
    ['CBS — valor', r.cbs.valor, 'v_cbs', false],
  ];
  return linhas
    .map(([rotulo, calc, k, percentual]) => ({ rotulo, calculado: calc, oficial: oficial[k] ?? null, igual: iguais(calc, oficial[k] ?? null), percentual }))
    .filter(l => l.oficial !== null || !/redução/.test(l.rotulo));
}

// ------------------------------------------------------------------ situação da conferência
export type Situacao = 'calculado' | 'simulado' | 'incompativel' | 'indisponivel';
export const SITUACAO_ROTULO: Record<Situacao, string> = {
  calculado: 'Calculado', simulado: 'Simulado', incompativel: 'Incompatível', indisponivel: 'Indisponível',
};
const INDISPONIVEL = new Set(['RTC_DISABLED', 'RTC_UNAVAILABLE', 'RTC_INVALID_RESPONSE']);
/** Erro da API → situação: recusa da calculadora = incompatível; serviço fora = indisponível; dado do formulário = null. */
export function situacaoDoErro(code: string | undefined, status: number | undefined): Situacao | null {
  if (code && INDISPONIVEL.has(code)) return 'indisponivel';
  if (code === 'RTC_INPUT_REJECTED') return 'incompativel';
  if (status === undefined || status >= 500 || status === 0) return 'indisponivel';
  return null;
}
export function situacaoDoCalculo(r: ResultadoCalculo, e: Estado): Situacao {
  return r.simulado || ajustado(e) || exigeAliquotas(e) ? 'simulado' : 'calculado';
}

// ------------------------------------------------------------------ navegação a partir da nota/rascunho
export interface Destino { companyId: string; origem: 'documento' | 'rascunho'; id: string; ambiente: string; versao?: number }
export function urlConferencia(d: Destino): string {
  const q = new URLSearchParams({ view: 'calculadora-rtc', company_id: d.companyId, origem: d.origem, id: d.id, ambiente: d.ambiente });
  if (d.versao !== undefined) q.set('versao', String(d.versao));
  return `?${q}`;
}
export function lerDestino(search: string): Omit<Destino, 'companyId'> & { companyId: string | null } | null {
  const q = new URLSearchParams(search);
  const origem = q.get('origem');
  const id = q.get('id');
  const ambiente = q.get('ambiente');
  if ((origem !== 'documento' && origem !== 'rascunho') || !id || !ambiente) return null;
  const versao = q.get('versao');
  if (origem === 'rascunho' && !(versao && /^\d+$/.test(versao))) return null;
  return { companyId: q.get('company_id'), origem, id, ambiente, ...(versao ? { versao: Number(versao) } : {}) };
}
/** Chave do contexto da conferência: resposta que chega depois de trocar empresa, ambiente ou origem é descartada. */
export const chaveContexto = (companyId: string | undefined, ambiente: string | undefined, origem: string) =>
  `${companyId ?? ''}|${ambiente ?? ''}|${origem}`;
/** Abre a conferência: na mesma aba (a tela de origem fica no histórico) ou em nova aba (editor de rascunho). */
export function irParaConferencia(d: Destino, novaAba = false): void {
  const url = urlConferencia(d);
  if (novaAba) { window.open(url, '_blank', 'noopener'); return; }
  window.history.pushState({}, '', url);
  window.dispatchEvent(new PopStateEvent('popstate'));
}
