// Troca do perfil de serviço no rascunho: o que o novo perfil preenche, o que foi editado (não sobrescrito sem
// decisão), o que vinha do perfil anterior (limpo) e o aviso depois de salvar (sem validar). Dados fictícios.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';
import type { ServiceProfile } from '@ctrl-fiscal/api-client';
import {
  AVISO_TROCA_SALVA, planejarTroca, resultadoTroca, resumoTroca, valoresDoPerfil, valoresVazios, type ValoresServico,
} from '../src/components/trocaPerfil.ts';

const IBS = { operation_indicator: '100301', cst: '000', class_code: '000001' };
const perfil = (id: string, over: Partial<ServiceProfile>): ServiceProfile => ({
  id, name: id, national_code: '', municipal_code: null, nbs_code: null, description: null, issqn_taxation: null,
  pis_cofins_cst: null, ibs_cbs: null, status: 'APPROVED', version: 1, ...over,
} as unknown as ServiceProfile);

const P1 = perfil('P1', { national_code: '071601', nbs_code: '101032000', municipal_code: '001',
  description: 'Supressão vegetal fictícia', issqn_taxation: 'TAXABLE', pis_cofins_cst: '01', ibs_cbs: IBS as any });
const P2 = perfil('P2', { national_code: '010101', nbs_code: '115021000', description: 'Desenvolvimento fictício',
  issqn_taxation: 'TAXABLE', ibs_cbs: { operation_indicator: '100301', class_code: '200001' } as any });
const SEM_IBS = perfil('P4', { national_code: '010201', description: 'Programação fictícia' });

/** Formulário com os valores do perfil (como logo depois de aplicá-lo ou ao reabrir um rascunho vinculado). */
const comPerfil = (p: ServiceProfile): ValoresServico => ({ ...valoresVazios(), issqn_taxation: 'TAXABLE', ...valoresDoPerfil(p) });

test('troca logo após selecionar: todos os campos do perfil anterior passam a ser os do novo, sem perguntar', () => {
  const atual = comPerfil(P1);
  const plano = planejarTroca(atual, P1, P2, true);
  assert.deepEqual(plano.conflitos, []);
  const r = resultadoTroca(atual, plano, false);
  assert.equal(r.national_code, '010101');
  assert.equal(r.nbs_code, '115021000');
  assert.equal(r.description, 'Desenvolvimento fictício');
  assert.equal(r['ibs.class_code'], '200001');
  assert.equal(r['ibs.cst'], '200'); // CST derivado do cClassTrib (E0959)
  // o que só existia pelo P1 e o P2 não define é limpo (cTribMun e CST PIS/COFINS de outro serviço)
  assert.equal(r.municipal_code, '');
  assert.equal(r.pis_cofins_cst, '');
  assert.deepEqual(plano.limpar.map((m) => m.campo).sort(), ['municipal_code', 'pis_cofins_cst']);
  assert.equal(plano.ibsHabilitado, true);
});

test('rascunho reaberto: o perfil vinculado é a referência dos campos "do perfil"; ida e volta restaura', () => {
  const ida = resultadoTroca(comPerfil(P1), planejarTroca(comPerfil(P1), P1, P2, true), false);
  const volta = planejarTroca(ida, P2, P1, true);
  assert.deepEqual(volta.conflitos, []);
  assert.deepEqual(resultadoTroca(ida, volta, false), comPerfil(P1));
});

test('campos editados (personalizados) não são sobrescritos sem decisão: conflito com as duas escolhas', () => {
  const atual = { ...comPerfil(P1), nbs_code: '101010100', description: 'Descrição escrita por mim' };
  const plano = planejarTroca(atual, P1, P2, true);
  assert.deepEqual(plano.conflitos.map((c) => c.campo).sort(), ['description', 'nbs_code']);
  const manter = resultadoTroca(atual, plano, false);
  assert.equal(manter.nbs_code, '101010100');
  assert.equal(manter.description, 'Descrição escrita por mim');
  assert.equal(manter.national_code, '010101'); // o resto troca mesmo assim
  const substituir = resultadoTroca(atual, plano, true);
  assert.equal(substituir.nbs_code, '115021000');
  assert.equal(substituir.description, 'Desenvolvimento fictício');
  assert.match(resumoTroca(plano, false).join('\n'), /cNBS: mantido “101010100” \(editado; o perfil sugere “115021000”\)/);
  assert.match(resumoTroca(plano, true).join('\n'), /substituído por decisão sua/);
});

test('editado que o novo perfil não define é mantido e informado, nunca limpo', () => {
  const atual = { ...comPerfil(P1), municipal_code: '002' }; // cTribMun digitado (P1 tinha 001)
  const plano = planejarTroca(atual, P1, P2, true);
  assert.deepEqual(plano.mantidos, ['municipal_code']);
  assert.equal(resultadoTroca(atual, plano, false).municipal_code, '002');
  assert.match(resumoTroca(plano, false).join('\n'), /cTribMun: mantido/);
});

test('rascunho de nota anterior: valores do XML iguais ao perfil da operação são trocados; diferentes, perguntados', () => {
  // perfil da operação criado a partir da nota (mesmos códigos do XML); o tomador não faz parte da troca
  const operacao = perfil('OP', { national_code: '072101', issqn_taxation: 'TAXABLE', pis_cofins_cst: '01',
    status: 'PENDING_REVIEW' });
  const daNota = { ...valoresVazios(), national_code: '072101', description: 'Servico fixture 4321',
    issqn_taxation: 'TAXABLE', pis_cofins_cst: '01' };
  const plano = planejarTroca(daNota, operacao, P2, false);
  // a discriminação veio da nota (não do perfil): decisão explícita
  assert.deepEqual(plano.conflitos.map((c) => c.campo), ['description']);
  const r = resultadoTroca(daNota, plano, false);
  assert.equal(r.national_code, '010101');
  assert.equal(r.pis_cofins_cst, ''); // vinha do perfil da operação; o P2 não define
  assert.equal(r.description, 'Servico fixture 4321');
  assert.equal(plano.ibsHabilitado, true); // P2 define o grupo IBS/CBS
  assert.deepEqual(Object.keys(r).sort(), Object.keys(valoresVazios()).sort()); // só campos do serviço
});

test('primeira aplicação: vazio e valor padrão do formulário não contam como edição', () => {
  const novo = { ...valoresVazios(), issqn_taxation: 'TAXABLE' };
  const plano = planejarTroca(novo, null, P1, false);
  assert.deepEqual(plano.conflitos, []);
  assert.deepEqual(resultadoTroca(novo, plano, false), comPerfil(P1));
  const imune = perfil('IM', { national_code: '010101', issqn_taxation: 'IMMUNE' });
  assert.equal(resultadoTroca(novo, planejarTroca(novo, null, imune, false), false).issqn_taxation, 'IMMUNE');
});

test('perfil sem IBS/CBS: grupo aplicado pelo anterior é limpo e desabilitado; IBS digitado permanece', () => {
  const plano = planejarTroca(comPerfil(P1), P1, SEM_IBS, true);
  const r = resultadoTroca(comPerfil(P1), plano, false);
  assert.equal(r['ibs.class_code'], '');
  assert.equal(plano.ibsHabilitado, false);
  const digitado = { ...comPerfil(P1), 'ibs.class_code': '000002', 'ibs.cst': '000' };
  const p2 = planejarTroca(digitado, P1, SEM_IBS, true);
  assert.equal(p2.ibsHabilitado, true);
  assert.equal(resultadoTroca(digitado, p2, false)['ibs.class_code'], '000002');
});

test('mesmo valor no novo perfil: nada a fazer nem a perguntar', () => {
  const p1b = perfil('P1b', { ...P1, id: 'P1b', description: 'Outra descrição' } as any);
  const plano = planejarTroca(comPerfil(P1), P1, p1b, true);
  assert.deepEqual(plano.aplicar.map((m) => m.campo), ['description']);
  assert.deepEqual(plano.conflitos, []);
});

test('salvar a troca não valida: só avisa que a validação anterior deixou de valer e aponta o botão Validar', () => {
  assert.match(AVISO_TROCA_SALVA, /validação anterior deixou de valer/);
  assert.match(AVISO_TROCA_SALVA, /“Validar”/);
});

test('validação (consulta oficial da alíquota do ISS) só nos handlers do botão Validar, nunca ao salvar', () => {
  // Cada chamada validateDraft( nas telas do rascunho fica dentro de uma função handleValidate*.
  const arquivos = ['../src/pages/NovaNfsePage.tsx', '../src/pages/DraftsPage.tsx', '../src/components/trocaPerfil.ts',
    '../src/components/ServiceProfilePicker.tsx'];
  const dentro: string[] = [];
  for (const rel of arquivos) {
    let funcao = '';
    for (const linha of readFileSync(new URL(rel, import.meta.url), 'utf-8').split(/\r?\n/)) {
      const m = linha.match(/const (\w+) = (?:async )?\(/);
      if (m) funcao = m[1];
      if (linha.includes('validateDraft(')) dentro.push(`${rel.split('/').pop()}:${funcao}`);
    }
  }
  assert.deepEqual(dentro.sort(), [
    'DraftsPage.tsx:handleValidateDraft', 'DraftsPage.tsx:handleValidateInEditor', 'NovaNfsePage.tsx:handleValidateDraft',
  ]);
});
