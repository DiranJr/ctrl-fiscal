// Conferência IBS/CBS: máscaras BR, fuso do workspace, origem dos campos, ausente ≠ zero, montagem das requisições,
// leitura do resultado real da calculadora (formato da revisão fixada), comparação com a nota e situação.
import assert from 'node:assert/strict';
import { test } from 'node:test';
import type { RtcSource } from '@ctrl-fiscal/api-client';
import {
  aliquotaApi, ajustado, baseParaCampo, comparar, dataApi, dhFatoGerador, editar, editarAjustes, estadoVazio,
  horaApi, lerBase, lerCalculo, lerDestino, montarBase, montarCalculo, montarConsulta, moedaApi, moedaBr,
  preencher, situacaoDoCalculo, situacaoDoErro, somar, textoOrigem, urlConferencia,
} from '../src/components/rtcConferencia.ts';

const campo = (key: string, value: unknown, kind = 'XML', detail = 'infNFSe/DPS/infDPS/x') => ({ key, label: key, value, origin: { kind, detail } });
const FONTE = {
  source: { kind: 'DOCUMENT', id: 'd1', status: 'AUTHORIZED', environment: 'mock', read_only: true, origin: 'OFFICIAL_XML' },
  fields: [
    campo('data_fato_gerador', '2026-10-08'), campo('hora_fato_gerador', null, 'MISSING', 'A nota não tem hora.'),
    campo('nbs', '101021100'), campo('ctribnac', '072101'), campo('cindop', '100301'), campo('cst', '000'),
    campo('cclasstrib', '000001'), campo('municipio', '1505536'), campo('uf', 'PA', 'DERIVED'),
    campo('vserv', '15000.00'), campo('vdescincond', null, 'MISSING', 'A nota não traz vDescIncond.'),
    campo('vissqn', '300.00'), campo('vpis', '97.50'), campo('vcofins', '450.00'), campo('ajustes', []),
    campo('opsimpnac', '1'), campo('regapibscbssn', null, 'DERIVED', 'Não se aplica.'), campo('situacao', 'comum', 'DERIVED'),
  ],
  missing: ['hora_fato_gerador', 'vdescincond'], not_in_base: [],
  official: { vbc: '1000.00', p_ibs_uf: '0.1000', p_red_ibs_uf: null, p_efet_ibs_uf: '0.1000', v_ibs_uf: '1.00',
    p_ibs_mun: '0.0000', p_red_ibs_mun: null, p_efet_ibs_mun: '0.0000', v_ibs_mun: '0.00', v_ibs: '1.00',
    p_cbs: '0.9000', p_red_cbs: null, p_efet_cbs: '0.9000', v_cbs: '9.10' },
  notice: '',
} as unknown as RtcSource;

// Resposta real (revisão 0d4b073, app 1.7.3, db V0074) de /regime-geral, com e sem redução.
const REAL = { app_version: '1.7.3', db_version: 'V0074', simulation_warning: null, data: { objetos: [{ nObj: 1, calculoSimulado: false,
  tribCalc: { IBSCBS: { CST: '000', cClassTrib: '000001', gIBSCBS: { vBC: '1000.00', gIBSUF: { pIBSUF: '0.10', vIBSUF: '1.00' },
    gIBSMun: { pIBSMun: '0.00', vIBSMun: '0.00' }, vIBS: '1.00', gCBS: { pCBS: '0.90', vCBS: '9.00' } },
  memoriaCalculo: { cbs: 'Base R$ 1.000,00, alíquota 0,90%.', ibsUF: 'uf', ibsMun: 'mun' } } } }] } };
const REDUZIDO = { data: { objetos: [{ calculoSimulado: false, tribCalc: { IBSCBS: { CST: '200', cClassTrib: '200052', gIBSCBS: {
  vBC: '1000.00', gIBSUF: { pIBSUF: '0.10', gRed: { pRedAliq: '30.00', pAliqEfet: '0.07' }, vIBSUF: '0.70' },
  gIBSMun: { pIBSMun: '0.00', gRed: { pRedAliq: '30.00', pAliqEfet: '0.00' }, vIBSMun: '0.00' }, vIBS: '0.70',
  gCBS: { pCBS: '0.90', gRed: { pRedAliq: '30.00', pAliqEfet: '0.63' }, vCBS: '6.30' } } } } }] } };

test('máscaras BR de moeda e alíquota sem float', () => {
  assert.equal(moedaBr('1234.5'), '1.234,50');
  assert.equal(moedaBr('15000.00'), '15.000,00');
  assert.equal(moedaApi('1.234,56'), '1234.56');
  assert.equal(moedaApi('1234,5'), '1234.50');
  assert.equal(moedaApi('0'), '0.00');
  assert.equal(moedaApi('12.34'), null);  // ponto como decimal é ambíguo: recusado
  assert.equal(moedaApi('1,234'), null);
  assert.equal(moedaApi('-1,00'), null);
  assert.equal(moedaApi('99999999999999,00'), null);
  assert.equal(moedaApi('9999999999999,99'), '9999999999999.99');
  assert.equal(aliquotaApi('0,9'), '0.9000');
  assert.equal(aliquotaApi('17,1234'), '17.1234');
  assert.equal(aliquotaApi('17,12345'), null);  // 5 casas: fora do leiaute
  assert.equal(aliquotaApi('100'), '100.0000');
  assert.equal(aliquotaApi('100,01'), null);
});

test('data e hora: formato BR, data inexistente e sem fração de segundo', () => {
  assert.equal(dataApi('08/10/2026'), '2026-10-08');
  assert.equal(dataApi('31/02/2026'), null);
  assert.equal(horaApi('9:05'), '09:05:00');
  assert.equal(horaApi('09:05:30'), '09:05:30');
  assert.equal(horaApi('09:05:30.5'), null);
  assert.equal(horaApi('24:00'), null);
});

test('fuso do workspace, não o do navegador', () => {
  assert.equal(dhFatoGerador('2026-12-02', '10:00:00', 'America/Sao_Paulo'), '2026-12-02T10:00:00-03:00');
  assert.equal(dhFatoGerador('2026-12-02', '10:00:00', 'America/Manaus'), '2026-12-02T10:00:00-04:00');
  assert.equal(dhFatoGerador('2026-12-02', '10:00:00', 'America/Noronha'), '2026-12-02T10:00:00-02:00');
  assert.equal(dhFatoGerador('2026-12-02', '23:30:00', 'UTC'), '2026-12-02T23:30:00+00:00');
});

test('preenche da origem com a origem de cada campo; ausente fica vazio, sem zero e sem hora inventada', () => {
  const e = preencher(FONTE);
  assert.equal(e.campos.data.valor, '08/10/2026');
  assert.equal(e.campos.vserv.valor, '15.000,00');
  assert.equal(e.campos.vserv.origem.kind, 'XML');
  assert.equal(e.campos.vdescincond.valor, '');
  assert.equal(e.campos.vdescincond.origem.kind, 'MISSING');
  assert.equal(e.campos.hora.valor, '');
  assert.equal(e.campos.base.valor, '');  // base nunca é preenchida com bruto ou líquido
  assert.deepEqual(e.ajustes, []);
  assert.equal(e.campos.uf.origem.kind, 'DERIVED');
});

test('ajuste manual é marcado como simulação e volta à origem ao desfazer; a origem não muda', () => {
  const e0 = preencher(FONTE);
  const e1 = editar(e0, 'vserv', '14.000,00');
  assert.equal(e1.campos.vserv.origem.kind, 'ADJUSTED');
  assert.match(e1.campos.vserv.origem.detail, /15\.000,00/);
  assert.equal(ajustado(e1), true);
  assert.equal(e0.campos.vserv.valor, '15.000,00');  // estado anterior intacto
  const e2 = editar(e1, 'vserv', '15.000,00');
  assert.equal(e2.campos.vserv.origem.kind, 'XML');
  assert.equal(ajustado(e2), false);
  const e3 = editar(e2, 'vdescincond', '0,00');  // ausente informado: manual, não ajuste
  assert.equal(e3.campos.vdescincond.origem.kind, 'MANUAL');
  assert.equal(ajustado(e3), false);
  const e4 = editarAjustes(e3, [{ tipo: '101', valor: '10,00', descricao: '' }]);
  assert.equal(e4.ajustesOrigem.kind, 'ADJUSTED');
  assert.equal(editarAjustes(e4, []).ajustesOrigem.kind, 'XML');
});

test('base: componentes ausentes pedidos campo a campo antes de calcular; zero só quando informado', () => {
  const e = preencher(FONTE);
  const r = montarBase(e);
  assert.equal(r.body, null);
  assert.deepEqual(Object.keys(r.erros), ['vdescincond']);
  assert.match(r.erros.vdescincond!, /Ausente não é zero/);
  const ok = montarBase(editar(e, 'vdescincond', '0,00'));
  assert.deepEqual(ok.body, { year: 2026, opSimpNac: '1', situacao: 'comum', vServ: '15000.00', vDescIncond: '0.00',
    vISSQN: '300.00', vPIS: '97.50', vCOFINS: '450.00', ajustes: [] });
  const sn = montarBase(editar(editar(e, 'vdescincond', '0,00'), 'opsimpnac', '3'));
  assert.match(sn.erros.regapibscbssn!, /regime de apuração/);
  const semAjuste = montarBase(editarAjustes(editar(e, 'vdescincond', '0,00'), null));
  assert.match(semAjuste.erros.ajustes!, /confirme que não há/);
  const outros = montarBase(editarAjustes(editar(e, 'vdescincond', '0,00'), [{ tipo: '199', valor: '1,00', descricao: ' ' }]));
  assert.match(outros.erros.ajustes!, /199.*descrição/);
  const loc = montarBase(editar(editar(e, 'vdescincond', '0,00'), 'situacao', 'locacao9903'));
  assert.match(loc.erros.situacao!, /99\.03/);
});

test('base em 2027: PIS/COFINS deixam de ser exigidos; ISSQN segue até 2032', () => {
  let e = editar(editar(preencher(FONTE), 'vdescincond', '0,00'), 'data', '10/03/2027');
  e = editar(editar(editar(e, 'vpis', ''), 'vcofins', ''), 'vissqn', '');
  assert.deepEqual(Object.keys(montarBase(e).erros), ['vissqn']);
});

test('consulta: data e NBS obrigatórias; indicador e classificação juntos', () => {
  const e = preencher(FONTE);
  assert.deepEqual(montarConsulta(e).body, { on: '2026-10-08', nbs: '101021100', cIndOp: '100301', cClassTrib: '000001', cTribNac: '072101' });
  const so = montarConsulta(editar(e, 'cclasstrib', ''));
  assert.match(so.erros.cclasstrib!, /informe também/);
  assert.match(montarConsulta(estadoVazio()).erros.data!, /data de emissão não é usada/);
});

test('cálculo: exige hora, local da operação coerente e base; não usa bruto/líquido; alíquotas só a partir de 2027', () => {
  const e = preencher(FONTE);
  const r = montarCalculo(e, 'America/Sao_Paulo');
  assert.equal(r.body, null);
  assert.deepEqual(Object.keys(r.erros).sort(), ['base', 'hora']);
  assert.match(r.erros.base!, /bruto ou líquido não é usado/);
  let ok = editar(editar(e, 'hora', '10:00:00'), 'base', '1.000,00');
  assert.deepEqual(montarCalculo(ok, 'America/Sao_Paulo').body, { occurred_at: '2026-10-08T10:00:00-03:00',
    municipality: 1505536, uf: 'PA', nbs: '101021100', cst: '000', cClassTrib: '000001', base: '1000.00' });
  assert.match(montarCalculo(editar(ok, 'uf', 'SP'), 'America/Sao_Paulo').erros.uf!, /é de PA/);
  ok = editar(ok, 'data', '10/03/2027');
  const sim = montarCalculo(ok, 'America/Sao_Paulo');
  assert.deepEqual(Object.keys(sim.erros).sort(), ['p_cbs', 'p_ibs_mun', 'p_ibs_uf']);
  assert.match(sim.erros.p_cbs!, /não é extrapolada/);
  ok = editar(editar(editar(ok, 'p_cbs', '8,8'), 'p_ibs_uf', '0,05'), 'p_ibs_mun', '0,0512');
  assert.deepEqual(montarCalculo(ok, 'America/Sao_Paulo').body!.nominal_rates, { cbs: '8.8000', ibsEstadual: '0.0500', ibsMunicipal: '0.0512' });
});

test('resultado real: valores, alíquotas nominal/reduzida/efetiva, memória e versões', () => {
  const r = lerCalculo(REAL)!;
  assert.equal(r.base, '1000.00');
  assert.deepEqual(r.cbs, { nominal: '0.90', reducao: null, efetiva: '0.90', valor: '9.00' });
  assert.equal(r.total, '10.00');
  assert.equal(r.dbVersion, 'V0074');
  assert.equal(r.memoria.length, 3);
  const red = lerCalculo(REDUZIDO)!;
  assert.deepEqual(red.cbs, { nominal: '0.90', reducao: '30.00', efetiva: '0.63', valor: '6.30' });
  assert.equal(red.total, '7.00');
  assert.equal(lerCalculo({ data: { objetos: [] } }), null);
  assert.equal(somar('0.70', '6.3'), '7.00');
  assert.equal(somar('1', null), null);
});

test('comparação com a nota: igualdade numérica exata e divergência apontada', () => {
  const linhas = comparar(lerCalculo(REAL)!, FONTE.official);
  const por = Object.fromEntries(linhas.map(l => [l.rotulo, l]));
  assert.equal(por['Base de cálculo'].igual, true);
  assert.equal(por['CBS — alíquota nominal'].igual, true);  // 0.90 = 0.9000
  assert.equal(por['CBS — valor'].igual, false);  // 9.00 × 9.10
  assert.equal(por['CBS — redução'], undefined);  // a nota não traz redução: linha omitida
  assert.deepEqual(comparar(lerCalculo(REAL)!, null), []);
});

test('base da calculadora: memória, erros e uso explícito na seção 4', () => {
  const b = lerBase({ data: { baseRG: '883.5', baseSN: null, avisos: [], erros: [{ codigo: 'E1', mensagem: 'Falha' }] },
    memory: [{ label: 'ISSQN', value: '30.00', op: '-' }], db_version: 'V0074' });
  assert.equal(b.baseRG, '883.5');
  assert.deepEqual(b.erros, ['Falha']);
  assert.equal(baseParaCampo('883.5'), '883,50');
  assert.equal(baseParaCampo('-1'), null);
});

test('situação: recusa = incompatível, serviço fora = indisponível, ajuste/2027 = simulado', () => {
  assert.equal(situacaoDoErro('RTC_INPUT_REJECTED', 422), 'incompativel');
  assert.equal(situacaoDoErro('RTC_DISABLED', 503), 'indisponivel');
  assert.equal(situacaoDoErro(undefined, undefined), 'indisponivel');  // rede
  assert.equal(situacaoDoErro('VALIDATION_ERROR', 422), null);  // erro do formulário: fica no campo
  const e = preencher(FONTE);
  assert.equal(situacaoDoCalculo(lerCalculo(REAL)!, e), 'calculado');
  assert.equal(situacaoDoCalculo(lerCalculo(REAL)!, editar(e, 'vserv', '1,00')), 'simulado');
});

test('link para a conferência: rascunho exige versão; parâmetros inválidos são ignorados', () => {
  const u = urlConferencia({ companyId: 'c1', origem: 'rascunho', id: 'r1', ambiente: 'mock', versao: 3 });
  assert.equal(u, '?view=calculadora-rtc&company_id=c1&origem=rascunho&id=r1&ambiente=mock&versao=3');
  assert.deepEqual(lerDestino(u), { companyId: 'c1', origem: 'rascunho', id: 'r1', ambiente: 'mock', versao: 3 });
  assert.equal(lerDestino('?origem=rascunho&id=r1&ambiente=mock'), null);
  assert.equal(lerDestino('?origem=outro&id=r1&ambiente=mock'), null);
  assert.equal(lerDestino('?view=calculadora-rtc'), null);
});

test('texto da origem não repete o rótulo', () => {
  assert.equal(textoOrigem({ kind: 'XML', detail: 'XML oficial · infDPS/dCompet' }), 'XML oficial · infDPS/dCompet');
  assert.equal(textoOrigem({ kind: 'DERIVED', detail: 'Do código IBGE.' }), 'Derivado — Do código IBGE.');
  assert.equal(textoOrigem({ kind: 'MANUAL', detail: '' }), 'Informado aqui');
});
