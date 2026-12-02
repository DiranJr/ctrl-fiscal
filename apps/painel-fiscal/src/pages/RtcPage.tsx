import React, { useEffect, useMemo, useRef, useState } from 'react';
import { Alert, Badge, Button, Input, PageHeader, Select, Skeleton, useDebouncedValue } from '@ctrl-fiscal/ui';
import { ProblemDetailsException, formatCurrencyPtBr } from '@ctrl-fiscal/api-client';
import type { Draft, FiscalDocument, RtcResponse, RtcSource } from '@ctrl-fiscal/api-client';
import { useFiscal } from '../context/FiscalContext.js';
import { ScreenSection, InfoTile } from '../components/screen/ScreenSection.js';
import * as C from '../components/rtcConferencia.js';

type Acao = 'fonte' | 'consulta' | 'base' | 'calculo';
type Modo = 'ISSUED' | 'RECEIVED' | 'DRAFT' | 'MANUAL';
interface Falha { situacao: C.Situacao | null; mensagem: string; motivo?: string }

const CAMPO_API: Record<string, C.Chave | 'ajustes'> = {
  vServ: 'vserv', vDescIncond: 'vdescincond', vISSQN: 'vissqn', vPIS: 'vpis', vCOFINS: 'vcofins',
  regApIBSCBSSN: 'regapibscbssn', opSimpNac: 'opsimpnac', situacao: 'situacao', ajustes: 'ajustes', year: 'data',
  on: 'data', occurred_at: 'hora', nbs: 'nbs', cIndOp: 'cindop', cClassTrib: 'cclasstrib', cTribNac: 'ctribnac',
  municipality: 'municipio', uf: 'uf', cst: 'cst', base: 'base',
  cbs: 'p_cbs', ibsEstadual: 'p_ibs_uf', ibsMunicipal: 'p_ibs_mun',
};

function lerFalha(e: unknown): { code?: string; status?: number; mensagem: string; campos: C.Erros; motivo?: string } {
  if (e instanceof ProblemDetailsException) {
    const p = e.problem;
    const campos: C.Erros = {};
    let motivo: string | undefined;
    for (const [campo, msgs] of Object.entries(e.formatFieldErrors())) {
      const ultimo = campo.split('.').pop() ?? campo;
      const chave = CAMPO_API[ultimo];
      if (chave) campos[chave] = msgs.join(' ');
      else motivo = msgs.join(' ');
    }
    return { code: p.code, status: p.status, mensagem: p.detail || p.title, campos, motivo };
  }
  return { mensagem: 'Não foi possível falar com o servidor. Os dados informados foram mantidos.', campos: {} };
}

const pct = (v: string | null) => (v == null ? '—' : `${v.replace('.', ',')}%`);
const brl = (v: string | null) => (v == null ? '—' : formatCurrencyPtBr(v));
const SITUACAO_BADGE: Record<C.Situacao, string> = {
  calculado: 'VALID', simulado: 'SCHEDULED', incompativel: 'REJECTED', indisponivel: 'UNKNOWN',
};

/** Campo com rótulo acima, máscara BR, origem visível e ausência destacada. */
const CampoRtc: React.FC<{
  k: C.Chave; estado: C.Estado; erro?: string; onChange: (k: C.Chave, v: string) => void;
  mascara?: (v: string) => string; placeholder?: string; inputMode?: React.HTMLAttributes<HTMLInputElement>['inputMode'];
  opcoes?: { value: string; label: string }[]; required?: boolean; ajuda?: string;
}> = ({ k, estado, erro, onChange, mascara, placeholder, inputMode, opcoes, required, ajuda }) => {
  const c = estado.campos[k];
  const origem = C.textoOrigem(c.origem);
  const helper = [ajuda, origem].filter(Boolean).join(' · ');
  return (
    <div className="rtc-campo" data-origem={c.origem.kind}>
      {opcoes
        ? <Select id={`rtc-${k}`} label={C.ROTULOS[k]} value={c.valor} required={required} error={erro} helperText={helper}
            options={[{ value: '', label: 'Não informado' }, ...opcoes]} onChange={e => onChange(k, e.target.value)} />
        : <Input id={`rtc-${k}`} label={C.ROTULOS[k]} value={c.valor} required={required} error={erro} helperText={helper}
            placeholder={placeholder} inputMode={inputMode} autoComplete="off"
            onChange={e => onChange(k, mascara ? mascara(e.target.value) : e.target.value)} />}
    </div>
  );
};

const OPSIMPNAC = [
  { value: '1', label: '1 — Não optante' }, { value: '2', label: '2 — Optante MEI' },
  { value: '3', label: '3 — Optante ME/EPP' }, { value: '4', label: '4 — Optante (excesso de sublimite)' },
];
const REGAP = [
  { value: '1', label: '1 — Regime regular' }, { value: '2', label: '2 — Simples Nacional (valores fixos)' },
  { value: '3', label: '3 — Simples Nacional (regime regular por opção)' },
];
const SITUACOES = [
  { value: 'comum', label: 'Comum' }, { value: 'salaoParceiro', label: 'Salão parceiro (06.01)' },
  { value: 'locacao9903', label: 'Locação de imóveis (99.03)' },
];
const TIPOS_AJUSTE = [
  { value: '101', label: '101 — Reembolso/repasse' }, { value: '102', label: '102' }, { value: '103', label: '103' },
  { value: '104', label: '104' }, { value: '105', label: '105' }, { value: '199', label: '199 — Outros (descrever)' },
  { value: '9', label: '9 — Informativo (não deduz)' },
];

export const RtcPage: React.FC = () => {
  const { currentCompany, clients } = useFiscal();
  const companyId = currentCompany?.id;
  const ambiente = currentCompany?.environment ?? 'mock';
  const fuso = currentCompany?.timezone || 'America/Sao_Paulo';
  const canView = !!currentCompany?.permissions?.includes('view');

  const destinoUrl = useMemo(() => C.lerDestino(window.location.search), []);
  const destinoOutraEmpresa = !!destinoUrl && !!destinoUrl.companyId && destinoUrl.companyId !== companyId;

  const [modo, setModo] = useState<Modo>(destinoUrl?.origem === 'rascunho' ? 'DRAFT' : 'ISSUED');
  const [fonte, setFonte] = useState<RtcSource | null>(null);
  const [trocandoFonte, setTrocandoFonte] = useState(!destinoUrl);
  const [estado, setEstado] = useState<C.Estado>(C.estadoVazio);
  const [erros, setErros] = useState<C.Erros>({});
  const [ocupado, setOcupado] = useState<Partial<Record<Acao, boolean>>>({});
  const [falhas, setFalhas] = useState<Partial<Record<Acao, Falha | null>>>({});
  const [consulta, setConsulta] = useState<{ resp: RtcResponse; chave: string; listas: string } | null>(null);
  const [base, setBase] = useState<{ r: C.ResultadoBase; chave: string } | null>(null);
  const [calc, setCalc] = useState<{ r: C.ResultadoCalculo; resp: RtcResponse; chave: string; situacao: C.Situacao } | null>(null);
  const [calcFalha, setCalcFalha] = useState<{ chave: string; situacao: C.Situacao } | null>(null);

  // Contexto da resposta: empresa, ambiente e origem. Resposta que chega depois de mudar é descartada.
  const ctx = C.chaveContexto(companyId, ambiente, fonte ? `${fonte.source.kind}:${fonte.source.id}:${fonte.source.version ?? ''}` : 'manual');
  const ctxRef = useRef(ctx); ctxRef.current = ctx;
  const estadoRef = useRef(estado); estadoRef.current = estado;
  const seq = useRef<Record<Acao, number>>({ fonte: 0, consulta: 0, base: 0, calculo: 0 });

  const chaveConsulta = (e: C.Estado) => JSON.stringify(C.montarConsulta(e).body);
  const chaveListas = (e: C.Estado) => `${e.campos.data.valor}|${e.campos.nbs.valor}`;
  const chaveBase = (e: C.Estado) => JSON.stringify(C.montarBase(e).body);
  const chaveCalculo = (e: C.Estado) => `${JSON.stringify(C.montarCalculo(e, fuso).body)}|${C.ajustado(e)}`;

  // Troca de ambiente do workspace com a tela aberta: a origem de outro ambiente sai de cena.
  const ambienteAnterior = useRef(ambiente);
  useEffect(() => {
    if (ambienteAnterior.current === ambiente) return;
    ambienteAnterior.current = ambiente;
    setFonte(null); setEstado(C.estadoVazio()); setConsulta(null); setBase(null); setCalc(null); setTrocandoFonte(true);
  }, [ambiente]);

  async function executar<T>(acao: Acao, chaveAtual: () => string, chamada: () => Promise<T>, ok: (v: T) => void,
    erro?: (f: ReturnType<typeof lerFalha>) => void) {
    const n = ++seq.current[acao];
    const ctxEnvio = ctxRef.current;
    const chave = chaveAtual();
    const vigente = () => seq.current[acao] === n && ctxRef.current === ctxEnvio && chaveAtual() === chave;
    setOcupado(o => ({ ...o, [acao]: true }));
    setFalhas(f => ({ ...f, [acao]: null }));
    try {
      const v = await chamada();
      if (vigente()) ok(v);
    } catch (e) {
      if (!vigente()) return;
      const f = lerFalha(e);
      setErros(x => ({ ...x, ...f.campos }));
      setFalhas(x => ({ ...x, [acao]: { situacao: C.situacaoDoErro(f.code, f.status), mensagem: f.mensagem, motivo: f.motivo } }));
      erro?.(f);
    } finally {
      if (seq.current[acao] === n) setOcupado(o => ({ ...o, [acao]: false }));
    }
  }

  const alterar = (k: C.Chave, v: string, origem?: C.Origem) => {
    setEstado(e => C.editar(e, k, v, origem));
    setErros(x => { const { [k]: _, ...resto } = x; return resto; });
  };
  const alterarAjustes = (lista: C.Ajuste[] | null) => {
    setEstado(e => C.editarAjustes(e, lista));
    setErros(x => { const { ajustes: _, ...resto } = x; return resto; });
  };

  const carregarFonte = (alvo: { origem: 'documento' | 'rascunho'; id: string; versao?: number; ambiente: string }) => {
    if (!companyId) return;
    setConsulta(null); setBase(null); setCalc(null); setCalcFalha(null); setErros({});
    void executar('fonte', () => `${alvo.origem}:${alvo.id}:${alvo.versao ?? ''}`,
      () => (alvo.origem === 'documento'
        ? clients.fiscal.rtcSourceDocument(companyId, alvo.id, alvo.ambiente)
        : clients.fiscal.rtcSourceDraft(companyId, alvo.id, alvo.versao!, alvo.ambiente)),
      f => { setFonte(f); setEstado(C.preencher(f)); setTrocandoFonte(false); });
  };

  // Entrada pela nota ou pelo rascunho (?origem=&id=&versao=&ambiente=): carrega uma vez, só na mesma empresa.
  const carregouDestino = useRef(false);
  useEffect(() => {
    if (carregouDestino.current || !destinoUrl || destinoOutraEmpresa || !companyId || !canView) return;
    carregouDestino.current = true;
    carregarFonte(destinoUrl);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [companyId, canView]);

  const manual = () => {
    setFonte(null); setEstado(C.estadoVazio()); setConsulta(null); setBase(null); setCalc(null); setCalcFalha(null);
    setErros({}); setTrocandoFonte(false); setModo('MANUAL');
  };

  const focarPrimeiroErro = (e: C.Erros) => {
    const k = (C.CHAVES as readonly string[]).find(c => e[c as C.Chave]) ?? (e.ajustes ? 'ajustes' : null);
    if (k) setTimeout(() => document.getElementById(`rtc-${k}`)?.focus(), 0);
  };

  const consultar = (ev: React.FormEvent) => {
    ev.preventDefault();
    if (!companyId) return;
    const { body, erros: e } = C.montarConsulta(estado);
    setErros(x => ({ ...x, ...e }));
    if (!body) { focarPrimeiroErro(e); return; }
    void executar('consulta', () => chaveConsulta(estadoRef.current), () => clients.fiscal.rtcClassifications(companyId, body),
      resp => setConsulta({ resp, chave: chaveConsulta(estadoRef.current), listas: chaveListas(estadoRef.current) }),
      () => setConsulta(null)); // falha (inclusive calculadora desligada) não deixa resultado anterior à vista
  };

  const calcularBase = (ev: React.FormEvent) => {
    ev.preventDefault();
    if (!companyId) return;
    const { body, erros: e } = C.montarBase(estado);
    setErros(x => ({ ...x, ...e }));
    if (!body) { focarPrimeiroErro(e); return; }
    void executar('base', () => chaveBase(estadoRef.current), () => clients.fiscal.rtcBase(companyId, body),
      resp => setBase({ r: C.lerBase(resp.result), chave: chaveBase(estadoRef.current) }),
      () => setBase(null));
  };

  const calcular = (ev: React.FormEvent) => {
    ev.preventDefault();
    if (!companyId) return;
    const { body, erros: e } = C.montarCalculo(estado, fuso);
    setErros(x => ({ ...x, ...e }));
    if (!body) { focarPrimeiroErro(e); return; }
    setCalcFalha(null);
    void executar('calculo', () => chaveCalculo(estadoRef.current), () => clients.fiscal.rtcCalculate(companyId, body),
      resp => {
        const r = C.lerCalculo(resp.result);
        const chave = chaveCalculo(estadoRef.current);
        if (r) setCalc({ r, resp, chave, situacao: C.situacaoDoCalculo(r, estadoRef.current) });
        else { setCalc(null); setFalhas(x => ({ ...x, calculo: { situacao: 'indisponivel', mensagem: 'A calculadora respondeu em formato não reconhecido.' } })); }
      },
      f => { const s = C.situacaoDoErro(f.code, f.status); setCalc(null); if (s) setCalcFalha({ chave: chaveCalculo(estadoRef.current), situacao: s }); });
  };

  if (!currentCompany) return null;
  if (!canView) {
    return <div className="pf-stack">
      <PageHeader title="Conferir IBS/CBS" />
      <Alert variant="error" title="Sem permissão">É necessária a permissão Consultar neste workspace.</Alert>
    </div>;
  }

  const consultaVigente = consulta && consulta.listas === chaveListas(estado) ? consulta : null;
  const validacaoVigente = consulta && consulta.chave === chaveConsulta(estado);
  const baseVigente = base && base.chave === chaveBase(estado) ? base : null;
  const calcVigente = calc && calc.chave === chaveCalculo(estado) ? calc : null;
  const falhaCalcVigente = calcFalha && calcFalha.chave === chaveCalculo(estado) ? calcFalha : null;
  const faltando = C.CHAVES.filter(k => estado.campos[k].origem.kind === 'MISSING' && !estado.campos[k].valor && k !== 'base' && !k.startsWith('p_'));
  const simulacao = C.ajustado(estado);
  const comp = calcVigente && fonte?.official ? C.comparar(calcVigente.r, fonte.official) : [];
  const campo = (k: C.Chave, extra: Partial<React.ComponentProps<typeof CampoRtc>> = {}) =>
    <CampoRtc k={k} estado={estado} erro={erros[k]} onChange={(kk, v) => alterar(kk, v)} {...extra} />;

  return (
    <div className="pf-stack rtc">
      <PageHeader title="Conferir IBS/CBS"
        description="Confira classificação, base e valores de IBS/CBS pela calculadora oficial da Receita Federal (RTC), a partir de uma nota, de um rascunho ou de dados informados." />
      <Alert variant="warning" title="Conferência — não é autorização">
        O resultado não altera notas, rascunhos nem perfis e não substitui a validação da Sefin. Valores de 2027 em diante com
        alíquotas informadas são simulação.
      </Alert>
      {destinoOutraEmpresa && (
        <Alert variant="info" title="Origem de outro workspace">
          O link aponta para uma nota ou rascunho de outro workspace. Ele não foi carregado; escolha uma origem deste workspace.
        </Alert>
      )}

      {/* 1. Documento de origem */}
      <ScreenSection title="1. Documento de origem"
        description={`Workspace ${currentCompany.display_name || currentCompany.name} · ambiente ${ambiente}. Somente leitura: nada é gravado na origem.`}
        actions={fonte && !trocandoFonte ? <Button variant="outline" size="sm" onClick={() => setTrocandoFonte(true)}>Trocar origem</Button> : undefined}>
        {ocupado.fonte && <div aria-busy="true" aria-label="Carregando origem" className="pf-stack"><Skeleton height="1.25rem" width="50%" /><Skeleton height="4rem" /></div>}
        {falhas.fonte && (
          <Alert variant="error" title="Origem não carregada">{falhas.fonte.mensagem} Os dados já informados foram mantidos.</Alert>
        )}
        {fonte && !ocupado.fonte && <ResumoFonte fonte={fonte} />}
        {!fonte && !trocandoFonte && !ocupado.fonte && (
          <p className="rtc-nota">Preenchimento manual: todos os campos vêm do que você informar.</p>
        )}
        {trocandoFonte && (
          <SeletorOrigem companyId={currentCompany.id} ambiente={ambiente} modo={modo} setModo={setModo}
            onEscolher={alvo => carregarFonte(alvo)} onManual={manual} onCancelar={fonte ? () => setTrocandoFonte(false) : undefined} />
        )}
        {(fonte || modo === 'MANUAL') && faltando.length > 0 && (
          <Alert variant="warning" title={`${faltando.length} campo(s) sem valor na origem`}>
            {faltando.map(k => C.ROTULOS[k]).join(', ')}. Ausente não vira zero: informe antes de calcular.
          </Alert>
        )}
        {simulacao && (
          <Alert variant="info" title="Simulação com ajustes">
            Há campos alterados em relação à origem (marcados como “Ajuste de simulação”). O resultado será simulado e a origem não muda.
          </Alert>
        )}
      </ScreenSection>

      {/* 2. Classificação e local — Enter consulta códigos e compatibilidade */}
      <ScreenSection title="2. Classificação e local" description="Data do fato gerador, códigos da operação e local de incidência (não o município do prestador).">
        <form onSubmit={consultar} noValidate aria-label="Consulta de códigos e compatibilidade" className="pf-stack">
          <div className="pf-form-grid">
            {campo('data', { mascara: C.mascaraData, placeholder: 'dd/mm/aaaa', inputMode: 'numeric', required: true })}
            {campo('hora', { mascara: C.mascaraHora, placeholder: 'hh:mm:ss', inputMode: 'numeric',
              ajuda: `Fuso do workspace: ${fuso}` })}
            {campo('nbs', { inputMode: 'numeric', placeholder: '9 dígitos', required: true })}
            {campo('ctribnac', { inputMode: 'numeric' })}
            {campo('cindop', { inputMode: 'numeric' })}
            {campo('cst', { inputMode: 'numeric' })}
            {campo('cclasstrib', { inputMode: 'numeric' })}
            {campo('municipio', { inputMode: 'numeric', placeholder: '7 dígitos' })}
            {campo('uf', { opcoes: C.UFS.map(u => ({ value: u, label: u })) })}
          </div>
          <div className="pf-actions-row">
            <Button type="submit" variant="outline" isLoading={!!ocupado.consulta}>Consultar códigos e compatibilidade</Button>
          </div>
          {falhas.consulta && <FalhaAlert f={falhas.consulta} />}
          {consulta && !consultaVigente && <p className="rtc-nota" role="status">Data ou NBS alteradas: consulte de novo.</p>}
          {consultaVigente && (
            <ResultadoConsulta resp={consultaVigente.resp} validacaoVigente={!!validacaoVigente}
              onIndicador={v => alterar('cindop', v, { kind: 'ENGINE', detail: 'Escolhido na lista de indicadores da calculadora.' })}
              onClassificacao={(cst, cls) => {
                const o: C.Origem = { kind: 'ENGINE', detail: 'Escolhido na lista de classificações da calculadora.' };
                alterar('cst', cst, o); alterar('cclasstrib', cls, o);
              }} />
          )}
        </form>
      </ScreenSection>

      {/* 3. Composição da base — Enter calcula a base */}
      <ScreenSection title="3. Composição da base"
        description="A base IBS/CBS da NFS-e pela calculadora: valor do serviço menos desconto incondicional, ajustes, ISSQN (até 2032) e PIS/COFINS (até 2026). Retenções não deduzem a base.">
        <form onSubmit={calcularBase} noValidate aria-label="Cálculo da base" className="pf-stack">
          <div className="pf-form-grid">
            {campo('vserv', { inputMode: 'decimal', placeholder: '0,00' })}
            {campo('vdescincond', { inputMode: 'decimal', placeholder: '0,00' })}
            {campo('vissqn', { inputMode: 'decimal', placeholder: '0,00' })}
            {campo('vpis', { inputMode: 'decimal', placeholder: '0,00' })}
            {campo('vcofins', { inputMode: 'decimal', placeholder: '0,00' })}
            {campo('opsimpnac', { opcoes: OPSIMPNAC })}
            {(estado.campos.opsimpnac.valor === '3' || estado.campos.opsimpnac.valor === '4') && campo('regapibscbssn', { opcoes: REGAP })}
            {campo('situacao', { opcoes: SITUACOES })}
          </div>
          <EditorAjustes estado={estado} erro={erros.ajustes} onChange={alterarAjustes} />
          {fonte && fonte.not_in_base.length > 0 && (
            <details className="rtc-detalhes">
              <summary>Informações da origem que não entram na base ({fonte.not_in_base.length})</summary>
              <dl className="pf-dl">{fonte.not_in_base.map(i => <React.Fragment key={i.label}><dt>{i.label}</dt><dd className="ui-mono">{i.value}</dd></React.Fragment>)}</dl>
            </details>
          )}
          <div className="pf-actions-row">
            <Button type="submit" variant="outline" isLoading={!!ocupado.base}>Calcular a base</Button>
          </div>
          {falhas.base && <FalhaAlert f={falhas.base} />}
          {base && !baseVigente && <p className="rtc-nota" role="status">Componentes alterados: calcule a base de novo.</p>}
          {baseVigente && <ResultadoDaBase r={baseVigente.r}
            onUsar={v => alterar('base', v, { kind: 'CALC', detail: 'Base calculada pela calculadora (base-calculo-unificada-nfse).' })} />}
        </form>
      </ScreenSection>

      {/* 4. Resultado e comparação — Enter calcula IBS/CBS */}
      <ScreenSection title="4. Resultado e comparação" description="Cálculo de CBS, IBS estadual e IBS municipal sobre a base informada.">
        <form onSubmit={calcular} noValidate aria-label="Cálculo de IBS/CBS" className="pf-stack">
          <div className="pf-form-grid">
            {campo('base', { inputMode: 'decimal', placeholder: '0,00',
              ajuda: 'Use a base calculada na seção 3 ou digite uma base conferida.' })}
            {C.exigeAliquotas(estado) && (['p_cbs', 'p_ibs_uf', 'p_ibs_mun'] as const).map(k =>
              <React.Fragment key={k}>{campo(k, { inputMode: 'decimal', placeholder: '0,0000', ajuda: 'Simulação: até 4 casas.' })}</React.Fragment>)}
          </div>
          <div className="pf-actions-row">
            <Button type="submit" variant="primary" isLoading={!!ocupado.calculo}>Calcular IBS/CBS</Button>
          </div>
          {falhas.calculo && <FalhaAlert f={falhas.calculo} />}
          {falhaCalcVigente && <p><Badge status={SITUACAO_BADGE[falhaCalcVigente.situacao]} customLabel={C.SITUACAO_ROTULO[falhaCalcVigente.situacao]} size="md" /></p>}
          {calc && !calcVigente && <p className="rtc-nota" role="status">Dados alterados depois do cálculo: o resultado anterior foi descartado. Calcule de novo.</p>}
          {!calc && !falhas.calculo && !ocupado.calculo && <p className="rtc-nota">Nenhum cálculo ainda.</p>}
          {calcVigente && <ResultadoDoCalculo c={calcVigente} comp={comp} fonte={fonte} simulacao={simulacao} />}
        </form>
      </ScreenSection>
    </div>
  );
};

const FalhaAlert: React.FC<{ f: Falha }> = ({ f }) => (
  <Alert variant={f.situacao === 'indisponivel' ? 'warning' : 'error'}
    title={f.situacao === 'indisponivel' ? 'Calculadora indisponível' : f.situacao === 'incompativel' ? 'Recusado pela calculadora' : 'Não concluído'}>
    {f.mensagem}{f.motivo && f.motivo !== f.mensagem ? ` ${f.motivo}` : ''} Os dados informados foram mantidos.
  </Alert>
);

const ResumoFonte: React.FC<{ fonte: RtcSource }> = ({ fonte }) => {
  const s = fonte.source;
  const titulo = s.kind === 'DRAFT' ? `Rascunho — versão salva v${s.version}`
    : `NFS-e ${s.direction === 'RECEIVED' ? 'recebida' : 'emitida'}${s.number ? ` nº ${s.number}` : ''}`;
  return (
    <div className="pf-stack" style={{ gap: '0.5rem' }}>
      <div className="pf-grid-tiles">
        <InfoTile label="Origem">{titulo}</InfoTile>
        <InfoTile label="Dados lidos de">{s.origin === 'OFFICIAL_XML' ? 'XML oficial' : s.origin === 'SAVED_VERSION' ? `Versão salva v${s.version}` : 'Registro (sem XML)'}</InfoTile>
        <InfoTile label="Situação">{s.status}{s.simulated ? ' · simulação' : ''}</InfoTile>
        <InfoTile label="Ambiente">{s.environment}</InfoTile>
      </div>
      {s.kind === 'DRAFT' && (
        <p className="rtc-nota">Usa somente a versão salva v{s.version}. Alterações não salvas no editor não entram; se o rascunho mudar, recarregue a origem.</p>
      )}
      <p className="rtc-nota">{fonte.notice}</p>
    </div>
  );
};

const SeletorOrigem: React.FC<{
  companyId: string; ambiente: string; modo: Modo; setModo: (m: Modo) => void;
  onEscolher: (a: { origem: 'documento' | 'rascunho'; id: string; versao?: number; ambiente: string }) => void;
  onManual: () => void; onCancelar?: () => void;
}> = ({ companyId, ambiente, modo, setModo, onEscolher, onManual, onCancelar }) => {
  const { clients } = useFiscal();
  const [busca, setBusca] = useState('');
  const termo = useDebouncedValue(busca.trim(), 350);
  const [itens, setItens] = useState<{ docs: FiscalDocument[]; drafts: Draft[] }>({ docs: [], drafts: [] });
  const [estadoLista, setEstadoLista] = useState<'carregando' | 'ok' | 'erro'>('carregando');
  const [erroLista, setErroLista] = useState('');
  const [recarga, setRecarga] = useState(0);

  useEffect(() => {
    if (modo === 'MANUAL') return;
    let vivo = true;
    setEstadoLista('carregando');
    const p = modo === 'DRAFT'
      ? clients.fiscal.getDrafts(companyId, 1, 50, 'all').then(r => ({ docs: [], drafts: r.items
        .filter(d => !d.environment || d.environment === ambiente)
        .filter(d => !termo || `${d.customer_name ?? d.customer?.name ?? ''} ${d.service?.description ?? ''} ${d.id}`.toLowerCase().includes(termo.toLowerCase())) }))
      : clients.fiscal.getDocuments(companyId, { direction: modo, query: termo || undefined, environment: ambiente, page: 1, page_size: 10 })
        .then(r => ({ docs: r.items, drafts: [] }));
    p.then(v => { if (vivo) { setItens(v); setEstadoLista('ok'); } })
      .catch(e => { if (vivo) { setErroLista(lerFalha(e).mensagem); setEstadoLista('erro'); } });
    return () => { vivo = false; };
  }, [clients, companyId, ambiente, modo, termo, recarga]);

  const MODOS: { id: Modo; label: string }[] = [
    { id: 'ISSUED', label: 'Nota emitida' }, { id: 'RECEIVED', label: 'Nota recebida' },
    { id: 'DRAFT', label: 'Rascunho' }, { id: 'MANUAL', label: 'Informar manualmente' },
  ];
  return (
    <div className="pf-stack rtc-seletor">
      <div role="radiogroup" aria-label="Tipo de origem" className="rtc-modos">
        {MODOS.map(m => (
          <label key={m.id} className="rtc-modo" data-ativo={modo === m.id}>
            <input type="radio" name="rtc-modo" value={m.id} checked={modo === m.id}
              onChange={() => { setModo(m.id); setBusca(''); if (m.id === 'MANUAL') onManual(); }} />
            {m.label}
          </label>
        ))}
      </div>
      {modo !== 'MANUAL' && (
        <>
          <Input label={modo === 'DRAFT' ? 'Buscar rascunho (tomador, descrição)' : 'Buscar nota (número, chave, nome, CNPJ)'}
            value={busca} onChange={e => setBusca(e.target.value)} type="search" autoComplete="off"
            helperText={`Somente deste workspace e do ambiente ${ambiente}.`} />
          {estadoLista === 'carregando' && <div aria-busy="true" aria-label="Carregando lista"><Skeleton height="3rem" /></div>}
          {estadoLista === 'erro' && <Alert variant="error" title="Lista não carregada"
            action={<Button size="sm" variant="outline" onClick={() => setRecarga(x => x + 1)}>Tentar de novo</Button>}>{erroLista}</Alert>}
          {estadoLista === 'ok' && (modo === 'DRAFT' ? itens.drafts.length : itens.docs.length) === 0 && (
            <p className="rtc-nota">{termo ? 'Nada encontrado para a busca.' : modo === 'DRAFT' ? 'Nenhum rascunho neste ambiente.' : 'Nenhuma nota neste ambiente.'}</p>
          )}
          {estadoLista === 'ok' && (
            <ul className="rtc-lista" aria-label={modo === 'DRAFT' ? 'Rascunhos' : 'Notas'}>
              {modo === 'DRAFT' ? itens.drafts.map(d => (
                <li key={d.id}>
                  <div className="rtc-lista-texto">
                    <strong>{d.customer_name || d.customer?.name || 'Tomador não informado'}</strong>
                    <span>{brl(d.amount)} · competência {d.competence} · versão salva v{d.version} · {d.status}</span>
                  </div>
                  <Button size="sm" variant="outline" aria-label={`Usar versão salva v${d.version} do rascunho de ${d.customer_name || 'tomador não informado'}`}
                    onClick={() => onEscolher({ origem: 'rascunho', id: d.id, versao: d.version, ambiente })}>Usar v{d.version}</Button>
                </li>
              )) : itens.docs.map(d => {
                const parte = modo === 'ISSUED' ? d.recipient : d.issuer;
                return (
                  <li key={d.id}>
                    <div className="rtc-lista-texto">
                      <strong>NFS-e {d.number ? `nº ${d.number}` : 'sem número'} · {parte?.name || '—'}</strong>
                      <span>{brl(d.amount ?? null)} · {d.issued_at ? `emitida em ${new Date(d.issued_at).toLocaleDateString('pt-BR')}` : 'sem data de emissão'} · {d.status}</span>
                    </div>
                    <Button size="sm" variant="outline" aria-label={`Usar NFS-e ${d.number ?? ''}`}
                      onClick={() => onEscolher({ origem: 'documento', id: d.id, ambiente })}>Usar esta nota</Button>
                  </li>
                );
              })}
            </ul>
          )}
        </>
      )}
      {onCancelar && <div><Button variant="ghost" size="sm" onClick={onCancelar}>Manter a origem atual</Button></div>}
    </div>
  );
};

const EditorAjustes: React.FC<{ estado: C.Estado; erro?: string; onChange: (l: C.Ajuste[] | null) => void }> = ({ estado, erro, onChange }) => {
  const lista = estado.ajustes;
  const o = estado.ajustesOrigem;
  return (
    <fieldset className="rtc-ajustes rtc-campo" data-origem={o.kind} id="rtc-ajustes" tabIndex={-1} aria-describedby="rtc-ajustes-msg">
      <legend>Documentos de ajuste da base (reembolso, repasse, ressarcimento)</legend>
      <label className="rtc-check">
        <input type="checkbox" checked={lista !== null && lista.length === 0}
          onChange={e => onChange(e.target.checked ? [] : null)} />
        Não há documentos de ajuste
      </label>
      {(lista ?? []).map((a, i) => (
        <div key={i} className="pf-form-grid rtc-ajuste">
          <Select label={`Tipo do ajuste ${i + 1}`} value={a.tipo} options={[{ value: '', label: 'Escolha' }, ...TIPOS_AJUSTE]}
            onChange={e => onChange(lista!.map((x, j) => (j === i ? { ...x, tipo: e.target.value } : x)))} />
          <Input label={`Valor do ajuste ${i + 1}`} value={a.valor} inputMode="decimal" placeholder="0,00"
            onChange={e => onChange(lista!.map((x, j) => (j === i ? { ...x, valor: e.target.value } : x)))} />
          <Input label={`Descrição do ajuste ${i + 1}`} value={a.descricao} maxLength={150}
            onChange={e => onChange(lista!.map((x, j) => (j === i ? { ...x, descricao: e.target.value } : x)))} />
          <div className="rtc-ajuste-remover"><Button size="sm" variant="ghost" onClick={() => onChange(lista!.filter((_, j) => j !== i))}>Remover ajuste {i + 1}</Button></div>
        </div>
      ))}
      <div><Button size="sm" variant="outline" onClick={() => onChange([...(lista ?? []), { tipo: '', valor: '', descricao: '' }])}>Adicionar ajuste</Button></div>
      <span id="rtc-ajustes-msg" role={erro ? 'alert' : undefined} className={erro ? 'rtc-erro' : 'rtc-nota'}>
        {erro || C.textoOrigem(o)}
      </span>
    </fieldset>
  );
};

const ResultadoConsulta: React.FC<{
  resp: RtcResponse; validacaoVigente: boolean;
  onIndicador: (v: string) => void; onClassificacao: (cst: string, cls: string) => void;
}> = ({ resp, validacaoVigente, onIndicador, onClassificacao }) => {
  const lista = (v: unknown) => ((v as { data?: unknown })?.data as Record<string, unknown>[] | undefined) ?? [];
  const ind = lista(resp.result.indicators);
  const cls = lista(resp.result.classifications);
  const val = (resp.result.validation as { data?: { valido?: boolean } } | null)?.data;
  return (
    <div className="pf-stack rtc-resultado" aria-live="polite">
      {val && (validacaoVigente
        ? <Alert variant={val.valido ? 'success' : 'error'} title={val.valido ? 'Combinação compatível' : 'Combinação incompatível'}>
            {val.valido ? 'A calculadora confirma indicador e classificação para a NBS e a data.' : 'A calculadora não confirma este indicador com esta classificação para a NBS e a data.'}
            {' '}Isto não confirma a aceitação da DPS pela Sefin.
          </Alert>
        : <p className="rtc-nota" role="status">Indicador ou classificação alterados: consulte de novo para conferir a combinação.</p>)}
      <h3 className="rtc-h3">Indicadores da operação ({ind.length})</h3>
      {ind.length === 0 ? <p className="rtc-nota">Nenhum indicador para a NBS e a data.</p> : (
        <div className="rtc-tabela-wrap"><table className="rtc-tabela">
          <thead><tr><th scope="col">cIndOp</th><th scope="col">Operação</th><th scope="col">Local de incidência</th><th scope="col"><span className="sr-only">Ação</span></th></tr></thead>
          <tbody>{ind.map((r, i) => <tr key={i}>
            <td className="ui-mono">{String(r.cIndOp ?? '—')}</td><td>{String(r.tipoOperacao ?? '—')}</td><td>{String(r.localIncidencia ?? '—')}</td>
            <td><Button size="sm" variant="ghost" onClick={() => onIndicador(String(r.cIndOp))} aria-label={`Usar indicador ${String(r.cIndOp)}`}>Usar</Button></td>
          </tr>)}</tbody>
        </table></div>)}
      <h3 className="rtc-h3">Situações e classificações ({cls.length})</h3>
      {cls.length === 0 ? <p className="rtc-nota">Nenhuma classificação para a NBS e a data.</p> : (
        <div className="rtc-tabela-wrap"><table className="rtc-tabela">
          <thead><tr><th scope="col">CST</th><th scope="col">cClassTrib</th><th scope="col">Descrição</th><th scope="col"><span className="sr-only">Ação</span></th></tr></thead>
          <tbody>{cls.map((r, i) => <tr key={i}>
            <td className="ui-mono">{String(r.codigoSituacaoTributaria ?? '—')}</td>
            <td className="ui-mono">{String(r.codigoClassificacaoTributaria ?? '—')}</td>
            <td>{String(r.descricaoClassificacaoTributaria ?? r.descricaoSituacaoTributaria ?? '—')}</td>
            <td><Button size="sm" variant="ghost" aria-label={`Usar classificação ${String(r.codigoClassificacaoTributaria)}`}
              onClick={() => onClassificacao(String(r.codigoSituacaoTributaria), String(r.codigoClassificacaoTributaria))}>Usar</Button></td>
          </tr>)}</tbody>
        </table></div>)}
      <details className="rtc-detalhes"><summary>Detalhes técnicos (JSON)</summary><pre>{JSON.stringify(resp.result, null, 2)}</pre></details>
    </div>
  );
};

const ResultadoDaBase: React.FC<{ r: C.ResultadoBase; onUsar: (v: string) => void }> = ({ r, onUsar }) => {
  const usar = r.baseRG ? C.baseParaCampo(r.baseRG) : null;
  return (
    <div className="pf-stack rtc-resultado" aria-live="polite">
      {r.erros.length > 0 && <Alert variant="error" title="A calculadora apontou erros">{r.erros.join(' ')}</Alert>}
      {r.avisos.length > 0 && <Alert variant="warning" title="Avisos da calculadora">{r.avisos.join(' ')}</Alert>}
      <div className="pf-grid-tiles">
        <InfoTile label="Base IBS/CBS (regime geral)">{r.baseRG != null ? brl(r.baseRG) : '—'}</InfoTile>
        {r.baseSN != null && <InfoTile label="Base no Simples Nacional">{brl(r.baseSN)}</InfoTile>}
      </div>
      <table className="rtc-tabela rtc-memoria">
        <caption>Memória da base</caption>
        <tbody>{r.memoria.map(m => <tr key={m.label}>
          <td aria-label="Operação">{m.op === '+' ? '+' : m.op === '-' ? '−' : '·'}</td>
          <th scope="row">{m.label}</th>
          <td className="ui-num">{m.value != null ? brl(m.value) : '—'}</td>
          <td className="rtc-nota">{m.note || (m.op === '0' ? 'não deduz' : '')}</td>
        </tr>)}</tbody>
      </table>
      {usar && <div><Button size="sm" variant="secondary" onClick={() => onUsar(usar)}>Usar esta base no cálculo (seção 4)</Button></div>}
      <small className="rtc-nota">{r.appVersion || r.dbVersion
        ? `Calculadora ${r.appVersion ?? '—'} · base de dados ${r.dbVersion ?? '—'}`
        : 'A calculadora não informa a versão neste cálculo de base.'}</small>
    </div>
  );
};

const ResultadoDoCalculo: React.FC<{
  c: { r: C.ResultadoCalculo; resp: RtcResponse; situacao: C.Situacao }; comp: C.LinhaComparacao[];
  fonte: RtcSource | null; simulacao: boolean;
}> = ({ c, comp, fonte, simulacao }) => {
  const { r } = c;
  const linhas: [string, C.Tributo][] = [['CBS', r.cbs], ['IBS estadual', r.ibsUf], ['IBS municipal', r.ibsMun]];
  return (
    <div className="pf-stack rtc-resultado" aria-live="polite">
      <div className="rtc-situacao">
        <Badge status={SITUACAO_BADGE[c.situacao]} customLabel={C.SITUACAO_ROTULO[c.situacao]} size="md" />
        <span className="rtc-nota">{c.situacao === 'simulado'
          ? 'Simulação: dados ajustados ou alíquotas informadas. Não vale como conferência da nota.'
          : 'Calculado pela calculadora oficial com os dados acima. Não é autorização: a Sefin calcula e autoriza os valores da nota.'}</span>
      </div>
      <div className="pf-grid-tiles">
        <InfoTile label="Base de cálculo">{brl(r.base)}</InfoTile>
        <InfoTile label="CBS">{brl(r.cbs.valor)}</InfoTile>
        <InfoTile label="IBS estadual">{brl(r.ibsUf.valor)}</InfoTile>
        <InfoTile label="IBS municipal">{brl(r.ibsMun.valor)}</InfoTile>
        <InfoTile label="Total IBS + CBS" variant="outline">{brl(r.total)}</InfoTile>
      </div>
      <div className="rtc-tabela-wrap"><table className="rtc-tabela">
        <caption>Alíquotas</caption>
        <thead><tr><th scope="col">Tributo</th><th scope="col">Nominal</th><th scope="col">Redução</th><th scope="col">Efetiva</th><th scope="col">Valor</th></tr></thead>
        <tbody>{linhas.map(([n, t]) => <tr key={n}>
          <th scope="row">{n}</th><td className="ui-num">{pct(t.nominal)}</td>
          <td className="ui-num">{t.reducao == null ? 'sem redução' : pct(t.reducao)}</td>
          <td className="ui-num">{pct(t.efetiva)}</td><td className="ui-num">{brl(t.valor)}</td>
        </tr>)}</tbody>
      </table></div>
      {r.avisoSimulacao && <Alert variant="warning" title="Dados simulados pela calculadora">A calculadora informou o uso de dados simulados (código {r.avisoSimulacao}).</Alert>}
      {fonte?.source.kind === 'DOCUMENT' && (
        fonte.official ? (
          <div className="rtc-tabela-wrap"><table className="rtc-tabela">
            <caption>Comparação com os valores autorizados na nota{simulacao ? ' (simulação: diferenças esperadas)' : ''}</caption>
            <thead><tr><th scope="col">Item</th><th scope="col">Calculado</th><th scope="col">Na nota</th><th scope="col">Conferência</th></tr></thead>
            <tbody>{comp.map(l => <tr key={l.rotulo} data-igual={String(l.igual)}>
              <th scope="row">{l.rotulo}</th>
              <td className="ui-num">{l.percentual ? pct(l.calculado) : brl(l.calculado)}</td>
              <td className="ui-num">{l.oficial == null ? 'não informado' : l.percentual ? pct(l.oficial) : brl(l.oficial)}</td>
              <td>{l.igual === null ? '—' : l.igual ? 'Igual' : <strong>Diferente</strong>}</td>
            </tr>)}</tbody>
          </table></div>
        ) : <p className="rtc-nota">A nota não traz o grupo IBS/CBS calculado pela Sefin: não há valores oficiais para comparar.</p>
      )}
      {r.memoria.length > 0 && (
        <div>
          <h3 className="rtc-h3">Memória de cálculo</h3>
          <ul className="rtc-memoria-lista">{r.memoria.map(m => <li key={m.rotulo}><strong>{m.rotulo}:</strong> {m.texto}</li>)}</ul>
        </div>
      )}
      <small className="rtc-nota">Fonte: {c.resp.source} · revisão {c.resp.revision} · calculadora {r.appVersion ?? '—'} · base de dados {r.dbVersion ?? '—'} · CST {r.cst ?? '—'} / {r.cClassTrib ?? '—'}</small>
      <details className="rtc-detalhes"><summary>Detalhes técnicos (JSON)</summary><pre>{JSON.stringify(c.resp.result, null, 2)}</pre></details>
    </div>
  );
};
